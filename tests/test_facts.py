import pytest

from backend import facts
from backend.facts import METRICS, select_facts


def fact(end, val, *, start=None, accn="A1", fy=2024, fp="FY", form="10-K", filed="2024-11-01"):
    d = {"end": end, "val": val, "accn": accn, "fy": fy, "fp": fp, "form": form, "filed": filed}
    if start:
        d["start"] = start
    return d


def cf(tags: dict, unit="USD") -> dict:
    """tags: {tag: [fact, ...]} -> companyfacts dict."""
    return {
        "cik": 1,
        "entityName": "Test Co",
        "facts": {"us-gaap": {t: {"label": t + " label", "units": {unit: fs}} for t, fs in tags.items()}},
    }


def test_comparatives_with_same_fy_do_not_win():
    data = cf({"Revenues": [
        fact("2022-09-30", 100, start="2021-10-01"),
        fact("2023-09-30", 200, start="2022-10-01"),
        fact("2024-09-30", 300, start="2023-10-01"),
    ]})
    r = select_facts(data, "revenue")
    assert [v["value"] for v in r["values"]] == [300]
    assert r["values"][0]["end"] == "2024-09-30"


def test_quarterly_fact_in_10k_is_dropped():
    data = cf({"Revenues": [
        fact("2024-09-30", 300, start="2023-10-01"),
        fact("2024-09-30", 80, start="2024-07-01"),
        fact("2024-12-31", 90, start="2024-10-01"),  # later end, 91 days: must not win
    ]})
    r = select_facts(data, "revenue")
    assert r["values"][0]["value"] == 300


def test_one_value_per_filing_newest_first_and_periods_limit():
    data = cf({"Revenues": [
        fact("2022-09-30", 100, start="2021-10-01", accn="A22", fy=2022, filed="2022-11-01"),
        fact("2023-09-30", 200, start="2022-10-01", accn="A23", fy=2023, filed="2023-11-01"),
        fact("2022-09-30", 101, start="2021-10-01", accn="A23", fy=2023, filed="2023-11-01"),  # comparative
        fact("2024-09-30", 300, start="2023-10-01", accn="A24", fy=2024, filed="2024-11-01"),
    ]})
    r = select_facts(data, "revenue")
    assert [v["value"] for v in r["values"]] == [300, 200, 100]
    assert [v["accn"] for v in r["values"]] == ["A24", "A23", "A22"]
    assert [v["value"] for v in select_facts(data, "revenue", periods=2)["values"]] == [300, 200]


def test_tag_switch_picks_tag_that_has_the_year():
    data = cf({
        "Revenues": [
            fact("2017-12-31", 10, start="2017-01-01", accn="A17", fy=2017),
            fact("2018-12-31", 20, start="2018-01-01", accn="A18", fy=2018),
        ],
        "RevenueFromContractWithCustomerExcludingAssessedTax": [
            fact("2019-12-31", 30, start="2019-01-01", accn="A19", fy=2019),
            fact("2024-12-31", 40, start="2024-01-01", accn="A24", fy=2024),
        ],
    })
    r18 = select_facts(data, "revenue", fy=2018)
    assert r18["tag"] == "Revenues" and r18["values"][0]["value"] == 20
    r24 = select_facts(data, "revenue", fy=2024)
    assert r24["tag"] == "RevenueFromContractWithCustomerExcludingAssessedTax"
    assert r24["values"][0]["value"] == 40
    # no fy: each filing uses the tag it reported, newest first
    allv = select_facts(data, "revenue", periods=10)
    assert [v["value"] for v in allv["values"]] == [40, 30, 20, 10]


def test_fy_filter():
    data = cf({"NetIncomeLoss": [
        fact("2023-09-30", 5, start="2022-10-01", accn="A23", fy=2023),
        fact("2024-09-30", 6, start="2023-10-01", accn="A24", fy=2024),
    ]})
    r = select_facts(data, "net_income", fy=2023)
    assert [v["value"] for v in r["values"]] == [5]
    assert select_facts(data, "net_income", fy=2019) is None


def test_instant_fact_has_no_start():
    data = cf({"Assets": [fact("2024-09-28", 999)]})
    v = select_facts(data, "total_assets")["values"][0]
    assert v["start"] is None and v["value"] == 999


