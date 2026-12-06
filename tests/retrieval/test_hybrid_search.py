"""Tests for backend.retrieval.hybrid_search.

No network, no OpenAI, no real Chroma: _embed and _chroma.get_collection are
patched per test with a FakeCollection that records every get()/query() call.
"""

import pytest

from backend.retrieval import hybrid_search as hs

IDS = ["c1", "c2", "c3"]
DOCS = ["revenue grew in fiscal 2024", "risk factors regulation", "item 7a market risk"]
METAS = [{"parent_text": f"parent-{i}", "heading": "Body"} for i in IDS]


class FakeCollection:
    """Stands in for a chromadb Collection."""

    def __init__(self, collection_id, ids, documents, metadatas=None, vector_ids=None):
        self.id = collection_id
        self.metadata = {"embedder": "local"}
        self._ids = ids
        self._documents = documents
        self._metadatas = metadatas or [{} for _ in ids]
        self.vector_ids = vector_ids if vector_ids is not None else list(ids)
        self.get_calls = []
        self.query_calls = []

    def get(self, ids=None, where=None, include=None):
        self.get_calls.append({"ids": ids, "where": where, "include": include})
        if where is not None:
            return {"ids": [], "documents": [], "metadatas": []}
        if ids is not None:
            rows = {i: (d, m) for i, d, m in zip(self._ids, self._documents, self._metadatas)}
            # Return rows in reverse order on purpose, to prove hybrid_search
            # doesn't rely on get(ids=...) preserving request order.
            found = [i for i in reversed(ids) if i in rows]
            return {
                "ids": found,
                "documents": [rows[i][0] for i in found],
                "metadatas": [rows[i][1] for i in found],
            }
        return {"ids": list(self._ids), "documents": list(self._documents)}

    def query(self, query_embeddings=None, n_results=None, include=None):
        self.query_calls.append({"include": include, "n_results": n_results})
        return {"ids": [self.vector_ids[:n_results]]}


@pytest.fixture(autouse=True)
def _clear_cache():
    hs._clearbm25_cache()
    yield
    hs._clearbm25_cache()


def _patch(monkeypatch, collection, embedding=None):
    monkeypatch.setattr(hs._chroma, "get_collection", lambda name: collection)
    monkeypatch.setattr(hs, "_embed", lambda query, embedder: embedding or [0.0])


def _corpus_fetches(collection):
    return [c for c in collection.get_calls if c["ids"] is None and c["where"] is None]


def test_cache_hit_fetches_corpus_once(monkeypatch):
    col = FakeCollection("col-1", IDS, DOCS, METAS)
    _patch(monkeypatch, col)

    hs.hybrid_search("revenue", "any", top_k=2)
    hs.hybrid_search("revenue", "any", top_k=2)

    assert len(_corpus_fetches(col)) == 1


def test_cache_invalidation_rebuilds_on_new_collection_id(monkeypatch):
    col1 = FakeCollection("col-1", IDS, DOCS, METAS)
    _patch(monkeypatch, col1)
    hs.hybrid_search("revenue", "any", top_k=2)

    new_ids = ["c9", "c10"]
    new_docs = ["fresh revenue text", "fresh revenue detail"]
    new_metas = [{"parent_text": "p", "heading": "h"} for _ in new_ids]
    col2 = FakeCollection("col-2", new_ids, new_docs, new_metas)
    _patch(monkeypatch, col2)

    results = hs.hybrid_search("revenue", "any", top_k=2)

    assert len(_corpus_fetches(col2)) == 1
    assert all(r["chunk_id"] in new_ids for r in results)


def test_corpus_fetch_requests_documents_only(monkeypatch):
    col = FakeCollection("col-1", IDS, DOCS, METAS)
    _patch(monkeypatch, col)

    hs.hybrid_search("revenue", "any", top_k=2)

    corpus_calls = _corpus_fetches(col)
    assert len(corpus_calls) == 1
    assert corpus_calls[0]["include"] == ["documents"]


def test_vector_query_requests_no_fields(monkeypatch):
    col = FakeCollection("col-1", IDS, DOCS, METAS)
    _patch(monkeypatch, col)

    hs.hybrid_search("revenue", "any", top_k=2)

    assert col.query_calls[0]["include"] == []


