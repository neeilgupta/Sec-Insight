"""Schema check for the fresh token-cost held-out questions (labels are checked by check-labels --children)."""

import json
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "evals" / "heldout_tokens.json"
TICKERS = {"HD", "PG", "JNJ", "CVX", "ADBE", "CRM", "NKE", "PEP"}


def test_heldout_tokens_schema():
    questions = json.loads(PATH.read_text())
    assert [q["id"] for q in questions] == [f"t{i:02d}" for i in range(1, 25)]
    assert len({q["id"] for q in questions}) == 24
    assert {q["ticker"] for q in questions} == TICKERS
    assert len({q["collection"] for q in questions}) == 8
    for q in questions:
        assert q["collection"].startswith(q["ticker"] + "_")
        assert q["question"] and q["evidence"] and all(q["evidence"])
