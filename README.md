# SEC Insight

> A local-first research tool for SEC 10-K/10-Q filings: hybrid search, cross-encoder reranking, and answers grounded in cited filing sections.

## What it does

Give it a ticker. It pulls the filing from SEC EDGAR, parses it with tables intact, and indexes it on your machine. Then it retrieves the passages that answer your question. Retrieval runs locally (BM25 + vector search + cross-encoder reranking) and needs no API key.

You can use it three ways:

- **As an agent skill** (Claude Code, Codex, Cursor): your coding agent calls the CLI, gets the top passages back as JSON, and writes a cited answer. See [Use as an agent skill](#use-as-an-agent-skill).
- **From the command line**: `python -m backend.cli search AAPL 10-K "main risk factors"`.
- **Through the web app** (optional): a Vue UI with GPT-4o streaming answers, source highlighting, and side-by-side company comparison.

## Architecture

```mermaid
graph LR
    A[SEC EDGAR] -->|HTML filing| B[Unstructured Parser]
    B -->|table-aware chunks| C[Recursive Chunker]
    C -->|child chunks| D[Embeddings: local bge-small or OpenAI]
    D --> E[(Chroma DB)]
    F[User Query] --> G[BM25 Index]
    F --> H[Vector Search]
    G --> I[RRF Merge k=60]
    H --> I
    I --> J[Cross-Encoder Reranker]
    J -->|top-k parent chunks| K[CLI JSON → your agent]
    J -->|top-8 parent chunks| M[GPT-4o → Vue 3 UI]
    E --> G
    E --> H
```

## Technical highlights

| Feature | Details |
|---|---|
| **Table-aware parsing** | Unstructured preserves balance sheet rows/columns; naive text splitters mangle them |
| **Hybrid search** | BM25 + vector search merged with Reciprocal Rank Fusion (k=60) |
| **Local-first embeddings** | `BAAI/bge-small-en-v1.5` by default, no API key; OpenAI `text-embedding-3-small` optional. Each collection records its embedder, so query and index vectors always come from the same model |
| **Cross-encoder reranking** | ms-marco-MiniLM-L-6-v2 re-scores the top-50 candidates |
| **Small-to-big retrieval** | Embed 512-token child chunks, feed 2048-token parent chunks to LLM |
| **Source highlighting** | UI shows the exact paragraph the answer came from with rerank scores |
| **Structured output** | `/structured_query` endpoint returns typed JSON (Instructor + Pydantic) |
| **RAGAS eval harness** | Faithfulness + context precision over 30 ground-truth Q&A pairs |
| **LLM-as-a-judge** | GPT-4o scores every answer on accuracy, faithfulness, completeness |

## Benchmark results

### Retrieval (no LLM)

n=30 questions over 8 10-K filings; a hit is a returned parent passage containing a verbatim evidence string from the filing. Run 2026-12-05 with `evals/retrieval_eval.py`; per-question results are in `evals/results/retrieval_openai_2026-12-05.json` and `evals/results/retrieval_local_2026-12-05.json`.

| Embedder | Arm | R@1 | R@3 | R@5 (95% CI) | R@10 | MRR@10 | Pool hit |
|---|---|---|---|---|---|---|---|
| none | bm25 | 10% | 33% | 47% [30–63] | 73% | 0.259 | — |
| openai | vector | 43% | 63% | 63% [47–80] | 80% | 0.554 | — |
| openai | hybrid | 17% | 47% | 70% [53–87] | 80% | 0.363 | — |
| openai | vector+rerank | 37% | 70% | 80% [63–93] | 87% | 0.543 | 87% |
| openai | hybrid+rerank | 40% | 63% | 77% [60–90] | 87% | 0.551 | 90% |
| local | vector | 33% | 57% | 60% [43–77] | 80% | 0.468 | — |
| local | hybrid | 17% | 57% | 73% [57–87] | 83% | 0.392 | — |
| local | vector+rerank | 37% | 67% | 73% [57–87] | 83% | 0.525 | 87% |
| local | hybrid+rerank | 40% | 60% | 73% [57–87] | 83% | 0.538 | 87% |

`hybrid+rerank` is what the CLI and agent skill run; local embeddings are their default. Pool hit is the share of questions with a relevant passage among the 20 candidates given to the reranker. This table was measured with 20 candidates; the CLI now uses 50 (next section).

How to read it:

- At this sample size the 95% intervals overlap widely. `hybrid+rerank` against `vector` on R@5 is 6 wins, 2 losses and 22 ties with either embedder, which is suggestive and not significant.
- With the reranker on, adding BM25 showed no measurable gain over vector search alone (`vector+rerank`).
- Without the reranker, BM25 fusion had lower R@1 than vector search alone (17% against 43% with OpenAI, 17% against 33% local).
- Many questions ask for headline figures that a filing repeats in several places, which makes them easier. Two-part questions count as a hit if either part is found.
- The section-aware boost had no part in these numbers: at the time it matched on a chunk `heading` field that is empty for these filings.

Reproduce:

```bash
python evals/retrieval_eval.py check-labels
python evals/retrieval_eval.py run --label openai --pool 20 --out openai.json
python scripts/reembed_local.py --dst /tmp/chroma_local --collections <the 8 collections in ground_truth.json>
python evals/retrieval_eval.py run --label local --chroma-path /tmp/chroma_local --pool 20 --out local.json
python evals/retrieval_eval.py table openai.json local.json
```

### Candidate pool

With 20 candidates, 3 (openai) and 4 (local) of the 30 questions never reached the reranker. Pool sizes 20, 30 and 50 were compared on those 30 questions, and the chosen setting was then run once on the 18 held-out questions (`evals/heldout.json`, 6 other companies). Run 2026-12-05 with `evals/retrieval_eval.py run --arms hybrid+rerank` on the same collections as above (held-out: the AMZN, LLY, MA, TSLA, V and WMT 10-Ks).

| Questions | Embedder | Candidates | R@1 | R@5 (95% CI) | Pool hit | Result file in `evals/results/` |
|---|---|---|---|---|---|---|
| tuning (30) | openai | 20 | 40% | 77% [60–90] | 90% | `retrieval_pool20_openai_2026-12-05.json` |
| tuning (30) | openai | 50 | 40% | 83% [70–97] | 100% | `retrieval_pool50_openai_2026-12-05.json` |
| tuning (30) | local | 20 | 40% | 73% [57–87] | 87% | `retrieval_local_2026-12-05.json` |
| tuning (30) | local | 50 | 40% | 83% [70–97] | 100% | `retrieval_pool50_local_2026-12-05.json` |
| held-out (18) | openai | 20 | 44% | 89% [72–100] | 94% | `recall_heldout_baseline_openai_2026-12-05.json` |
| held-out (18) | openai | 50 | 50% | 94% [83–100] | 100% | `recall_heldout_chosen_openai_2026-12-05.json` |
| held-out (18) | local | 20 | 50% | 94% [83–100] | 100% | `recall_heldout_baseline_local_2026-12-05.json` |
| held-out (18) | local | 50 | 56% | 94% [83–100] | 100% | `recall_heldout_chosen_local_2026-12-05.json` |

- On held-out questions the gain at R@5 is one question with OpenAI embeddings and none with local embeddings, with no losses. That is too small to be significant.
- Also tried: detecting subsection headings at ingest and putting them on table chunks. At 50 candidates it found no additional answers and R@1 fell from 40% to 30% on the tuning questions, so it is off (`retrieval_hdr_*.json`, produced at the commit recorded in each file).
- The section boost was measured on and off with the 30 tuning questions plus 8 that name a section (`evals/section_questions.json`). It changed which candidates reached the reranker but no final rank, with either embedder (`boost_*.json`), so it was removed.

### Token cost

`search` returns whole parent passages, which is a lot of text for an agent to read. Cutoffs were tuned on the 30 questions above (prose evidence relabelled to chunk level) and then run once on 24 new questions about 8 companies not used for tuning (`evals/heldout_tokens.json`: HD, PG, JNJ, CVX, ADBE, CRM, NKE, PEP). The rerank pool is 50. Run 2026-12-06 with `evals/retrieval_eval.py` (`dump`, `sweep`, `report`). The sweep covers 4,536 settings and picks the cheapest one that loses at most 1 tuning question on both embedders, once over everything (A) and once with whole-parent text only (B). The rule for shipping: a pick must lose at most 1 of the 24 held-out questions on both embedders.

| Questions | Embedder | Setting | Answer returned (95% CI) | Mean chars | Mean tokens (o200k) |
|---|---|---|---|---|---|
| held-out (24) | openai | no cutoffs (default) | 92% [79–100] | 32,164 | 6,038 |
| held-out (24) | openai | B: `--max-gap 4 --max-chars 24000` | 83% [67–96] | 16,177 | 3,208 |
| held-out (24) | openai | A: `--text child --min-score 0 --max-gap 6 --max-chars 12000` | 71% [54–88] | 8,781 | 1,899 |
| held-out (24) | local | no cutoffs (default) | 92% [79–100] | 32,006 | 6,024 |
| held-out (24) | local | B | 83% [67–96] | 15,987 | 3,177 |
| held-out (24) | local | A | 71% [54–88] | 8,804 | 1,907 |

**Neither pick passes, so the default is unchanged.** B halves the text but lost 2 of 24 answers (t21, t24) on both embedders. A lost 5 (t03, t15, t16, t18, t21) on both. Results: `evals/results/tokens_tune_followups_audited_2026-12-06.json` and `evals/results/tokens_test_followups_audited_2026-12-06.json`. The cutoff flags stay available for callers who prefer smaller output, and `omitted` counts the passages they dropped.

What happened: the first held-out run (`tokens_test_followups_2026-12-06.json`, with its tune file) passed B at 1 lost question. A review then found two NIKE (t21) evidence strings that sat outside the answer's own risk factor, which broke the relevance rule fixed before the run (a chunk counts only inside the answer's own unit). With those two strings in a commodities risk factor and a forward-looking-statements list, B looked like it found the answer at rank 1 when the real tariff risk factor was cut by the character budget. The audit applied the rule to every label (5 strings dropped across t15, t21 and the Apple tuning question q014; none added), the tune picks did not change, and the held-out comparison was recomputed from the same cached dumps. The audited result is the one that counts. Token counts cover passage text, not the JSON around it. 24 questions is a small sample and the set has now been used once.

