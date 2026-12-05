"""reembed_local on two tmp Chroma dirs with a fake embedder."""

import chromadb
import pytest

from scripts import reembed_local as rl


class FakeEmbedder:
    name = "local"
    model = "fake-model"

    def embed_documents(self, texts):
        return [[float(len(t)), 1.0] for t in texts]


@pytest.fixture
def src(tmp_path, monkeypatch):
    monkeypatch.setattr(rl, "get_embedder", lambda name: FakeEmbedder())
    path = str(tmp_path / "src")
    col = chromadb.PersistentClient(path=path).create_collection(
        "col", metadata={"embedder": "openai"}
    )
    col.add(
        ids=["a", "b"],
        documents=["one", "three"],
        embeddings=[[0.0, 0.0, 1.0], [0.0, 1.0, 0.0]],
        metadatas=[{"parent_id": "p1"}, {"parent_id": "p2"}],
    )
    return path


def test_copies_rows_and_stamps_local_embedder(src, tmp_path):
    dst = str(tmp_path / "dst")
    assert rl.reembed(src, dst, ["col"]) == {"col": 2}
    rl.reembed(src, dst, ["col"])  # re-running replaces, never duplicates

    col = chromadb.PersistentClient(path=dst).get_collection("col")
    got = col.get(include=["documents", "metadatas", "embeddings"])
    rows = {i: (d, m, list(e)) for i, d, m, e in zip(
        got["ids"], got["documents"], got["metadatas"], got["embeddings"])}
    assert rows == {
        "a": ("one", {"parent_id": "p1"}, [3.0, 1.0]),
        "b": ("three", {"parent_id": "p2"}, [5.0, 1.0]),
    }
    assert col.metadata["embedder"] == "local"
    assert col.metadata["embed_model"] == "fake-model"


def test_refuses_to_write_over_source_or_repo_index(src):
    with pytest.raises(ValueError, match="source"):
        rl.reembed(src, src + "/", ["col"])
    with pytest.raises(ValueError, match="repo"):
        rl.reembed(src, str(rl.REPO_CHROMA), ["col"])
