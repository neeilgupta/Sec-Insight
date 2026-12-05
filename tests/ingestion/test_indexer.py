"""Tests for backend.ingestion.indexer against a real on-disk Chroma in tmp_path."""

import chromadb
import pytest

from backend import embeddings as emb
from backend.ingestion import indexer
from backend.ingestion.chunker import Chunk


class KeywordEmbedder:
    """Deterministic 3-d embedder: one axis per keyword."""

    name = "local"
    model = "fake/keyword"
    AXES = ("revenue", "risk", "cash")

    def _vec(self, text):
        t = text.lower()
        v = [1.0 if k in t else 0.0 for k in self.AXES]
        return v if any(v) else [0.1, 0.1, 0.1]

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


def _chunk(i, text):
    return Chunk(
        child_text=text,
        parent_text=f"PARENT {text}",
        parent_id=f"p{i}",
        metadata={"heading": f"H{i}", "page_number": None},
        chunk_id=f"c{i}",
    )


@pytest.fixture
def chroma(tmp_path, monkeypatch):
    client = chromadb.PersistentClient(path=str(tmp_path))
    monkeypatch.setattr(indexer, "_chroma", client)
    fake = KeywordEmbedder()
    monkeypatch.setattr(indexer, "get_embedder", lambda name=None: fake)
    return client


def test_collection_records_embedder(chroma):
    name = indexer.index_chunks([_chunk(0, "revenue grew")], "TST", "10-K", "2025-01-01")
    meta = chroma.get_collection(name).metadata
    assert name == "TST_10-K_2025-01-01"
    assert meta["embedder"] == "local"
    assert meta["embed_model"] == "fake/keyword"


def test_roundtrip_query_and_parent_lookup(chroma):
    chunks = [_chunk(0, "revenue grew"), _chunk(1, "risk factors"), _chunk(2, "cash on hand")]
    name = indexer.index_chunks(chunks, "TST", "10-K", "2025-01-01")
    col = chroma.get_collection(name)

    hit = col.query(query_embeddings=[KeywordEmbedder().embed_query("risk")], n_results=1)
    assert hit["ids"][0] == ["c1"]
    assert indexer.get_parent(name, "c1") == "PARENT risk factors"


def test_reindex_replaces_collection(chroma):
    indexer.index_chunks([_chunk(0, "revenue")], "TST", "10-K", "2025-01-01")
    name = indexer.index_chunks([_chunk(1, "risk"), _chunk(2, "cash")], "TST", "10-K", "2025-01-01")
    assert chroma.get_collection(name).count() == 2


def test_tagged_collection_round_trips_through_embedder_lookup(chroma):
    name = indexer.index_chunks([_chunk(0, "revenue")], "TST", "10-K", "2025-01-01")
    e = emb.embedder_for_collection(chroma.get_collection(name))
    assert (e.name, e.model) == ("local", "fake/keyword")


def test_failed_embedding_leaves_existing_collection_intact(chroma, monkeypatch):
    name = indexer.index_chunks([_chunk(0, "revenue")], "TST", "10-K", "2025-01-01")

    class Boom(KeywordEmbedder):
        def embed_documents(self, texts):
            raise RuntimeError("embedding API down")

    monkeypatch.setattr(indexer, "get_embedder", lambda name=None: Boom())
    with pytest.raises(RuntimeError):
        indexer.index_chunks([_chunk(1, "risk")], "TST", "10-K", "2025-01-01")

    assert chroma.get_collection(name).count() == 1


def test_unknown_backend_fails_before_delete(tmp_path, monkeypatch):
    client = chromadb.PersistentClient(path=str(tmp_path))
    monkeypatch.setattr(indexer, "_chroma", client)
    client.create_collection("TST_10-K_2025-01-01").add(ids=["x"], embeddings=[[0.0]])

    with pytest.raises(ValueError):
        indexer.index_chunks([_chunk(0, "r")], "TST", "10-K", "2025-01-01", embedder="nope")

    assert client.get_collection("TST_10-K_2025-01-01").count() == 1
