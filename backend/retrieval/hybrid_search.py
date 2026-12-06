"""
Hybrid search — BM25 (keyword) + Chroma vector search, merged with
Reciprocal Rank Fusion (RRF, k=60).

Query path only. Ingestion / embedding lives in backend/ingestion/indexer.py.

The BM25 index is cached in-process per Chroma collection id, for the life of
the process. This is safe because `index_chunks` (backend/ingestion/indexer.py)
deletes and recreates a collection on re-index rather than updating it in
place, so a re-indexed collection gets a fresh uuid and the cache key
self-invalidates - there is no explicit invalidation path because none is needed.

Public API
----------
hybrid_search(query, collection_name, top_k=20, mode="hybrid") -> List[dict]
    Each dict: chunk_id, text, metadata, rrf_score
"""

from __future__ import annotations

import logging
import re
import time

import numpy as np
from rank_bm25 import BM25Okapi

logger = logging.getLogger(__name__)

import chromadb
from dotenv import load_dotenv

load_dotenv()

from backend import config  # noqa: E402
from backend.embeddings import Embedder, embedder_for_collection  # noqa: E402

# ---------------------------------------------------------------------------
# Module-level singletons — match indexer.py exactly
# ---------------------------------------------------------------------------

_chroma = chromadb.PersistentClient(path=config.CHROMA_PATH)

BM25_CANDIDATES = 50
VECTOR_CANDIDATES = 50
RRF_K = 60

MODES = ("hybrid", "vector", "bm25")

# BM25 index per collection id. Keyed on collection.id (not name/count) so a
# delete-then-recreate re-index - which assigns a fresh uuid - invalidates
# the entry for free. See module docstring.
_BM25_CACHE: dict[str, tuple[list[str], BM25Okapi]] = {}


def _clearbm25_cache() -> None:
    """Clear the BM25 cache. For testing only."""
    _BM25_CACHE.clear()


# Maps lowercase query substrings → heading substrings to boost from Chroma
_SECTION_BOOST: dict[str, str] = {
    "risk factor": "Risk Factor",
    "item 1a": "Risk Factor",
    "management discussion": "Management",
    "md&a": "Management",
    "capital expenditure": "Capital Expenditure",
    "liquidity": "Liquidity",
    "properties": "Properties",
    "legal proceeding": "Legal",
}


