"""The `verify` stage (03 §2, 03a P5.4; I-5): deterministic, no model calls.

1. Every evidence quote must equal the parsed text at its locator, on the side it names, and the
   evidence must fit the change type: a change cites both sides (AC-1), an omission cites only the
   earlier side (no absence quotes, AC-2..4, AC-9), an addition only the newer side. Anything else
   is withheld and counted, never shown (AC-9, AC-10).
2. Uncertain or low-confidence findings go to "needs review", never shown as certain (AC-10).
3. A block-level diff of the visible text is cross-checked against the kept findings. A changed
   block that no finding covers is an unexplained difference. An "equivalent" verdict comes from
   the model, so it does not count as an explanation: a false equivalence forced by injected text
   still surfaces (AC-18). Blocks that only moved or were reformatted (list marker, capitals) are
   presentation-only (AC-5, AC-6).
4. A one-sided finding (an addition, or an omission of any scope) whose quoted sentence, ignoring
   list marker, spacing and case, is in a contiguous visible span of the other version is dropped: the text
   is on both sides, so nothing was added or left out. This happens when extraction types or
   names the same sentence differently in the two versions, and must not fabricate a change on a
   reordered or unchanged pair (AC-6). Wrapped PDF lines may form that span, but pages, hidden
   blocks and unparsed non-whitespace gaps are barriers. Any edit around it is still caught by (3).
5. An exact duplicate (same change type, category, values and evidence locators as a kept finding)
   is merged into it: it says nothing new. The kept finding takes the lower confidence, so a copy
   that needs review still sends it to review (AC-10). Duplicates arise when one fact is extracted
   twice (I-7).
"""
from __future__ import annotations

import difflib
import re
from collections import Counter

from changelens.pipeline.types import DraftFinding, Evidence, Locator, ParsedDocument, VerifyResult

REVIEW_BELOW = 0.5  # fact confidence under this routes a finding to needs review (medium is 0.6)
SIDES = {"changed": {"earlier", "later"}, "equivalent": {"earlier", "later"},
         "removed": {"earlier"}, "not_addressed": {"earlier"}, "added": {"later"}}


def _quotes_match(f: DraftFinding, docs: dict[str, ParsedDocument]) -> bool:
    return bool(f.evidence) and all(
        0 <= ev.locator.char_start < ev.locator.char_end and docs[ev.side].slice(ev.locator) == ev.quote
        for ev in f.evidence)


def _sides_fit(f: DraftFinding) -> bool:
    sides = {ev.side for ev in f.evidence}
    if f.change_type == "uncertain":  # an omission under unknown scope stays earlier-only
        return sides == {"earlier"} if f.note == "scope_unknown" else bool(sides)
    return sides == SIDES.get(f.change_type, set())


_MARKER = re.compile(r"^(?:[-*+•–]|\d+[.)]|[a-z][.)])\s+", re.I)


def _norm(text: str) -> str:
    return " ".join(text.split())


def _loose(text: str) -> str:
    """Presentation-free form: no list marker, no case. A block equal in this form only moved or
    was reformatted (bullet style, numbering, capitals)."""
    return _MARKER.sub("", _norm(text)).casefold()


def _visible_spans(doc: ParsedDocument) -> list[str]:
    """Exact source slices across adjacent visible blocks on one page, whitespace gaps only.
    Never concatenate disconnected fragments: a hidden block, a page boundary or omitted page
    text must not make an added/omitted sentence appear unchanged.
    """
    spans, current = [], None
    for block in doc.blocks:
        loc = block.locator
        page = (loc.page or 1) - 1
        valid = (0 <= page < len(doc.pages)
                 and 0 <= loc.char_start < loc.char_end <= len(doc.pages[page]))
        if block.hidden or not valid:
            if current is not None:
                spans.append(_loose(doc.slice(current)))
                current = None
            continue
        contiguous = (current is not None and current.page == loc.page
                      and current.char_end <= loc.char_start
                      and not doc.pages[page][current.char_end:loc.char_start].strip())
        if contiguous:
            current = Locator(current.char_start, loc.char_end, loc.page)
        else:
            if current is not None:
                spans.append(_loose(doc.slice(current)))
            current = loc
    if current is not None:
        spans.append(_loose(doc.slice(current)))
    return spans


def _on_other_side(f: DraftFinding, docs: dict[str, ParsedDocument]) -> bool:
    sides = {ev.side for ev in f.evidence}
    if len(sides) != 1 or f.uncertainty == "contradiction":
        return False
    other = docs["later" if sides == {"earlier"} else "earlier"]
    spans = _visible_spans(other)
    for ev in f.evidence:
        q = re.compile(rf"(?<!\w){re.escape(_loose(ev.quote))}(?!\w)")
        if not any(q.search(span) for span in spans):
            return False
    return True


