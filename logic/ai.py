"""OpenAI-compatible AI client and the library keyword-refinement task.

The client talks to any endpoint exposing ``POST /chat/completions`` (OpenAI,
OpenRouter, Groq, Together, Ollama/LM Studio's ``/v1`` shim, …).  No provider
SDK is required -- only ``requests``.

The first task sends compact paper records (title, authors, venue, abstract,
current keywords) and asks the model to return a strict JSON object mapping
each paper id to a refined keyword list. Responses are validated before any
library row is updated.
"""

import json
import os
import re

from typing import Callable, Iterable, Optional

try:
    import requests
except Exception:  # pragma: no cover - requests is a normal dependency
    requests = None

from .doi import clean_doi, extract_record_doi
from .parsers import extract_title_and_authors


DEFAULT_AI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_AI_MODEL = "gpt-4o-mini"
DEFAULT_AI_MAX_KEYWORDS = 12
DEFAULT_AI_BATCH_SIZE = 12
DEFAULT_AI_INSTRUCTIONS = (
    "Produce concise, precise scholarly keywords that a researcher would use "
    "to search for this paper. Cover the topic, method and application; prefer "
    "established terms over long phrases."
)


class AIError(RuntimeError):
    """Raised when the AI endpoint is unreachable or returns unusable data."""


# --------------------------------------------------------------------- client
class AIClient:
    """Minimal OpenAI-compatible chat-completions client."""

    def __init__(self, base_url=DEFAULT_AI_BASE_URL, api_key="", model=DEFAULT_AI_MODEL,
                 timeout=120):
        self.base_url = (base_url or DEFAULT_AI_BASE_URL).strip()
        self.api_key = (api_key or os.environ.get("OPENAI_API_KEY") or "").strip()
        self.model = (model or DEFAULT_AI_MODEL).strip()
        self.timeout = int(timeout)

    def endpoint(self):
        """Return the chat-completions URL for this base URL."""
        url = self.base_url.rstrip("/")
        if url.endswith("/chat/completions"):
            return url
        return url + "/chat/completions"

    def chat(self, messages, temperature=0.2, max_tokens=4096):
        """Send chat *messages* and return the assistant's text content."""
        if requests is None:
            raise AIError("The requests package is not installed.")
        if not self.model:
            raise AIError("No AI model is configured (set a model name).")
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model,
            "messages": list(messages or []),
            "temperature": float(temperature),
            "max_tokens": int(max_tokens),
        }
        try:
            response = requests.post(
                self.endpoint(), json=payload, headers=headers,
                timeout=self.timeout)
        except Exception as error:
            raise AIError(f"Could not reach the AI endpoint: {error}") from error
        if response.status_code >= 400:
            detail = (response.text or "").strip().replace("\n", " ")[:500]
            raise AIError(
                f"AI endpoint returned HTTP {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as error:
            raise AIError("AI endpoint returned non-JSON data.") from error
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            try:
                content = data["choices"][0]["text"]
            except (KeyError, IndexError, TypeError):
                raise AIError("Unexpected AI response shape (no choices[0] message).")
        if isinstance(content, list):
            content = " ".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content)
        return str(content or "")


# ------------------------------------------------------------ response parsing
def _balanced_json(text, opener, closer):
    """Return the first balanced JSON *opener*…*closer* block, or ``None``."""
    start = text.find(opener)
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for i in range(start, len(text)):
            char = text[i]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == opener:
                depth += 1
            elif char == closer:
                depth -= 1
                if depth == 0:
                    candidate = text[start:i + 1]
                    try:
                        return json.loads(candidate)
                    except (ValueError, TypeError):
                        break
        start = text.find(opener, start + 1)
    return None


def extract_json(text):
    """Parse JSON from a model reply, tolerating markdown fences and prose."""
    if not text or not str(text).strip():
        raise AIError("The AI returned an empty response.")
    cleaned = str(text).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except (ValueError, TypeError):
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        parsed = _balanced_json(cleaned, opener, closer)
        if parsed is not None:
            return parsed
    raise AIError("The AI response did not contain valid JSON.")


