"""OA paper finder pipeline (IEEE / ScienceDirect / Unpaywall)."""

import re
import csv
import json
import time

from dataclasses import dataclass, field, asdict

from dataclasses import dataclass, field, asdict

from urllib.parse import urljoin, quote

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

FINDER_CONCEPT_MAP = {
    "deep learning": ['"deep learning"', '"neural network"', '"CNN"', '"transformer"'],
    "predictive maintenance": ['"predictive maintenance"', '"condition monitoring"', '"fault detection"'],
    "wind turbine": ['"wind turbine"', '"wind energy"', '"wind farm"'],
    "machine learning": ['"machine learning"', '"supervised learning"', '"reinforcement learning"'],
    "fault diagnosis": ['"fault diagnosis"', '"anomaly detection"', '"fault detection"'],
}

class FinderPaper:
    """One candidate paper from the OA finder: metadata, OA flags, URLs and
    the outcome of any full-text retrieval attempt."""

    title: str = ""
    authors: list = field(default_factory=list)
    abstract: str = ""
    doi: str = ""
    year: str = ""
    database: str = ""
    open_access: bool = False
    oa_source: str = ""
    oa_status: str = ""
    url: str = ""
    pdf_url: str = ""
    article_number: str = ""
    relevance_score: float = 0.0
    retrieval_status: str = "not_attempted"
    retrieval_reason: str = ""

def _finder_safe_get(obj, *keys, default=None):
    """Descend a nested structure (dict/list mix, e.g. Elsevier XML-as-JSON)
    following *keys* in order; returns default when any hop is missing."""
    for key in keys:
        if isinstance(obj, dict):
            obj = obj.get(key, default)
        elif isinstance(obj, list) and isinstance(key, int) and key < len(obj):
            obj = obj[key]
        else:
            return default
    return obj

def _finder_normalize_doi(doi):
    """Strip doi.org prefixes + trailing punctuation from a finder DOI."""
    if not doi:
        return ""
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(doi).strip().lower())
    return doi.rstrip(".,;:")

def _finder_rate_limit_sleep(resp):
    """Honor HTTP 429 by sleeping on the Retry-After header, else a fixed 2 s."""
    retry_after = resp.headers.get("Retry-After")
    if retry_after:
        try:
            time.sleep(float(retry_after))
            return
        except ValueError:
            pass
    time.sleep(2)

def finder_build_boolean_query(question):
    """Convert a natural-language question into a Boolean query string."""
    q = question.lower()
    clauses = []
    for concept, variants in FINDER_CONCEPT_MAP.items():
        if concept in q or any(v.strip('"').lower() in q for v in variants):
            clauses.append("(" + " OR ".join(variants) + ")")
    if not clauses:
        words = [w for w in re.findall(r"\b[a-z]{4,}\b", q)
                 if w not in {"what", "have", "been", "used", "with", "from",
                              "that", "this", "which", "their"}]
        clauses = ['"' + " ".join(words[:3]) + '"'] if words else ['"research"']
    return " AND ".join(clauses)

