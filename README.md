# CodePulse AI

Local Python static analysis with an optional Ollama AI Fix Assistant.

## Windows PowerShell setup

Run these commands from PowerShell:

```powershell
Set-Location 'C:\Users\SWETHA\OneDrive\Desktop\CodePulse-AI'
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend/requirements.txt
# First installation only: interactively create your local owner account.
python -B backend/app/auth_setup.py create-owner
python -m uvicorn app.main:app --app-dir backend --reload
```

After starting the server, open http://127.0.0.1:8000/health.
The response is `{"status":"healthy"}`.
Interactive API documentation is available at http://127.0.0.1:8000/docs.

Package installation and server startup are manual setup steps; they have not been performed as part of creating these files.


## Local Python project analysis

Open http://127.0.0.1:8000/ and choose Project Analysis. Paste an absolute
folder path from File Explorer, then click Analyze project. The path refers to
the machine running FastAPI. Browsers cannot directly read arbitrary local
folders; the backend reads the chosen folder. No upload is required.

POST `/api/analyze` accepts JSON: `{"project_path": "C:\\Projects\\example"}`.
The response includes summary statistics, relative file paths, line numbers,
severity, issue type, certainty, explanations, skipped files, and recommendations.
Syntax errors are confirmed parser/compiler diagnostics; unused imports and bare
except warnings are heuristics. TODO/FIXME entries come from actual comments,
not matching text inside string literals. Unused imports use symbol-table scopes with conservative export/annotation handling. Dynamic uses and rebinding remain heuristic limitations.

Only `.py` files are read. Project code is never imported, executed, or repaired.
Dependency folders, Git metadata, caches, symbolic links, and Windows junctions
are skipped. Analysis of `self-healing-ai` is excluded. Scans are limited to
500 files, 512 KiB per file, 10 MiB source, 20,000 directory entries, and 2,000
findings; incomplete coverage is reported. Use a stable folder while scanning.
Keep Uvicorn bound to localhost; the endpoint rejects remote clients and
cross-origin browser requests. Completed analyses are saved locally as described below.

The overview cards remain clearly labeled demo data; scan history uses real saved records.
Real results appear separately under Results & Recommendations. No Ruff or
Bandit dependency is needed; neither was installed in the checked environments.


## Optional Ollama fix suggestions

Ollama is contacted only at `http://127.0.0.1:11434`, using the standard-library
HTTP client. No API keys, paid APIs, SDK packages, or automatic model downloads.
Start Ollama, install a local model separately, and click Refresh models in the
Results & Recommendations panel. Analyze a project, select an installed model,
and click Suggest a fix next to a finding.

`GET /api/ollama/status` lists installed local models and connection status.
`POST /api/ollama/suggest` takes a model and a finding, then requests structured
explanation, suggested_fix, example_code, and verification fields from Ollama.
For **Suggest a fix**, only diagnostic metadata is sent, not source files.
Cloud-tagged models are excluded. Model responses are displayed as text, never executed or rendered as
HTML. Examples are illustrative, not verified patches. Nothing is applied to
source files. Timeouts and missing models leave static analysis working.

API references: https://docs.ollama.com/api/chat and https://docs.ollama.com/api/tags


## Phase 1 compatibility and regression checks

Supported baseline: Python 3.12+ (`Path.is_junction()` was introduced in 3.12).
Verified environment: Python 3.13.7, FastAPI 0.162.0, Pydantic 2.14.1,
Uvicorn 0.54.0. Requirements remain unchanged; no arbitrary version pins added.
The Ollama client uses Pydantic v2 APIs, as supplied by the verified environment.