def _detect_section(query: str) -> str | None:
    """Return a heading substring to boost if query targets a known 10-K section."""
    q = query.lower()
    for keyword, heading_fragment in _SECTION_BOOST.items():
        if keyword in q:
            return heading_fragment
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _embed(query: str, embedder: Embedder) -> list[float]:
    return embedder.embed_query(query)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def hybrid_search(
    query: str,
    collection_name: str,
    top_k: int = 20,
    mode: str = "hybrid",
    n_candidates: int | None = None,
) -> list[dict]:
    """Hybrid BM25 + vector search merged with Reciprocal Rank Fusion.

    Args:
        query: Natural-language question.
        collection_name: Chroma collection (e.g. ``"AAPL_10K_2024-09-28"``).
        top_k: Number of merged results to return (default 20).
        mode: "hybrid" (default), or "vector" / "bm25" for single-retriever
            ablations. The section boost applies in "hybrid" only.

        n_candidates: Per-retriever candidate depth, overriding
            BM25_CANDIDATES / VECTOR_CANDIDATES.

    Returns:
        List of dicts with keys: ``chunk_id``, ``text``, ``metadata``,
        ``rrf_score``.  Sorted by ``rrf_score`` descending.
    """
    if mode not in MODES:
        raise ValueError(f"Unknown mode {mode!r}; expected one of {MODES}")

    try:
        collection = _chroma.get_collection(name=collection_name)
    except Exception:
        logger.error("Collection not found in Chroma: %r", collection_name)
        return []

    # ------------------------------------------------------------------
    # 1. Fetch all child chunks for BM25 index
    # ------------------------------------------------------------------
    cache_key = str(collection.id)
    cached = _BM25_CACHE.get(cache_key)
    if cached is not None:
        all_ids, bm25 = cached
        cache_hit = True
    else:
        build_start = time.perf_counter()
        corpus_data = collection.get(include=["documents"])
        all_ids = corpus_data["ids"]
        if not all_ids:
            return []
        corpus = [_tokenize(doc) for doc in corpus_data["documents"]]
        bm25 = BM25Okapi(corpus)
        _BM25_CACHE[cache_key] = (all_ids, bm25)
        cache_hit = False
        logger.info(
            "bm25_cache_build | collection=%r | docs=%d | %.1fms",
            collection_name, len(all_ids), (time.perf_counter() - build_start) * 1000,
        )

    logger.debug(
        "hybrid_search | collection=%r | total_docs=%d | cache_hit=%s | query=%r",
        collection_name, len(all_ids), cache_hit, query[:80]
    )

    # ------------------------------------------------------------------
    # 2. BM25 search — top-50, dropping zero-relevance candidates.
    # `_tokenize` runs on the corpus and the query in the same process, so
    # there is no index/query drift to worry about.
    # ------------------------------------------------------------------
    bm25_ids: list[str] = []
    if mode != "vector":
        bm25_scores = bm25.get_scores(_tokenize(query))
        for i in np.argsort(bm25_scores)[::-1]:
            if bm25_scores[i] <= 0.0:
                break # scores are sorted descending, nothing after this qualifies
            bm25_ids.append(all_ids[i])
            if len(bm25_ids) >= (n_candidates or BM25_CANDIDATES):
                break

        if not bm25_ids:
            logger.info(
                "bm25_zero_candidates | collection=%r | query=%r", collection_name, query[:80],
            )

    # ------------------------------------------------------------------
    # 3. Vector search — top-50. The query is embedded with whichever model
    # built this collection (recorded in its metadata), never the current
    # EMBEDDING_BACKEND setting, so vectors from two models can't be mixed.
    # ------------------------------------------------------------------
    vector_ids: list[str] = []
    if mode != "bm25":
        query_embedding = _embed(query, embedder_for_collection(collection))
        n_vector = min(n_candidates or VECTOR_CANDIDATES, len(all_ids))
        vector_results = collection.query(
            query_embeddings=[query_embedding],
            n_results=n_vector,
            include=[],
        )
        vector_ids = vector_results["ids"][0]

    # ------------------------------------------------------------------
    # 4. Reciprocal Rank Fusion (k=60)
    # ------------------------------------------------------------------
    rrf_scores: dict[str, float] = {}
    for rank, id_ in enumerate(bm25_ids):
        rrf_scores[id_] = rrf_scores.get(id_, 0.0) + 1.0 / (RRF_K + rank + 1)
    for rank, id_ in enumerate(vector_ids):
        rrf_scores[id_] = rrf_scores.get(id_, 0.0) + 1.0 / (RRF_K + rank + 1)

    # ------------------------------------------------------------------
    # 4b. Section-aware boost
    # ------------------------------------------------------------------
    section_fragment = _detect_section(query) if mode == "hybrid" else None
    if section_fragment:
        try:
            boosted = collection.get(
                where={"heading": {"$contains": section_fragment}},
                include=[],
            )
            boost_score = 1.0 / (RRF_K + 1)  # rank-1 equivalent
            added = 0
            for id_ in boosted["ids"]:
                if id_ not in rrf_scores:
                    rrf_scores[id_] = boost_score
                    added += 1
            logger.info(
                "section_boost | fragment=%r | boosted=%d new chunks",
                section_fragment, added,
            )
        except Exception:
            logger.warning("section_boost failed for fragment=%r", section_fragment)

    sorted_ids = sorted(rrf_scores, key=lambda x: rrf_scores[x], reverse=True)
    top_ids = sorted_ids[:top_k]

    # ------------------------------------------------------------------
    # 5. Hydrate only the top-k, indexed by id so ordering doesn't depend
    # on Chroma preserving the order of `ids=` in `get()` (undocumented)
    # ------------------------------------------------------------------
    if not top_ids:
        return []

    hydrated = collection.get(ids=top_ids, include=["documents", "metadatas"])
    hydrate_map = {
        id_: (doc, meta)
        for id_, doc, meta in zip(hydrated["ids"], hydrated["documents"], hydrated["metadatas"])
    }
    return [
        {
            "chunk_id": id_,
            "text": hydrate_map[id_][0],
            "metadata": hydrate_map[id_][1],
            "rrf_score": rrf_scores[id_],
        }
        for id_ in top_ids
    ]


# ---------------------------------------------------------------------------
# Manual verification
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    COLLECTION = "META_10-K_2026-01-29"
    QUERIES = [
        "What were the principal risk factors related to regulation?",
        "Item 7A quantitative and qualitative disclosures about market risk",
        "total revenue fiscal 2025",
    ]

    for q in QUERIES:
        print(f"\nQuery: {q}")
        start = time.perf_counter()
        results = hybrid_search(q, COLLECTION, top_k=20)
        elapsed_ms = (time.perf_counter() - start) * 1000
        print(f"  {elapsed_ms:.1f}ms total | {len(results)} results")
        print(f"  {'chunk_id':<45} rrf_score")
        print(f"  {'-'*45} ---------")
        for r in results[:5]:
            print(f"  {r['chunk_id']:<45} {r['rrf_score']:.6f}")
