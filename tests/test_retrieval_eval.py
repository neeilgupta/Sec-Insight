"""Retrieval eval core, on fake data: no Chroma, no models, no network."""

import json
from pathlib import Path

import pytest

from evals import retrieval_eval as rv


def test_normalize_case_quotes_nbsp_whitespace():
    assert rv.normalize("The Company’s  “Net”\n Sales") == 'the company\'s "net" sales'


def test_is_relevant_matches_any_evidence_string():
    assert rv.is_relevant("Total net sales $ 391,035", ["nope", "$ 391,035"])
    assert not rv.is_relevant("Total net sales 383,285", ["391,035"])


def test_first_relevant_rank_is_one_based_or_none():
    assert rv.first_relevant_rank(["x", "has 42 here", "42"], ["42"]) == 2
    assert rv.first_relevant_rank(["x"], ["42"]) is None


def test_summarize_recall_and_mrr():
    s = rv.summarize([1, 4, None, 11])
    assert s["n"] == 4
    assert s["recall@1"] == 0.25
    assert s["recall@3"] == 0.25
    assert s["recall@5"] == 0.5
    assert s["recall@10"] == 0.5
    assert s["mrr@10"] == pytest.approx((1 + 0.25) / 4)


def test_bootstrap_ci_is_deterministic_and_brackets_the_mean():
    hits = [1] * 15 + [0] * 5
    lo, hi = rv.bootstrap_ci(hits)
    assert (lo, hi) == rv.bootstrap_ci(hits)
    assert 0 <= lo < 0.75 < hi <= 1
    assert rv.bootstrap_ci([1, 1, 1]) == (1.0, 1.0)


def _hit(i, parent, text=None, item="7"):
    return {
        "chunk_id": f"c{i}",
        "text": text or f"child {i}",
        "metadata": {"parent_id": parent, "parent_text": f"parent {parent}", "section_item": item},
        "rrf_score": 1.0 / (i + 1),
    }


def _fake_search(calls, hits):
    def search(question, collection, top_k=20, mode="hybrid"):
        calls.append({"top_k": top_k, "mode": mode})
        return hits[:top_k]

    return search


def _reverse_rerank(question, candidates, collection, top_k=5):
    ranked = list(reversed(candidates))[:top_k]
    return [
        {**c, "text": c["metadata"]["parent_text"], "rerank_score": float(len(ranked) - n)}
        for n, c in enumerate(ranked)
    ]


HITS = [_hit(0, "p1"), _hit(1, "p1"), _hit(2, "p2"), _hit(3, "p3")]


def test_arms():
    assert list(rv.ARMS) == ["bm25", "vector", "hybrid", "vector+rerank", "hybrid+rerank"]


def test_retrieve_without_rerank_returns_distinct_parent_text():
    calls = []
    out = rv.retrieve("q", "col", "vector", search_fn=_fake_search(calls, HITS))
    assert calls == [{"top_k": 50, "mode": "vector"}]
    assert [p["text"] for p in out["passages"]] == ["parent p1", "parent p2", "parent p3"]
    assert out["pool"] is None


def test_retrieve_with_rerank_uses_cli_pool_and_keeps_it():
    calls = []
    out = rv.retrieve(
        "q", "col", "hybrid+rerank", k=2,
        search_fn=_fake_search(calls, HITS), rerank_fn=_reverse_rerank,
    )
    assert calls == [{"top_k": 20, "mode": "hybrid"}]
    assert [p["text"] for p in out["passages"]] == ["parent p3", "parent p2"]
    assert sorted(out["pool"]) == ["parent p1", "parent p2", "parent p3"]


def test_retrieve_with_no_candidates_raises():
    with pytest.raises(RuntimeError, match="col"):
        rv.retrieve("q", "col", "hybrid", search_fn=_fake_search([], []))


def test_run_rows_and_summaries():
    questions = [{"id": "q1", "question": "?", "collection": "col", "evidence": ["parent p3"]}]
    out = rv.run(
        questions, ["hybrid", "hybrid+rerank"],
        search_fn=_fake_search([], HITS), rerank_fn=_reverse_rerank,
    )
    plain, reranked = out["rows"]
    assert (plain["id"], plain["arm"], plain["rank"], plain["pool_hit"]) == ("q1", "hybrid", 3, None)
    assert (reranked["rank"], reranked["pool_hit"]) == (1, True)
    assert reranked["top3"][0] == ["7", 4.0]
    assert plain["top3"][0] == ["7", None]
    s = out["summaries"]["hybrid+rerank"]
    assert s["recall@1"] == 1.0 and s["pool_hit"] == 1.0 and s["recall@5_ci"] == [1.0, 1.0]
    assert out["summaries"]["hybrid"]["pool_hit"] is None