From the project root, run without installing test packages:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
```

Tests use temporary fixtures and mock Ollama; no GPU/model or project code
execution is involved. The syntax-error demo fixture is intentionally invalid.

The Ollama status response preserves `available`, `models`, and `message`.
`available` means server/model-list reachability only. Added `model_available`
and per-model `inference` records distinguish `unverified`, `passed`, and
`failed`, with timestamps and error details. These are the last suggestion
attempt in this backend process, not guarantees of future availability; they
reset on restart. Reading status never runs generation. A green verified badge
requires a validated real suggestion response. Upstream errors, including CUDA
runner failures, are surfaced rather than replaced by generic messages.


## Stage 1: persistent local scan snapshots

After each completed analysis, CodePulse saves a snapshot using Python's built-in
`sqlite3`; no package installation is needed. Default Windows database location:

```text
%LOCALAPPDATA%\CodePulse-AI\history.sqlite3
```

If LOCALAPPDATA is unavailable, Windows uses `~/AppData/Local/CodePulse-AI`.
macOS uses `~/Library/Application Support/CodePulse-AI`; other platforms use
`$XDG_DATA_HOME/CodePulse-AI` or `~/.local/share/CodePulse-AI`.
The default is outside this project's OneDrive folder. An optional absolute
`CODEPULSE_HISTORY_DB` environment variable overrides the full database filename.
Tests instead set `app.state.history_db_path` or pass an explicit temporary path
to the helper; they never open the user's real database.

Tables: `scans`, `findings`, and `skipped_files`. Snapshots include the project
name/path, UTC timestamps, analysis duration, analyzer/result-format versions,
summary and partial flag, ordered findings/skipped files, recommendations,
warnings, and limitations. Parent/child rows commit together or roll back together.
Connections are short-lived, foreign keys are enabled, and lock waits are bounded
at two seconds. Stage 1 used schema version 1. The Combined PDF enhancement below adds a backward-compatible version-2 migration recorded using SQLite user_version.

Scan snapshots do not store source files, ASTs, complete source contents, or Ollama suggestions. The Combined PDF enhancement below stores validated AI advice in a separate table linked to saved findings.
Diagnostic explanations can contain identifiers and TODO/FIXME comment text; the
SQLite file therefore contains private project metadata and is not encrypted.
Records remain on this computer unless you explicitly sync, copy, or configure
the database elsewhere. SQLite files and their sidecars are ignored by Git.

The analysis response keeps its current fields. A successful save adds `scan_id`,
`started_at`, `completed_at`, and `duration_seconds`. Invalid project paths never
create a snapshot. Empty scans, syntax-error findings, and partial scans are saved.
If storage fails, analysis still succeeds with an explicit warning and no invented
scan ID or persistence timestamps. The coverage partial flag is not changed by a
storage failure. Database creation is lazy: importing or starting the app does not
create history; the first completed analysis does.

Stage 1 introduced persistence only. Stage 2 adds the read-only history APIs
below. Stage 3 connects them to the dashboard.


## Stage 2: read-only scan history API

- `GET /api/scans?limit=20&offset=0` returns `scans`, `total`, `limit`, and
  `offset`. Limit is 1-100; offset is a nonnegative SQLite integer. Scan metadata
  includes project name/path, UTC timestamps, duration, analyzer/result-format
  versions, summary, and partial flag. Findings are not loaded for list pages.
- `GET /api/scans/{scan_id}` restores the full saved snapshot, including findings
  and skipped files in original order. IDs must be positive SQLite integers.

History is ordered by completion timestamp descending, then scan ID descending.
An unknown ID returns 404; invalid parameters return 422. Storage read failures
return a clear 503. A missing database returns empty history without creating it.
Both endpoints retain local-client, local-host, and same-origin protections.
They never rescan a source folder or call Ollama, and remain usable if the
original project folder has moved or disappeared. Tests use temporary databases.


## Stage 3: dashboard history and JSON/CSV reports

History & Reports loads real saved scans, newest first, with 20 scans per page.
Empty history is shown honestly. Open restores a previous scan in the existing
results panel, showing the original completion time in your browser's local time.
Opening history does not scan files or request AI suggestions. Suggest a fix
remains an explicit user action and uses the currently selected local model.

JSON report and CSV report buttons are available for saved results only:
`GET /api/scans/{scan_id}/report?format=json` (default) or `format=csv`.
JSON contains the full saved snapshot. CSV has one row per finding with stable
headers: file, line, severity, issue_type, certainty, explanation. Zero findings
produce headers only. CSV uses UTF-8 with a BOM for spreadsheet compatibility,
proper quoting, and an apostrophe prefix for formula-like cells; JSON preserves
original text unchanged. Reports include diagnostic metadata that may contain
private project paths or comment text. Downloads stay local unless you share them.

Downloads use safe scan-ID filenames and attachment headers. Unknown scans return
404; invalid IDs or unsupported formats return 422. Local-access protections apply.
Reports use database snapshots only, never source-file reads or Ollama calls.
Stage 3 added no PDF generation or new dependency. Stage 4 PDF support is described below; Stage 5 adds deterministic risk; new AI features remain out of scope.


## Stage 4: local PDF reports

Install the updated requirements into the existing virtual environment:

```powershell
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
```

ReportLab is the only new direct dependency (verified: ReportLab 5.1.0 on Python
3.13.7). Its required dependencies are Pillow and charset-normalizer. No paid API,
cloud service, extra AI service, or downloaded font is used.

Open a saved scan under History & Reports, then click PDF report beside JSON and
CSV. API: `/api/scans/{scan_id}/report?format=pdf`. PDF reports use saved database
data only and include project/scan metadata, original scan time, duration,
coverage, summary counts, findings, skipped files, warnings, recommendations and
limitations when present. The generated-report time is labeled separately in UTC,
and every page is numbered. Missing optional values are marked Not recorded.

The white-and-blue PDF uses an embedded bundled Bitstream Vera TrueType font.
Accented Latin characters supported by that font are preserved. Unsupported
characters (including most CJK, emoji and complex scripts) appear as `[U+XXXX]`
with a font-coverage note; JSON keeps the exact original text. Complex-script
shaping is not provided. Long text wraps and flows across pages; finding details
are paragraphs rather than oversized table rows. Diagnostic markup is escaped,
so it cannot embed images, read files, or trigger network requests.

Safe attachment filenames use the numeric scan ID. Unknown IDs return 404,
unsupported formats return 422, missing ReportLab returns 503, and PDF generation
failures return a clear 500 while JSON/CSV remain available. Repeated download
clicks are blocked while a request is active. The SQLite schema and Ollama
configuration are unchanged. Tests use temporary databases and mocked browser
downloads, never the real history database.


## Stage 5: explainable heuristic risk and fixture evaluation

Risk is a triage estimate, NOT a calibrated probability of failure. No learned
model, training, Ollama call, source execution, or automatic repair is involved.
The analyzer and SQLite schema are unchanged. An additive `risk` response field
contains `version`, `disclaimer`, parallel `findings` entries (zero-based
`finding_index`, score, level, explanation, factor, insufficient_evidence), and
an aggregate `summary`. Original findings and summary fields remain unchanged.
Risk is derived at response time for fresh scans and saved snapshots. Old scans
use the current scoring version, not an invented historical score. Risk is not
persisted; JSON/PDF include the derived view; CSV's six existing columns remain
unchanged. History listing stays lightweight; open a scan to view its risk.

### Scoring formula (heuristic-v1)

Use ONE rule-category weight: syntax_error=90, bare_except=65,
unused_import=30, fixme=20, todo=10. Do not add severity or certainty again.
TODO/FIXME indicate maintenance markers, not proven runtime defects. If the rule
is unknown, use the EXISTING severity once: error=70, warning=40, info=10.
If neither is recognized, use a clearly flagged insufficient-evidence default
of 15. No exposure, complexity, security impact, frequency, or test coverage is
invented. These weights are explicit design choices, not empirically calibrated.

Levels: Low 0-24, Medium 25-49, High 50-74, Critical 75-100. These risk levels are
separate from the analyzer's existing severity labels. Project score = maximum
finding score; findings are never summed, so duplicates cannot increase it.
Counts show reported instances by risk level; the top five contributors are
ordered by score and original finding order. A complete or partial scan with
scanned files but no findings has observed score 0, not proof of safety. No
findings AND no confirmed scanned-file coverage yields an unavailable score.
A missing or malformed findings list also makes the aggregate unavailable.
Partial coverage is always disclosed and receives no invented numerical penalty.

### Stage 5 benchmark (archived synthetic-v1)

`backend/benchmark/labels-v1.json` preserves the original 18 controlled fixtures
and their separate expected rule/line labels; Stage 6 expands the default set. The detector
analyzes temporary copies only. Both positive and negative examples cover the
five supported rules; 9 fixtures are rule-positive and 9 negative. Rebinding and
dynamic globals access deliberately expose known unused-import limitations.
This is a curated synthetic test set, not a held-out real-world validation set.
There is no training/test leakage claim because no model is trained.

The archived **synthetic-v1** dataset has 18 fixtures and is available through the
explicit CLI option below. The current `GET /api/evaluation`, dashboard benchmark,
and default CLI command instead run **synthetic-v2: 40 fixtures**, under the
existing local-access protections. The dashboard runs it only when Run included
benchmark is clicked; it does not access user projects or history. The comparison
uses **filewide-reference-v1**, an independently documented file-wide rule set,
not a historical analyzer release. Archived dataset CLI reproduction:

```powershell
.\.venv\Scripts\python.exe -B backend/app/evaluation.py --dataset synthetic-v1
```

Classification unit = one fixture/rule pair (18 x 5 = 90). A positive means at
least one expected finding for that rule in that fixture. Count TP/FP/FN/TN on
those pairs. Separately, localization matches exact rule plus 1-based line within
each fixture: duplicate predictions count once; unmatched predictions are FP and
unmatched labels FN. Localization TN is unavailable because no finite universe
of negative line locations is defined. Marker positives are not necessarily bugs.

Precision=TP/(TP+FP); recall=TP/(TP+FN); F1=2TP/(2TP+FP+FN). A zero denominator
returns null/Unavailable, never an invented perfect score. Dataset version and a
SHA-256 over labels and source fixture contents accompany each run.

Measured execution in this environment: 18 fixtures, 90 classification units;
TP=8, FP=1, FN=1, TN=80. Precision=0.888889, recall=0.888889, F1=0.888889.
Exact localization: TP=8, FP=1, FN=1, TN unavailable; the same P/R/F1 values.
Duplicates ignored: 0. The false negative is rebinding_known_limit; the false
positive is dynamic_known_limit. Dataset SHA-256:
`0af55720b89c2743e19d97dcb9d2b1172f2755963a197444d661285ac433557a`.
These results do not establish general accuracy on arbitrary Python projects or
validate the risk weights. Future changes to fixtures/detector require rerunning
the measurement. The API/dashboard display actual computed results, not these
hardcoded documentation values.


## Stage 6: research-quality validation

The default benchmark now has 40 labeled fixtures: 20 positive, 20 negative,
200 fixture/rule pairs (21 positive pairs). All five existing rules have clear
positive, negative, formatting and structural cases, with explicit reasons for
every label and borderline policy. The original 18 cases and measurements remain
reproducible using `--dataset synthetic-v1`. No production analyzer, risk scoring,
SQLite schema, Ollama configuration, report format or user history was changed.

There is no versioned historical baseline in this project folder. Comparison is
against an independently implemented file-wide Name/string-substring reference,
explicitly labeled filewide-reference-v1, NOT a claimed historical release.
The same sources, labels and matching rules are used for both systems.

### Reproduce tests and measured results

```powershell
Set-Location 'C:\Users\SWETHA\OneDrive\Desktop\CodePulse-AI'
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
.\.venv\Scripts\python.exe -B backend/app/evaluation.py
.\.venv\Scripts\python.exe -B backend/app/evaluation.py --dataset synthetic-v1 --repeats 3
```

The default evaluates synthetic-v2 with three measured repetitions and one
unmeasured warm-up per fixture/system. System order alternates. perf_counter
includes source reads, parsing and rule evaluation, excluding fixture setup and
manifest reads. Runtime is environment-dependent; means/min/max and individual
samples are returned. This is not a production throughput or speedup claim: the
reference omits production scan safeguards. `backend/benchmark/measured_results.json`
is the actual output of the documented default command, with dataset/detector/
reference hashes and Python/platform provenance. The dashboard/API recompute
measurements on demand; they do not load hardcoded metrics from that artifact.

### Measured results (this implementation, included fixtures only)

| System / method | TP | FP | FN | TN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Current / fixture/rule | 19 | 3 | 2 | 176 | 0.863636 | 0.904762 | 0.883721 |
| Current / exact rule/line | 19 | 3 | 2 | Unavailable | 0.863636 | 0.904762 | 0.883721 |
| Documented reference / fixture/rule | 16 | 0 | 5 | 179 | 1.000000 | 0.761905 | 0.864865 |
| Documented reference / exact rule/line | 16 | 0 | 5 | Unavailable | 1.000000 | 0.761905 | 0.864865 |

Fixture/rule matching evaluates presence of a rule per file. Exact matching
requires the same rule AND line; duplicates count once and unmatched locations
are FP/FN. Exact TN has no defined finite universe and is unavailable. Precision,
recall and F1 retain the Stage 5 definitions; zero denominators remain null.
The two methods happen to give equal P/R/F1 here; they are not interchangeable.

Per-rule classification counts below; exact-location TP/FP/FN are the same on
this run, with TN unavailable. Full results for both methods are in the artifact.

| System / rule | TP | FP | FN | TN | Precision | Recall | F1 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Current / syntax_error | 4 | 0 | 0 | 36 | 1.000000 | 1.000000 | 1.000000 |
| Current / unused_import | 7 | 3 | 2 | 28 | 0.700000 | 0.777778 | 0.736842 |
| Current / todo | 3 | 0 | 0 | 37 | 1.000000 | 1.000000 | 1.000000 |
| Current / fixme | 3 | 0 | 0 | 37 | 1.000000 | 1.000000 | 1.000000 |
| Current / bare_except | 2 | 0 | 0 | 38 | 1.000000 | 1.000000 | 1.000000 |
| Reference / syntax_error | 4 | 0 | 0 | 36 | 1.000000 | 1.000000 | 1.000000 |
| Reference / unused_import | 4 | 0 | 5 | 31 | 1.000000 | 0.444444 | 0.615385 |
| Reference / todo | 3 | 0 | 0 | 37 | 1.000000 | 1.000000 | 1.000000 |
| Reference / fixme | 3 | 0 | 0 | 37 | 1.000000 | 1.000000 | 1.000000 |
| Reference / bare_except | 2 | 0 | 0 | 38 | 1.000000 | 1.000000 | 1.000000 |

Measured total runtime per 40-fixture pass in the saved artifact:

- current: mean 0.063380 seconds; min 0.063357; max 0.063404.
- reference: mean 0.024726 seconds; min 0.023910; max 0.025710.

### Known errors and interpretation

The two original errors were investigated and DOCUMENTED, not silently fixed.
Rebinding loses which definition a name reference belongs to, causing false
negatives in rebinding_known_limit and alias_rebinding_regression. Dynamic
`globals()["os"]`/`globals()["math"]` usage has no ordinary AST Name load and
causes false positives in dynamic_known_limit and dynamic_math_regression.
Recognizing arbitrary dynamic uses or adding def/use analysis could introduce
new errors; broad string suppression also hides unrelated strings. A third
current false positive, nested_global_use, exposes global lookup through two
nested functions: the recursive helper does not follow that intermediate global
chain. Focused tests now preserve these known outcomes for future corrections.

The reference misses unused imports across sibling scopes, parameter shadowing,
incidental string substrings and rebinding. Thus current recall is higher but
precision is lower on this set. No universal superiority claim is justified.
Every mismatch and its label rationale is available in the evaluation response.

These are curated synthetic examples, not held-out real projects. Marker labels
are maintenance observations, not necessarily runtime bugs. Neither detector
metrics nor chosen risk weights establish calibrated failure probabilities.
No repairs are performed. No source programs are executed, no model is trained,
and benchmark runs create no saved scans or Ollama requests. The dashboard shows
per-rule comparisons and measured runtime while preserving the original fields.
See `backend/benchmark/README.md` for detailed policies and protocol.


## Stage 7: repeatable project validation

Run `.\.venv\Scripts\python.exe -B backend/app/project_validation.py` from the
project root. This validates only three authored, temporary project fixtures:
known issues, clean code and nested structures. No real project has been approved
or scanned. Source files are never executed or repaired; pre/post hashes verify
unchanged fixture files. No history database or Ollama calls are involved.

See [the Stage 7 procedure and findings](backend/project_validation/README.md)
and [the measured JSON report](backend/project_validation/measured_results.json)
for commands, permissions, timing, per-project observations and limitations.
The structured fixture retains documented dynamic-import false positives and
rebinding misses. Results are separate from the Stage 6 synthetic benchmark;
this small sample provides no statistical generalization. External project scans
require explicit approval of their exact root and scope first.


## Stage 8B: targeted reliability fixes

Analysis and saved history retain complete diagnostic explanations. For AI
suggestions only, the dashboard limits explanation text to 3,000 Unicode code
points, prefers a word boundary, and appends an explicit truncated-excerpt marker
when shortening is necessary. The assistant displays a notice during the request
and with the result/error. Other oversized finding fields are rejected with a
manual-review message rather than silently changing paths or classifications.
Direct API clients must still respect the existing FindingInput limits; oversized
requests return 422. No request/response schema or analyzer rule changed.

Protected endpoints reject malformed Host values with HTTP 403, including invalid
brackets, ports, user information and URL components. Local-client and same-origin
checks remain in place. These changes introduce no dependencies or database changes.

Stage 8B verification: the complete unittest command above passed 127 tests in
17.468 seconds (0 failures, 0 errors, 0 skips), including nine added regressions.
The default benchmark was rerun: synthetic-v2, 40 fixtures/200 rule units,
TP=19 FP=3 FN=2 TN=176, precision=0.863636, recall=0.904762, F1=0.883721.
The archived synthetic-v1 command with three repeats retained TP=8 FP=1 FN=1
TN=80 on 18 fixtures/90 rule units. The packaged project-validation command
retained five expected controlled findings, zero clean findings, and the known
structured-fixture false positive and missed import. All fixture sources stayed
unchanged. These are synthetic observations, not real-world accuracy claims.
Ollama was mocked for these checks; no real generation or user database was used.


## Stage 9A: single-owner local login and logout

The dashboard now requires a local owner login. `/health`, `/login`, and public
CSS/JavaScript remain accessible; `/`, API documentation and sensitive APIs are
protected on the server. Existing analyzer, report and history formats are
preserved for authenticated clients. This is a single-owner workspace: existing
scan history is retained and becomes available after login. There is no public
registration endpoint, cloud authentication, email delivery, default account,
or automatic creation of a real account.

### First account: run this yourself in interactive PowerShell

From the project root with the existing virtual environment:

```powershell
.\.venv\Scripts\python.exe -B backend/app/auth_setup.py create-owner
.\.venv\Scripts\python.exe -B -m uvicorn app.main:app --app-dir backend --reload
```

Enter a username (3-64 ASCII letters/digits, dots, underscores or hyphens), an
optional email address, and a password of 12-1,024 characters. Password entry is
hidden and confirmed; no password is passed on the command line or stored in
source files. Do not send your real password in chat. Open
http://127.0.0.1:8000/login and sign in with the username or configured email.
The setup command refuses to overwrite an existing owner. If no account exists,
the login page explains setup and disables sign-in; it does not open registration.
Use one consistent dashboard address: localhost and 127.0.0.1 have separate cookies.

Argon2id hashing uses the high-level `argon2-cffi` PasswordHasher and its library
default parameters/random salts. This is the only new direct dependency. Install
updated requirements only into this project's virtual environment. Dependencies
are not pinned arbitrarily; the implementation is tested with Python 3.13.7.

### Storage and sessions

Authentication uses a separate local database, defaulting on Windows to:

```text
%LOCALAPPDATA%\CodePulse-AI\auth.sqlite3
```

It uses the same user-local application-data platform fallbacks described for
history, but never uses CODEPULSE_HISTORY_DB. Optional CODEPULSE_AUTH_DB must be
an absolute filename for authentication only. Do not point it at history.sqlite3.
The CLI also accepts `--database` for an explicit authentication database path.
If an override was used for setup, configure the same CODEPULSE_AUTH_DB for the
server. Runtime requests do not create the database or the owner account.

The separate tables hold the singleton owner, server-side sessions, and a bounded
login-attempt counter. Only password hashes and hashes of random 256-bit session
tokens are stored. CSRF tokens, username/email and session timestamps are local
metadata; the database is not encrypted and relies on operating-system file
permissions. It is outside the default OneDrive project directory and covered by
the existing SQLite Git exclusions. The scan-history database/schema is unchanged.

Login rotates both the session cookie and CSRF token. Authenticated sessions
expire after 30 minutes idle or eight hours absolute; a reload refreshes activity
but not the absolute deadline. Pre-login CSRF sessions expire after ten minutes.
Sessions survive a normal backend restart until expiry. At most 100 active/nonce
session records are retained; expired records are cleaned during session creation.
Log out uses a CSRF-protected POST, deletes the server session, clears the cookie,
and returns the browser to login. Replaying a logged-out token is rejected.

Cookies are host-only, HttpOnly, SameSite=Strict, Path=/, and Secure on HTTPS.
Secure is deliberately false for the local HTTP development address. Keep the
server bound to loopback. This setup is not a public Internet deployment; HTTPS
and a separate deployment security review would be required before exposing it.
Cookie-based login does not protect against another process running as the same
OS user or someone with access to local account/database files.

Five login attempts are allowed per five-minute window, shared across the local
owner workspace and persisted across nonce changes/restarts. The sixth attempt
returns 429 with Retry-After. Failed credentials use a generic message. Wait for
the window to expire or use the explicit local password-recovery procedure.

### Recovery without losing scan history

```powershell
.\.venv\Scripts\python.exe -B backend/app/auth_setup.py reset-password
```

Enter the existing username, type RESET, and enter/confirm a new hidden password.
This is a trusted local-console recovery operation: it does not require the old
password. It invalidates all sessions and clears throttling, retaining the owner
identifier and all scan history. A wrong username, cancelled confirmation or
password mismatch makes no account change. Never delete history.sqlite3 to reset
login. No account or recovery operation is performed automatically on startup.

### API clients and architecture

`GET /api/auth/session` returns authentication/setup status and a CSRF token,
setting a short-lived HttpOnly nonce cookie when setup is complete. Preserve that
cookie and send `X-CSRF-Token` with JSON `POST /api/auth/login` containing
`identifier` and `password`. Login rotates the cookie; fetch session status again
for the rotated CSRF token. All protected POSTs, including analysis, AI suggestions
and `POST /api/auth/logout`, require the authenticated cookie and current CSRF
header. Keep requests same-origin. Never put passwords/tokens in URLs or logs.
Unauthenticated APIs return 401, missing/mismatched CSRF returns 403, malformed
login fields return a sanitized 422, and auth-storage failures return 503.
Dashboard/documentation pages redirect unauthenticated visitors to /login.
Protected responses use no-store to reduce stale authenticated-page caching.

`app/auth.py` owns hashing/account/session persistence; `app/auth_setup.py` is the
interactive provisioning/recovery CLI; `app/auth_web.py` installs the server-side
authentication/CSRF boundary and auth routes. `login.html`, `login.css` and
`login.js` provide the sign-in interface; `auth.js` adds dashboard session handling
and logout. Existing backend local-client/Host/Origin protections remain active.
No JWT, cloud provider, new AI model or client-side credential storage is used.

### Authentication verification

Run the complete established suite:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
```

