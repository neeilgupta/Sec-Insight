"""Exact reported financials from SEC's XBRL company-facts API.

`select_facts` is pure (takes the companyfacts dict). Rules, learned the hard way:
- A fact's `fy` is the fiscal year of the *filing*, so one 10-K carries several periods all tagged with its
  `fy`. A filing's own value is the fact with the latest `end` per accession.
- 10-K duration facts must span ~a year (a 10-K also tags quarters); 10-Q ones ~a quarter.
- One row per period `end`: when a 10-K and a 10-K/A share it, the latest `filed` wins (`amended` flags /A).
- Companies switch revenue tags over time, so each filing uses the first alias tag that reported for it.
"""

from __future__ import annotations

import json
import os
import time
from datetime import date

import httpx

from backend.ingestion.edgar_fetcher import _get_cik

SEC_COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"

METRICS: dict[str, list[str]] = {
    "revenue": [
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "RevenuesNetOfInterestExpense",
    ],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "operating_income": ["OperatingIncomeLoss"],
    "gross_profit": ["GrossProfit"],
    "eps_diluted": ["EarningsPerShareDiluted"],
    "eps_basic": ["EarningsPerShareBasic"],
    "total_assets": ["Assets"],
    "total_liabilities": ["Liabilities"],
    "stockholders_equity": ["StockholdersEquity"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": [
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsToAcquireProductiveAssets",
        "PaymentsToAcquireOtherPropertyPlantAndEquipment",
    ],
    "rd_expense": ["ResearchAndDevelopmentExpense"],
    "buybacks": ["PaymentsForRepurchaseOfCommonStock"],
    "dividends": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"],
    "long_term_debt": ["LongTermDebtNoncurrent", "LongTermDebt"],
}

_UNIT_PREFERENCE = ("USD", "USD/shares", "shares")
_DURATION_DAYS = {"10-K": (350, 380), "10-Q": (80, 100)}


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _tag_entries(tag_data: dict, form: str) -> tuple[str, dict[str, dict]]:
    """Return (unit, {accn: fact}) keeping one primary-period fact per filing."""
    units = tag_data.get("units", {})
    unit = next((u for u in _UNIT_PREFERENCE if u in units), next(iter(units), None))
    if unit is None:
        return "", {}
    lo, hi = _DURATION_DAYS.get(form, (0, 10**6))
    best: dict[str, dict] = {}
    for f in units[unit]:
        if f.get("form") not in (form, form + "/A"):
            continue
        if f.get("start") and not lo <= _days(f["start"], f["end"]) <= hi:
            continue
        cur = best.get(f["accn"])
        if cur is None or f["end"] > cur["end"]:
            best[f["accn"]] = f
    return unit, best


def select_facts(
    companyfacts: dict,
    metric_or_tag: str,
    *,
    form: str = "10-K",
    fy: int | None = None,
    periods: int = 3,
) -> dict | None:
    if periods < 1:
        raise ValueError("periods must be at least 1")
    tags = METRICS.get(metric_or_tag, [metric_or_tag])
    gaap = companyfacts.get("facts", {}).get("us-gaap", {})

    chosen: dict[str, tuple[str, dict]] = {}  # accn -> (tag, fact); first alias tag wins per filing
    meta: dict[str, tuple[str, str]] = {}  # tag -> (label, unit)
    for tag in tags:
        if tag not in gaap:
            continue
        unit, entries = _tag_entries(gaap[tag], form)
        meta[tag] = (gaap[tag].get("label", tag), unit)
        for accn, f in entries.items():
            chosen.setdefault(accn, (tag, f))

    rows = [(tag, f) for tag, f in chosen.values() if fy is None or f.get("fy") == fy]
    if not rows:
        return None
    rows.sort(key=lambda r: (r[1]["end"], r[1].get("filed", "")), reverse=True)
    # One row per fiscal period: an original 10-K and its 10-K/A share an `end`; the latest `filed` wins.
    rows = list({r[1]["end"]: r for r in reversed(rows)}.values())[::-1]
    rows = rows[:periods]
    top_tag = rows[0][0]
    return {
        "metric": metric_or_tag,
        "tag": top_tag,
        "label": meta[top_tag][0],
        "unit": meta[top_tag][1],
        "values": [
            {
                "tag": tag,
                "fy": f.get("fy"),
                "fp": f.get("fp"),
                "start": f.get("start"),
                "end": f["end"],
                "value": f["val"],
                "form": f["form"],
                "amended": f["form"].endswith("/A"),
                "accn": f["accn"],
                "filed": f.get("filed"),
            }
            for tag, f in rows
        ],
    }


async def fetch_company_facts(
    ticker: str,
    user_agent: str,
    cache_dir: str,
    *,
    refresh: bool = False,
    client: httpx.AsyncClient | None = None,
    max_age_s: float = 86400,
) -> dict:
    """Company facts JSON for a ticker, cached on disk for `max_age_s`.

    The CIK lookup runs even on a cache hit: tickers in edgar_fetcher._CIK_OVERRIDES need no request,
    others fetch the tickers map (small, acceptable).
    """
    own = client is None
    if own:
        client = httpx.AsyncClient(
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
            follow_redirects=True,
            timeout=30.0,
        )
    try:
        cik = await _get_cik(ticker.upper(), client)
        path = os.path.join(cache_dir, f"CIK{cik:010d}.json")
        if not refresh and os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age_s:
            with open(path) as fh:
                return json.load(fh)
        resp = await client.get(SEC_COMPANYFACTS_URL.format(cik=cik))
        resp.raise_for_status()
        data = resp.json()
        os.makedirs(cache_dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
        return data
    finally:
        if own:
            await client.aclose()
