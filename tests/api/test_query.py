import asyncio
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from backend.api.query import _stream, app

client = TestClient(app)


def _make_col(name: str) -> MagicMock:
    col = MagicMock()
    col.name = name
    return col


def test_collections_returns_sorted_list():
    cols = [_make_col("MSFT_10-K_2025-01-29"), _make_col("AAPL_10-K_2024-09-28")]
    with patch("backend.api.query.chromadb.PersistentClient") as mock_cls:
        mock_cls.return_value.list_collections.return_value = cols
        resp = client.get("/collections")

    assert resp.status_code == 200
    assert resp.json() == {
        "collections": ["AAPL_10-K_2024-09-28", "MSFT_10-K_2025-01-29"]
    }


def test_collections_returns_empty_list():
    with patch("backend.api.query.chromadb.PersistentClient") as mock_cls:
        mock_cls.return_value.list_collections.return_value = []
        resp = client.get("/collections")

    assert resp.status_code == 200
    assert resp.json() == {"collections": []}


def test_query_stream_searches_the_shared_candidate_pool(monkeypatch):
    seen = []

    def fake_search(query, collection_name, top_k=20):
        seen.append(top_k)
        return []  # the stream stops here: no reranker, no LLM

    monkeypatch.setattr("backend.api.query.hybrid_search", fake_search)

    async def drain():
        return [event async for event in _stream("q", "col", "session")]

    asyncio.run(drain())

    assert seen == [50]