Tests create isolated synthetic owners and temporary auth/history databases.
Existing protected integration tests log in through the real session endpoints;
authentication is not disabled. Additional tests cover absent accounts, denied
APIs/pages, password hashing, valid/invalid login, cookie flags, CSRF, session
rotation/expiry, throttling, logout replay, storage failures, and CLI recovery.
Installed-Chrome tests exercise login/logout at desktop and narrow window sizes
using an isolated test server/profile and mocked Ollama discovery. They skip if
the existing Chrome executable is unavailable; they do not install a browser.
No real account, password, user history or model generation is needed for tests.

Stage 9A verified results: the full command above completed 156 tests in
150.875 seconds: 156 passed, 0 failures, 0 errors, 0 skips (exit code 0).
All 127 previous tests remain, with 27 new backend authentication regressions
and two new live local browser login/logout tests. The CLI help command was
executed; create/reset behavior was exercised only with isolated test accounts.
All 24 application/test Python files passed syntax compilation, and `pip check`
reported no broken requirements. Installed versions: argon2-cffi 25.1.0,
argon2-cffi-bindings 26.1.0, cffi 2.1.1, pycparser 3.12.

Intermediate runs exposed headless Chrome timeouts; disposable test profiles now
disable background networking/components/extensions. One earlier loopback origin
check encountered a connection-aborted error and passed its focused and final
runs. A new malformed-Unicode test was corrected to expect Pydantic's sanitized
422 response (the direct password-verifier rejection remains separately tested).
No original test assertions were removed. Final original and new tests passed.
These checks do not constitute a production security audit. No real owner account
was created, no real password was supplied, and the real history database was not
opened for implementation/testing. Real Ollama inference was not exercised.


