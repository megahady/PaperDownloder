"""Result summaries, text reports, CSV / CAPTCHA export."""

import os
import csv
import time

def safe_name_for(session, doi):
    """Build the standard download filename for a DOI: DOI with /: replaced by
    _ plus .pdf, inside the configured download directory."""
    d = session.config.download_dir()
    name = doi.replace("/", "_").replace(":", "_") + ".pdf"
    return os.path.join(d, name)

def summarize(results):
    """Crunch a list of result dicts into {total, downloaded, failed, skipped,
    captcha, …} counters keyed by each row's status."""
    s = {"total": len(results), "downloaded": 0, "failed": 0, "skipped": 0, "captcha": 0}
    for r in results:
        s[r.get("status", "failed")] = s.get(r.get("status", "failed"), 0) + 1
    return s

def build_text_report(results):
    """Render a human-readable text report of the whole run (title, DOI,
    publisher, OA, status + file/location per paper)."""
    lines = ["PaperFetch Download Report", "=" * 80, f"Date: {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    for i, r in enumerate(results, 1):
        lines.append(f"- {i}. {r.get('title', '')}")
        lines.append(f"   DOI: {r.get('doi') or 'N/A'}  Publisher: {r.get('publisher') or 'N/A'}")
        oa = r.get("open_access")
        oa_txt = "Yes" if oa else ("No" if oa is not None else "?")
        lines.append(f"   Open access: {oa_txt}   Status: {r.get('status')}  {r.get('detail', '')}")
        if r.get("file"):
            lines.append(f"   File: {r['file']}")
        if r.get("location"):
            lines.append(f"   Location: {r['location']}")
    return "\n".join(lines)

def save_csv(results, path):
    """Write the run results as a CSV with the standard column set."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["#", "Title", "Authors", "DOI", "Publisher", "OA", "Status", "Detail", "File", "Location"])
        for i, r in enumerate(results, 1):
            oa = r.get("open_access")
            oa_txt = "Yes" if oa else ("No" if oa is not None else "?")
            loc = r.get("location") or (r.get("file", "") if r.get("status") == "downloaded" else "")
            w.writerow([i, r.get("title", ""), r.get("authors", ""), r.get("doi", ""),
                        r.get("publisher", ""), oa_txt, r.get("status", ""),
                        r.get("detail", ""), r.get("file", ""), loc])

def save_captcha_list(results, path):
    """Persist a clickable list of CAPTCHA-blocked DOIs (one doi.org URL per
    line) for manual browser download. Returns how many were written."""
    captcha_items = [r for r in results if r.get("status") == "captcha"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("# CAPTCHA / bot-blocked DOIs – open in browser to download manually\n")
        f.write(f"# Exported: {time.strftime('%Y-%m-%d %H:%M:%S')}  total={len(captcha_items)}\n\n")
        for r in captcha_items:
            f.write(f"https://doi.org/{r.get('doi', '')}  [{r.get('publisher', '')}]  {r.get('title', '')}\n")
    return len(captcha_items)


def save_attempts_csv(attempts, path):
    """Write retrieval attempts (Attempt objects or dicts) as a CSV.

    Columns expose channel, tier, mirror, outcome, HTTP status, challenge flag
    and latency so runs can be compared across publishers and mirrors.
    Returns the number of rows written.
    """
    rows = []
    for attempt in attempts or []:
        rows.append(attempt.as_dict() if hasattr(attempt, "as_dict") else dict(attempt))
    fields = ["timestamp", "doi", "channel", "tier", "mirror", "outcome",
              "http_status", "challenge", "duration_ms", "detail"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return len(rows)


__all__ = ['build_text_report', 'safe_name_for', 'save_attempts_csv',
           'save_captcha_list', 'save_csv', 'summarize']