def test_eps_unit():
    data = cf({"EarningsPerShareDiluted": [fact("2024-09-28", 6.08, start="2023-10-01")]}, unit="USD/shares")
    r = select_facts(data, "eps_diluted")
    assert r["unit"] == "USD/shares" and r["values"][0]["value"] == 6.08


def test_raw_tag_passthrough():
    data = cf({"SomeCustomTag": [fact("2024-09-28", 7)]})
    r = select_facts(data, "SomeCustomTag")
    assert r["tag"] == "SomeCustomTag" and r["metric"] == "SomeCustomTag" and r["values"][0]["value"] == 7


def test_unknown_metric_returns_none():
    assert select_facts(cf({"Revenues": [fact("2024-09-30", 1, start="2023-10-01")]}), "nonsense") is None


def test_10q_uses_three_month_duration():
    data = cf({"Revenues": [
        fact("2024-06-29", 90, start="2024-03-31", form="10-Q", fp="Q3", accn="Q3"),
        fact("2024-06-29", 270, start="2023-10-01", form="10-Q", fp="Q3", accn="Q3"),  # 9-month YTD
        fact("2024-09-30", 300, start="2023-10-01", form="10-K", accn="K"),
    ]})
    r = select_facts(data, "revenue", form="10-Q")
    assert [v["value"] for v in r["values"]] == [90]
    assert r["values"][0]["form"] == "10-Q"


def test_amended_form_accepted():
    data = cf({"Revenues": [fact("2024-09-30", 300, start="2023-10-01", form="10-K/A")]})
    assert select_facts(data, "revenue")["values"][0]["form"] == "10-K/A"


def test_metrics_table_has_expected_keys():
    for k in ("revenue", "net_income", "eps_diluted", "total_assets", "operating_cash_flow", "capex"):
        assert METRICS[k]
    assert facts.METRICS["revenue"][0] == "Revenues"


# ---- fetch + cache (no network: httpx.MockTransport) ----
import asyncio
import json
import os
import time

import httpx

COMPANY = {"cik": 320193, "entityName": "Apple Inc.", "facts": {"us-gaap": {}}}


def mock_client(requests: list[str], *, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requests.append(url)
        if "company_tickers" in url:
            return httpx.Response(200, json={"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple"}})
        return httpx.Response(status, json=COMPANY)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def fetch(tmp_path, client, ticker="AAPL", **kw):
    return asyncio.run(facts.fetch_company_facts(ticker, "Test Bot test@example.com", str(tmp_path), client=client, **kw))


def facts_requests(reqs):
    return [u for u in reqs if "companyfacts" in u]


def test_fetch_writes_cache_and_reuses_it(tmp_path):
    reqs: list[str] = []
    client = mock_client(reqs)
    assert fetch(tmp_path, client)["entityName"] == "Apple Inc."
    assert (tmp_path / "CIK0000320193.json").exists()
    assert fetch(tmp_path, client)["cik"] == 320193
    assert len(facts_requests(reqs)) == 1
    assert not list(tmp_path.glob("*.tmp"))


def test_refresh_refetches(tmp_path):
    reqs: list[str] = []
    client = mock_client(reqs)
    fetch(tmp_path, client)
    fetch(tmp_path, client, refresh=True)
    assert len(facts_requests(reqs)) == 2


def test_stale_cache_refetches(tmp_path):
    reqs: list[str] = []
    client = mock_client(reqs)
    fetch(tmp_path, client)
    old = time.time() - 2 * 86400
    os.utime(tmp_path / "CIK0000320193.json", (old, old))
    fetch(tmp_path, client)
    assert len(facts_requests(reqs)) == 2


def test_404_raises_http_status_error(tmp_path):
    with pytest.raises(httpx.HTTPStatusError):
        fetch(tmp_path, mock_client([], status=404))
    assert not list(tmp_path.glob("CIK*.json"))


def test_xom_uses_override_cik(tmp_path):
    reqs: list[str] = []
    fetch(tmp_path, mock_client(reqs), ticker="xom")
    assert any("CIK0000034088" in u for u in facts_requests(reqs))
    assert not any("company_tickers" in u for u in reqs)
    assert json.loads((tmp_path / "CIK0000034088.json").read_text())["cik"] == 320193


def test_unknown_ticker_raises_value_error(tmp_path):
    with pytest.raises(ValueError):
        fetch(tmp_path, mock_client([]), ticker="ZZZZ")