def normalize_keywords(value, max_k=DEFAULT_AI_MAX_KEYWORDS):
    """Turn a model keyword value into a clean, deduplicated list."""
    if isinstance(value, (list, tuple, set)):
        raw = [str(item) for item in value]
    else:
        raw = re.split(r"[;\n,]+", str(value or ""))
    out, seen = [], set()
    for item in raw:
        keyword = re.sub(r"^[\s\"'`\-•*]+|[\s\"'`\-•*]+$", "", str(item))
        keyword = re.sub(r"\s+", " ", keyword).strip()
        if not keyword or len(keyword) > 80:
            continue
        key = keyword.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(keyword)
        if len(out) >= max(1, int(max_k)):
            break
    return out


def _response_items(payload):
    """Normalise several plausible model payload shapes into item dicts."""
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("papers", "results", "data", "keywords"):
        items = payload.get(key)
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
        if isinstance(items, dict):
            payload = items
            break
    out = []
    for key, value in payload.items():
        if isinstance(value, list):
            out.append({"id": key, "keywords": value})
        elif isinstance(value, dict) and "keywords" in value:
            item = dict(value)
            item.setdefault("id", key)
            out.append(item)
    return out


# ------------------------------------------------------------- record loading
def _truncate(value, limit):
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _norm_title(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _bib_value(record, *keys):
    """First non-empty value among *keys* in a parsed BibTeX record."""
    for key in keys:
        value = record.get(key)
        if isinstance(value, list):
            value = "; ".join(str(v).strip() for v in value if str(v).strip())
        if value not in (None, ""):
            return str(value).strip()
    return ""


def prepare_library_records(rows):
    """Compact library rows into the records sent to the AI."""
    records = []
    for row in rows or []:
        paper_id = row.get("id")
        if paper_id is None:
            continue
        records.append({
            "id": paper_id,
            "doi": row.get("doi") or "",
            "title": _truncate(row.get("title"), 400),
            "authors": _truncate(row.get("authors"), 300),
            "year": row.get("year") or "",
            "venue": _truncate(row.get("journal") or row.get("publisher"), 250),
            "abstract": _truncate(row.get("abstract"), 1200),
            "current_keywords": _truncate(row.get("keywords"), 500),
        })
    return records


def match_bib_records(bib_records, library_rows):
    """Match parsed BibTeX entries to library rows by DOI, then exact title.

    Returns ``(records, stats)`` where *records* are library rows enriched with
    any BibTeX abstract/keywords for the AI context. Entries that do not match
    a library row are reported in ``stats["unmatched"]`` and never updated.
    """
    by_doi, by_title = {}, {}
    for row in library_rows or []:
        doi = (clean_doi(row.get("doi") or "") or "").lower()
        if doi:
            by_doi[doi] = row
        title_key = _norm_title(row.get("title"))
        if title_key:
            by_title.setdefault(title_key, row)

    matched, unmatched = {}, 0
    for record in bib_records or []:
        doi = (clean_doi(
            extract_record_doi(record)
            or _bib_value(record, "doi", "DOI") or "") or "").lower()
        bib_title, _authors = extract_title_and_authors(record)
        row = by_doi.get(doi) if doi else None
        if row is None and bib_title:
            row = by_title.get(_norm_title(bib_title))
        if row is None:
            unmatched += 1
            continue
        paper_id = row.get("id")
        if paper_id is None:
            unmatched += 1
            continue
        merged = dict(row)
        if not merged.get("abstract"):
            merged["abstract"] = _bib_value(record, "abstract", "Abstract", "AB")
        if not merged.get("keywords"):
            merged["keywords"] = _bib_value(record, "keywords", "Keywords", "KW")
        if not merged.get("title") and bib_title:
            merged["title"] = bib_title
        if not merged.get("authors"):
            merged["authors"] = _bib_value(record, "author", "Author", "AU")
        if not merged.get("year"):
            merged["year"] = _bib_value(record, "year", "Year", "PY")
        if not merged.get("journal"):
            merged["journal"] = _bib_value(
                record, "journal", "Journal", "booktitle", "publisher")
        matched[paper_id] = merged
    return prepare_library_records(list(matched.values())), {
        "matched": len(matched), "unmatched": unmatched}


# --------------------------------------------------------------- prompt/task
def build_keyword_messages(records, max_keywords=DEFAULT_AI_MAX_KEYWORDS,
                           instructions=""):
    """Build the system + user messages for one keyword-refinement batch."""
    max_keywords = max(1, int(max_keywords))
    system = (
        "You are a scholarly metadata assistant. Refine the keywords of every "
        "paper supplied by the user. Use only the supplied title, authors, "
        "venue, abstract and current keywords; do not invent facts. Return "
        f"between 3 and {max_keywords} concise keywords per paper, deduplicated, "
        "ordered from most to least specific.\n"
        "Respond with ONLY a JSON object in this exact shape:\n"
        '{"papers":[{"id":123,"keywords":["term one","term two"]}]}\n'
        "Echo each supplied id exactly as given. No prose and no markdown."
    )
    extra = str(instructions or "").strip()
    if extra:
        system += "\nAdditional instructions: " + extra
    payload = {"papers": [
        {
            "id": record.get("id"),
            "doi": record.get("doi") or "",
            "title": record.get("title") or "",
            "authors": record.get("authors") or "",
            "year": record.get("year") or "",
            "venue": record.get("venue") or "",
            "abstract": record.get("abstract") or "",
            "current_keywords": record.get("current_keywords")
            or record.get("keywords") or "",
        }
        for record in records
    ]}
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


def refine_keywords(records, client, batch_size=DEFAULT_AI_BATCH_SIZE,
                    max_keywords=DEFAULT_AI_MAX_KEYWORDS, instructions="",
                    apply=True, progress=None, stop=None, on_update=None):
    """Refine keywords for *records* in batches and optionally persist them.

    *progress* is called as ``(done, total, message)``.
    *on_update* is called as ``(record, keyword_text, changed)``.
    Returns a summary dict; individual batch failures are collected instead of
    aborting the whole run.
    """
    from . import db

    records = [record for record in (records or []) if record.get("id") is not None]
    total = len(records)
    batch_size = max(1, int(batch_size))
    summary = {
        "total": total, "updated": 0, "unchanged": 0, "skipped": 0,
        "failed": 0, "batches": 0, "applied": bool(apply),
        "stopped": False, "model": getattr(client, "model", ""), "errors": [],
    }
    done = 0
    for start in range(0, total, batch_size):
        if stop is not None and stop():
            summary["stopped"] = True
            break
        batch = records[start:start + batch_size]
        summary["batches"] += 1
        if progress:
            progress(done, total,
                     f"Batch {summary['batches']}: sending {len(batch)} paper(s)…")
        try:
            messages = build_keyword_messages(batch, max_keywords, instructions)
            reply = client.chat(messages)
            items = _response_items(extract_json(reply))
        except Exception as error:
            summary["failed"] += len(batch)
            summary["errors"].append(str(error))
            done += len(batch)
            if progress:
                progress(done, total, f"Batch failed: {error}")
            continue

        by_key = {}
        for item in items:
            for key_name in ("id", "paper_id", "doi"):
                value = item.get(key_name)
                if value not in (None, ""):
                    by_key[str(value).strip().lower()] = item
        for record in batch:
            if stop is not None and stop():
                summary["stopped"] = True
                break
            paper_id = record.get("id")
            item = (by_key.get(str(paper_id).strip().lower())
                    or by_key.get(str(record.get("doi") or "").strip().lower()))
            keywords = normalize_keywords(
                item.get("keywords") if item else None, max_keywords)
            if not keywords:
                summary["skipped"] += 1
                done += 1
                if progress:
                    progress(done, total,
                             f"Skipped (no keywords): {_truncate(record.get('title'), 70)}")
                continue
            text = "; ".join(keywords)
            existing = str(record.get("current_keywords")
                           or record.get("keywords") or "").strip()
            changed = text.strip().casefold() != existing.casefold()
            if changed:
                summary["updated"] += 1
                if apply:
                    db.update_paper_keywords(paper_id, text)
            else:
                summary["unchanged"] += 1
            if on_update:
                on_update(record, text, changed)
            done += 1
            if progress:
                progress(done, total,
                         f"{'Updated' if changed else 'Unchanged'}: "
                         f"{_truncate(record.get('title'), 70)}")
        if summary["stopped"]:
            break
    return summary


__all__ = [
    "DEFAULT_AI_BASE_URL",
    "DEFAULT_AI_MODEL",
    "DEFAULT_AI_MAX_KEYWORDS",
    "DEFAULT_AI_BATCH_SIZE",
    "DEFAULT_AI_INSTRUCTIONS",
    "AIError",
    "AIClient",
    "extract_json",
    "normalize_keywords",
    "prepare_library_records",
    "match_bib_records",
    "build_keyword_messages",
    "refine_keywords",
]