An earlier run (2026-12-05, 20 candidates, parent-level labels) also left defaults unchanged: child-mode cutoffs lost 2 and 3 of 18 held-out answers.

### Exact financials (`facts` vs text search)

Numbers in filings sit in bare tables split from their headings, so text retrieval is weakest on them. `facts` reads the same numbers from SEC's XBRL company-facts API instead. Measured with `evals/facts_eval.py` on `evals/facts_questions.json` (48 questions, 3 per eval filing, 6 metrics; every expected value was read off the filing's statement before any facts code existed, 2026-12-06). *Facts* = the selected value equals the filing's number exactly (EPS to the cent). *Text* = the CLI search path (k=4 passages, pool 50) returned a passage containing the number as printed. Text measures whether retrieval surfaces the number, not whether an agent then picks the right one.

| Split | Questions | Facts exact | Text hit |
|---|---|---|---|
| tune (8 filings) | 24 | 24 (100%) | 21 (88%) |
| test (8 other filings), pre-fix | 24 | 22 (92%) | 19 (79%) |
| **fresh held-out (8 new companies, post-fix)** | 47 | **46 (98%)** | 36 (77%)† |

† Text arm on the fresh set runs against a **local bge-small scratch index** (`--backend local`), not the OpenAI index used for the older rows, so the text columns aren't comparable across rows.

