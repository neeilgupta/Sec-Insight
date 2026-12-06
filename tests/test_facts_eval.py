"""Facts eval core, on canned companyfacts: no network, no Chroma."""

import json

from evals import facts_eval as fe


def fact(end, val, *, start=None, accn="A1", fy=2024, form="10-K"):
    d = {"end": end, "val": val, "accn": accn, "fy": fy, "fp": "FY", "form": form, "filed": "2024-11-01"}
    if start:
        d["start"] = start
    return d


def cf(tag, facts, unit="USD"):
    return {"cik": 1, "entityName": "X", "facts": {"us-gaap": {tag: {"label": tag, "units": {unit: facts}}}}}


def q(metric="revenue", fy=2024, expected=300, **kw):
    base = {"id": "f01", "ticker": "AAA", "collection": "AAA_10-K_2024-11-01", "fy": fy, "metric": metric,
            "question": "?", "expected_value": expected, "scale": "units", "evidence": "300", "split": "tune"}
    return {**base, **kw}


REV = cf("Revenues", [
    fact("2023-09-30", 200, start="2022-10-01", accn="A23", fy=2023),
    fact("2024-09-30", 300, start="2023-10-01", accn="A24", fy=2024),
])


def test_score_exact():
    s = fe.score_question(q(), REV)
    assert s["exact"] is True and s["tag"] == "Revenues" and s["accn"] == "A24"
    assert s["value"] == 300 and s["miss_reason"] is None


def test_score_eps_rounds_to_cents():
    data = cf("EarningsPerShareDiluted", [fact("2024-09-30", 6.0801, start="2023-10-01")], unit="USD/shares")
    assert fe.score_question(q("eps_diluted", expected=6.08), data)["exact"] is True
    assert fe.score_question(q("eps_diluted", expected=6.09), data)["exact"] is False


def test_score_wrong_value():
    s = fe.score_question(q(expected=301), REV)
    assert s["exact"] is False and s["miss_reason"] == "wrong_value" and s["value"] == 300


def test_score_no_tag():
    s = fe.score_question(q("net_income"), REV)
    assert s["exact"] is False and s["miss_reason"] == "no_tag" and s["value"] is None


def test_score_wrong_period():
    # asked for fy2024 but the expected number is FY2023's, which the filings do carry
    s = fe.score_question(q(expected=200), REV)
    assert s["exact"] is False and s["miss_reason"] == "wrong_period"


def test_score_wrong_period_when_requested_fy_absent():
    s = fe.score_question(q(fy=2025, expected=300), REV)
    assert s["miss_reason"] == "wrong_period"


def test_select_split():
    qs = [q(id="a", split="tune"), q(id="b", split="test")]
    assert [x["id"] for x in fe.select_split(qs, "test")] == ["b"]
    assert [x["id"] for x in fe.select_split(qs, "all")] == ["a", "b"]


def test_run_records_facts_and_text_arm():
    qs = [q(id="a"), q(id="b", evidence="999")]
    out = fe.run(qs, fetch=lambda t: REV, text_search=lambda x: ["foo 300 bar"])
    assert [r["facts"]["exact"] for r in out["records"]] == [True, True]
    assert [r["text"]["hit"] for r in out["records"]] == [True, False]
    out = fe.run(qs, fetch=lambda t: REV, text_search=None)
    assert all(r["text"] is None for r in out["records"])


def test_summarize_and_table(tmp_path):
    qs = [q(id="a"), q(id="b", metric="capex", expected=1), q(id="c", expected=1)]
    res = fe.run(qs, fetch=lambda t: REV, text_search=lambda x: ["300"])
    res.update(split="tune", date="2026-12-06", git_sha="abc")
    by = fe.summarize(res["records"])
    assert by["revenue"] == {"n": 2, "facts_exact": 1, "text_hit": 2}
    assert by["capex"]["facts_exact"] == 0
    p = tmp_path / "r.json"
    p.write_text(json.dumps(res))
    table = fe.render_table([str(p)])
    assert "tune" in table and "revenue" in table and "1/2" in table and "ALL" in table


def test_run_passes_chroma_path_to_use_index(monkeypatch, tmp_path):
    import pytest

    seen = []

    def fake_use_index(path):
        seen.append(path)
        raise SystemExit(0)  # stop before any network or model work

    monkeypatch.setenv("SEC_INSIGHT_FACTS_CACHE", str(tmp_path))
    monkeypatch.setattr(fe, "_use_index", fake_use_index)
    with pytest.raises(SystemExit):
        fe.main(["run", "--split", "test", "--out", str(tmp_path / "o.json"), "--chroma-path", "/scratch/idx"])
    assert seen == ["/scratch/idx"]
    with pytest.raises(SystemExit):
        fe.main(["run", "--split", "test", "--out", str(tmp_path / "o.json")])
    assert seen[1].endswith("chroma_db")
