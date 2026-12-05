"""
Per-stage retrieval benchmark for backend.retrieval.hybrid_search.

Phase A found that rebuilding BM25 from scratch cost 11-30ms per query, but
the OpenAI embedding round trip cost ~440ms — roughly 95% of end-to-end
latency. Caching BM25 (change 1c) cuts the local retrieval work ~15x, but
that number alone is misleading: report it next to the end-to-end p50, where
the embedding call still dominates and the improvement is only 3-7%. Quoting
the 15x without the second number is the kind of claim that collapses under
one interview question.

This script re-runs hybrid_search's own code path (same _BM25_CACHE,
_tokenize, _embed, and Chroma collection) but times each stage separately,
which hybrid_search() itself doesn't expose. It does not re-time the RRF
merge or the section-boost lookup — RRF is pure in-memory list work with no
I/O, and the section boost is a no-op on every pre-1d collection (empty
`heading`, decision d in docs/handoff-1c.md), so neither would tell you
anything about the local-vs-network tradeoff this script exists to measure.

Usage:
    ./.venv/bin/python scripts/bench_retrieval.py --collection JPM_10-K_2026-02-13 --queries 20
"""

import argparse
import logging
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import numpy as np
from rank_bm25 import BM25Okapi

logging.basicConfig(level=logging.WARNING)

from backend.embeddings import embedder_for_collection
from backend.retrieval import hybrid_search as hs

TOP_K = 20

# Fixed so runs are comparable; cycled to reach --queries N.
QUERIES = [
    "What were the principal risk factors related to regulation?",
    "Item 7A quantitative and qualitative disclosures about market risk",
    "total revenue fiscal 2025",
    "Reality Labs operating loss",
    "CIK number",
    "management discussion and analysis of financial condition",
    "capital expenditures for the fiscal year",
    "liquidity and capital resources",
]


def _percentile(values: list[float], pct: float) -> float:
    if len(values) < 2:
        return values[0] if values else 0.0
    return statistics.quantiles(values, n=100, method="inclusive")[pct - 1]


def _timed_query(query: str, collection) -> dict[str, float]:
    """Run one query through hybrid_search's real logic, timing each stage."""
    stage_ms: dict[str, float] = {}

    t0 = time.perf_counter()
    cache_key = str(collection.id)
    cached = hs._BM25_CACHE.get(cache_key)
    if cached is not None:
        all_ids, bm25 = cached
    else:
        corpus_data = collection.get(include=["documents"])
        all_ids = corpus_data["ids"]
        corpus = [hs._tokenize(doc) for doc in corpus_data["documents"]]
        bm25 = BM25Okapi(corpus)
        hs._BM25_CACHE[cache_key] = (all_ids, bm25)
    query_tokens = hs._tokenize(query)
    bm25_scores = bm25.get_scores(query_tokens)
    bm25_ids: list[str] = []
    for i in np.argsort(bm25_scores)[::-1]:
        if bm25_scores[i] <= 0.0:
            break
        bm25_ids.append(all_ids[i])
        if len(bm25_ids) >= hs.BM25_CANDIDATES:
            break
    stage_ms["bm25"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    query_embedding = hs._embed(query, embedder_for_collection(collection))
    stage_ms["embed"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    n_vector = min(hs.VECTOR_CANDIDATES, len(all_ids))
    vector_results = collection.query(
        query_embeddings=[query_embedding], n_results=n_vector, include=[],
    )
    vector_ids: list[str] = vector_results["ids"][0]
    stage_ms["vector"] = (time.perf_counter() - t0) * 1000

    rrf_scores: dict[str, float] = {}
    for rank, id_ in enumerate(bm25_ids):
        rrf_scores[id_] = rrf_scores.get(id_, 0.0) + 1.0 / (hs.RRF_K + rank + 1)
    for rank, id_ in enumerate(vector_ids):
        rrf_scores[id_] = rrf_scores.get(id_, 0.0) + 1.0 / (hs.RRF_K + rank + 1)
    top_ids = sorted(rrf_scores, key=lambda x: rrf_scores[x], reverse=True)[:TOP_K]

    t0 = time.perf_counter()
    if top_ids:
        collection.get(ids=top_ids, include=["documents", "metadatas"])
    stage_ms["hydrate"] = (time.perf_counter() - t0) * 1000

    stage_ms["total"] = sum(stage_ms.values())
    return stage_ms


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--collection", required=True, help="Chroma collection name")
    parser.add_argument("--queries", type=int, default=20, help="Number of queries to run (cycles QUERIES)")
    args = parser.parse_args()

    hs._clearbm25_cache()
    collection = hs._chroma.get_collection(name=args.collection)

    first = _timed_query(QUERIES[0], collection)
    print(f"First query (pays cache build): {first}")

    rest: list[dict[str, float]] = []
    for i in range(1, args.queries):
        rest.append(_timed_query(QUERIES[i % len(QUERIES)], collection))

    if not rest:
        return

    print(f"\nSteady state, n={len(rest)} queries, collection={args.collection!r}")
    print(f"  {'stage':<8} {'p50':>8} {'p95':>8}")
    for stage in ("embed", "bm25", "vector", "hydrate", "total"):
        values = [r[stage] for r in rest]
        p50 = _percentile(values, 50)
        p95 = _percentile(values, 95)
        print(f"  {stage:<8} {p50:7.1f}ms {p95:7.1f}ms")

    local_p50 = statistics.median(r["bm25"] + r["vector"] + r["hydrate"] for r in rest)
    total_p50 = statistics.median(r["total"] for r in rest)
    print(f"\n  local work (bm25+vector+hydrate) p50: {local_p50:.1f}ms")
    print(f"  end-to-end p50: {total_p50:.1f}ms (embedding round trip is the rest)")


if __name__ == "__main__":
    main()
