import chromadb
import pytest

from scripts.find_evidence import find


@pytest.fixture
def chroma(tmp_path):
    path = str(tmp_path / "chroma")
    col = chromadb.PersistentClient(path=path).create_collection("col")
    parent = "x" * 200 + " Total net sales $ 391,035 " + "y" * 200
    col.add(
        ids=["a", "b", "c"],
        documents=["child a", "child b", "no match"],
        embeddings=[[0.0, 1.0], [1.0, 0.0], [1.0, 1.0]],
        metadatas=[
            {"parent_id": "p1", "parent_text": parent, "section_item": "7"},
            {"parent_id": "p1", "parent_text": parent, "section_item": "7"},
            {"parent_id": "p2", "parent_text": "nothing here", "section_item": "1"},
        ],
    )
    return path


def test_find_reports_each_matching_parent_once_with_context(chroma):
    (hit,) = find(chroma, "col", "net sales $ 391,035")
    assert (hit["parent_id"], hit["section_item"], hit["count"]) == ("p1", "7", 1)
    assert "391,035" in hit["snippets"][0]
    assert len(hit["snippets"][0]) < 260


def test_find_regex(chroma):
    assert [h["parent_id"] for h in find(chroma, "col", r"\d{3},\d{3}", regex=True)] == ["p1"]
    assert find(chroma, "col", "absent") == []


def test_children_of_lists_chunks_of_each_parent_in_order():
    from scripts.find_evidence import children_of

    data = {
        "ids": ["c2", "c1", "c3"],
        "documents": ["second  child\ntext", "first child", "other"],
        "metadatas": [
            {"parent_id": "p1", "chunk_index": 1},
            {"parent_id": "p1", "chunk_index": 0},
            {"parent_id": "p2", "chunk_index": 0},
        ],
    }
    out = children_of(data, ["p1"], width=8)
    assert [c["chunk_id"] for c in out["p1"]] == ["c1", "c2"]
    assert out["p1"][1]["chunk_index"] == 1
    assert out["p1"][1]["text"] == "second c"
    assert "p2" not in out
