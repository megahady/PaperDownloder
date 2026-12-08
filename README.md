# PaperFetch 2.0

## Overview
**PaperFetch** is a cross-platform reference paper downloader with a PyQt5-based graphical user interface (GUI). It is designed to help users search, download, and manage academic papers efficiently. The application is modular, with the core logic separated from the user interface, making it easy to maintain and extend.

---

## Features
### 1. **Cross-Platform Compatibility**
- Runs on Windows, macOS, and Linux.
- Built using Python and PyQt5, ensuring a consistent user experience across platforms.

### 2. **Graphical User Interface (GUI)**
- A user-friendly interface built with PyQt5.
- Includes various widgets such as buttons, text fields, tables, and dialogs for seamless interaction.

### 3. **Paper Downloading**
- Allows users to search for academic papers using metadata (e.g., title, author, DOI).
- Supports downloading papers directly from online repositories.

### 4. **PDF Metadata Parsing**
- Extracts metadata (e.g., title, authors, publication year) from downloaded PDF files.
- Uses optional dependencies like `PyPDF2` or `fitz` (PyMuPDF) for PDF handling.

### 5. **Browser Automation**
- Supports browser-based automation for downloading papers from websites that require login or CAPTCHA handling.
- Utilizes Selenium (if installed) for automated browser interactions.

### 6. **Configuration Management**
- Stores user preferences and settings in a JSON configuration file.
- The configuration file is located in the user's application data directory.

### 7. **Optional Dependency Support**
- The application can function with or without optional dependencies:
  - **PDF Handling**: `PyPDF2` or `fitz` for parsing PDF metadata.
  - **Browser Automation**: `Selenium` for automated downloads.
  - **HTTP Requests**: `curl_cffi` for efficient HTTP communication.

### 8. **Modular Design**
- **Logic Package**: Contains the core functionality, including parsers, engines, and helpers. This package is independent of the GUI.
- **UI Package**: Contains all PyQt5-based components, such as windows, dialogs, and models.

---

## Application Structure
The application is divided into two main packages:

### 1. **Logic Package**
- Handles all non-GUI functionality.
- Includes:
  - **Engines**: Core logic for searching and downloading papers.
  - **Parsers**: Extracts metadata from PDFs and other sources.
  - **Helpers**: Utility functions for file handling, HTTP requests, etc.

### 2. **UI Package**
- Contains the PyQt5-based graphical user interface.
- Includes:
  - **Windows**: Main application window and other sub-windows.
  - **Dialogs**: Pop-up dialogs for user input or notifications.
  - **Models**: Data models for managing and displaying information in tables and lists.

---

## Entry Point
The application starts with the `Fetcher.py` script, which serves as the entry point. Below is a breakdown of its functionality:

### **Main Functionality**
1. **PyQt5 Check**:
   - Ensures that PyQt5 is installed. If not, the application exits with an error message.

2. **Application Initialization**:
   - Creates a `QApplication` object, which is required to run any PyQt5 application.
   - Sets the application name (`PaperFetch`) and organization name.

3. **Configuration Loading**:
   - Loads the configuration file (`config.json`) from the user's application data directory.
   - The `Config` object manages user preferences and settings.

4. **Main Window**:
   - Creates an instance of the `MainWindow` class, which represents the main GUI window.
   - Passes the `Config` object to the `MainWindow` for accessing user settings.

5. **Event Loop**:
   - Starts the Qt event loop using `app.exec_()`, which keeps the application running and responsive to user interactions.

---

## Dependencies
### **Required**
- **Python 3.x**
- **PyQt5**: Provides the GUI framework.

### **Optional**
- **PyPDF2** or **fitz**: For PDF metadata extraction.
- **Selenium**: For browser automation.
- **curl_cffi**: For efficient HTTP requests.

---

## How to Run
1. **Install Dependencies**:
   ```bash
   pip install PyQt5
   ```

2. **Start the app** (from this `PaperFetch/` directory):
   ```bash
   python3.13 Fetcher.py
   ```

---

## Project Layout & Storage

```
Paper3/
├─ paper_tank/          ← downloaded PDFs (created on first run)
└─ PaperFetch/          ← this application
    ├─ lib/             ← SQLite catalog (papers.db) + access logs
    ├─ logic/           ← Qt-free engine, parsers, SQLite, clustering
    ├─ ui/              ← PyQt5 windows, dialogs, models, workers
    ├─ Fetcher.py       ← entry point
    └─ README.md
```

- PDFs are saved to `paper_tank/` **beside** the app.
- The library catalog lives in `lib/papers.db`; `file_path` values are stored
  **relative to the project root** (`Paper3/`), so the library is portable.
- `lib/` and `paper_tank/` hold local data and are gitignored.
- Set `FETCHER_ROOT` to relocate both data folders under one alternate root
  (used by tests/CI).

---

## Metadata & Topics

- **Scan folder…** reads each PDF's DOI. If the filename itself is a DOI
  (`10.1007_978-3-319-95588-9_110.pdf`) it is treated as authoritative, so a
  damaged PDF title never leaks into the library; the clean title, authors, year
  and journal are fetched from **CrossRef** (abstracts fall back to **OpenAlex**).
- **Repair metadata** re-resolves damaged/identifier-only rows by DOI without
  re-parsing the PDFs — use it to fix a library indexed by an older version.
- **Topics** uses scikit-learn TF-IDF + k-means over titles, abstracts and
  keywords, and draws a cluster map with translucent convex hulls, coloured
  centroids, and each cluster's mutual terms + paper count.