def test_tokenize_strips_punctuation_keeps_financial_tokens():
    assert hs._tokenize("Revenue, net") == ["revenue", "net"]
    assert hs._tokenize("10-K") == ["10-k"]
    assert hs._tokenize("Item 7A.") == ["item", "7a"]
    assert hs._tokenize("$391.0") == ["391.0"]
    assert hs._tokenize("46.2%") == ["46.2"]


def test_zero_score_threshold_excludes_disjoint_bm25_candidates(monkeypatch):
    docs = ["alpha beta gamma", "delta epsilon zeta"]
    ids = ["v1", "v2"]
    metas = [{"parent_text": "p", "heading": "h"} for _ in ids]
    col = FakeCollection("col-1", ids, docs, metas, vector_ids=["v2", "v1"])
    _patch(monkeypatch, col)

    results = hs.hybrid_search("totally unrelated query text", "any", top_k=2)

    # No token overlap with the corpus -> BM25 contributes zero candidates,
    # so RRF order is purely the vector order.
    assert [r["chunk_id"] for r in results] == ["v2", "v1"]


def test_all_zero_bm25_still_returns_vector_results(monkeypatch):
    docs = ["alpha beta gamma", "delta epsilon zeta"]
    ids = ["v1", "v2"]
    metas = [{"parent_text": "p", "heading": "h"} for _ in ids]
    col = FakeCollection("col-1", ids, docs, metas, vector_ids=["v1", "v2"])
    _patch(monkeypatch, col)

    results = hs.hybrid_search("totally unrelated query text", "any", top_k=2)

    assert len(results) == 2


def test_hydration_carries_parent_text_and_heading(monkeypatch):
    metas = [{"parent_text": f"parent-{i}", "heading": "Md&A"} for i in IDS]
    col = FakeCollection("col-1", IDS, DOCS, metas)
    _patch(monkeypatch, col)

    results = hs.hybrid_search("revenue", "any", top_k=2)

    assert results
    for r in results:
        assert "parent_text" in r["metadata"]
        assert "heading" in r["metadata"]


