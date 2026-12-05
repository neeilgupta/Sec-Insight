# Failure Analysis

For each question where accuracy < 3 in the benchmark, document root cause and fix.

Fill this in after running the full benchmark:
```
python evals/benchmark.py --output evals/benchmark_results.json
```

Then look at `per_question` entries where `accuracy < 3`.

---

## Template

**Question ID:**
**Question:**
**Config:** naive / hybrid / longctx
**Scores:** accuracy=, faithfulness=, completeness=

**What went wrong:**

**Fix attempted:**

**Result:**

---

## Failure #1

*(fill in after running full benchmark)*

---

## Failure #2

*(fill in after running full benchmark)*

---

## Failure #3

*(fill in after running full benchmark)*

---

## Retrieval misses, 2026-12-05

Every question `hybrid+rerank` missed at R@5, from `evals/results/retrieval_{openai,local}_2026-12-05.json`.
Causes come from reading the top passages next to the evidence passages; they are diagnoses, not tested fixes.

| Question | Missed by (rank) | Arms that found it in top 5 (rank) | Likely cause |
|---|---|---|---|
| q002 AAPL gross margin % | local (none); openai finds it at 4 | local: bm25 (3) | The figure is in one bare table; prose about gross margin outranks it, and it never enters the local rerank pool. |
| q007 NVDA total revenue | openai (7), local (7) | openai: bm25 (3). local: bm25 (3), hybrid (2) | Reranker order: note passages in Item 15 that mention revenue score above passages stating the total. |
| q012 META advertising revenue | openai, local (none) | openai: vector+rerank (3). local: vector+rerank (3) | The figure is only in two short tables; MD&A prose about advertising growth, which omits the total, outranks them. Not in the hybrid pool. |
| q019 AAPL growth vs margin | openai, local (none) | none | The 135-character table holding 46.2% has almost no context to match a two-part comparison question. |
| q021 MSFT income tax provisions | openai, local (none) | openai: vector (2), vector+rerank (3). local: vector+rerank (4) | The figure is in tables split from their NOTE 11 heading; accounting-policy and MD&A prose outranks them. Not in the hybrid pool. |
| q023 JPM provision for credit losses | openai (10), local (9) | openai: bm25 (2). local: bm25 (2), hybrid (2), vector (5) | Reranker order: short fragments flagged as tables (prior-year sentences, page footers) score highest. |
| q025 XOM capital and exploration expenditures | openai (6), local (7) | openai: vector (1), hybrid (2), vector+rerank (5). local: vector (3), hybrid (2) | The question uses a term the filing no longer uses (it reports "cash capex"); the reranker prefers passages about exploration. |
| q029 NVDA total inventory | openai, local (none) | none | The balance sheet and inventory note (pointer Item 8, so filed under Item 15) lose to other Item 15 note passages. |

Notes:

- q021 had a known miss with the query "Microsoft income tax provisions" (NOTE 17 ranked above NOTE 11). On the current
  index NOTE 11 ranks first for that query and NOTE 17 third, but the table with the figure is still not returned.
- The section boost in `hybrid_search` filters on `heading`, which is empty in every chunk of the eval index, so it has
  never fired on this data. Not fixed here.
