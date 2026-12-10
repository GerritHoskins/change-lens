"""The `extract` stage (03 §2, 03a P5.1; I-2): visible blocks -> ExtractedFacts with exact locators.

Visible blocks are sent in chunks, numbered, as untrusted data; a block longer than one chunk is
cut into pieces first (`pieces`). The model returns a `FactList`
whose facts name a block number and a quote; the quote is located deterministically in that
block's page text (whitespace-flexible), so every locator is ours and `raw_text` is always the
exact parsed slice. Facts whose quote cannot be found are dropped and counted, never guessed.

A chunk whose output is still invalid after the adapter's one retry is marked unextracted and the
comparison becomes partial (AC-11). Unavailability and the cost ceiling propagate: there is no
fallback model (06, 2026-10-31), so the job is retried later instead.

Results are cached per version (03 §2, AD-4) under a key that covers the version hash, this
stage's prompt and schema, and the model config, so any change invalidates the cache. Results with
unextracted chunks are never cached.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Optional, Protocol, Sequence

from changelens.llm.errors import LlmOutputInvalid
from changelens.llm.schemas import FACT_LIST
from changelens.pipeline.types import Block, ExtractedFact, Locator, ParsedDocument
from changelens.topics import canonical_category

EXTRACT_VERSION = "extract-v7"  # O-14: financial budget, approval wording and distinct facts per topic
CHUNK_CHARS = 6000
CONFIDENCE = {"high": 0.9, "medium": 0.6, "low": 0.3}

SYSTEM = """You extract the facts of a client brief so two versions can be compared later.

The data block holds one version's visible text as numbered lines: "[n] text". Return every
fact that a later version could add, change or drop:
- deliverable: what is produced or done, including its format, technical spec, style or tone
  (a page, a video, "exported in 1080p", "delivered as SVG", "warm and playful").
- quantity: an amount of work; an item whose main point is a number of units (8 page templates,
  3 videos, 24 pages, 15 photographs).
- date_deadline: a date, deadline, duration or milestone.
- responsibility_owner: who provides, does, organises or owns a task.
- approval_wording: who signs off, approves or must confirm something, and how binding it is.
  This is wording in the brief, not a record that the client actually approved.
- budget: financial budgets, fees, prices, VAT, payment amounts and payment conditions.
  Counts of work belong to quantity; dates and deadlines belong to date_deadline.
- other_material: any other material term or condition that does not fit a category above.

For each fact:
- subject: a short, stable name for what the fact is about, without its value
  (for example "budget", "deadline", "blog page", "hosting"), lower case.
- value: the value as written (amount, date, name, "included", "excluded"), or null if none.
- block: the number n of the line the quote comes from.
- quote: an exact, contiguous copy of the whole sentence or list item in that line that states the
  fact (it may continue onto the next lines). Copy characters exactly; never paraphrase, shorten or
  complete it.
- ambiguity: "ambiguous_date" if a date could be read two ways (03/04, next Friday),
  "ambiguous_entity" if it is unclear who or what is meant, "ambiguous_value" if the value is
  hedged or unclear (around, TBD, ca.), otherwise null.
- confidence: high, medium or low.

