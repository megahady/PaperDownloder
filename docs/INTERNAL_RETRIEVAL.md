# Internal retrieval notes (maintainer reference)

> **Internal / maintainer document.** This repository is public, but this file is
> intentionally **not linked from `README.md`**, which describes advanced retrieval
> channels only in neutral terms. Keep it that way unless the project decides to
> document these channels publicly.

This document describes the retrieval pipeline and advanced channels as they are
actually implemented in `logic/`. It is a map of the code, not a how-to for
unauthorized access.

**Responsible use.** PaperFetch is an authorized publisher-access / security-evaluation
workbench. Operators are responsible for authorization, scope, rate limits and any
publisher terms that apply. The app does not implement a new circumvention
technique; it organizes existing HTTP/Firefox routes and records what happened.

---

## Where the retrieval code lives

| Module | Responsibility |
|---|---|
| `logic/engine.py` | `DownloadSession`, tier orchestration (`_download_paper`, `download_paper`), Sci-Hub HTTP/browser routes, aggregator fallback, human handoff |
| `logic/scihub.py` | Mirror list/discovery, per-mirror health probes, `Attempt` / `AttemptLog`, summaries |
| `logic/http.py` | `HTTPClient` (GET/download, identity rotation, proxies) |
| `logic/browser.py` | `FirefoxEngine` (Selenium) PDF resolution |
| `logic/report.py` | `save_attempts_csv` — writes the access-log CSV |
| `ui/workers.py` | `DownloadWorker`, `SingleWorker`, `MirrorCheckWorker`, `_save_access_log` |
| `ui/dialogs.py` | Settings UI for the Sci-Hub channel, Firefox, proxies, delays |
| `ui/window.py` | `_check_mirrors` (currently a placeholder — see *Known gaps*) |

---

## Tier order (as implemented)

`_download_paper()` in `logic/engine.py` resolves the DOI first; a record with no
DOI returns `status="skipped"` immediately. Otherwise the tiers run in this order:

1. **Tier 1 — Unpaywall OA** (`check_unpaywall_first`).
   - Skipped when the DOI is already classified as non-OA (`oa_map`).
   - A Unpaywall link that is only `https://doi.org/<doi>` is discarded (it is an
     article page, not a PDF).
   - On failure the link is kept as `oa_hint` for a real-browser retry.
2. **Tier 1.5 — Aggregator OA** (Semantic Scholar, then OpenAlex) while the paper
   is not classified non-OA. Useful when Unpaywall only returns the DOI link.
3. **Tier 1.6 — ScienceDirect "View PDF"** when the paper is OA, the publisher is
   Elsevier/ScienceDirect, and Selenium is available.
4. **Tier 1.7 — OA PDF via Firefox** when the paper is OA and Selenium is
   available, reusing the failed Unpaywall/aggregator link as a hint.
5. **Tier 2 — Publisher OA page** (`try_publisher_oa(..., skip_unpaywall=True)`).
6. **Tier 2 — Sci-Hub HTTP** (`try_scihub_http`), but only for papers that are
   **not** OA. For OA papers it is deferred (see step 8).
7. **Tier 3 — Firefox escalation** when the HTTP routes hit a CAPTCHA or produced
   no PDF: retry the publisher hint in Firefox; retry Sci-Hub in Firefox for
   non-OA papers.
8. **OA last resort** — if the paper is OA, every OA route failed, and
   `scihub_oa_last_resort` is on, try Sci-Hub HTTP and then Sci-Hub via Firefox.
9. **Human handoff** — only for OA papers and only outside bulk runs
   (`session.is_bulk == False`). Opens the article in the user's browser, then
   watches `watch_dir()` (default `~/Downloads`) for up to 240 s and adopts the
   newest PDF (or one whose filename matches the DOI slug).
10. **Result** — `status="captcha"` if any route was challenged, otherwise
    `status="failed"`.

Notable behavior:

- Non-OA papers never use human handoff in the current implementation, and bulk
  runs disable it (`is_bulk`).
- Downloaded files are named through `safe_name_for(session, doi)` (DOI-style
  filename convention).
- Politeness delay between attempts comes from `Config.delay()`
  (`delay_min`/`delay_max`, randomized).

---

## Sci-Hub channel

### Mirror list and discovery

- `DownloadSession.__init__` builds `session.scihub_domains` from
  `combine_mirrors(config["sci_hub_domains"], DEFAULT_MIRRORS)`.
- `ensure_scihub_mirrors(session)` runs **once per session**. When
  `scihub_discover_mirrors` is true it fetches the public mirror index
  (`DISCOVERY_URL`) and merges the result. Discovery can only **add** mirrors;
  configured/default entries are never removed. New mirrors are persisted back to
  `config["sci_hub_domains"]`.
- `combine_mirrors` normalizes `scheme://host[:port]`, filters non-Sci-Hub hosts
  via a regex, and de-duplicates case-insensitively while preserving order.

### HTTP route — `try_scihub_http`

For each mirror in order:

1. Emit `Sci-Hub HTTP: <mirror>`, sleep the configured politeness delay.
2. `GET <mirror>/<doi>`.
3. If the body looks binary/undecodable (`looks_binary`), record `blocked` and
   continue.
4. Parse the page for a PDF target: first `<iframe src>`, then `<embed>`,
   `<object>` or `<a>` whose `src`/`data`/`href` contains `.pdf` or `/pdf`.
5. If a target is found, record `pdf` and return it. The caller downloads it with
   the mirror DOI URL as `Referer`.