**Fresh held-out** (`evals/facts_heldout.json`, `evals/results/facts_heldout_2026-12-06.json`, n=47): COST, KO, UNH, BAC, CAT, PFE, DIS, ORCL, none of them in the eval index or used for tuning. Labels were read off each filing's statements before the alias changes below, and the set was run once. BAC has no capex line, so it has 5 questions; the other seven have 6. By metric (facts / text): revenue 8/8 / 6/8, net income 7/8 / 6/8, diluted EPS 8/8 / 8/8, total assets 8/8 / 2/8, operating cash flow 8/8 / 8/8, capex 7/7 / 6/7. The one facts miss is CAT net income: Caterpillar tags no `NetIncomeLoss` for FY2025, so the alias falls back to `ProfitLoss` (8,882, profit including noncontrolling interests) instead of the 8,884 attributable to common stockholders. Left as is, since aliases were frozen before the run.

Fixes made after the test-split misses (all tuned on the 48 older questions, which are now tuning data: 46/48 before, 48/48 after): `Revenues` now comes before `RevenueFromContractWithCustomerExcludingAssessedTax` (WMT total, not net sales; a "largest value per filing" rule scored the same on revenue, so the simpler reorder was kept), `PaymentsToAcquireOtherPropertyPlantAndEquipment` is a capex fallback (LLY), a 10-K/A for the same period replaces the original instead of adding a second row (`amended: true`), and `--periods 0` now returns a JSON usage error.

