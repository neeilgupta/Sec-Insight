from backend.retrieval.passages import distinct_parents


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
