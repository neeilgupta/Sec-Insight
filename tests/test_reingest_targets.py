import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import dotenv
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from backend.ingestion import edgar_fetcher


@pytest.fixture
def reingest(monkeypatch):
    # the script loads .env at import; keep real keys out of the test process
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: False)
    import reingest_all

    dates = ["2026-11-03", "2025-10-31", "2024-11-01"]

    async def fake_get_filing_info(ticker, form_type, user_agent, index=0):
        if index >= len(dates):
            raise ValueError("index out of range")
        return SimpleNamespace(filing_date=dates[index])

    monkeypatch.setattr(edgar_fetcher, "get_filing_info", fake_get_filing_info)
    return reingest_all


def test_preflight_resolves_by_date(reingest, monkeypatch):
    monkeypatch.setattr(reingest, "TARGETS", [("AAPL", "2024-11-01")])
    resolved = asyncio.run(reingest._preflight("ua"))
    assert resolved == {("AAPL", 2): "AAPL_10-K_2024-11-01"}


def test_preflight_aborts_when_date_missing(reingest, monkeypatch):
    monkeypatch.setattr(reingest, "TARGETS", [("AAPL", "2024-11-01"), ("AAPL", "2019-01-01")])
    ingested = []
    monkeypatch.setattr(reingest, "_run", lambda resolved: ingested.append(resolved))
    monkeypatch.setenv("SEC_USER_AGENT", "ua")
    with pytest.raises(SystemExit):
        asyncio.run(reingest._main(dry_run=False))
    assert not ingested