## Combined Static Analysis and Saved AI Recommendations PDF

This feature adds a separate **Download Combined PDF** button. The existing PDF
button is labeled **Static Analysis PDF** and retains its static-only behavior;
JSON and CSV exports also retain their existing structure. No dependency, model,
Ollama prompt, generation budget or timeout was changed for this enhancement.
The unfinished response-time optimization is not included.

### Website workflow

1. Sign in with your local owner account.
2. Analyze an explicitly approved, non-sensitive Python demo folder, or open an
   existing saved scan under History & Reports. No rescan is required to use an
   existing snapshot. Opening history does not generate AI suggestions.
3. Select an installed local model and click **Suggest a fix** for a finding.
   Generation is an explicit user action. A successfully validated response is
   saved against that exact saved finding; the UI confirms the scan/finding and
   timestamp. Failed/timed-out generations do not replace an earlier success.
4. Click **Download Combined PDF** beside the existing report buttons. The PDF
   includes original static findings and separate saved, UNVERIFIED AI advice.
   It works even with no saved advice: findings are labeled accordingly.
5. After a page refresh or backend restart, reopen the same scan and download its
   Combined PDF. Saved advice remains available without another model request.
   The transient on-page suggestion panel is not automatically regenerated or
   populated; downloading uses persisted advice directly.