List deliverables one by one when a line lists several. Do not invent facts, values or numbers
that are not in the text. Headings, greetings and notes addressed to the reader are not facts.
A sentence can state facts in more than one topic. Emit a separate fact for each distinct topic,
with its own category, subject and value; the facts may quote the same complete sentence.
For example, "Produce a logo for EUR 800 by 12 June" states a deliverable, a budget and a deadline:
return three facts, all citing that sentence. Never merge topics into one fact or invent a topic
that the sentence does not state.
Return {"facts": []} if there are none."""

# Fingerprint of everything that shapes the output, for the cache key.
PROMPT_HASH = hashlib.sha256((EXTRACT_VERSION + SYSTEM + json.dumps(FACT_LIST, sort_keys=True))
                             .encode()).hexdigest()[:16]


class Llm(Protocol):
    def structured(self, schema: str, system: str, data: Sequence[str]) -> dict: ...


class FactCache(Protocol):
    def get(self, key: str) -> Optional[dict]: ...

    def put(self, key: str, value: dict) -> None: ...


@dataclass
class ExtractionResult:
    facts: list[ExtractedFact] = field(default_factory=list)
    unextracted: list[Locator] = field(default_factory=list)  # first..last block of each failed chunk
    unlocated: int = 0  # model facts whose quote was not found in the cited block's page
    chunks: int = 0
    cached: bool = False

    def to_json(self) -> dict:
        return {"facts": [asdict(f) for f in self.facts],
                "unextracted": [asdict(u) for u in self.unextracted],
                "unlocated": self.unlocated, "chunks": self.chunks}

    @classmethod
    def from_json(cls, d: dict, cached: bool = False) -> "ExtractionResult":
        facts = [ExtractedFact(**{**f, "type": canonical_category(f["type"]),
                                "locator": Locator(**f["locator"])}) for f in d["facts"]]
        return cls(facts, [Locator(**u) for u in d["unextracted"]], d["unlocated"], d["chunks"], cached)


def cache_key(version_sha256: str, model_config_id: str) -> str:
    return hashlib.sha256(f"{version_sha256}|{PROMPT_HASH}|{model_config_id}".encode()).hexdigest()


_SENTENCE_END = re.compile(r"[.!?;:]\s")


def pieces(block: Block, limit: int = CHUNK_CHARS) -> list[Block]:
    """A block of at most `limit` characters as it is; a longer one (a line without a break) in
    pieces of at most `limit`, so no request grows with the length of one line (LR-32). A piece ends
    after the last sentence end in its second half, else at the last white space there, else at the
    limit. Each piece is an exact slice with its own locator, so facts are located as in any block.
    A sentence cut in two is read in two halves; a fact stated across the cut can be missed."""
    text, start = block.text, block.locator.char_start
    if len(text) <= limit:
        return [block]
    out, pos = [], 0
    while pos < len(text):
        end = min(pos + limit, len(text))
        if end < len(text):
            half = pos + limit // 2
            ends = [m.start() + 1 for m in _SENTENCE_END.finditer(text, half, end)]
            spaces = [m.start() for m in _WS.finditer(text, half, end + 1)]
            end = ends[-1] if ends else spaces[-1] if spaces else end
        piece = text[pos:end].rstrip()
        out.append(Block(piece, Locator(start + pos, start + pos + len(piece), block.locator.page),
                         block.hidden, block.hidden_reason))
        pos = end + len(text[end:]) - len(text[end:].lstrip())
    return out


def chunks(blocks: Sequence[Block], limit: int = CHUNK_CHARS) -> list[list[Block]]:
    out: list[list[Block]] = []
    cur: list[Block] = []
    size = 0
    for b in (piece for block in blocks for piece in pieces(block, limit)):
        if cur and size + len(b.text) > limit:
            out.append(cur)
            cur, size = [], 0
        cur.append(b)
        size += len(b.text) + 8
    if cur:
        out.append(cur)
    return out


_WS = re.compile(r"\s+")
_SEP = re.compile(r"(?<=\d)[.,'  ](?=\d{3}\b)")
_TRIM = " \t\r\n.,;:!?\"'()[]*-–"


def normalise(s: Optional[str]) -> str:
    """Comparison form: case-folded, single spaces, digit-group separators removed. I-3 adds dates."""
    if not s:
        return ""
    return _SEP.sub("", _WS.sub(" ", s).strip(_TRIM).casefold())


# The first standalone number in a value (not part of "PDF/X-4" or "v2.1"), and what follows it.
_NUMBER = re.compile(r"(?<![\w/.\-])\d+(?:[.,]\d+)?")
_UNIT = re.compile(r"\s?(?:mm|cm|m|km|inch(?:es)?|ft|px|pt|dpi|ppi|[kmg]b|tb|k?hz|mhz|[km]bps|fps|p|k|"
                   r"s|secs?|seconds?|mins?|minutes?|hrs?|hours?|%|x)(?![\w%])", re.I)
_SIZED = frozenset({"deliverable", "quantity"})


def fact_type(model_type: str, value: str) -> str:
    """The 07 §4 boundary, enforced between deliverable and quantity: a count of things ("3",
    "24 pages", "design packaging for 5 tea flavours") is a quantity, and a measurement of the thing
    delivered ("1080p", "30 seconds", "48 kHz", "3 mm bleed", "2 m by 1 m") is a deliverable. The
    first standalone number decides. The model does not always follow the prompt (I-7), and the two
    versions must type the same item alike to align. Other types are never changed."""
    model_type = canonical_category(model_type)
    m = _NUMBER.search(value or "")
    if model_type not in _SIZED or m is None:
        return model_type
    return "deliverable" if _UNIT.match(value, m.end()) else "quantity"


def locate(doc: ParsedDocument, block: Block, quote: str) -> Optional[Locator]:
    """The quote's exact span on `block`'s page, starting inside the block; None if absent."""
    words = quote.split()
    if not words:
        return None
    page = doc.pages[(block.locator.page or 1) - 1]
    pattern = re.compile(r"\s+".join(re.escape(w) for w in words))
    m = pattern.search(page, block.locator.char_start)
    if m is None or m.start() >= block.locator.char_end:
        return None
    return Locator(m.start(), m.end(), block.locator.page)


_END = re.compile(r"[.!?;](?=\s|$)")
_BULLET = re.compile(r"[\-*•\d\[(A-Z]")


def _breaks_at(page: str, nl: int) -> bool:
    """A line break at `nl` ends a unit unless the next line continues a wrapped sentence."""
    before = page[:nl].rstrip(" \t\r")
    after = page[nl + 1:].lstrip(" \t")
    return not before or before[-1] in ".!?;:" or not after or bool(_BULLET.match(after)) or after.startswith("\n")


def sentence_of(page: str, loc: Locator, wrapped: bool = False, limit: int = 400) -> str:
    """The sentence or list item around a located quote, deterministic (I-3 compares these).
    Only PDF text is `wrapped`: there a line may continue on the next; in text every line ends."""
    start = loc.char_start
    while start > 0 and loc.char_start - start < limit:
        if page[start - 1] == "\n" and (not wrapped or _breaks_at(page, start - 1)):
            break
        if _END.match(page, start - 1) and start - 1 < loc.char_start - 1:
            break
        start -= 1
    end = loc.char_end
    while end < len(page) and end - loc.char_end < limit:
        if page[end] == "\n" and (not wrapped or _breaks_at(page, end)):
            break
        if _END.match(page, end) and end >= loc.char_end - 1:
            end += 1
            break
        end += 1
    return " ".join(page[start:end].split())


def _data(chunk: Sequence[Block]) -> str:
    return "\n".join(f"[{i}] {b.text}" for i, b in enumerate(chunk, 1))


def extract(doc: ParsedDocument, llm: Llm) -> ExtractionResult:
    visible = [b for b in doc.blocks if not b.hidden]  # hidden text never reaches the model (AC-18)
    result = ExtractionResult()
    for chunk in chunks(visible, CHUNK_CHARS):
        result.chunks += 1
        try:
            out = llm.structured("FactList", SYSTEM, [_data(chunk)])
        except LlmOutputInvalid:
            first, last = chunk[0].locator, chunk[-1].locator
            result.unextracted.append(Locator(first.char_start, last.char_end if last.page == first.page
                                              else len(doc.pages[(first.page or 1) - 1]), first.page))
            continue
        for f in out["facts"]:
            n = f["block"]
            loc = locate(doc, chunk[n - 1], f["quote"]) if 1 <= n <= len(chunk) else None
            if loc is None:
                result.unlocated += 1
                continue
            value = normalise(f["value"])
            result.facts.append(ExtractedFact(
                type=fact_type(f["type"], value), raw_text=doc.slice(loc), normalised_value=value,
                locator=loc, status="ambiguous" if f["ambiguity"] else "ok",
                confidence=CONFIDENCE[f["confidence"]], subject=normalise(f["subject"]),
                ambiguity=f["ambiguity"], context=sentence_of(doc.pages[(loc.page or 1) - 1], loc, doc.kind == "pdf")))
    return result


def extract_cached(doc: ParsedDocument, version_sha256: str, model_config_id: str,
                   cache: FactCache, llm: Llm) -> ExtractionResult:
    key = cache_key(version_sha256, model_config_id)
    hit = cache.get(key)
    if hit is not None:
        return ExtractionResult.from_json(hit, cached=True)
    result = extract(doc, llm)
    if not result.unextracted:
        cache.put(key, result.to_json())
    return result