def finder_search_ieee(api_key, query, max_results, year_from, year_to, emit):
    """Search IEEE Xplore metadata API; returns list[FinderPaper]."""
    if not api_key:
        emit("[i] IEEE_API_KEY not set — skipping IEEE search.")
        return []
    base = "https://ieeexploreapi.ieee.org/api/v1/search/articles"
    papers = []
    page_size = min(100, max_results)
    start = 1
    emit(f"[i] IEEE search: {query}")
    while len(papers) < max_results:
        params = {"apikey": api_key, "querytext": query,
                  "max_records": page_size, "start_record": start}
        if year_from:
            params["start_year"] = year_from
        if year_to:
            params["end_year"] = year_to
        try:
            resp = requests.get(base, params=params, timeout=30)
            if resp.status_code == 429:
                _finder_rate_limit_sleep(resp)
                continue
            resp.raise_for_status()
        except requests.RequestException as e:
            emit(f"[!] IEEE request failed: {e}")
            break
        data = resp.json()
        articles = data.get("articles", [])
        if not articles:
            break
        for art in articles:
            authors_raw = art.get("authors", [])
            author_names = [a.get("full_name", a.get("author_name", "")) for a in authors_raw if isinstance(a, dict)]
            access = art.get("accessType", "")
            papers.append(FinderPaper(
                title=art.get("articleTitle", ""),
                authors=author_names,
                abstract=art.get("abstract") or "",
                doi=_finder_normalize_doi(art.get("doi")),
                year=str(art.get("publication_year") or ""),
                database="IEEE",
                open_access=(access == "Open Access"),
                oa_source="IEEE" if access == "Open Access" else "",
                url=art.get("html_url") or "",
                pdf_url=art.get("pdf_url") or "",
                article_number=str(art.get("article_number") or ""),
            ))
        start += len(articles)
        time.sleep(0.5)
    emit(f"[i] IEEE: retrieved {len(papers)} papers.")
    return papers[:max_results]

def finder_search_sciencedirect(api_key, query, max_results, year_from, year_to, emit):
    """Search ScienceDirect Search API; returns list[FinderPaper]."""
    if not api_key:
        emit("[i] ELSEVIER_API_KEY not set — skipping ScienceDirect search.")
        return []
    url = "https://api.elsevier.com/content/search/sciencedirect"
    headers = {"X-ELS-APIKey": api_key, "Accept": "application/json",
               "Content-Type": "application/json"}
    papers = []
    page_size = min(100, max_results)
    start = 0
    emit(f"[i] ScienceDirect search: {query}")
    while len(papers) < max_results:
        payload = {"qs": query, "display": {"offset": start, "show": page_size}}
        if year_from or year_to:
            payload["date"] = f"{year_from or 1900}-{year_to or 2100}"
        try:
            resp = requests.put(url, headers=headers, json=payload, timeout=30)
            if resp.status_code == 429:
                _finder_rate_limit_sleep(resp)
                continue
            resp.raise_for_status()
        except requests.RequestException as e:
            emit(f"[!] ScienceDirect request failed: {e}")
            break
        data = resp.json()
        results = _finder_safe_get(data, "search-results", "entry", default=[]) or []
        if not results:
            break
        for res in results:
            authors = []
            auth_list = res.get("authors", {}).get("author", []) if isinstance(res.get("authors"), dict) else []
            if isinstance(auth_list, list):
                authors = [a.get("$", "") for a in auth_list if isinstance(a, dict)]
            elif isinstance(auth_list, dict):
                authors = [auth_list.get("$", "")]
            cover = res.get("prism:coverDate") or ""
            papers.append(FinderPaper(
                title=res.get("dc:title", ""),
                authors=authors,
                abstract=res.get("dc:description") or "",
                doi=_finder_normalize_doi(res.get("prism:doi")),
                year=str(cover)[:4],
                database="ScienceDirect",
                open_access=str(res.get("openaccess", "")).lower() in ("true", "1"),
                url=(res.get("link") or [{}])[0].get("@href") if isinstance(res.get("link"), list) else "",
            ))
        start += len(results)
        time.sleep(0.5)
    emit(f"[i] ScienceDirect: retrieved {len(papers)} papers.")
    return papers[:max_results]

