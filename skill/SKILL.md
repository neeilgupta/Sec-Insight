---
name: sec-insight
description: Answer questions about a US public company's SEC 10-K (annual) or 10-Q (quarterly) filing, citing the filing's own sections. Use when the user asks about a listed company's exact reported financials (revenue, net income, EPS, total assets, cash flow, capex), risk factors, segment results, margins, MD&A, liquidity and cash, debt, legal proceedings, business description, or wants two companies' filings compared ("What are NVDA's main risks?", "Compare AAPL and MSFT liquidity"). Retrieval runs locally (hybrid BM25 + vector search + cross-encoder reranking) with no API key. Not for stock prices, news, analyst estimates, or filings other than 10-K/10-Q.
---

# SEC Insight: grounded answers from 10-K / 10-Q filings

This skill downloads a filing from SEC EDGAR, indexes it locally, and returns
the most relevant passages as JSON. **You write the answer, and you write it only
from those passages.**

All commands go through `scripts/run.sh` in this skill's directory (call it
`$SKILL` below). Every command prints one JSON document to stdout. Progress logs
go to stderr.

## 1. One-time setup

Check whether setup has been done:

```bash
"$SKILL/scripts/run.sh" config
```

- If the output is `{"error": "not_installed", ...}`, run setup once. It takes 1–3 minutes and needs about 2 GB of disk (PyTorch plus two small models). Tell the user before you start. Requirements: Python 3.11+; Linux needs glibc 2.28+ (Ubuntu 20.04+, Debian 10+, RHEL 8+).
  ```bash
  bash "$SKILL/scripts/setup.sh"
  ```
- If `"configured": false`, SEC EDGAR needs a contact string for every request. **Ask the user for their name and email**; don't make one up. Then save it:
  ```bash
  "$SKILL/scripts/run.sh" config "Full Name email@example.com"
  ```
  Use plain ASCII without quotes or apostrophes, e.g. `Jane ONeil jane@example.com`. The setting is stored in `~/.sec-insight/config.env` and is only sent to sec.gov.

## 2. Make sure the filing is indexed

```bash
"$SKILL/scripts/run.sh" list
```

Each entry has `ticker`, `form`, `filing_date` and `embedder`. If the ticker and
form the user asked about are missing, ingest the most recent filing:

```bash
"$SKILL/scripts/run.sh" ingest NVDA 10-K      # or 10-Q
"$SKILL/scripts/run.sh" ingest NVDA 10-K --index 1   # previous year's filing
```

Ingest takes about 15–60 s per filing and returns `{"collection", "embedder", "chunks"}`.
If the user asks about "last year's" or an older filing, use `--index N`
(0 = latest). Don't re-ingest a filing that `list` already shows.

## 3. Search

```bash
"$SKILL/scripts/run.sh" search NVDA 10-K "What are the main supply chain risks?" --k 8
```