For an unsaved scan (for example, a history-storage failure), the legacy suggestion
endpoint still works, but the UI explicitly says that advice is not saved and
cannot be included in a Combined PDF. If generation succeeds but persistence
fails, the advice is displayed with an explicit **could not be saved** warning.
It is not presented as saved. Advice generated before this feature was not stored
and cannot be recovered automatically from earlier browser sessions.

### Persistence and migration

History schema **version 2** adds `ai_suggestions`; existing `scans`, `findings`,
`skipped_files`, authentication data and owner access rules are retained. Each
record has the exact `(scan_id, finding_position)` composite foreign key to an
immutable saved finding, its SHA-256 identity fingerprint, successful-generation
status, UTC timestamp, model, exact structured response JSON and an input-excerpt
flag. Position is zero-based original finding order, not a file line number.
Only the latest successfully generated and validated response per finding is
retained. Failed attempts are not saved as recommendations and do not overwrite
an earlier success. This is not a generation-attempt audit log.

Migration from v1 runs inside the existing bounded SQLite write transaction on
an explicit scan/advice save. It creates the new table and updates user_version;
it does not rewrite or delete old scan/finding rows. A failure rolls back the
migration and write together. Report downloads and snapshot reads never migrate
or create a database. A v1 database without advice remains readable/exportable;
missing advice is represented honestly. Do not downgrade to an older application
that only accepts v1 writes after migration. No real database is migrated during
automated tests; all migration/failure cases use temporary databases.