def finder_enrich_unpaywall(email, papers, emit):
    """Check Unpaywall for legally available OA copies (no API key)."""
    if not email:
        emit("[i] Unpaywall email not set — skipping OA enrichment.")
        return papers
    for paper in papers:
        if not paper.doi:
            continue
        if paper.open_access and paper.pdf_url:
            paper.oa_source = paper.oa_source or paper.database
            continue
        try:
            url = f"https://api.unpaywall.org/v2/{quote(paper.doi, safe='')}?email={email}"
            resp = requests.get(url, timeout=15)
            if resp.status_code == 404:
                continue
            resp.raise_for_status()
            data = resp.json()
            if data.get("is_oa"):
                paper.open_access = True
                locations = data.get("oa_locations") or []
                if not locations and data.get("best_oa_location"):
                    locations = [data.get("best_oa_location")]
                # Prefer a real PDF from *any* copy (publisher or green
                # repository); fall back to the best landing URL.
                pdf = best = None
                for loc in locations:
                    loc = loc or {}
                    if not best and loc.get("url"):
                        best = loc
                    if loc.get("url_for_pdf"):
                        pdf = loc
                        break
                pick = pdf or best
                if pick:
                    paper.oa_source = pick.get("host_type") or "unpaywall"
                    paper.pdf_url = pdf.get("url_for_pdf") if pdf else (best.get("url_for_pdf") or best.get("url") or "")
                    paper.url = paper.url or best.get("url") or ""
                    paper.oa_status = data.get("oa_status") or paper.oa_status
        except requests.RequestException:
            pass
        time.sleep(0.2)
    emit("[i] Unpaywall enrichment complete.")
    return papers

def finder_deduplicate_papers(papers):
    """Merge duplicates by DOI (or normalized title)."""
    unique = {}
    for paper in papers:
        key = paper.doi or re.sub(r"\s+", " ", (paper.title or "").lower().strip())
        if not key:
            continue
        if key not in unique:
            unique[key] = paper
        else:
            existing = unique[key]
            if paper.open_access and not existing.open_access:
                existing.open_access = True
                existing.oa_source = paper.oa_source
            if paper.pdf_url and not existing.pdf_url:
                existing.pdf_url = paper.pdf_url
            if paper.abstract and not existing.abstract:
                existing.abstract = paper.abstract
            if paper.database not in existing.database:
                existing.database = f"{existing.database}+{paper.database}"
    return list(unique.values())

def finder_score_relevance(papers, question):
    """Simple keyword-overlap relevance score (0.0–1.0)."""
    q_terms = set(re.findall(r"\b[a-z]{3,}\b", question.lower()))
    for paper in papers:
        text = " ".join(filter(None, [paper.title or "", paper.abstract or ""])).lower()
        if not text:
            continue
        overlap = len(q_terms & set(re.findall(r"\b[a-z]{3,}\b", text)))
        paper.relevance_score = round(min(1.0, overlap / max(len(q_terms), 1)), 2)
    papers.sort(key=lambda p: p.relevance_score, reverse=True)
    return papers

def finder_download_pdf(url, out_dir, name, emit):
    """Download a PDF from a direct URL."""
    if not url:
        return None
    if requests is None:
        return None
    safe_name = re.sub(r"[^\w\-.]", "_", name)[:100]
    try:
        resp = requests.get(url, timeout=60, headers={"User-Agent": "PaperFinder/1.0"})
        resp.raise_for_status()
        if "pdf" not in resp.headers.get("Content-Type", "").lower():
            emit(f"[!] Not a PDF: {resp.headers.get('Content-Type')}")
            return None
        out = out_dir / f"{safe_name}.pdf"
        out.write_bytes(resp.content)
        return out
    except requests.RequestException as e:
        emit(f"[!] PDF download failed for {url}: {e}")
        return None

def finder_download_ieee_fulltext(paper, api_key, out_dir, emit):
    """Download IEEE OA full text (XML) via article_number."""
    if not paper.article_number or not api_key:
        return None
    url = f"https://ieeexploreapi.ieee.org/api/v1/search/document/{paper.article_number}/fulltext"
    try:
        resp = requests.get(url, params={"apikey": api_key, "format": "xml"}, timeout=60)
        resp.raise_for_status()
        out = out_dir / f"{paper.article_number}.xml"
        out.write_bytes(resp.content)
        return out
    except requests.RequestException as e:
        emit(f"[!] IEEE full text failed: {e}")
        return None