def test_paired_counts_wins_and_losses():
    rows = [
        {"id": "q1", "arm": "a", "rank": 1}, {"id": "q1", "arm": "b", "rank": None},
        {"id": "q2", "arm": "a", "rank": 7}, {"id": "q2", "arm": "b", "rank": 2},
        {"id": "q3", "arm": "a", "rank": 2}, {"id": "q3", "arm": "b", "rank": 3},
    ]
    assert rv.paired(rows, "a", "b", k=5) == {"wins": 1, "losses": 1, "ties": 1}


def test_render_table_one_row_per_embedder_arm_and_bm25_once(tmp_path):
    s = {"n": 2, "recall@1": 0.5, "recall@3": 0.5, "recall@5": 1.0, "recall@10": 1.0,
         "mrr@10": 0.75, "recall@5_ci": [1.0, 1.0], "pool_hit": None}
    files = []
    for label in ("openai", "local"):
        f = tmp_path / f"{label}.json"
        f.write_text(json.dumps({"label": label, "summaries": {"bm25": s, "vector": s}}))
        files.append(str(f))
    table = rv.render_table(files)
    assert table.count("| bm25 |") == 1
    assert table.count("| vector |") == 2
    assert "100% [100–100]" in table and "0.750" in table


def test_local_label_refuses_repo_index():
    with pytest.raises(SystemExit):
        rv.resolve_chroma_path("local", str(rv.REPO_CHROMA))
    with pytest.raises(SystemExit):
        rv.resolve_chroma_path("local", None)
    assert rv.resolve_chroma_path("openai", None) == str(rv.REPO_CHROMA)


def test_check_labels_reports_missing_strings():
    docs = {"col": ["revenue was 42", "other"]}
    questions = [{"id": "q1", "collection": "col", "evidence": ["42", "absent"]}]
    report = rv.check_labels(questions, docs.__getitem__)
    assert report == [{"id": "q1", "parents": 1, "missing": ["absent"]}]


def test_recorded_path_hides_where_a_scratch_index_lives():
    assert rv.recorded_path(str(rv.REPO_CHROMA)) == "./chroma_db"
    assert rv.recorded_path("/some/private/dir/chroma_local") == "<scratch>/chroma_local"


@pytest.mark.parametrize("argv, expected", [([], "ground_truth.json"), (["--gt", "x/heldout.json"], "heldout.json")])
def test_check_labels_gt_flag(argv, expected):
    args = rv.build_parser().parse_args(["check-labels", *argv])
    assert Path(args.gt).name == expected


def test_first_relevant_child_rank_reads_parent_text():
    hits = [_hit(0, "a"), _hit(1, "b"), _hit(2, "c")]

    assert rv.first_relevant_child_rank(hits, ["parent b"]) == 2
    assert rv.first_relevant_child_rank(hits, ["child 1"]) is None


def test_child_ranks_reports_each_retriever_with_deep_candidates():
    calls = []

    def search(question, collection, top_k=20, mode="hybrid", n_candidates=None):
        calls.append((mode, n_candidates))
        hits = [_hit(0, "a"), _hit(1, "b")]
        return hits if mode != "vector" else hits[::-1]

    q = {"id": "q1", "question": "x", "collection": "C", "evidence": ["parent b"]}
    assert rv.child_ranks([q], search, n=300) == [{"id": "q1", "bm25": 2, "vector": 1, "fused": 2}]
    assert calls == [("bm25", 300), ("vector", 300), ("hybrid", 300)]


def test_retrieve_passes_pool_size_to_search_for_rerank_arms():
    calls = []
    hits = [_hit(0, "a"), _hit(1, "b")]

    rv.retrieve("q", "C", "hybrid+rerank", search_fn=_fake_search(calls, hits),
                rerank_fn=_reverse_rerank, pool=30)
    rv.run([{"id": "q1", "question": "q", "collection": "C", "evidence": ["x"]}],
           ["hybrid+rerank"], search_fn=_fake_search(calls, hits),
           rerank_fn=_reverse_rerank, pool=50)

    assert [c["top_k"] for c in calls] == [30, 50]


def test_run_parser_defaults_pool_and_ground_truth():
    args = rv.build_parser().parse_args(["run", "--label", "openai", "--out", "o"])

    assert args.pool == rv.RERANK_POOL
    from backend.cli import DEFAULT_CANDIDATES

    assert rv.RERANK_POOL == DEFAULT_CANDIDATES == 50
    assert args.gt == str(rv.GROUND_TRUTH)


def test_retrieve_can_switch_section_boost_off():
    seen = []

    def search(question, collection, top_k=20, mode="hybrid", section_boost=True):
        seen.append(section_boost)
        return [_hit(0, "a")]

    rv.retrieve("q", "C", "hybrid", search_fn=search)
    rv.retrieve("q", "C", "hybrid", search_fn=search, section_boost=False)

    assert seen == [True, False]
    args = rv.build_parser().parse_args(["run", "--label", "openai", "--out", "o", "--no-section-boost"])
    assert args.no_section_boost
