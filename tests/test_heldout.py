"""Schema check for the held-out questions (labels are checked against the index by check-labels)."""

import json
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "evals" / "heldout.json"
COLLECTIONS = {
    "AMZN_10-K_2026-02-06", "LLY_10-K_2026-02-12", "MA_10-K_2026-02-11",
    "TSLA_10-K_2026-01-29", "V_10-K_2025-11-06", "WMT_10-K_2026-03-13",
}


def test_heldout_schema():
    questions = json.loads(PATH.read_text())
    assert [q["id"] for q in questions] == [f"h{i:02d}" for i in range(1, 19)]
    for q in questions:
        assert q["collection"] in COLLECTIONS
        assert q["collection"].startswith(q["ticker"] + "_")
        assert q["question"] and q["evidence"] and all(q["evidence"])