def _identity(f: DraftFinding) -> tuple:
    return (f.change_type, f.category, f.old_value, f.new_value,
            tuple(sorted((ev.side, ev.locator.page or 0, ev.locator.char_start, ev.locator.char_end)
                         for ev in f.evidence)))


def _overlaps(a: Locator, b: Locator) -> bool:
    return a.page == b.page and a.char_start < b.char_end and b.char_start < a.char_end


# The sequence match below costs up to (pairs of equal blocks across the two versions) times (blocks):
# every match is found by a scan that can meet all equal pairs again. Two texts built from one repeated
# line push that to hours inside every input limit: 800 against 1,600 such lines took 18 s on
# 2026-11-18, eight times more per doubling, in the only worker (review ledger LR-1). Over this bound
# the order of the blocks is not computed. Measured the same day: about 1 s per 10 million. Ordinary
# texts are far below it: 2,000 distinct lines give 4 million and take 0.02 s.
MAX_DIFF_WORK = 30_000_000


def block_diff(earlier: ParsedDocument, later: ParsedDocument) -> tuple[list[Evidence], list[Evidence]]:
    """(changed, presentation-only) visible blocks. A block whose text, ignoring list markers and
    case, is also on the other side only moved or was reformatted; it is not a change.

    Copies count (LR-30): a text that is on one side more often than on the other has that many
    blocks without a counterpart, and they are changes. The last such copies are the ones named.

    Which texts changed, and how many blocks of each, never depends on their order. So over
    `MAX_DIFF_WORK` the changed blocks are the same, except that with a repeated text another copy
    of it may be the one named, and only the presentation-only list is left empty."""
    a = [b for b in earlier.blocks if not b.hidden]
    b = [x for x in later.blocks if not x.hidden]
    changed, moved = [], []
    left, right = Counter(_loose(x.text) for x in a), Counter(_loose(x.text) for x in b)
    norm_a, norm_b = [_norm(x.text) for x in a], [_norm(x.text) for x in b]
    in_b = Counter(norm_b)
    equal_pairs = sum(n * in_b[text] for text, n in Counter(norm_a).items())
    if equal_pairs * min(len(a), len(b)) > MAX_DIFF_WORK:
        for side, blocks, own, other in (("earlier", a, left, right), ("later", b, right, left)):
            spare = _without_counterpart(blocks, own, other)
            changed += [Evidence(side, blk.locator, blk.text) for blk in blocks if id(blk) in spare]
        return changed, []
    sm = difflib.SequenceMatcher(a=norm_a, b=norm_b, autojunk=False)
    ops = [op for op in sm.get_opcodes() if op[0] != "equal"]
    spare = (_without_counterpart([blk for _, i1, i2, _, _ in ops for blk in a[i1:i2]], left, right)
             | _without_counterpart([blk for _, _, _, j1, j2 in ops for blk in b[j1:j2]], right, left))
    for _, i1, i2, j1, j2 in ops:
        for side, blocks in (("earlier", a[i1:i2]), ("later", b[j1:j2])):
            for blk in blocks:
                (changed if id(blk) in spare else moved).append(Evidence(side, blk.locator, blk.text))
    return changed, moved


def _without_counterpart(blocks: list, own: Counter, other: Counter) -> set[int]:
    """The `id`s of the blocks among `blocks` that have no counterpart on the other side: for each
    text, as many as the side has more of it than the other, taken from the end. `blocks` must hold
    at least that many of each text; the blocks outside an equal run always do, because an equal
    run pairs one block with one."""
    spare = {text: n - other[text] for text, n in own.items() if n > other[text]}
    found = set()
    for blk in reversed(blocks):
        text = _loose(blk.text)
        if spare.get(text, 0) > 0:
            spare[text] -= 1
            found.add(id(blk))
    return found


def _covered(ev: Evidence, explaining: list[DraftFinding]) -> bool:
    return any(x.side == ev.side and _overlaps(x.locator, ev.locator) for f in explaining for x in f.evidence)


def verify(drafts: list[DraftFinding], earlier: ParsedDocument, later: ParsedDocument) -> VerifyResult:
    docs = {"earlier": earlier, "later": later}
    kept, withheld, seen = [], 0, {}
    for f in drafts:
        if not (_quotes_match(f, docs) and _sides_fit(f)):
            withheld += 1
            continue
        if _on_other_side(f, docs):
            continue
        if (first := seen.get(_identity(f))) is not None:
            f, first.confidence = first, min(first.confidence, f.confidence)
        else:
            seen[_identity(f)] = f
            kept.append(f)
        if f.change_type == "uncertain" or f.confidence < REVIEW_BELOW:
            f.group = "needs_review"
    changed, moved = block_diff(earlier, later)
    explaining = [f for f in kept if f.change_type != "equivalent"]
    unexplained = [ev for ev in changed if not _covered(ev, explaining)]
    return VerifyResult(kept, withheld, unexplained, moved)