The saved JSON contains the existing response fields: model, explanation,
suggested_fix, example_code, verification and disclaimer. It stores no password,
session token, source file or AST. Generated advice and diagnostics may still
contain project identifiers or comment-derived text, so treat the local database
and downloaded reports as private. Existing history-location and SQLite Git
exclusions apply. Historical scans retain the same single-owner access model.

### Protected API and report behavior

`POST /api/scans/{scan_id}/findings/{position}/suggest` accepts `model` and
`finding_fingerprint`. The authenticated browser sends the current CSRF token.
The server loads the canonical finding from SQLite, checks the fingerprint bound
to scan ID, position and all original finding fields, and generates from that
finding only. It rejects extra client-supplied finding/AI-response fields. The
identity is rechecked inside the save transaction after generation. Unknown
scans/findings return 404; identity conflicts return 409; malformed input returns
422; generation failures return 503. Generation success returns the original
response fields plus association metadata and a `saved` flag. If storage fails,
it returns the valid advice with `saved:false` and a clear warning.

The full original analyzer explanation remains unchanged. Long explanations are
shortened only in a clearly marked prompt copy, using the established 3,000-code-
point input limit. Saved input_truncated metadata discloses this in the PDF. The
legacy `/api/ollama/suggest` remains compatible but does not persist advice.

