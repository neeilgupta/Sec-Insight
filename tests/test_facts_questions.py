import json
from pathlib import Path

QUESTIONS = Path(__file__).resolve().parent.parent / "evals" / "facts_questions.json"

COLLECTIONS = [
    "AAPL_10-K_2024-11-01", "AAPL_10-K_2025-10-31", "AMZN_10-K_2026-02-06", "GOOGL_10-K_2026-02-05",
    "JPM_10-K_2026-02-13", "LLY_10-K_2026-02-12", "MA_10-K_2026-02-11", "META_10-K_2026-01-29",
    "MSFT_10-K_2025-07-30", "MSFT_10-K_2026-07-29", "NFLX_10-K_2026-01-23", "NVDA_10-K_2026-02-25",
    "TSLA_10-K_2026-01-29", "V_10-K_2025-11-06", "WMT_10-K_2026-03-13", "XOM_10-K_2026-02-18",
]
TUNE = {
    "AAPL_10-K_2024-11-01", "MSFT_10-K_2025-07-30", "NVDA_10-K_2026-02-25", "GOOGL_10-K_2026-02-05",
    "META_10-K_2026-01-29", "JPM_10-K_2026-02-13", "XOM_10-K_2026-02-18", "NFLX_10-K_2026-01-23",
}
METRICS = {"revenue", "net_income", "eps_diluted", "total_assets", "operating_cash_flow", "capex"}
FIELDS = {"id", "ticker", "collection", "fy", "metric", "question", "expected_value", "scale", "evidence", "split"}


def load():
    return json.loads(QUESTIONS.read_text())


def test_schema():
    qs = load()
    assert len(qs) == 48
    for q in qs:
        assert set(q) == FIELDS
        assert isinstance(q["fy"], int) and not isinstance(q["fy"], bool)
        assert isinstance(q["expected_value"], (int, float)) and not isinstance(q["expected_value"], bool)
        for k in ("id", "ticker", "collection", "metric", "question", "scale", "evidence", "split"):
            assert isinstance(q[k], str) and q[k]
        assert q["scale"] in {"millions", "thousands", "units"}
    assert [q["id"] for q in qs] == [f"f{i:02d}" for i in range(1, 49)]


def test_split_and_balance():
    qs = load()
    assert sum(q["split"] == "tune" for q in qs) == 24
    assert sum(q["split"] == "test" for q in qs) == 24
    for q in qs:
        assert q["split"] == ("tune" if q["collection"] in TUNE else "test")
    for c in COLLECTIONS:
        assert sum(q["collection"] == c for q in qs) == 3


def test_metrics_known():
    qs = load()
    assert {q["metric"] for q in qs} <= METRICS
    for m in METRICS:
        assert sum(q["metric"] == m for q in qs) == 8


def test_collections_known():
    assert {q["collection"] for q in load()} <= set(COLLECTIONS)


HELDOUT = QUESTIONS.parent / "facts_heldout.json"
HELDOUT_TICKERS = {"COST", "KO", "UNH", "BAC", "CAT", "PFE", "DIS", "ORCL"}


def test_heldout_schema_and_disjoint():
    qs = json.loads(HELDOUT.read_text())
    assert 40 <= len(qs) <= 48
    ids = [q["id"] for q in qs]
    assert ids == [f"g{i:02d}" for i in range(1, len(qs) + 1)]
    assert len(set(ids)) == len(ids)
    eval_tickers = {c.split("_")[0] for c in COLLECTIONS}
    for q in qs:
        assert set(q) == FIELDS
        assert q["split"] == "test"
        assert q["metric"] in METRICS
        assert q["collection"] not in COLLECTIONS
        assert q["ticker"] in HELDOUT_TICKERS and q["ticker"] not in eval_tickers
        assert q["collection"].startswith(q["ticker"] + "_10-K_")
        assert isinstance(q["expected_value"], (int, float)) and not isinstance(q["expected_value"], bool)
        assert isinstance(q["fy"], int) and q["evidence"]
