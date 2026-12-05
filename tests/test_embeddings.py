"""Tests for backend.embeddings — no model downloads, no network."""

import os
import subprocess
import sys

import numpy as np
import pytest

from backend import embeddings as emb


class FakeST:
    """Stands in for SentenceTransformer; records what it was asked to encode."""

    def __init__(self, dim=4):
        self.dim = dim
        self.calls = []

    def encode(self, texts, normalize_embeddings=False, **kwargs):
        self.calls.append(list(texts))
        rng = np.random.default_rng(0)
        vecs = rng.normal(size=(len(texts), self.dim))
        if normalize_embeddings:
            vecs = vecs / np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs


@pytest.fixture
def local():
    e = emb.LocalEmbedder("BAAI/bge-small-en-v1.5")
    e._st = FakeST()
    return e


def test_local_documents_are_not_prefixed(local):
    local.embed_documents(["Revenue grew 2%."])
    assert local._st.calls[-1] == ["Revenue grew 2%."]


def test_local_query_gets_bge_instruction_prefix(local):
    local.embed_query("risk factors")
    assert local._st.calls[-1] == [emb.BGE_QUERY_INSTRUCTION + "risk factors"]


def test_non_bge_model_gets_no_prefix():
    e = emb.LocalEmbedder("sentence-transformers/all-MiniLM-L6-v2")
    e._st = FakeST()
    e.embed_query("risk factors")
    assert e._st.calls[-1] == ["risk factors"]


def test_local_vectors_are_unit_norm_python_floats(local):
    vecs = local.embed_documents(["a", "b", "c"])
    assert len(vecs) == 3
    for v in vecs:
        assert all(isinstance(x, float) for x in v)
        assert np.linalg.norm(v) == pytest.approx(1.0)
    q = local.embed_query("q")
    assert np.linalg.norm(q) == pytest.approx(1.0)


def test_get_embedder_defaults_to_config_and_caches(monkeypatch):
    monkeypatch.setattr(emb.config, "EMBEDDING_BACKEND", "local")
    assert emb.get_embedder().name == "local"
    assert emb.get_embedder("local") is emb.get_embedder("local")
    assert emb.get_embedder("OpenAI").name == "openai"


def test_get_embedder_rejects_unknown_backend():
    with pytest.raises(ValueError, match="Unknown embedding backend"):
        emb.get_embedder("cohere")


class _Col:
    def __init__(self, metadata):
        self.metadata = metadata


@pytest.mark.parametrize("metadata", [None, {}, {"hnsw:space": "l2"}])
def test_legacy_collections_resolve_to_openai(metadata):
    assert emb.embedder_for_collection(_Col(metadata)).name == "openai"


def test_tagged_collection_resolves_to_its_embedder_and_model():
    e = emb.embedder_for_collection(_Col({"embedder": "local", "embed_model": "x/y"}))
    assert (e.name, e.model) == ("local", "x/y")


def test_collection_metadata_records_embedder(local):
    meta = emb.collection_metadata(local)
    assert meta["embedder"] == "local"
    assert meta["embed_model"] == "BAAI/bge-small-en-v1.5"


def test_openai_embedder_batches(monkeypatch):
    class FakeClient:
        def __init__(self):
            self.batches = []
            self.embeddings = self

        def create(self, model, input):
            self.batches.append(len(input))
            data = [type("D", (), {"embedding": [0.0]})() for _ in input]
            return type("R", (), {"data": data})()

    monkeypatch.setattr(emb.time, "sleep", lambda s: None)
    e = emb.OpenAIEmbedder()
    e._client = FakeClient()
    out = e.embed_documents(["t"] * 250)
    assert len(out) == 250
    assert e._client.batches == [100, 100, 50]


def test_local_path_imports_without_openai_key():
    """The CLI, indexer and search modules must import with no OPENAI_API_KEY."""
    env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
    env["OPENAI_API_KEY"] = ""
    code = (
        "import backend.cli, backend.ingestion.indexer, backend.retrieval.hybrid_search;"
        "from backend.embeddings import get_embedder; get_embedder('openai')"
    )
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(not os.environ.get("RUN_SLOW"), reason="downloads a model; set RUN_SLOW=1")
def test_real_bge_small_dimension():
    e = emb.LocalEmbedder("BAAI/bge-small-en-v1.5")
    assert len(e.embed_query("total net sales")) == 384
