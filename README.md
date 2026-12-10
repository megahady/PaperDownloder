<div align="center">
  <img src="docs/banner.svg" alt="PaperFetch — find, download, organize and analyze papers" width="100%">
  <h3>Find. Download. Organize. Analyze.</h3>
  <p>A desktop workbench for academic papers: a local SQLite library, reference-list reconciliation,<br>
  topic maps, visual abstracts and AI-assisted keyword refinement — all in one PyQt5 app.</p>

  <p>
    <img alt="Python 3.13" src="https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white">
    <img alt="PyQt5" src="https://img.shields.io/badge/UI-PyQt5-41CD52">
    <img alt="SQLite" src="https://img.shields.io/badge/catalog-SQLite-003B57?logo=sqlite&logoColor=white">
    <img alt="Platforms" src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows%20%7C%20Linux-lightgrey">
  </p>
</div>

---

## Contents

- [Overview](#overview)
- [Screenshots](#screenshots)
- [Features in depth](#features-in-depth)
- [Installation](#installation)
- [Usage walkthrough](#usage-walkthrough)
- [Configuration reference](#configuration-reference)
- [Project structure](#project-structure)
- [Development](#development)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [License](#license)
- [Credits](#credits)

---

## Overview

**PaperFetch** turns a folder of PDFs and a pile of reference lists into a searchable, organized research library. It is built around a fast desktop workflow:

1. **Index** the PDFs you already have.
2. **Compare** a bibliography against your collection.
3. **Fetch** what is missing through open-access and publisher routes.
4. **Explore** the collection with topic clustering and categorical groupings.
5. **Enrich** metadata with deep keyword extraction and an optional AI pass.

Everything is local-first: the catalog is a single SQLite file, PDFs stay on your disk, and optional network calls (metadata, downloads, AI) happen only when you ask for them.

> **Use responsibly.** PaperFetch can be configured with retrieval channels that may be restricted by publisher terms or local law. Only use the app for content you are authorized to access, and review the settings before enabling advanced retrieval options.

---

## Screenshots

### Library — your local catalog

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/library-dark.png">
    <img src="docs/screenshots/library-light.png" alt="PaperFetch Library tab with Year, Venue, DOI, Title, Authors, Keywords, Status and File columns" width="100%">
  </picture>
  <br>
  <sub>Light and dark themes. Resizable columns, sortable rows, live status, keyword counts and a floating preview card.</sub>
</p>

Hover any row for a scrollable preview with the abstract and keywords:

<p align="center">
  <img src="docs/screenshots/library-hover-light.png" alt="Paper preview card showing title, venue, abstract and keywords" width="92%">
</p>

### Fetch and AI Analysis

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/fetch-light.png" alt="Fetch tab: load a reference file or DOIs, compare against a folder, see downloaded/missing/not-in-list">
    </td>
    <td width="50%">
      <img src="docs/screenshots/ai-analysis-light.png" alt="AI Analysis tab: endpoint, model, task, source, batch size, keyword cap, dry run and log">
    </td>
  </tr>
  <tr>
    <td align="center"><sub><b>Fetch</b> — reconcile a reference list with a folder and download the gaps.</sub></td>
    <td align="center"><sub><b>AI Analysis</b> — refine keywords with any OpenAI-compatible endpoint.</sub></td>
  </tr>
</table>

### Topics — see the shape of your collection

<p align="center">
  <img src="docs/screenshots/topics-light.png" alt="Topics tab with a cluster list, 2D topic map and filtered paper table" width="100%">
</p>

Five grouping modes, a cluster list with counts, a 2D map with translucent hulls and labelled centroids, and a paper table filtered to the selected group.

---

## Features in depth

### Library management

- **Local SQLite catalog** at `lib/papers.db` — one row per paper, with DOI, title, authors, year, venue, abstract, keywords, work type, file path and status.
- **Columns:** Year, Venue, DOI, Title, Authors, Keywords, Status, File.
  - Drag any column edge to resize it.
  - Click a header to sort.
  - Year and Venue use a theme-aware accent (luminous green in dark mode, blue in light mode).
- **Hover preview** — a floating, scrollable 14 px card with title, venue, year, abstract and keywords. It never steals focus, so you can keep working.
- **Context menu** on any paper:
  - Open PDF
  - Reveal in folder
  - Copy DOI
  - Re-analyze keywords (or metadata-only when no PDF is present)
  - Download / open visual abstract (journal papers)
  - Remove from library
  - Delete the PDF but keep the row (marked *missing*)
  - Delete both the row and the file
- **Live counts** for the library and for each topic group.
- **Themed SVG icons** throughout the shell, toolbar, search field, context menus and dialogs.

### Indexing and metadata

- **Scan folder…** reads PDFs and adds them to the catalog.
- If a filename is itself a DOI (for example `10.1007_978-3-319-95588-9_110.pdf`), the DOI is treated as authoritative, so a damaged PDF title never leaks into the library.
- Clean titles, authors, years and venues are resolved online through **CrossRef**, with abstracts filled from **OpenAlex** when available.
- When scanning the configured download folder (`paper_tank/`), manually added PDFs are renamed in place to the DOI filename convention so the library stays uniform. Scanning other folders leaves filenames untouched.
- **Repair metadata** re-resolves damaged or identifier-only rows by DOI without re-parsing every PDF.
- **Portable paths** — file paths are stored relative to the project root, so the catalog can move with your data.

### Deep keyword analysis

- **Deep keywords** runs over the whole library in the background; **Re-analyze keywords** runs it for one paper from the context menu.
- It reads the first page and `/Keywords` metadata from each PDF, combines them with the stored title and abstract, and ranks candidate phrases against the library corpus using IDF.
- Author-provided keywords are treated as the most reliable source; ranked phrases fill the gaps.
- Results are deduplicated case-insensitively, capped at **15 keywords** per paper, and written back to the catalog.
- Rows without a PDF fall back to title/abstract metadata only.

### Fetch: reconcile and download

- Load references from:
  - BibTeX `.bib`
  - RIS `.ris`
  - CSV `.csv`
  - plain text `.txt`
  - or paste DOIs directly
- Choose a folder of PDFs and **Scan & compare**:
  - **Downloaded** — present in the folder
  - **Missing** — in the reference list but not in the folder
  - **Not in list** — in the folder but not in the reference list
- Matching is DOI-first, then normalized title.
- **Download missing** runs the retrieval pipeline for the missing set.
- **Export missing list** writes a CSV for later use.

### Retrieval pipeline

PaperFetch uses a tiered strategy so open-access copies are preferred before more invasive routes:

1. **Open-access discovery** (for example Unpaywall).
2. **Metadata/aggregator assistance** (OpenAlex, Semantic Scholar, arXiv in relevant flows).
3. **Publisher and OA page routes** where available.
4. **Browser-assisted escalation** when a page blocks a plain HTTP client.
5. **Advanced/configured channels** (optional, off by default if you prefer).
6. **Manual handoff** when automation cannot safely continue.

Advanced retrieval options, limits and logging live in **Settings**. Each run can write an access-log CSV (channel, tier, outcome, HTTP status, challenge flag, latency) for auditing and troubleshooting.

### Topics and clustering

Choose **Group by**:

| Mode | What it does | Needs |
|---|---|---|
| **Topic (TF-IDF)** | TF-IDF over titles, abstracts and keywords, then k-means; clusters are labelled by mutual terms | `scikit-learn`, `numpy` |
| **Venue type** | Journal / conference / book / preprint / thesis / report using CrossRef types and heuristics | — |
| **Article type** | Review / research / theory / application from title and abstract | — |
| **Top venues** | Exact journal/proceedings names; largest 15 plus *Other venues* | — |
| **Custom keyword clusters** | One `Name: keyword, keyword` rule per line; title-weighted matching with rarity weighting; unmatched papers go to *Unclassified* | — |

Every mode shares the same result shape, so the UI renders the same way:

- A **cluster list** with each group's paper count, e.g. `Conference (79)`.
- A **2D map** with translucent convex hulls, coloured centroids and labels showing the group name and count.
- A **paper table** filtered to the selected group.
- If `matplotlib` is missing, the map degrades to a readable text summary instead of failing.

### Visual abstracts (journal papers)

- Right-click a journal paper and choose **Download visual abstract**.
- PaperFetch searches Elsevier's image CDN, Springer Nature media objects and the DOI landing page for a graphical/visual abstract.
- The image is cached under `visual_abstract/` beside `paper_tank/`; choosing the action again opens the cached image.
- Papers without a visual abstract fail gracefully.
- Conference papers are skipped by design.

### AI Analysis

The **AI Analysis** tab sends a task plus library data to any endpoint that implements the OpenAI `/chat/completions` contract.

- **Task:** Refine library keywords.
- **Source:**
  - the live catalog (`papers.db`), or
  - a `.bib` file whose entries are matched to catalog rows by DOI first, then title.
- **Batching:** each request contains a configurable number of papers (`id`, DOI, title, authors, year, venue, abstract and current keywords).
- **Response contract:** the model must return strict JSON:
  ```json
  {"papers":[{"id":123,"keywords":["term one","term two"]}]}
  ```
  The parser also tolerates markdown fences, surrounding prose, a bare list, or a dict keyed by paper id.
- **Validation:** keywords are trimmed, deduplicated case-insensitively and capped before anything is written.
- **Dry run:** clear *Write results to the library* to preview changes in the table and log without saving.
- **Live updates:** changed rows update the visible **Keywords** column immediately.
- **Stop:** ends the run before the next paper.
- **Failure isolation:** a failed batch is logged and counted, and the run continues with the next batch.
- **Worker thread:** all network calls run in `AIAnalysisWorker`, so the UI stays responsive.

#### Supported endpoints

| Provider | Base URL | Notes |
|---|---|---|
| OpenAI | `https://api.openai.com/v1` | API key required |
| OpenRouter | `https://openrouter.ai/api/v1` | API key required; use the provider's model id |
| Groq | `https://api.groq.com/openai/v1` | API key required |
| Ollama | `http://localhost:11434/v1` | Key can be blank; model must be pulled locally |
| LM Studio | `http://localhost:1234/v1` | Key can be blank |

If the key field is blank, PaperFetch falls back to the `OPENAI_API_KEY` environment variable.

### UI, theming and icons

- Light and dark themes, toggled from the sidebar; charts and the topic map follow the theme.
- All interface icons are **Feather Icons** (MIT), bundled locally under `ui/icons/`. Nothing is fetched from the network at runtime.
- `ui/icons.py` reads an SVG, replaces Feather's `currentColor` with the active theme colour, renders it through `QSvgRenderer`, and caches the pixmap and `QIcon`.
- The per-page primary action is contextual:
  - Fetch → **Download missing**
  - Library → **Scan folder…**
  - Topics → **Cluster library** / **Classify library**
  - AI Analysis → **Run AI analysis** / **Preview AI changes**

---

## Installation

### Requirements

| Dependency | Required? | Used for |
|---|---|---|
| **Python 3.13** (recommended) | yes | runtime |
| **PyQt5** | yes | desktop UI |
| **requests** | yes | metadata, downloads and AI calls |
| **PyMuPDF** (`fitz`) or **PyPDF2** | recommended | PDF metadata and keyword extraction |
| **scikit-learn**, **numpy**, **scipy** | optional | TF-IDF topic clustering and keyword ranking |
| **matplotlib** | optional | topic map rendering (text fallback without it) |
| **beautifulsoup4**, **selenium** | optional | browser-assisted retrieval |
| **curl_cffi** | optional | TLS impersonation for stubborn endpoints |
| **platformdirs** | optional | OS-standard config/download directories |

Missing optional dependencies degrade gracefully; the app reports what is unavailable instead of crashing.

### Quick start

```bash
git clone https://github.com/megahady/PaperDownloder.git
cd PaperDownloder

python3.13 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install --upgrade pip
pip install -r requirements.txt
pip install -r requirements-optional.txt   # optional, recommended

python Fetcher.py
```

On macOS/Linux, `python3.13` may need to be replaced with the path to your interpreter:

```bash
/Library/Frameworks/Python.framework/Versions/3.13/bin/python3.13 Fetcher.py
```

### First launch

- PDFs are written to `paper_tank/` beside the app (created on first run).
- The catalog is created at `lib/papers.db`.
- User settings are stored in the platform config directory (for example
  `~/Library/Application Support/PaperFetch/config.json` on macOS,
  `%APPDATA%\PaperFetch` on Windows, or `~/.config/PaperFetch` on Linux).
- Set `FETCHER_ROOT` to relocate `paper_tank/` and `lib/` under another root, which is useful for tests or a shared data drive.

---

## Usage walkthrough

### 1) Build the library

1. Open **Library**.
2. Click **Scan folder…** and pick a folder of PDFs.
3. Wait for metadata resolution, then check the Status and Keywords columns.
4. Use **Repair metadata** for old or damaged rows.
5. Use **Deep keywords** when you want a stronger keyword pass.

### 2) Find and fetch missing papers

1. Open **Fetch**.
2. Load a `.bib`, `.ris`, `.csv` or `.txt` file, or paste DOIs.
3. Click **Scan & compare** and choose the folder to compare against.
4. Review the Downloaded / Missing / Not in list counts.
5. Click **Download missing**, or **Export missing list** to handle them elsewhere.

### 3) Explore topics

1. Open **Topics**.
2. Pick a **Group by** mode.
3. For *Topic (TF-IDF)*, choose *k* and click **Cluster library**.
4. Select a group in the list to filter the table and inspect its papers.

### 4) Refine keywords with AI

1. Open **AI Analysis**.
2. Enter the base URL, model and key (or leave the key blank to use `OPENAI_API_KEY`).
3. Choose the source: the catalog or a `.bib` file.
4. Leave *Write results to the library* unchecked and click **Preview AI changes**.
5. Review the per-paper log and the Keywords column.
6. Check the box and click **Run AI analysis** to save the refined keywords.

### 5) Work with an individual paper

- **Double-click** a row in Library/Topics to open its PDF.
- **Right-click** for the full action menu (reveal, copy DOI, keywords, visual abstract, delete options).
- **Hover** for the abstract and keywords without opening anything.

---

## Configuration reference

Settings live in `config.json` in the platform config directory. The most useful keys:

| Key | Default | Purpose |
|---|---|---|
| `download_dir` | empty | Where downloaded PDFs are saved (defaults to `paper_tank/`) |
| `delay_min`, `delay_max` | `4.0`, `8.0` | Politeness delay range between download attempts (seconds) |
| `check_unpaywall_first` | `true` | Try open-access discovery before other routes |
| `unpaywall_email` | built-in placeholder | Contact email for Unpaywall requests |
| `use_selenium` | `true` | Allow browser-assisted retrieval |
| `selenium_headless` | `true` | Run Firefox without a visible window |
| `theme` | `light` | `light` or `dark` |
| `classify_mode` | `topic` | Last Topics grouping mode |
| `keyword_clusters` | empty | Saved custom keyword-cluster rules |
| `ai_base_url` | `https://api.openai.com/v1` | OpenAI-compatible base URL |
| `ai_model` | `gpt-4o-mini` | Model id sent to the endpoint |
| `ai_batch_size` | `12` | Papers per AI request |
| `ai_max_keywords` | `12` | Keyword cap per paper |
| `ai_instructions` | empty | Extra instructions appended to the AI system prompt |
| `ai_api_key` | empty | API key; blank falls back to `OPENAI_API_KEY` |

> Advanced retrieval settings are also available in the Settings dialog. Review them before enabling channels you are not authorized to use.

---

## Project structure

```
PaperDownloder/                 # repository root (this app)
├─ Fetcher.py                   # entry point
├─ logic/                       # Qt-free core
│  ├─ ai.py                     # OpenAI-compatible client + keyword refinement
│  ├─ db.py                     # SQLite catalog and migrations
│  ├─ parsers.py                # BibTeX / RIS / CSV / TXT parsing
│  ├─ pdf.py                    # folder scanning and PDF metadata
│  ├─ keywords.py               # deep keyword extraction and ranking
│  ├─ cluster.py                # TF-IDF + k-means topic clustering
│  ├─ classify.py               # venue/article/keyword/categorical grouping
│  ├─ visual_abstract.py        # journal visual-abstract search
│  ├─ http.py, engine.py        # request/metadata + retrieval pipeline
│  └─ …
├─ ui/                          # PyQt5 UI
│  ├─ window.py                 # main shell, pages, orchestration
│  ├─ workers.py                # background QThreads (scan, keywords, AI, …)
│  ├─ models.py                 # table models and proxies
│  ├─ dialogs.py                # settings and helper dialogs
│  ├─ icons.py                  # theme-aware SVG loader
│  └─ icons/                    # Feather SVG assets + license
├─ docs/
│  ├─ banner.svg                # README banner
│  └─ screenshots/              # README screenshots
├─ requirements.txt             # core dependencies
└─ requirements-optional.txt    # optional feature dependencies
```

### Design notes

- **Logic is Qt-free.** `logic/` can be imported and tested without a display.
- **Threads for slow work.** Scanning, metadata repair, keyword analysis, visual abstracts and AI calls run in `QThread` workers with progress and stop support.
- **One result shape for Topics.** Clustering and every categorical classifier return the same dict, so the list, map and table share one renderer.
- **Conservative writes.** AI output is validated and capped before it reaches SQLite; dry runs never write.
- **Portable data.** The catalog stores relative paths, and `FETCHER_ROOT` relocates data for CI or alternate layouts.

---

## Development

### Compile check

```bash
python3.13 -m py_compile Fetcher.py logic/*.py ui/*.py
```

### Headless smoke test

```bash
QT_QPA_PLATFORM=offscreen python3.13 - <<'PY'
import os, tempfile
from PyQt5.QtWidgets import QApplication
from logic.config import Config
from ui.window import MainWindow

app = QApplication([])
cfg = Config(os.path.join(tempfile.mkdtemp(), "config.json"))
win = MainWindow(cfg)
win.show()
print("pages:", win.stack.count())
print("nav:", [win.nav.item(i).text().strip() for i in range(win.nav.count())])
PY
```

### Adding a feature

- Put non-UI logic in `logic/`, with no Qt imports.
- Put workers in `ui/workers.py` and connect them to signals from `ui/window.py`.
- Keep new table columns in `LibraryModel.COLUMNS` and `PAPER_COLUMN_WIDTHS` in sync.
- Add icons through `ui/icons.py` so they retint with the theme.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `No module named PyQt5` | `pip install PyQt5` inside the active virtual environment |
| Topics clustering is disabled | `pip install scikit-learn numpy` |
| Topic map is missing | `pip install matplotlib` |
| PDF keywords are empty | `pip install pymupdf` (or `PyPDF2`) |
| Browser routes fail | `pip install selenium`, install Firefox, and put `geckodriver` on `PATH` |
| AI calls return HTTP 401 | Check the API key, or set `OPENAI_API_KEY` |
| AI calls return HTTP 404 | Check the base URL — it usually ends in `/v1` |
| AI calls time out | Try a smaller batch size, a faster model, or a local server |
| Linux Qt platform plugin error | Install the distro's `libxcb`/`libxkbcommon` packages |
| `python3.13: command not found` | Use the full interpreter path or a virtual environment |

---

## Contributing

Issues and pull requests are welcome.

1. Fork the repository and create a feature branch.
2. Keep `logic/` free of Qt imports.
3. Run the compile check and the headless smoke test.
4. Describe user-visible changes and include a screenshot when the UI changes.

Please avoid committing local data: `lib/`, `paper_tank/`, downloaded PDFs, databases, logs and API keys are ignored by `.gitignore`.

---

## License

**No license has been declared for this repository yet.**

Before distributing the app or accepting outside contributions, add a `LICENSE` file and update this section. Note that **PyQt5 is available under the GPL and a commercial license**; review those terms if you plan to ship binaries.

Third-party assets:

- **Feather Icons** — MIT, see `ui/icons/LICENSE-feather.txt`.
- Python packages retain their own licenses.

---

## Credits

- UI icons: [Feather Icons](https://feathericons.com/) (MIT)
- Built with [PyQt5](https://riverbankcomputing.com/software/pyqt/), [SQLite](https://sqlite.org/), and optional scientific Python libraries.
- Metadata and open-access discovery rely on public services such as CrossRef, OpenAlex, Semantic Scholar, arXiv and Unpaywall; please respect their terms and rate limits.
