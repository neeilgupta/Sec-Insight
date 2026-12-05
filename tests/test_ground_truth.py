"""Schema checks for evals/ground_truth.json (no Chroma)."""

import json
from pathlib import Path

ROWS = json.loads((Path(__file__).parent.parent / "evals" / "ground_truth.json").read_text())

EVAL_COLLECTIONS = {
    "AAPL_10-K_2024-11-01", "AAPL_10-K_2025-10-31", "AMZN_10-K_2026-02-06", "GOOGL_10-K_2026-02-05",
    "JPM_10-K_2026-02-13", "LLY_10-K_2026-02-12", "MA_10-K_2026-02-11", "META_10-K_2026-01-29",
    "MSFT_10-K_2025-07-30", "MSFT_10-K_2026-07-29", "NFLX_10-K_2026-01-23", "NVDA_10-K_2026-02-25",
    "TSLA_10-K_2026-01-29", "V_10-K_2025-11-06", "WMT_10-K_2026-03-13", "XOM_10-K_2026-02-18",
}


def test_thirty_unique_ids():
    ids = [r["id"] for r in ROWS]
    assert len(ids) == len(set(ids)) == 30


def test_every_row_has_nonempty_evidence_strings():
    for r in ROWS:
        evidence = r.get("evidence")
        assert isinstance(evidence, list) and evidence, r["id"]
        assert all(isinstance(e, str) and e.strip() for e in evidence), r["id"]


def test_every_collection_is_an_eval_collection():
    assert {r["collection"] for r in ROWS} <= EVAL_COLLECTIONS
