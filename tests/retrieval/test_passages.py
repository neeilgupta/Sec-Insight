from backend.retrieval.passages import distinct_parents, select_passages


def _hit(text, parent=None):
    meta = {"parent_id": parent} if parent else {}
    return {"text": text, "metadata": meta}


def test_dedupes_on_parent_id_and_keeps_order():
    ranked = [_hit("a", "p1"), _hit("b", "p2"), _hit("c", "p1"), _hit("d", "p3")]
    assert [h["text"] for h in distinct_parents(ranked, 5)] == ["a", "b", "d"]


def test_falls_back_to_text_without_parent_id():
    ranked = [_hit("same"), _hit("same"), _hit("other")]
    assert [h["text"] for h in distinct_parents(ranked, 5)] == ["same", "other"]


def test_stops_at_k():
    ranked = [_hit("a", "p1"), _hit("b", "p2"), _hit("c", "p3")]
    assert len(distinct_parents(ranked, 2)) == 2


def _scored(chunk, parent, score, size=10):
    return {
        "chunk_id": chunk,
        "text": parent[0] * size,
        "child_text": f"child {chunk}",
        "rerank_score": score,
        "metadata": {"parent_id": parent},
    }


RANKED = [_scored("c1", "a", 5.0), _scored("c2", "a", 4.0), _scored("c3", "b", 2.0),
          _scored("c4", "d", -1.0), _scored("c5", "e", -3.0)]


def _ids(result):
    return [h["chunk_id"] for h in result[0]]


def test_select_without_cutoffs_matches_distinct_parents():
    assert select_passages(RANKED, 3) == (distinct_parents(RANKED, 3), 0)


def test_select_min_score():
    out = select_passages(RANKED, 4, min_score=0)
    assert _ids(out) == ["c1", "c3"]
    assert out[1] == 2


def test_select_max_gap():
    out = select_passages(RANKED, 4, max_gap=3)
    assert _ids(out) == ["c1", "c3"]
    assert out[1] == 2


def test_select_max_chars_stops_without_refilling():
    ranked = [_scored("c1", "a", 3.0, 10), _scored("c2", "b", 2.0, 50), _scored("c3", "d", 1.0, 5)]
    out = select_passages(ranked, 3, max_chars=30)
    assert _ids(out) == ["c1"]
    assert out[1] == 2


def test_select_always_keeps_rank_one():
    ranked = [_scored("c1", "a", -9.0, 100), _scored("c2", "b", -10.0)]
    out = select_passages(ranked, 2, min_score=0, max_chars=5)
    assert _ids(out) == ["c1"]
    assert out[1] == 1


def test_select_child_mode_dedupes_on_chunk_and_returns_child_text():
    out = select_passages(RANKED + [RANKED[0]], 3, text="child")
    assert _ids(out) == ["c1", "c2", "c3"]
    assert out[0][0]["text"] == "child c1"
    assert RANKED[0]["text"] == "a" * 10  # input not mutated


def test_select_empty():
    assert select_passages([], 3) == ([], 0)
