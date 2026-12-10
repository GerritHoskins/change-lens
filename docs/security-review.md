# Security review before launch

Task L22 (D-9). The findings of the review of 2026-11-18, with their state. Fixed findings also have a row
in [`review-ledger.md`](review-ledger.md); open ones get theirs when they are fixed or accepted. The tasks
named here are in [`tasks/launch-todo.md`](../tasks/launch-todo.md). The incident runbook is
[`incident-runbook.md`](incident-runbook.md).

## Review of 2026-11-18

Method: four read-only reviews of the code on `main` (tenancy and sign-in; documents, model and queue;
logging, secrets and deployment; the mobile app), each finding then checked against the code. Nothing was
checked on the server or on a device. No way was found for one account to read or change another's data, no
route without authentication, no secret in the repository and no SQL built from input.

Fixed in the same change (rows in [`review-ledger.md`](review-ledger.md)): LR-1 (high), LR-2 (medium), LR-5 to LR-9 (low). Fixed afterwards: LR-3 (task L31, 2026-11-18), LR-4 (task L32, 2026-11-18), LR-12 (2026-11-19), LR-10 (task L33, 2026-11-21) and LR-13 (task L32, the key split of 2026-11-19, the backup job's internet access on 2026-11-21); the release of 2026-11-19 brought LR-3, LR-4 and LR-12 to the server (runbook F; results in the rows below), the releases of 2026-11-21 brought LR-10 and the backup job's change.

Medium, open unless the last column says fixed:

| ID | Finding | Checked how | Next |
|---|---|---|---|
| LR-3 | A deleted account can be re-created: deletion clears the sign-in subject, and a token issued before the deletion stays valid for up to 15 minutes. `POST /session` with it creates a new account that nobody can sign in to or delete afterwards | Read in `0004_account_deletion.py`, `0003_rls.py` and `api/session.py` | Fixed in task L31: before a first sign-in creates an account, the api asks Logto whether the user still exists |
| LR-4 | The worker holds the Logto Management credential and can reach Logto directly, although 03 §6 limits both to the api and retention. The PDF parser runs with resource caps but the worker's user and network, so a parser exploit would reach every account. Listed as a known gap in the runbook | Read in `compose.yaml`, `config.py` and `pipeline/sandbox.py` | Fixed in task L32: the worker reads its own env file and doesn't start with the credential, Logto is on no network the worker is on, and the parse child can't read the worker's environment or memory or start a process. The child keeps the worker's network, without a credential. On the server since the release of 2026-11-19: every service is up, and the worker can't resolve `logto`. A comparison from the iPhone completed there on 2026-11-20 |
| LR-10 | No bound per account on uploads, stored bytes or queued work, and one worker serves one queue in order: one account can keep everyone else waiting and fill the disk without any model cost. Uploads are also held in memory with no limit on how many run at once | Read in `api/routes.py`, `api/comparisons.py`, `api/app.py`; the remaining cost of one hostile comparison was measured at about 3 s | Fixed in task L33, built 2026-11-21 and on the server since the release of the same day (the running api reads the four limits; the refusal itself was not triggered there): per account at most 8 unparsed uploads, 3 unfinished comparisons and 1 GiB of originals (the owner's numbers of 2026-11-21, set by environment), refused with `429 account_limit_reached`; at most 4 uploads in memory at once per api process, 2 of them for one account. Not covered: how long one upload may take |
| LR-11 | Android: signing out relies on a private browser tab, which the pinned plugin requests but the phone's browser may not honour. Where it doesn't, "Continue with email" after sign-out can enter without a code | Read in the plugin source (`flutter_web_auth_2` 5.1.0) and `auth/logto.dart` | Task L34. Fairphone check of 2026-11-20, before any change: with Chrome 157 on Android 15, "Continue with email" after sign-out asked for the address and the mail code again (one run, the owner's report). Other browsers not checked |
| LR-12 | Logto's own output records request lines, which carry email addresses and one-time sign-in tokens in query strings | Server check of 2026-11-19: 24 such lines in Logto's log. Reproduced in Docker with the pinned image: Logto prints every request line with its full query string | Fixed 2026-11-19: Logto's output passes through `deploy/ionos/logto/log-filter.awk`, which drops the query string of a request line and masks email addresses before Docker stores the line. Checked in Docker: no test value left in the log, a stop still takes under a second, a crash message still arrives, and without the filter file Logto doesn't stay up. On the server since the release of 2026-11-19: a test request with a made-up email address in its query string was logged as `?[removed]`, and neither the address nor a parameter name is in the log. Not reviewed: what else Logto may print |
| LR-13 | The backup job connects as the Postgres superuser and has unrestricted internet access. If the documents bucket and the backup bucket share one key, each key can read or delete the other's objects | Read in `backup.env.example` and `compose.yaml`. Server check of 2026-11-19: both sides use the same key | Fixed in three steps, the last on 2026-11-21. In task L32: the job connects as its own role, which may take base backups and call one function that prunes Logto's audit log (on the server since the release of 2026-11-19: the role connected for a base backup and called the function; the base backup of 2026-11-20 was uploaded with this role and the backup user's key). The shared key was replaced on the server on 2026-11-19 by one IONOS user and one bucket policy per side (`deploy/ionos/one-off-releases.md`, "Separate storage keys"): each key reaches its own bucket and is refused on the other, and the key check below prints `different keys`. With the new keys the running api wrote a test object to the documents bucket and the running worker read and deleted it, and the backup job shipped its log segments; a comparison from the iPhone completed on 2026-11-20. The copies of the old key files were removed from the server the same day (runbook step 10), so the account owner's key is no longer on it. The job's internet access: built 2026-11-21 and on the server since the release of the same day (`deploy/ionos/one-off-releases.md`, "The backup job behind the egress proxy"). The job has no route out and uploads through the egress proxy's allow-list. Checked in Docker with the shipped `compose.yaml` and made-up keys: before the change the container connected to an outside address and to an unlisted host; after it neither, and the storage host answered through the proxy. On the server: a direct connection from the job's container failed, the proxy refused an unlisted host (`TCP_DENIED/403`), the job listed its bucket through the proxy and shipped a log segment three minutes after its start. The first daily base backup through the proxy was uploaded on 2026-11-22 (07:47 UTC), followed by the 30-day deletion on the storage and the pruning of Logto's audit log. Not covered: the allow-list names hosts, not buckets, and the worker and the backup job share it; the restore test, run by hand, keeps direct internet access |

Server checks for the owner (results go into the table above):

**Local** (PowerShell):

```powershell
ssh root@<cube-ip>
```

**Server:**

```bash
cd /opt/changelens/deploy/ionos && docker compose logs logto | grep -c -E 'login_hint|primaryEmail|one_time_token'
```

```bash
grep -c '^CHANGELENS_TRUSTED_PROXIES=' /etc/changelens/changelens.env
```

```bash
A=$(grep '^CHANGELENS_S3_ACCESS_KEY=' /etc/changelens/changelens.env | cut -d= -f2); B=$(grep '^RCLONE_CONFIG_IONOS_ACCESS_KEY_ID=' /etc/changelens/backup.env | cut -d= -f2); [ "$A" = "$B" ] && echo "same key" || echo "different keys"
```

Expected: `0` (LR-12 does not apply), `1`, and `different keys`. The last command compares the two key IDs
without printing them. Results of 2026-11-19, before the release with task L32: `24`, `1` and `same key`, so
LR-12 and LR-13 both applied. After the key split of 2026-11-19 the third command prints `different keys`.
After the release of 2026-11-19 the first command prints `0`; that alone can also mean an empty log, so the
LR-12 row names the test request that showed the filter at work.

Open, low. Each is fixed, scheduled or accepted by the owner before L22 closes:

| ID | Finding |
|---|---|
| LR-14 | The egress proxy matches an allowed host name by reverse DNS for a raw IP address, so a compromised worker could tunnel to its own server. Fixed 2026-12-02: `dstdomain -n` in `squid.conf`, checked against the pinned image (row in [`review-ledger.md`](review-ledger.md)). Not on the server yet |
| LR-15 | A failed restore test or an interrupted base backup can leave an unencrypted database copy in a local volume |
| LR-16 | An exception outside the request and job handlers prints a full traceback, past the log scrubber. Fixed 2026-12-03: one scrubbed line with the class name and where it was raised (row in [`review-ledger.md`](review-ledger.md)). Not on the server yet |
| LR-17 | A point-in-time restore brings back accounts and projects deleted after that time, and nothing outside the database records those deletions (data inventory, backup row) |
| LR-18 | Start-up accepts an `http://` storage endpoint, a missing trusted-proxy setting and the development rate-limit key in deployed mode. Fixed 2026-12-03: each stops the start (row in [`review-ledger.md`](review-ledger.md)). Not on the server yet |
| LR-19 | No container but the worker (since task L32) drops capabilities or sets `no-new-privileges`; Caddy, Logto and the proxy run with image defaults; retention sees the Google secret it never uses |
| LR-20 | A removed Logto signing key stays trusted until a token with an unknown key arrives. The incident runbook now says to restart the api after a key change |
| LR-21 | Logto's Management API is reachable through the public address; a token protects it |
| LR-22 | `user_by_identity` trusts Logto's filter without checking that the returned user holds the identity; `user_by_email` does check. Not changed blind: the shape of Logto's answer has to be confirmed first |
| LR-23 | Google and Apple sign-in create accounts while registration is described as off (O-21). Owner's intent decides |
| LR-24 | Android: the app-switcher cover depends on timing; nothing sets `FLAG_SECURE` or disables the recents screenshot |
| LR-25 | The sign-in redirect uses a custom scheme, so a malicious Android app could imitate the app's sign-in. PKCE and the state check stop plain code theft |
| LR-26 | A request that times out but succeeds on the server is shown as a definite failure (consent, account deletion). Fixed 2026-12-04: a request that ran out of time says it couldn't be confirmed (row in [`review-ledger.md`](review-ledger.md)). Not in a device build yet |
| LR-27 | 03a P10 says documents are cleared from memory when the app goes to the background; the app only shows the cover |
| LR-28 | The iOS build carries the local-network allowance and its usage text for the development server; release builds don't check that the server addresses are `https`. Second half fixed 2026-12-04: a release build with another address stops at start (`AuthConfig.checked` in `app/lib/auth/logto.dart`, tested as a function in `app/test/auth_session_test.dart`, not in a release build). Still open: the local-network allowance and its usage text in the iOS build |
| LR-29 | The model-written explanation, shown as a finding's headline, is checked only for numbers and removal words, so text in the newer brief can steer its wording |
| LR-30 | A sentence that occurs twice and loses one copy produces no finding and no unexplained difference; the block counts as moved. Fixed 2026-12-10: the lost or gained copy is an unexplained difference (row in [`review-ledger.md`](review-ledger.md)) |
| LR-31 | Text drawn as vector outlines or as an annotation on a page that has a text layer is neither read nor warned about |
| LR-32 | A model request the provider rejects keeps its cost reservation, and a text block longer than one request is not split; a few accounts could reach the global spend cap with reservations alone. First half fixed 2026-12-05: an answer of 400, 404, 413, 422 or 429 without usage releases the attempt's hold (`REFUSED_BEFORE_INFERENCE` in `backend/changelens/llm/ionos.py`, `test_a_request_the_provider_refuses_releases_its_hold` in `backend/tests/unit/test_llm_ionos.py`, against a mocked provider, not the real one); server errors and timeouts keep theirs. Second half fixed 2026-12-10: a block longer than one request is sent in pieces (row in [`review-ledger.md`](review-ledger.md)) |
| LR-33 | Another site shares the parent domain and the same Caddy; its configuration is on the server only and was not reviewed |

Not covered: Logto's own configuration and behaviour, the live server (file modes, firewall, bucket
policies), plugin internals beyond the browser plugin, and known-vulnerability data for the pinned versions
(the weekly audit covers Python).

## Review of 2026-11-22: the early-bird list

Method: an independent read-only review of the early-bird list as committed in `1e1a5a3` (the public sign-up
and confirmation routes, the mail sender, migration `0009_early_bird`, the landing page and its Caddy site).
Nothing was checked on the server; the list is not deployed and the form is switched off. No way was found to
read an address through the api, and no SQL built from input. The owner asked for every finding to be fixed.
All fixes are in one change after the unsubscribe routes (migration `0011_early_bird_hardening`; tests in
`backend/tests/unit/test_early_bird_hardening.py` and `backend/tests/integration/test_early_bird_hardening_db.py`).
Fixed findings have a row in [`review-ledger.md`](review-ledger.md); EB-13 is open and gets its row when the
server check is done.

| ID | Review | Finding | State |
|---|---|---|---|
| EB-1 | M1, medium | No overall cap on confirmation mails: limits were per IP and per exact address, so many IPv6 addresses of one network, `+tag` variants and repeated requests could send unbounded mail | Fixed: mails to all addresses per hour and per UTC day (30 and 200), clients counted by IPv6 /64 network, the address counter ignores a `+tag`, at most 5 mails per unconfirmed sign-up. Limit: the caps for all addresses count requests that reach them, not mails sent, so a flood of valid requests can use them up and stop confirmation mails for the rest of the hour or day |
| EB-2 | M2, medium | The confirmation link confirmed on `GET`, so a mail scanner that opens links completed the double opt-in | Fixed: the link opens a page with one button; only its `POST` confirms. The page is shown for any well-formed token without reading the list |
| EB-3 | M3, medium | SMTP sends ran on the shared request thread pool; a slow mail server could hold the threads every route needs | Fixed: a queue with two threads of its own and 50 waiting places, one more is dropped and logged. One send gives up between its steps after 30 s; this is not a hard limit, the standard library has none (`mail/smtp.py`) |
| EB-4 | L1, low | A new token ended the previous link before the new mail was known to be sent | Fixed: the new token is the row's next token and replaces the mailed one only when its own mail is out |
| EB-5 | L2, low | A link's lifetime ran from the row's creation, so a link in a later mail could die earlier than the mail said | Fixed: lifetime from the token's issue time; an unconfirmed row is deleted 7 days after its creation or its last mailed link, whichever is later |
| EB-6 | L3, low | The app role chose the pending period as a function argument | Fixed: the period is a constant of migration 0011; no function takes it; the setting is gone |
| EB-7 | L4, low | The retention process needed the SMTP password and the other mail settings to start | Fixed: only the api requires and reads them. On the server retention still shares the api's env file, so the values are still in its environment (LR-19 covers what containers see) |
| EB-8 | L5, low | Two bursts around midnight UTC: the per-day limits allow a day's worth before and after it | Covered by EB-1's hourly cap for all addresses; no separate change |
| EB-9 | L6, low | Any exception's `reason` attribute was logged, not only a `MailError`'s | Fixed |
| EB-10 | N1, note | The per-IP count happened after the body was read, and the docstring said otherwise | Fixed for the sign-up route and the link routes' form posts |
| EB-11 | N2, note | `early_bird_accepted` could not be told apart from a mail that was actually due | Fixed: `early_bird_mail_due` is logged when a link is issued; the README says which line counts what |
| EB-12 | N3, note | The landing site set no Content-Security-Policy | Fixed in `deploy/ionos/Caddyfile`; checked in a browser against the pinned Caddy image on both pages and both themes, with an answer chosen and the form submitted. Not on the server yet. The call to the api (`connect-src`) was not exercised: the form is switched off |
| EB-13 | N4, note | Whether IPv6 visitors reach Caddy with their own address can't be seen in code or in a log. If they don't, all IPv6 visitors share one early-bird limit | **Open.** A check with two IPv6 networks is step 7 of the landing-page release in `deploy/ionos/one-off-releases.md`; not run |
