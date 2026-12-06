"""Cutoff sweep over cached rerank output, on fake data: no Chroma, no models, no tiktoken."""

import pytest

from evals import retrieval_eval as rv


def _cand(chunk, parent, score, child, text):
    return {"chunk_id": chunk, "parent_id": parent, "child_text": child, "text": text,
            "rerank_score": score}


# q1: answer at rank 1 (only in the parent). q2: answer at rank 2, scoring far below rank 1.
CACHE = {"questions": {
    "q1": [_cand("a", "p1", 5.0, "aaaa", "aaaa ANSWER1"), _cand("b", "p2", 4.0, "bb", "bbbbbbbb")],
    "q2": [_cand("c", "p3", 5.0, "cc", "cccc"), _cand("d", "p4", -1.0, "ANSWER2", "ANSWER2 dddd")],
}}
QS = [{"id": "q1", "evidence": ["answer1"]}, {"id": "q2", "evidence": ["answer2"]}]


def _cfg(**kw):
    return {"k": 8, "text": "parent", "max_gap": None, "min_score": None, "max_chars": None, **kw}


def test_default_grid_is_the_planned_one():
    grid = rv.default_grid()
    assert len(grid) == 9 * 2 * 6 * 3 * 7
    assert {c['k'] for c in grid} == {1, 2, 3, 4, 5, 6, 8, 10, 12}
    assert {c['max_chars'] for c in grid} == {None, 4000, 8000, 12000, 16000, 20000, 24000}
    assert rv.BASELINE == _cfg() and rv.BASELINE in grid


def test_dump_stores_every_reranked_candidate():
    def rerank(q, cands, name, top_k=5):
        assert top_k == len(cands)
        return [{**c, "text": "PARENT", "child_text": c["text"], "rerank_score": 1.0} for c in cands]

    def search(q, name, top_k=20):
        assert top_k == 50
        return [{"chunk_id": "c1", "text": "child", "metadata": {"parent_id": "p"}}]

    out = rv.dump([{"id": "q1", "question": "?", "collection": "col"}], search, rerank)
    assert out == {"q1": [{"chunk_id": "c1", "parent_id": "p", "child_text": "child",
                           "text": "PARENT", "rerank_score": 1.0}]}


def test_sweep_scores_hits_and_chars_per_config():
    base, gap, child = rv.sweep(CACHE, QS, [_cfg(), _cfg(max_gap=2), _cfg(text="child")])
    assert base["hits"] == [True, True] and base["hit_rate"] == 1.0
    assert base["chars"] == [20, 16] and base["mean_chars"] == 18
    assert base["max_chars_returned"] == 20 and base["p90_chars"] == 20
    assert gap["hits"] == [True, False] and gap["chars"] == [20, 4]
    assert child["hits"] == [False, True]  # answer1 lives only in the parent
    assert "mean_tokens" not in base


def test_sweep_counts_tokens_when_given_a_counter():
    [row] = rv.sweep(CACHE, QS, [_cfg()], count_tokens=len)
    assert row["mean_tokens"] == 18


def test_sweep_requires_every_question_in_the_cache():
    with pytest.raises(KeyError):
        rv.sweep(CACHE, [{"id": "q9", "evidence": ["x"]}], [_cfg()])


def _row(config, hits, mean_chars):
    return {"config": config, "hits": hits, "mean_chars": mean_chars,
            "hit_rate": sum(hits) / len(hits)}


def test_choose_cheapest_config_losing_at_most_one_on_both_embedders():
    base, ok, bad_on_local = _cfg(), _cfg(k=3), _cfg(k=1)
    rows = {
        "openai": [_row(base, [1, 1, 1], 100), _row(ok, [1, 1, 0], 40), _row(bad_on_local, [1, 1, 0], 10)],
        "local": [_row(base, [1, 1, 1], 100), _row(ok, [0, 1, 1], 60), _row(bad_on_local, [1, 0, 0], 10)],
    }
    assert rv.choose(rows)["config"] == ok
    assert rv.choose(rows)["mean_chars"] == 50
    assert rv.choose(rows)["lost"] == {"openai": 1, "local": 1}