def finder_retrieve_fulltexts(papers, pdf_dir, api_key, emit):
    """Attempt full-text download for every OA paper (IEEE XML via article
    number, else a direct PDF URL), recording retrieval_status/reason per paper."""
    pdf_dir.mkdir(parents=True, exist_ok=True)
    for paper in papers:
        if not paper.open_access:
            paper.retrieval_status = "skipped"
            paper.retrieval_reason = "not_oa"
            continue
        if paper.article_number and paper.database.startswith("IEEE"):
            path = finder_download_ieee_fulltext(paper, api_key, pdf_dir, emit)
            if path:
                paper.retrieval_status = "success"
                paper.retrieval_reason = "ieee_fulltext"
                continue
        if paper.pdf_url:
            name = paper.doi.replace("/", "_") if paper.doi else (paper.title or "paper")[:60]
            path = finder_download_pdf(paper.pdf_url, pdf_dir, name, emit)
            if path:
                paper.retrieval_status = "success"
                paper.retrieval_reason = "pdf_url"
                continue
        paper.retrieval_status = "failed"
        paper.retrieval_reason = "no_accessible_fulltext"
    return papers

FINDER_EXPORT_FIELDS = ["title", "authors", "year", "doi", "database", "open_access",
                        "oa_source", "relevance_score", "url", "pdf_url",
                        "retrieval_status", "retrieval_reason"]

def finder_export(papers, out_dir):
    """Write the finder results out as papers.json, papers.csv and dois.txt
    (the last usable directly with the main downloader)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "papers.json").write_text(
        json.dumps([asdict(p) for p in papers], indent=2, ensure_ascii=False), encoding="utf-8")
    lines = [",".join(FINDER_EXPORT_FIELDS)]
    for p in papers:
        row = []
        for f in FINDER_EXPORT_FIELDS:
            val = getattr(p, f, "") or ""
            if isinstance(val, (list, tuple)):
                val = "; ".join(str(v) for v in val)
            val = str(val).replace('"', '""')
            row.append(f'"{val}"')
        lines.append(",".join(row))
    (out_dir / "papers.csv").write_text("\n".join(lines), encoding="utf-8")
    # DOI list usable with the main downloader
    (out_dir / "dois.txt").write_text(
        "\n".join(p.doi for p in papers if p.doi), encoding="utf-8")
    return out_dir

def run_finder_pipeline(question, databases, year_from, year_to,
                        open_access_only, max_results, download_fulltext,
                        out_dir, api_ieee, api_elsevier, email, emit):
    """Main finder pipeline adapted for the dialog: returns list[FinderPaper]."""
    boolean_query = finder_build_boolean_query(question)
    emit(f"[i] Boolean query: {boolean_query}")
    all_papers = []
    if "ieee" in databases:
        all_papers.extend(finder_search_ieee(api_ieee, boolean_query, max_results,
                                             year_from, year_to, emit))
    if "sciencedirect" in databases:
        all_papers.extend(finder_search_sciencedirect(api_elsevier, boolean_query, max_results,
                                                      year_from, year_to, emit))
    all_papers = finder_deduplicate_papers(all_papers)
    if open_access_only:
        all_papers = [p for p in all_papers if p.open_access]
    all_papers = finder_enrich_unpaywall(email, all_papers, emit)
    if open_access_only:
        all_papers = [p for p in all_papers if p.open_access]
    all_papers = finder_score_relevance(all_papers, question)
    if download_fulltext:
        all_papers = finder_retrieve_fulltexts(all_papers, out_dir / "pdfs", api_ieee, emit)
    finder_export(all_papers, out_dir)
    return all_papers


__all__ = ['FINDER_CONCEPT_MAP', 'FINDER_EXPORT_FIELDS', 'FinderPaper', '_finder_normalize_doi', '_finder_rate_limit_sleep', '_finder_safe_get', 'finder_build_boolean_query', 'finder_deduplicate_papers', 'finder_download_ieee_fulltext', 'finder_download_pdf', 'finder_enrich_unpaywall', 'finder_export', 'finder_retrieve_fulltexts', 'finder_score_relevance', 'finder_search_ieee', 'finder_search_sciencedirect', 'run_finder_pipeline']