`GET /api/scans/{scan_id}/report?format=pdf&include_ai=true` returns an attachment
named `codepulse-scan-{scan_id}-combined.pdf`. Omitting include_ai preserves the
existing static report. include_ai is supported only for PDF; other combinations
return 422. Missing scans return 404, storage errors 503, missing ReportLab 503,
and PDF-generation errors 500. Existing session/local-client/Host/Origin checks
apply; downloads require no CSRF token because they are read-only GET requests.

The Combined PDF uses one consistent saved-data snapshot. It never rescans,
reads analyzed source files, discovers models or calls Ollama. It includes scan
metadata, severity/coverage/risk summaries, every original finding, separate
finding-linked saved advice, and counts with/without recommendations. Original
scan time, advice generation time and report generation time are distinct.
Missing optional metadata is labeled Not recorded. No finding text is replaced
by AI text; generation success does not mean the code was repaired or verified.

ReportLab, bundled fonts, escaping and page breaks are reused. Multiline code
preserves whitespace. Supported Unicode glyphs render normally; unsupported CJK,
emoji/complex-script characters use documented `[U+XXXX]` placeholders. Exact
stored text is unchanged. Long text is split into bounded paragraphs and wraps
across pages; no remote markup/images or executable content are enabled.

### Combined PDF regression checks

