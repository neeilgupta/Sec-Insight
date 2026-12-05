"""rerank() with a fake cross-encoder: no model load."""

import importlib.util
import sys
import types
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "backend" / "retrieval" / "reranker.py"


def _load(monkeypatch, scores):
    st = types.ModuleType("sentence_transformers")
    st.CrossEncoder = lambda name: types.SimpleNamespace(predict=lambda pairs: scores)
    hs = types.ModuleType("backend.retrieval.hybrid_search")
    hs.hybrid_search = None
    monkeypatch.setitem(sys.modules, "sentence_transformers", st)
    monkeypatch.setitem(sys.modules, "backend.retrieval.hybrid_search", hs)
    spec = importlib.util.spec_from_file_location("reranker_under_test", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_result_keeps_child_text_next_to_parent_text(monkeypatch):
    rr = _load(monkeypatch, [1.0])
    cand = {"chunk_id": "c1", "text": "child", "metadata": {"parent_text": "parent"}, "rrf_score": 0.1}
    [out] = rr.rerank("q", [cand], "coll")
    assert out["text"] == "parent"
    assert out["child_text"] == "child"