def test_hydration_preserves_rrf_rank_order_despite_shuffled_get(monkeypatch):
    docs = ["revenue revenue revenue", "revenue only once", "no overlap here at all"]
    ids = ["c1", "c2", "c3"]
    metas = [{"parent_text": f"p-{i}", "heading": "h"} for i in ids]
    col = FakeCollection("col-1", ids, docs, metas, vector_ids=["c1", "c2", "c3"])
    _patch(monkeypatch, col)

    results = hs.hybrid_search("revenue", "any", top_k=3)

    # FakeCollection.get(ids=...) intentionally returns rows in reverse
    # order; the ranking below must still follow rrf_score, not that order.
    scores = [r["rrf_score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    assert [r["chunk_id"] for r in results] == ["c1", "c2", "c3"]


def test_empty_collection_returns_empty_list(monkeypatch):
    col = FakeCollection("col-1", [], [], [])
    _patch(monkeypatch, col)

    assert hs.hybrid_search("revenue", "any", top_k=5) == []
    # An empty collection must not get cached in a way that breaks a retry.
    assert hs.hybrid_search("revenue", "any", top_k=5) == []


def test_query_embedder_comes_from_collection_metadata(monkeypatch):
    col = FakeCollection("col-1", IDS, DOCS, METAS)
    col.metadata = {"embedder": "local", "embed_model": "some/model"}
    monkeypatch.setattr(hs._chroma, "get_collection", lambda name: col)
    seen = []
    monkeypatch.setattr(hs, "_embed", lambda query, embedder: seen.append(embedder) or [0.0])

    hs.hybrid_search("revenue", "any", top_k=2)

    assert seen[0].name == "local" and seen[0].model == "some/model"


def test_missing_collection_returns_empty_list_and_logs(monkeypatch, caplog):
    def _raise(name):
        raise ValueError("no such collection")

    monkeypatch.setattr(hs._chroma, "get_collection", _raise)

    with caplog.at_level("ERROR"):
        results = hs.hybrid_search("revenue", "missing-collection", top_k=5)

    assert results == []
    assert "missing-collection" in caplog.text


def test_bm25_mode_never_embeds(monkeypatch):
    docs = ["revenue revenue revenue", "revenue only once", "no overlap here at all"]
    col = FakeCollection("col-1", IDS, docs, METAS, vector_ids=["c3", "c2", "c1"])
    _patch(monkeypatch, col)

    def _boom(query, embedder):
        raise AssertionError("bm25 mode must not embed")

    monkeypatch.setattr(hs, "_embed", _boom)

    results = hs.hybrid_search("revenue", "any", top_k=3, mode="bm25")

    assert [r["chunk_id"] for r in results] == ["c1", "c2"]
    assert col.query_calls == []


def test_vector_mode_ignores_bm25(monkeypatch):
    docs = ["revenue revenue revenue", "revenue only once", "no overlap here at all"]
    col = FakeCollection("col-1", IDS, docs, METAS, vector_ids=["c3", "c2", "c1"])
    _patch(monkeypatch, col)

    results = hs.hybrid_search("revenue", "any", top_k=3, mode="vector")

    assert [r["chunk_id"] for r in results] == ["c3", "c2", "c1"]


def test_unknown_mode_raises(monkeypatch):
    def _no_chroma(name):
        raise AssertionError("mode must be checked before Chroma")

    monkeypatch.setattr(hs._chroma, "get_collection", _no_chroma)

    with pytest.raises(ValueError, match="mode"):
        hs.hybrid_search("revenue", "any", mode="nope")


def test_n_candidates_caps_each_retriever(monkeypatch):
    ids = [f"c{i}" for i in range(8)]
    docs = [f"revenue item {i}" for i in range(5)] + ["other", "other", "other"]
    col = FakeCollection("col-n", ids, docs)
    _patch(monkeypatch, col)

    bm25 = hs.hybrid_search("revenue", "any", top_k=20, mode="bm25", n_candidates=3)
    vector = hs.hybrid_search("revenue", "any", top_k=20, mode="vector", n_candidates=3)

    assert len(bm25) == 3
    assert len(vector) == 3
    assert col.query_calls[-1]["n_results"] == 3


# ---------------------------------------------------------------------------
# section boost
# ---------------------------------------------------------------------------


class SectionCollection(FakeCollection):
    """FakeCollection whose get(where=...) filters on section_item."""

    def get(self, ids=None, where=None, include=None):
        if where is None:
            return super().get(ids=ids, include=include)
        found = [
            i for i, m in zip(self._ids, self._metadatas)
            if m.get("section_item") == where["section_item"]
        ]
        return {"ids": found}


def _section_col():
    ids = ["c1", "c2", "c3"]
    metas = [{"section_item": "7"}, {"section_item": "1A"}, {"section_item": "1A"}]
    # c3 is in Item 1A but neither retriever returns it
    return SectionCollection("col-s", ids, ["alpha", "beta", "gamma"], metas, vector_ids=["c1", "c2"])


def _scores(results):
    return {r["chunk_id"]: r["rrf_score"] for r in results}


@pytest.mark.parametrize("query,item", [
    ("Risk factors?", "1A"), ("per Item 1A", "1A"), ("in the MD&A", "7"),
    ("management discussion", "7"), ("capital expenditures", "7"), ("liquidity", "7"),
    ("legal proceedings", "3"), ("the properties section", "2"), ("total revenue", None),
])
def test_detect_section_maps_keyword_to_item(query, item):
    assert hs._detect_section(query) == item


def test_section_boost_adds_bonus_only_to_existing_candidates(monkeypatch):
    _patch(monkeypatch, _section_col())

    off = _scores(hs.hybrid_search("risk factors", "any", section_boost=False))
    on = _scores(hs.hybrid_search("risk factors", "any"))

    assert set(on) == set(off) == {"c1", "c2"}
    assert on["c1"] == off["c1"]
    assert on["c2"] == pytest.approx(off["c2"] + 1.0 / (hs.RRF_K + 1))


def test_section_boost_not_applied_to_single_retriever_modes(monkeypatch):
    _patch(monkeypatch, _section_col())

    results = hs.hybrid_search("risk factors", "any", mode="vector")

    assert _scores(results)["c2"] == pytest.approx(1.0 / (hs.RRF_K + 2))