Use the existing virtual environment and isolated tests:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_combined_reports.py -v
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_dashboard.py -k combined -v
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
.\.venv\Scripts\python.exe -m pip check
```

Migration/rollback, composite finding identity, Unicode round-trip, failed
regeneration, unsaved advice, read-only exports, no-AI/no-source export guards,
authentication/CSRF, PDF layout/errors, old exports and desktop/narrow download
controls are tested with temporary databases, isolated accounts and mocked AI.
No real account, history or model generation is needed for these tests.

Combined PDF verification results: focused backend tests passed 26/26 in 6.402
seconds; focused desktop/narrow UI tests passed 2/2 in 3.371 seconds. The complete
suite passed **184 tests in 47.547 seconds**, with 0 failures, 0 errors and 0
skips (exit code 0). All 156 previous tests remain; the two version/route-set
expectations were updated for the approved migration and endpoint. All 26 Python
application/test files passed syntax compilation; pip check reported no broken
requirements. No dependency was added. A PDF font-note syntax error caught before
testing was corrected; completed focused/full runs passed. The intentional
PDF-failure test logs an exception while asserting the expected HTTP 500 response.

Tests used only temporary auth/history databases and mocked AI. No real owner
account/history database was opened or migrated by this verification, no source
project was scanned, and no real Ollama generation was requested. The real database
will migrate on its next approved scan/advice write through the updated app.


## Download validation and illustrative-code copying

The report download handler now rejects redirected, empty, non-PDF and incomplete
PDF responses before creating a download link. It checks application/pdf, the
PDF signature and the EOF marker; these are transport/sanity checks, not a full
PDF security validator. Non-JSON server errors include the HTTP status instead
of exposing a JSON parse error. Missing saved-scan selection is explicit.
The status says **download requested** and asks you to check browser downloads:
JavaScript cannot guarantee that browser/operating-system policy saved a file.
Static PDF, Combined PDF, JSON and CSV filenames/URLs are unchanged.

The reported failed click could not be reproduced with a valid PDF in an isolated
browser: the baseline app downloaded it successfully. A separate reproducible
frontend defect was found and fixed: it previously accepted HTML as a successful
PDF response. Browser status/network details are still needed to establish the
cause of any failure specific to an existing user session. Do not infer that a
backend, session or browser-policy problem has been proven from the defensive
validation change alone.

Each illustrative AI code block now has an accessible **Copy illustrative code**
button with an icon. It copies only that block's displayed text, including tabs,
indentation and line breaks. It never includes headings or explanation text.
Copied! feedback appears only after Clipboard API success, then resets briefly.
Denied/unavailable clipboard access shows a manual-copy instruction; no deprecated
copy workaround or source-file edits are performed. Buttons are independent and
work with multiple displayed code blocks. The unverified/illustrative disclaimer
remains. Clipboard availability and permissions depend on your browser; use the
local dashboard address and allow clipboard access only if you choose.

Regression checks use mocked clipboard writes (not your real clipboard), temporary
accounts/history, and isolated Chrome profiles/download directories. Actual
Combined PDF download tests drive Chrome through its loopback debugging protocol
using the already-installed websockets dependency. They check HTTP 200,
application/pdf, attachment filename, and bytes saved to the temporary directory;
they do not write to your real Downloads folder or change your normal browser
profile/PDF-viewer settings. No database migration, new runtime dependency, model
request, or analyzed-project execution is needed for this change.

Verification for download/copy changes: focused dashboard tests passed 14/14 in
78.696 seconds; actual desktop/390px browser-download tests passed 2/2 in 10.128
seconds; focused combined-report tests passed 27/27 in 7.674 seconds. The full
command `.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v`
passed **191 tests in 86.437 seconds**, with 0 failures, 0 errors, 0 skips and exit
code 0. All original test methods remain. Syntax compilation passed for all 28
application/test Python files; pip check reported no broken requirements.

The HTML-as-PDF reproduction failed before the frontend fix and passed afterward.
Intermediate browser runs also had passive snapshot timeouts/missing markers,
then CDP wait/cleanup errors. The shared test-only driver now waits for explicit
QA completion within the existing timeout, waits for command responses without
resending application requests, handles document replacement, and closes only its
own disposable Chrome process tree. Final focused and full runs passed; no test
was removed, bypassed or skipped. The download tests check saved PDF bytes and
attachment headers, rather than substituting a successful anchor click.

No backend production module, authentication/CSRF code, database schema, Ollama
configuration, analyzer rule, report renderer, dependency file, benchmark data or
stored evaluation artifact changed. No real history database, user clipboard,
model generation, or analyzed project execution was used by these checks.


### Delete saved history

History & Reports provides Delete for one scan and Clear all history. Each action requires confirmation; clearing all requires typing `DELETE ALL HISTORY`. Only the signed-in local owner can delete, with the existing CSRF and origin protections. Source files, accounts and downloaded reports are never deleted. Deleted saved results and associated findings, skipped-file records and saved AI suggestions cannot be reopened or exported.

Schema version 3 adds a persistent scan-ID counter. The next write migrates version 1 or 2 atomically, preserves existing records/IDs, and prevents ID reuse after history deletion. No database reset or source-code access is involved. Reads do not migrate the database. The counter remembers IDs present at migration; IDs removed before migration cannot be reconstructed. Saved scan/finding totals describe retained snapshots, not unique projects or real-world accuracy. Existing overview sample cards remain marked demo data.

Deletion is transactional logical record removal, not a guarantee of forensic erasure from SQLite free pages, backups or downloaded reports. A failed/uncertain browser request prompts a history refresh rather than an automatic retry. Other already-open browser tabs should refresh to reflect deletions.


### Interface theme

The dashboard and local login page use the same dark theme by default: deep-navy
backgrounds, dark panels, high-contrast text, blue actions, and clear green/yellow/
red status states. The responsive layout and existing local-only functionality are
unchanged; no theme preference, external asset, or browser storage is required.

### AI finding recommendations

**Suggest a fix** is the dashboard's AI action for individual findings. Select an
installed local Ollama model (including `qwen2.5-coder:1.5b`) and request advice.
Only diagnostic metadata is supplied, not source-file excerpts. The response
contains an explanation, suggested improvement, illustrative code, verification
steps and an unverified-advice disclaimer. Use the existing copy button to copy
that illustrative code exactly; it is never executed or applied automatically.

Successful advice for saved findings can still be saved and included in Combined
PDF reports. Existing saved suggestions, scan history, accounts, schemas and
static PDF/JSON/CSV reports are unchanged. No source-excerpt review or side-by-side
AI replacement workflow is offered. The retained suggestion endpoints are:

- `POST /api/ollama/suggest` for diagnostic-only advice.
- `POST /api/scans/{scan_id}/findings/{position}/suggest` for a saved finding.

Existing authentication, CSRF, Origin, local-access and saved-finding identity
checks continue to apply. No new dependency, database migration, model download
or global Ollama configuration change is needed.

Regression verification uses temporary databases and isolated browser fixtures:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_feature_removal.py -v
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -p test_combined_reports.py -v
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
```

Automated tests mock Ollama. A live generation check is separate from a successful
status/model-list check and does not establish the correctness of generated code.
