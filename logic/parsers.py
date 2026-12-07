"""Reference file parsers (BibTeX/RIS/CSV/TXT/RefWorks), titles/authors, publisher hints."""

import os
import csv

from dataclasses import dataclass, field, asdict

from .doi import extract_record_doi, find_doi_from_text

def parse_csv_file(file_path):
    """Read a CSV/TSV reference file. Returns dict rows when a header exists,
    otherwise one {"raw": line} record per non-empty line."""
    records = []
    with open(file_path, "r", encoding="utf-8", errors="ignore", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames:
            for row in reader:
                records.append(row)
            return records
        f.seek(0)
        for line in f:
            if line.strip():
                records.append({"raw": line.strip()})
    return records

def parse_txt_file(file_path):
    """Read a .txt reference list. When every non-comment line carries a DOI,
    each line becomes its own record (round-trips exported lists); any other
    content becomes a single raw/bibliographic record."""
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        lines = [ln.strip() for ln in f]
    non_empty = [ln for ln in lines if ln]
    if not non_empty:
        return []
    # One DOI per line -> treat every line as its own paper (round-trips
    # exported lists). Mixed/bibliographic text -> one raw record instead.
    sample = [ln for ln in non_empty if not ln.startswith("#")][:60]
    if sample and all(find_doi_from_text(ln) for ln in sample):
        return [{"doi": find_doi_from_text(ln)} for ln in sample]
    return [{"raw": "\n".join(non_empty)}]

def parse_bib_file(file_path):
    """Parse a .bib file into a list of field dicts (title, author, doi, …),
    tolerating nested braces and comments. Raises if no @entry is found."""
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        text = f.read()
    entries = []
    pos = 0
    while pos < len(text):
        start = text.find("@", pos)
        if start == -1:
            break
        type_start = start + 1
        while type_start < len(text) and text[type_start].isspace():
            type_start += 1
        type_end = type_start
        while type_end < len(text) and (text[type_end].isalpha() or text[type_end] == "_"):
            type_end += 1
        if type_end == type_start:
            pos = start + 1
            continue
        open_pos = text.find("{", type_end)
        if open_pos == -1:
            break
        depth = 1
        i = open_pos + 1
        while i < len(text) and depth > 0:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    item = text[open_pos + 1:i]
                    fields = {}
                    j = 0
                    while j < len(item):
                        while j < len(item) and item[j].isspace():
                            j += 1
                        if j >= len(item):
                            break
                        if item[j] == ",":
                            j += 1
                            continue
                        key_start = j
                        while j < len(item) and (item[j].isalnum() or item[j] == "_"):
                            j += 1
                        key = item[key_start:j].strip()
                        if not key:
                            j += 1
                            continue
                        while j < len(item) and item[j].isspace():
                            j += 1
                        if j < len(item) and item[j] == "=":
                            j += 1
                            while j < len(item) and item[j].isspace():
                                j += 1
                            if j < len(item) and item[j] == "{":
                                val_depth = 1
                                value_start = j + 1
                                j += 1
                                while j < len(item) and val_depth > 0:
                                    if item[j] == "{":
                                        val_depth += 1
                                    elif item[j] == "}":
                                        val_depth -= 1
                                    j += 1
                                value = item[value_start:j - 1] if j > value_start else ""
                                fields[key] = value.strip()
                            elif j < len(item) and item[j] == '"':
                                j += 1
                                value_start = j
                                while j < len(item) and item[j] != '"':
                                    j += 1
                                value = item[value_start:j]
                                fields[key] = value.strip()
                                if j < len(item) and item[j] == '"':
                                    j += 1
                            else:
                                value_start = j
                                while j < len(item) and item[j] != ",":
                                    j += 1
                                fields[key] = item[value_start:j].strip()
                        while j < len(item) and item[j] != ",":
                            j += 1
                        if j < len(item) and item[j] == ",":
                            j += 1
                    entries.append(fields)
                    pos = i + 1
                    break
            i += 1
    if not entries:
        raise RuntimeError("No BibTeX entries were found.")
    return entries

def parse_ris_file(file_path):
    """Parse a RIS-format reference file (two-letter tag + value lines) into a
    list of tag->value dicts; 'ER' closes an entry, blank lines split entries."""
    entries = []
    current = {}
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                if current:
                    entries.append(current)
                    current = {}
                continue
            if len(line) >= 6 and line[2:6].strip() == "":
                continue
            if len(line) >= 6 and line[2:6].strip() and line[0:2].isalpha():
                tag = line[0:2].strip()
                value = line[6:].strip() if len(line) > 6 else ""
                if tag == "ER":
                    if current:
                        entries.append(current)
                        current = {}
                else:
                    current[tag] = value
    if current:
        entries.append(current)
    return entries

def parse_refworks_file(file_path):
    """Parse a RefWorks tag|value export into dicts of tag->value pairs;
    each '%%0' line starts a new entry."""
    entries = []
    current = {}
    with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.rstrip("\n")
            if line.startswith("%0"):
                if current:
                    entries.append(current)
                    current = {}
                continue
            if "|" in line:
                parts = line.split("|", 1)
                if len(parts) == 2:
                    key, value = parts
                    current[key.strip()] = value.strip()
    if current:
        entries.append(current)
    return entries

def parse_reference_file(file_path):
    """Route a reference file to the right parser by extension, then by
    content sniffing for ambiguous .txt/.refworks files."""
    ext = os.path.splitext(file_path)[1].lower()
    if ext == ".csv":
        return parse_csv_file(file_path)
    if ext == ".bib":
        return parse_bib_file(file_path)
    if ext == ".ris":
        return parse_ris_file(file_path)
    if ext in (".refworks", ".txt"):
        if ext == ".refworks":
            return parse_refworks_file(file_path)
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            if "@" in text:
                return parse_bib_file(file_path)
            if "TY  -" in text or "ER  -" in text:
                return parse_ris_file(file_path)
            if "|" in text:
                return parse_refworks_file(file_path)
            return parse_txt_file(file_path)
        except Exception:
            return parse_txt_file(file_path)
    return parse_txt_file(file_path)

def extract_title_and_authors(record):
    """Pull a display title + author string out of a parsed reference record,
    checking the common field names across CSV/BibTeX/RIS/RefWorks formats."""
    if not isinstance(record, dict):
        return "Unknown title", "Unknown"
    title = (record.get("title") or record.get("TI") or record.get("T1")
             or record.get("Title") or record.get("TITLE") or record.get("raw"))
    if isinstance(title, list):
        title = " ".join(str(x) for x in title if str(x).strip())
    if title is None:
        title = "Unknown title"
    authors = (record.get("author") or record.get("AU") or record.get("A1")
               or record.get("Author") or record.get("authors") or record.get("Authors"))
    if isinstance(authors, list):
        author_text = "; ".join(str(v).strip() for v in authors if str(v).strip()) or "Unknown"
    elif isinstance(authors, str):
        author_text = (authors.replace(" and ", "; ").replace(" AND ", "; ").strip() or "Unknown")
    else:
        author_text = str(authors).strip() if authors else "Unknown"
    return str(title).strip() or "Unknown title", author_text or "Unknown"

PUBLISHER_BY_DOI_PREFIX = [
    (("10.1016",), "ScienceDirect (Elsevier)"),
    (("10.1109",), "IEEE"),
    (("10.1007",), "Springer"),
    (("10.1002", "10.1111"), "Wiley"),
    (("10.1080",), "Taylor & Francis"),
    (("10.1049",), "IET"),
    (("10.1145",), "ACM"),
    (("10.1155",), "Hindawi"),
    (("10.3390",), "MDPI"),
    (("10.1088",), "IOP Publishing"),
    (("10.1021",), "ACS"),
    (("10.1038",), "Nature Portfolio"),
    (("10.1371",), "PLOS"),
    (("10.1186",), "BioMed Central"),
    (("10.1364",), "Optica Publishing"),
    (("10.1126",), "AAAS (Science)"),
    (("10.48550",), "arXiv"),
    (("10.32604",), "Tech Science Press"),
    (("10.2514",), "AIAA"),
    (("10.3847",), "AAS (IOP)"),
    (("10.20944",), "Preprints.org"),
]

PUBLISHER_BY_FILE_HINT = [
    (["sciencedirect", "elsevier", "sdarticle", "science direct"], "ScienceDirect (Elsevier)"),
    (["ieee", "ieeexplore"], "IEEE"),
    (["springer", "link.springer"], "Springer"),
    (["wiley", "onlinelibrary"], "Wiley"),
    (["taylor", "tandfonline"], "Taylor & Francis"),
    (["acm", "dl.acm"], "ACM"),
    (["mdpi"], "MDPI"),
    (["iop", "iopscience"], "IOP Publishing"),
    (["acs", "pubs.acs"], "ACS"),
    (["nature"], "Nature Portfolio"),
    (["plos"], "PLOS"),
    (["hindawi"], "Hindawi"),
    (["arxiv"], "arXiv"),
    (["pubmed", "ncbi"], "PubMed/NCBI"),
    (["web of science", "clarivate"], "Web of Science"),
    (["scopus"], "Scopus"),
    (["crossref"], "Crossref"),
]

def detect_publisher_from_doi(doi):
    """Map a DOI's registrant prefix (10.1016, 10.1109, …) to a publisher
    display name, or 'Unknown'."""
    if not doi:
        return "Unknown"
    lower = doi.lower()
    for prefixes, name in PUBLISHER_BY_DOI_PREFIX:
        for prefix in prefixes:
            if lower.startswith(prefix):
                return name
    return "Unknown"

def detect_publisher_from_file(file_path, records=None):
    """Guess the library's dominant publisher from, in order of strength:
    filename hints, record-text hints, then voting over the parsed DOI
    prefixes. Falls back to 'Unknown source'."""
    display = None
    if file_path:
        base = os.path.basename(str(file_path)).lower()
        for hints, name in PUBLISHER_BY_FILE_HINT:
            if any(h in base for h in hints):
                display = name
                break
    if not display and records:
        blob = " ".join(
            " ".join(str(v) for v in r.values()) if isinstance(r, dict) else str(r)
            for r in records[:60]
        ).lower()
        for hints, name in PUBLISHER_BY_FILE_HINT:
            if any(h in blob for h in hints):
                display = name
                break
    counts = {}
    for r in records or []:
        doi = extract_record_doi(r)
        if doi:
            name = detect_publisher_from_doi(doi)
            counts[name] = counts.get(name, 0) + 1
    if counts:
        major = max(counts, key=counts.get)
        if display is None or counts.get(major, 0) >= 2:
            display = major
    return display or "Unknown source"


__all__ = ['PUBLISHER_BY_DOI_PREFIX', 'PUBLISHER_BY_FILE_HINT', 'detect_publisher_from_doi', 'detect_publisher_from_file', 'extract_title_and_authors', 'parse_bib_file', 'parse_csv_file', 'parse_reference_file', 'parse_refworks_file', 'parse_ris_file', 'parse_txt_file']