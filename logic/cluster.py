"""K-means clustering over paper text (titles + abstracts + keywords).

Kept Qt-free so it can be tested headlessly. Uses scikit-learn TF-IDF + KMeans
and SVD for 2-D coordinates for the diagram. Returns None when clustering is
not possible (too few texts / sklearn missing).
"""
import re

try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.cluster import KMeans
    from sklearn.decomposition import TruncatedSVD
    HAVE_SKLEARN = True
except Exception:  # pragma: no cover
    HAVE_SKLEARN = False


def _clean(text):
    """Collapse whitespace and coerce to a stripped string."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def cluster_texts(texts, k, seed=42, max_features=8000):
    """Cluster *texts* into k groups with TF-IDF + KMeans.

    Returns a dict with keys:
        labels     list[int]   cluster id per input text
        k          int         effective number of clusters
        top_terms  dict[int, list[str]]  representative ("mutual") terms
        coords     list[[x,y]] 2-D coordinates for a scatter diagram
        terms      list[str]   the full vocabulary
    or None when clustering cannot run.
    """
    if not HAVE_SKLEARN:
        return None
    cleaned = [_clean(t) or "untitled" for t in (texts or [])]
    n = len(cleaned)
    if n < 2:
        return None
    k = max(2, min(int(k), n))
    try:
        vec = TfidfVectorizer(stop_words="english", max_features=max_features,
                              ngram_range=(1, 2), sublinear_tf=True)
        matrix = vec.fit_transform(cleaned)
        km = KMeans(n_clusters=k, random_state=seed, n_init=10)
        labels = km.fit_predict(matrix)
        terms = list(vec.get_feature_names_out())
        centroids = km.cluster_centers_
    except Exception:
        return None

    top_terms = {}
    for li in range(k):
        order = centroids[li].argsort()[::-1][:8]
        top_terms[li] = [terms[j] for j in order if centroids[li][j] > 0]

    # 2-D coordinates for the diagram.
    try:
        if matrix.shape[1] > 2:
            svd = TruncatedSVD(n_components=2, random_state=seed)
            coords = svd.fit_transform(matrix)
        else:
            dense = matrix.toarray()
            coords = dense[:, :2] if dense.shape[1] == 2 else \
                __import__("numpy").column_stack([dense[:, 0], dense[:, 0] * 0])
        coords = [[float(x), float(y)] for x, y in coords]
    except Exception:
        coords = [[0.0, 0.0] for _ in cleaned]

    return {
        "labels": [int(x) for x in labels],
        "k": int(k),
        "top_terms": top_terms,
        "coords": coords,
        "terms": terms,
        "names": {},
        "mode": "topic",
        "title": "Library topics (TF-IDF + k-means)",
        "description": "k=%d · title + abstract + keywords" % int(k),
    }


def cluster_label(top_terms, cluster_id, max_terms=4):
    """Human-readable cluster title from its representative terms."""
    terms = (top_terms or {}).get(cluster_id) or []
    label = ", ".join(terms[:max_terms]).strip()
    return label or f"Cluster {cluster_id + 1}"


def result_label(result, cluster_id, max_terms=4, max_len=None):
    """Label for a cluster in any result (topic or categorical).

    Categorical classifiers supply ``names`` (e.g. "Conference", "Review",
    "IEEE Transactions on Robotics"); topic clusters fall back to their mutual
    terms. *max_len* truncates long labels for compact diagram annotations.
    """
    result = result or {}
    names = result.get("names") or {}
    name = names.get(cluster_id)
    if name is None and str(cluster_id) in names:
        name = names[str(cluster_id)]
    if name is None:
        name = cluster_label(result.get("top_terms"), cluster_id, max_terms)
    name = str(name).strip() or f"Cluster {cluster_id + 1}"
    if max_len and len(name) > max_len:
        name = name[:max(1, max_len - 1)].rstrip() + "…"
    return name


__all__ = ["HAVE_SKLEARN", "cluster_texts", "cluster_label", "result_label"]