def test_choose_counts_lost_questions_not_net_and_breaks_ties_on_fewer_knobs():
    base, swaps, plain, knobbed = _cfg(), _cfg(k=1), _cfg(k=3), _cfg(k=3, max_gap=2)
    rows = {"openai": [
        _row(base, [1, 1, 0, 0], 100), _row(swaps, [0, 0, 1, 1], 1),
        _row(knobbed, [1, 1, 0, 0], 50), _row(plain, [1, 1, 0, 0], 50),
    ]}
    assert rv.choose(rows)["config"] == plain


def test_pareto_keeps_only_undominated_points():
    points = [{"mean_chars": 10, "hit_rate": 0.5}, {"mean_chars": 20, "hit_rate": 0.4},
              {"mean_chars": 30, "hit_rate": 0.9}]
    assert rv.pareto(points) == [points[0], points[2]]


def test_compare_reports_paired_wins_losses_and_ci():
    out = rv.compare(CACHE, QS, _cfg(max_gap=2), count_tokens=len)
    assert out["baseline"]["hit_rate"] == 1.0 and out["chosen"]["hit_rate"] == 0.5
    assert out["paired"] == {"wins": 0, "losses": 1, "ties": 1}
    assert out["lost_ids"] == ["q2"]
    assert len(out["chosen"]["hit_rate_ci"]) == 2


def _picks_rows():
    base, child, parent = _cfg(), _cfg(k=1, text="child"), _cfg(k=3, max_gap=6)
    return {"openai": [_row(base, [1, 1, 1], 100), _row(child, [1, 1, 1], 10), _row(parent, [1, 1, 1], 40)]}, child, parent


def test_choose_parent_only_skips_child_configs():
    rows, child, parent = _picks_rows()
    assert rv.choose(rows)["config"] == child
    assert rv.choose(rows, parent_only=True)["config"] == parent


def test_picks_gives_best_overall_and_best_parent_only():
    rows, child, parent = _picks_rows()
    picks = rv.picks(rows)
    assert picks["chosen"]["config"] == child and picks["chosen_parent"]["config"] == parent


def test_picks_parent_pick_equals_overall_when_overall_is_parent_mode():
    rows, _, parent = _picks_rows()
    rows["openai"] = [r for r in rows["openai"] if r["config"]["text"] == "parent"]
    picks = rv.picks(rows)
    assert picks["chosen"] == picks["chosen_parent"] and picks["chosen"]["config"] == parent


def _result(lost_ids, mean_chars):
    return {"lost_ids": lost_ids, "chosen": {"mean_chars": mean_chars}}


def test_ship_decision_takes_the_cheaper_passing_pick():
    results = {
        "chosen": {"openai": _result(["t1"], 10), "local": _result([], 20)},
        "chosen_parent": {"openai": _result([], 50), "local": _result([], 70)},
    }
    out = rv.ship_decision(results)
    assert out["passes"] == {"chosen": True, "chosen_parent": True}
    assert out["mean_chars"] == {"chosen": 15, "chosen_parent": 60}
    assert out["ship"] == "chosen"


def test_ship_decision_fails_a_pick_that_loses_two_on_either_embedder():
    results = {
        "chosen": {"openai": _result([], 10), "local": _result(["t1", "t2"], 20)},
        "chosen_parent": {"openai": _result([], 50), "local": _result(["t3"], 70)},
    }
    out = rv.ship_decision(results)
    assert out["passes"] == {"chosen": False, "chosen_parent": True}
    assert out["ship"] == "chosen_parent"


def test_ship_decision_is_none_when_nothing_passes():
    bad = {"openai": _result(["a", "b"], 1), "local": _result([], 1)}
    out = rv.ship_decision({"chosen": bad, "chosen_parent": bad})
    assert out["ship"] is None