6. If `is_active_challenge` matches, record `captcha` and continue.
7. Otherwise record `no_pdf`.
8. On an exception, record `error`.

Every mirror is attempted: one mirror's CAPTCHA does not stop the others. The
function reports `captcha=True` only if at least one mirror visibly challenged.

### Browser route — `try_scihub_browser`

Same per-mirror loop, but resolves the PDF through `FirefoxEngine.resolve_pdf_url`.
Each mirror records `pdf`, `captcha`, `no_pdf` or `error` in `session.attempts`.
Used only during Tier 3 escalation and the OA last-resort path.

### Recorded outcomes

`Attempt.outcome` values currently emitted by the engine:

`pdf`, `captcha`, `no_pdf`, `blocked`, `no_response`, `error`, plus per-run
pipeline outcomes stored as attempts (`downloaded`, `failed`, …) depending on
caller.

---

## Mirror health

`logic/scihub.py` provides:

- `MirrorHealth` — mirror, `reachable`, HTTP `status`, `challenge`, `latency_ms`,
  `detail`, `checked_at`.
- `probe_mirror(http, mirror)` — one GET; `reachable` for 200/301/302/403;
  challenge detected with `is_active_challenge`.
- `check_mirrors(http, mirrors)` — probes the configured list (or the defaults
  when no list is given) and emits one log line per mirror.

`MirrorCheckWorker` in `ui/workers.py` already wraps `check_mirrors` in a QThread
and returns the health payload.

**Current UI status:** the Settings dialog exposes a **Check mirror health**
button and a mirrors editor, but `MainWindow._check_mirrors()` is still a
placeholder that shows *"Mirror health check is not wired into this layout yet."*
Wiring it means starting `MirrorCheckWorker`, appending its log to the log view,
and persisting the result to `config["scihub_health"]`.

---

## Access log (audit CSV)

- `session.attempts` is an `AttemptLog`: thread-safe, insertion-ordered, bounded
  to 20,000 entries.
- At the end of `DownloadWorker` and `SingleWorker`, `_save_access_log()` writes
  `lib/logs/access_log_<YYYYmmdd_HHMMSS>.csv` when `evaluation_log` is true and
  there is at least one attempt.
- Columns (from `save_attempts_csv`):
  `timestamp, doi, channel, tier, mirror, outcome, http_status, challenge, duration_ms, detail`.
- `summarize_attempts()` produces counts by outcome/channel/mirror for cards or
  reports. `channel_from_detail()` infers a channel from a human-readable detail
  string (used for legacy result rows).

The `lib/` tree (catalog, logs, API keys in config) is gitignored and must never
be committed.

---

## Settings and config keys

| Key | Default | Effect |
|---|---|---|
| `scihub_enabled` | `true` | Master switch for the Sci-Hub HTTP/Firefox routes |
| `scihub_discover_mirrors` | `true` | Discover live mirrors once per session and persist them |
| `scihub_oa_last_resort` | `true` | Try Sci-Hub for OA papers after every OA route failed |
| `sci_hub_domains` | 13 mirrors | Ordered mirror list; discovery only adds |
| `scihub_health` | `[]` | Intended home for the last health-check payload (not written yet) |
| `evaluation_log` | `true` | Write the access-log CSV per run |
| `use_selenium` | `true` | Enable the Firefox escalation tiers |
| `selenium_headless` | `true` | Run Firefox without a visible window |
| `firefox_path` | `""` | Explicit Firefox binary |
| `firefox_profile` | `""` | Reuse a real Firefox profile (cookies help with Cloudflare) |
| `proxies` | `[]` | Proxy list for `HTTPClient` rotation |
| `human_handoff` | `true` | Allow the interactive browser handoff |
| `watch_dir` | `""` | Folder monitored by the handoff (defaults to `~/Downloads`) |
| `delay_min`, `delay_max` | `4.0`, `8.0` | Randomized politeness delay between attempts |
| `check_unpaywall_first` | `true` | Run Unpaywall before other routes |
| `unpaywall_email` | built-in placeholder | Unpaywall contact email |

Settings are persisted to `config.json` in the platform config directory. The
mirrors editor accepts one URL per line; the Firefox profile picker is read-only
and filled by a folder chooser.

---

## Operational notes

- **Politeness first.** Mirror loops call `Config.delay()` before each GET. Keep
  the delay range realistic; do not set both values to zero for bulk runs.
- **Challenge handling.** CAPTCHAs are recorded and the next mirror is tried. A
  single DDoS-Guard mirror should never mask working mirrors.
- **Escalation cost.** Firefox tiers are slower and only run after HTTP failure or
  a CAPTCHA, and only when Selenium + a working Firefox/geckodriver are present.
- **Bulk vs single.** `DownloadSession.is_bulk` is set by `DownloadWorker`; it
  disables the interactive human handoff for batch jobs.
- **Dedupe.** Papers already present in the SQLite catalog are skipped by
  `DownloadWorker`/`SingleWorker` before the pipeline runs.
- **Do not commit** `lib/`, `paper_tank/`, `*.csv`, `*.log`, `access_log_*`, or any
  `config.json` containing keys.

---

## Known gaps / TODO

1. Wire **Check mirror health** to `MirrorCheckWorker` and persist
   `config["scihub_health"]` (the worker and probe logic are complete).
2. `channel_from_detail()` is available but not consistently used by reporting.
3. Human handoff currently only applies to OA papers; decide whether non-OA
   single lookups should offer it.
4. Keep the public `README.md` neutral. If advanced channels are documented
   publicly, do it deliberately and with the responsible-use notice.