Test split by metric (4 questions each; `evals/results/facts_test_2026-12-06.json`):

| Metric | Facts | Text |
|---|---|---|
| revenue | 3/4 | 4/4 |
| net income | 4/4 | 3/4 |
| diluted EPS | 4/4 | 4/4 |
| total assets | 4/4 | 1/4 |
| operating cash flow | 4/4 | 4/4 |
| capex | 3/4 | 3/4 |

- Facts misses on test: LLY capex (reported under a tag outside the alias list, `PaymentsToAcquireOtherPropertyPlantAndEquipment`) and WMT revenue (the first alias, net sales, excludes membership income; the filing's total sits under `Revenues`). Both were left as is at the time; the alias table was frozen after tune, and both are fixed in the follow-up below.
- Text loses most on total assets (1/4 on test): the balance sheet number is a bare table cell, so a passage containing it rarely ranks in the top 4.
- Tuning: one alias was added on the tune split (`PaymentsToAcquireProductiveAssets` for NVDA capex). The test split was run once; afterwards one label I had mis-read (WMT diluted EPS, basic read as diluted) was corrected and test re-run with aliases unchanged. The first run (21/24 facts) is kept in `facts_test_2026-12-06_firstrun.json`.
- 24 questions per split over 16 filings is a small sample, and one fiscal year per filing. Percentages move 4 points per question.

### Answer quality (LLM judge, not yet run)

Run `python evals/benchmark.py` to reproduce. Three configs evaluated against 30 ground-truth Q&A pairs (numeric, prose, table, cross-section, comparison categories).

| Configuration | Accuracy /5 | Faithfulness /5 | Completeness /5 | Avg Latency |
|---|---|---|---|---|
| Naive RAG (vector only) | — | — | — | — |
| **Hybrid RAG (ours)** | **—** | **—** | **—** | **—** |
| Long-context (full filing) | — | — | — | — |

> Fill in after running: `python evals/benchmark.py --output evals/benchmark_results.json`

## Stack

| Layer | Technology |
|---|---|
| Backend | FastAPI · Python 3.11 · Chroma · sentence-transformers |
| CLI / agent skill | `python -m backend.cli` · SKILL.md bundle |
| LLM (web app only) | GPT-4o (streaming SSE) |
| Embeddings | BAAI/bge-small-en-v1.5 (local, default) · text-embedding-3-small (optional) |
| Parsing | Unstructured |
| Frontend | Vue 3 · Vite · TypeScript |
| Evals | RAGAS · LLM-as-a-judge (GPT-4o) |
| Self-hosting | Docker (optional) |

## Use as an agent skill

The `skill/` folder plus the CLI form an [Agent Skill](https://docs.claude.com/en/docs/agents-and-tools/agent-skills) (`SKILL.md` format). Build the self-contained bundle:

```bash
python scripts/build_skill.py
# -> dist/sec-insight/  and  dist/sec-insight.zip
```

The bundle holds `SKILL.md`, `scripts/setup.sh`, `scripts/run.sh`, a slim `requirements.txt` (no FastAPI, OpenAI, RAGAS, or pytest), and only the `backend/` modules the CLI needs. To install it, copy `dist/sec-insight/` into your agent's skills directory, e.g. `~/.claude/skills/sec-insight/` for Claude Code. The agent then:

1. Runs `scripts/setup.sh` once. This creates `~/.sec-insight/venv` and pre-downloads the models.
2. Asks you for a name + email for SEC EDGAR's required User-Agent and saves it with `run.sh config "Name email"`.
3. Runs `run.sh list` and ingests the filing if it's missing (`run.sh ingest NVDA 10-K`).
4. Runs `run.sh search NVDA 10-K "export control risks" --k 6`, and answers **only** from the returned passages, citing section names.

Indexed filings live in `~/.sec-insight/chroma_db` (override with `SEC_INSIGHT_HOME`). They're kept apart from the repo's `./chroma_db` and survive skill updates.

## Command line

```bash
python -m backend.cli list                                   # indexed filings + embedder
python -m backend.cli ingest AAPL 10-K [--index 1] [--backend local|openai]
python -m backend.cli search AAPL 10-K "What are Apple's main risk factors?" --k 8
python -m backend.cli facts AAPL revenue net_income --fy 2024   # exact reported values from SEC XBRL, no index needed
python -m backend.cli facts --metrics                           # metric aliases (or pass a raw us-gaap tag)
```

Every command prints one JSON document to stdout; logs go to stderr. `search` returns the top `k` *distinct* parent passages, each with `section`, `section_item`, `rerank_score`, `rrf_score`, `text`, and `source` (ticker, form, filing date, collection, chunk id). It makes no LLM call. `facts` returns, per metric, the tag, period end, accession number and value for the last `--periods` filings (cached 24 h in `SEC_INSIGHT_FACTS_CACHE`). Exit code 2 means the ticker/form isn't indexed yet.

### Embedding backends

`EMBEDDING_BACKEND` picks the embedder for **new** collections: `local` (default, `BAAI/bge-small-en-v1.5`, 384-d) or `openai` (`text-embedding-3-small`, 1536-d, needs `OPENAI_API_KEY`). The choice is written into the collection's metadata. At query time the embedder is read back from the collection rather than from the setting, so a query can never be embedded by a different model than the index. Collections built before this tagging existed are treated as `openai`. `scripts/reingest_all.py` pins `openai` so the eval index keeps its embedder.

## Running the web app locally

The web app adds GPT-4o answers on top of the same retrieval and needs `OPENAI_API_KEY`.

```bash
# Clone
git clone https://github.com/neeilgupta/sec-insight.git
cd sec-insight

# Backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Set SEC_USER_AGENT (and OPENAI_API_KEY for the web app / evals) in .env

# Ingest a filing
python -m backend.cli ingest AAPL 10-K

# Start API
uvicorn backend.api.query:app --reload

# Frontend (separate terminal)
cd frontend && npm install && npm run dev
# Open http://localhost:5173
```

## Evals

```bash
# RAGAS metrics (faithfulness + context precision)
python evals/ragas_eval.py --output evals/ragas_results.json

# LLM-as-a-judge (accuracy / faithfulness / completeness per question)
python evals/llm_judge.py --output evals/judge_results.json

# Three-config benchmark (naive vs hybrid vs long-context)
python evals/benchmark.py --output evals/benchmark_results.json
```

## Self-hosting the web app (optional)

```bash
docker compose up    # backend on :8000, mounts ./chroma_db
```

The frontend reads `VITE_API_BASE` for the backend URL. Hosted deployment isn't the focus of this project: it's built to run on your own machine.