def test_capex_falls_back_to_productive_assets_tag():
    # NVDA tags "purchases related to property and equipment and intangible assets" this way
    data = cf({"PaymentsToAcquireProductiveAssets": [fact("2026-01-25", 6042, start="2025-01-27")]})
    r = select_facts(data, "capex")
    assert r["tag"] == "PaymentsToAcquireProductiveAssets" and r["values"][0]["value"] == 6042


def test_select_facts_rejects_periods_below_one():
    data = cf({"Assets": [fact("2024-09-28", 1)]})
    with pytest.raises(ValueError):
        select_facts(data, "total_assets", periods=0)


def test_amendment_collapses_to_one_row_per_period():
    data = cf({"Revenues": [
        fact("2024-09-30", 300, start="2023-10-01", accn="ORIG", filed="2024-11-01"),
        fact("2024-09-30", 290, start="2023-10-01", accn="AMND", form="10-K/A", filed="2025-02-01"),
        fact("2023-09-30", 250, start="2022-10-01", accn="OLD", fy=2023, filed="2023-11-01"),
    ]})
    vals = select_facts(data, "revenue")["values"]
    assert [(v["end"], v["value"], v["amended"]) for v in vals] == [
        ("2024-09-30", 290, True), ("2023-09-30", 250, False)]


def test_amendment_same_value_still_one_row_and_original_is_not_flagged():
    data = cf({"Revenues": [
        fact("2024-09-30", 300, start="2023-10-01", accn="ORIG", filed="2024-11-01"),
        fact("2024-09-30", 300, start="2023-10-01", accn="AMND", form="10-K/A", filed="2025-02-01"),
    ]})
    vals = select_facts(data, "revenue")["values"]
    assert len(vals) == 1 and vals[0]["accn"] == "AMND" and vals[0]["amended"] is True
    orig = cf({"Revenues": [fact("2024-09-30", 300, start="2023-10-01")]})
    assert select_facts(orig, "revenue")["values"][0]["amended"] is False


def test_periods_applies_after_collapse():
    data = cf({"Revenues": [
        fact("2024-09-30", 300, start="2023-10-01", accn="ORIG", filed="2024-11-01"),
        fact("2024-09-30", 290, start="2023-10-01", accn="AMND", form="10-K/A", filed="2025-02-01"),
        fact("2023-09-30", 250, start="2022-10-01", accn="OLD", fy=2023, filed="2023-11-01"),
    ]})
    vals = select_facts(data, "revenue", periods=2)["values"]
    assert [v["end"] for v in vals] == ["2024-09-30", "2023-09-30"]


def test_amendment_with_different_end_stays_separate():
    data = cf({"Revenues": [
        fact("2024-09-30", 300, start="2023-10-01", accn="ORIG"),
        fact("2023-09-30", 250, start="2022-10-01", accn="AMND", fy=2023, form="10-K/A", filed="2025-02-01"),
    ]})
    assert len(select_facts(data, "revenue")["values"]) == 2


def test_total_revenue_tag_beats_net_sales_tag_in_one_filing():
    # WMT-shaped: both tags in one accession; `Revenues` is the total, the contract tag is net sales only.
    data = cf({
        "RevenueFromContractWithCustomerExcludingAssessedTax": [fact("2026-01-31", 706, start="2025-02-01")],
        "Revenues": [fact("2026-01-31", 713, start="2025-02-01")],
    })
    top = select_facts(data, "revenue")["values"][0]
    assert top["value"] == 713 and top["tag"] == "Revenues"


def test_capex_falls_back_to_other_ppe_payments_tag():
    # LLY-shaped: only the "other PP&E" tag reported.
    data = cf({"PaymentsToAcquireOtherPropertyPlantAndEquipment": [fact("2025-12-31", 7841, start="2025-01-01")]})
    assert select_facts(data, "capex")["values"][0]["value"] == 7841


def test_capex_prefers_ppe_tag_over_other_ppe_tag():
    data = cf({
        "PaymentsToAcquirePropertyPlantAndEquipment": [fact("2025-12-31", 100, start="2025-01-01")],
        "PaymentsToAcquireOtherPropertyPlantAndEquipment": [fact("2025-12-31", 7, start="2025-01-01")],
    })
    assert select_facts(data, "capex")["values"][0]["value"] == 100