- Phrase the query the way the filing would say it ("risk factors related to
  export controls", "liquidity and capital resources"). Using the section's own words ("risk
  factors", "liquidity and capital resources") helps because the filing uses them. Check
  `section_item` on each result.
- `--k` sets how many distinct passages come back. The default is 8. Passage sizes vary a lot,
  so use `--k 4` for narrow factual lookups.
- By default a search drops passages that score more than 4 below the best one and stops at
  24,000 characters of passage text (`--max-gap 4 --max-chars 24000`). In our tests that halved
  the text (about 3,200 tokens instead of 6,000) and lost 1 of 24 held-out answers.
- `omitted` in the response is the number of passages those cutoffs dropped. If what you need
  isn't there, search again with `--no-cutoffs` to get all k passages.
- To read even less, add `--text child --min-score 0`. It returns only the matched chunks, about a
  quarter of the text, but it missed 4 of 24 held-out answers. Use it only for quick lookups.
- `--collection NAME` pins an exact filing from `list` when several are indexed.
- For questions with several parts, run several focused searches instead of one broad search.

Each result looks like this:

```json
{"rank": 1, "section": "Item 1A. Risk Factors", "section_item": "1A",
 "rerank_score": 4.0, "is_table": false, "text": "...",
 "source": {"ticker": "NVDA", "form": "10-K", "filing_date": "2026-02-25", ...}}
```

`rerank_score` is a cross-encoder logit. Higher is more relevant, and a
negative score usually means a weak match.

## Exact numbers: facts

For headline financials (revenue, net income, diluted EPS, total assets, operating cash flow, capex,
buybacks, dividends, R&D, debt) ask `facts` first. It reads SEC's XBRL data directly, so the value is
exactly what the company reported. No ingest or search is needed.

```bash
"$SKILL/scripts/run.sh" facts NVDA revenue net_income capex --fy 2026
"$SKILL/scripts/run.sh" facts --metrics            # list metric aliases
```

Flags: `--fy YEAR` (the filing's fiscal year, e.g. 2026 for NVDA's year ended Jan 2026), `--periods N`
(default 3), `--form 10-K|10-Q`, `--refresh` (ignore the 24 h cache). A raw us-gaap tag such as
`PaymentsForRepurchaseOfCommonStock` also works as a metric. Values are in full units (dollars, not millions).

- Cite the `tag`, the period `end`, and `accn` (the filing's accession number), e.g.
  *(NVDA, Assets, as of 2026-01-25, accession 0001045810-26-000021)*.
- Each value has an `amended` flag. When a 10-K/A restates a period, you get one row for that period (the
  latest filing wins) with `amended: true`; say so when you quote it.
- Capex can come from several tags (`PaymentsToAcquirePropertyPlantAndEquipment`,
  `...ProductiveAssets`, `...OtherPropertyPlantAndEquipment`), so cite the `tag` you got.
- Anything in `missing` has no matching tag for that filing: fall back to `search`.
- Check the `tag` before trusting a total. A company can report net sales and total revenues under different
  tags (a net-sales tag can exclude membership or other income; the revenue alias now tries the total `Revenues` tag first), so say which line you quote.
- Use `search` for context, segment numbers, and anything not tagged (deliveries, KPIs, explanations).

## 4. Answer: grounded only

- Use **only** facts stated in the returned `text` fields. Don't fill gaps
  from memory, even for well-known companies. Numbers must appear in a passage
  exactly as you quote them.
- Cite every claim with its section and filing, e.g.
  *(Item 1A. Risk Factors, NVDA 10-K filed 2026-02-25)*.
- If the passages don't answer the question, or only partly answer it, say what's
  missing. Then search again with different wording or another section, or
  tell the user the filing doesn't appear to cover it. Never guess.
- Mention the filing date so the user knows how current the answer is.
- Summarize; don't paste whole passages. Use tables when you compare figures.

## 5. Comparing two companies

1. Ingest both if needed, using the same form (10-K vs 10-K).
2. Run the **same** question against each:
   ```bash
   "$SKILL/scripts/run.sh" search AAPL 10-K "liquidity and capital resources" --k 6
   "$SKILL/scripts/run.sh" search MSFT 10-K "liquidity and capital resources" --k 6
   ```
3. Synthesize side by side and keep each claim attributed to its own filing.
   Point out when the two fiscal years differ, e.g. a September vs. a June year end.
   If one filing lacks the information, say so instead of comparing against nothing.

## Troubleshooting

| JSON output | Meaning / fix |
|---|---|
| `"error": "not_installed"` | Run `bash "$SKILL/scripts/setup.sh"` |
| `"error": "missing_sec_user_agent"` | Ask the user for name + email, then `run.sh config "..."` |
| `"error": "not_indexed"` (exit 2) | Run the `ingest` command shown in `hint` |
| `"error": "ValueError"` from ingest | Unknown ticker or no such filing on EDGAR. Check the symbol |
| `HTTPStatusError 403` | SEC rejected the contact string. Re-run `config` with a real name and email |

Data lives in `~/.sec-insight/`. Set `SEC_INSIGHT_HOME` to move it. Deleting
`~/.sec-insight/chroma_db` clears every indexed filing.
