"""
Command-line interface — the agent-skill entry point.

    python -m backend.cli list
    python -m backend.cli ingest AAPL 10-K [--index 0] [--backend local|openai]
    python -m backend.cli search AAPL 10-K "What are the main risk factors?" [--k 8]
    python -m backend.cli facts AAPL revenue net_income [--fy 2024] [--form 10-K] [--periods 3]

Every command prints exactly one JSON document to stdout; logs and library
noise go to stderr. ``search`` makes no LLM call: it returns the top reranked
parent passages and the calling agent writes the answer from them.

Exit codes: 0 ok, 1 unexpected error, 2 nothing indexed for that ticker/form.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import sys
from typing import Any

# Must be set before chromadb is imported anywhere.
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("UNSTRUCTURED_DISABLE_NOTICE", "1")

from backend import catalog, config  # noqa: E402

EXIT_OK, EXIT_ERROR, EXIT_NOT_INDEXED = 0, 1, 2
DEFAULT_CANDIDATES = config.RERANK_CANDIDATES


# ---------------------------------------------------------------------------
# Commands — each returns (payload, exit_code); heavy imports stay local so
# `list` never loads torch.
# ---------------------------------------------------------------------------


def cmd_list(args: argparse.Namespace) -> tuple[dict, int]:
    return {"collections": catalog.list_collections()}, EXIT_OK


def _missing_user_agent() -> tuple[dict, int] | None:
    if os.environ.get("SEC_USER_AGENT", "").strip():
        return None
    return {
        "error": "missing_sec_user_agent",
        "message": "SEC EDGAR requires SEC_USER_AGENT, formatted 'Full Name email@example.com'.",
    }, EXIT_ERROR


def cmd_ingest(args: argparse.Namespace) -> tuple[dict, int]:
    if (missing := _missing_user_agent()) is not None:
        return missing

    from backend.ingestion.pipeline import ingest

    name = asyncio.run(
        ingest(args.ticker, args.form, index=args.index, embedding_backend=args.backend)
    )
    info = next((c for c in catalog.list_collections() if c["name"] == name), {})
    return {
        "collection": name,
        "embedder": info.get("embedder"),
        "chunks": _count(name),
    }, EXIT_OK


def cmd_search(args: argparse.Namespace) -> tuple[dict, int]:
    name = args.collection or catalog.resolve_collection(args.ticker, args.form)
    if name is None:
        return {
            "error": "not_indexed",
            "message": f"No {args.form.upper()} indexed for {args.ticker.upper()}.",
            "hint": f"Run: ingest {args.ticker.upper()} {args.form.upper()}",
        }, EXIT_NOT_INDEXED

    from backend.retrieval.hybrid_search import hybrid_search
    from backend.retrieval.passages import select_passages
    from backend.retrieval.reranker import rerank

    candidates = hybrid_search(args.question, name, top_k=max(DEFAULT_CANDIDATES, 2 * args.k))
    if not candidates:
        return {
            "error": "not_indexed",
            "message": f"Collection {name!r} is missing or empty.",
            "hint": f"Run: ingest {args.ticker.upper()} {args.form.upper()}",
        }, EXIT_NOT_INDEXED

    # Rerank every candidate, then keep up to k distinct passages within the cutoffs.
    ranked = rerank(args.question, candidates, name, top_k=len(candidates))
    results: list[dict[str, Any]] = []
    cutoffs = {"min_score": args.min_score, "max_gap": args.max_gap, "max_chars": args.max_chars}
    if args.no_cutoffs:
        cutoffs = dict.fromkeys(cutoffs)
    kept, omitted = select_passages(ranked, args.k, text=args.text, **cutoffs)
    for rank, r in enumerate(kept, 1):
        meta = r["metadata"]
        results.append(
            {
                "rank": rank,
                "section": meta.get("heading") or meta.get("section_title") or "Unknown Section",
                "section_item": meta.get("section_item") or None,
                "rerank_score": round(r["rerank_score"], 4),
                "rrf_score": round(r["rrf_score"], 6),
                "is_table": bool(meta.get("is_table", False)),
                "text": r["text"],
                "source": {
                    "ticker": meta.get("ticker"),
                    "form": meta.get("filing_type"),
                    "filing_date": meta.get("filing_date"),
                    "collection": name,
                    "chunk_id": r["chunk_id"],
                },
            }
        )

    return {
        "collection": name,
        "query": args.question,
        "omitted": omitted,
        "results": results,
    }, EXIT_OK


def cmd_facts(args: argparse.Namespace) -> tuple[dict, int]:
    from backend import facts

    if args.metrics:
        return {"metrics": facts.METRICS}, EXIT_OK
    if not args.ticker or not args.metric_names:
        return {
            "error": "usage",
            "message": "facts needs TICKER and at least one METRIC (see: facts --metrics).",
        }, EXIT_ERROR
    if args.periods < 1:
        return {"error": "usage", "message": "--periods must be at least 1."}, EXIT_ERROR
    if (missing := _missing_user_agent()) is not None:
        return missing

    try:
        data = asyncio.run(
            facts.fetch_company_facts(
                args.ticker,
                os.environ["SEC_USER_AGENT"].strip(),
                config.FACTS_CACHE_PATH,
                refresh=args.refresh,
            )
        )
    except ValueError as exc:
        return {"error": "unknown_ticker", "message": str(exc)}, EXIT_ERROR

    found, absent = [], []
    for name in args.metric_names:
        r = facts.select_facts(data, name, form=args.form, fy=args.fy, periods=args.periods)
        (found if r else absent).append(r or name)
    return {
        "ticker": args.ticker.upper(),
        "cik": data.get("cik"),
        "entity": data.get("entityName"),
        "form": args.form,
        "facts": found,
        "missing": absent,
    }, EXIT_OK


def _count(name: str) -> int | None:
    try:
        return catalog._client().get_collection(name=name).count()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _form(value: str) -> str:
    v = value.upper()
    if v not in ("10-K", "10-Q"):
        raise argparse.ArgumentTypeError("form must be 10-K or 10-Q")
    return v


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sec-insight", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List indexed filings").set_defaults(func=cmd_list)

    pi = sub.add_parser("ingest", help="Fetch, parse, embed and index a filing")
    pi.add_argument("ticker")
    pi.add_argument("form", nargs="?", default="10-K", type=_form)
    pi.add_argument("--index", type=int, default=0, help="0 = latest filing, 1 = previous, ...")
    pi.add_argument("--backend", choices=["local", "openai"], default=None)
    pi.set_defaults(func=cmd_ingest)

    ps = sub.add_parser("search", help="Return the top reranked passages as JSON")
    ps.add_argument("ticker")
    ps.add_argument("form", type=_form)
    ps.add_argument("question")
    ps.add_argument("--k", type=int, default=8, help="Passages to return (default 8)")
    ps.add_argument("--text", choices=["parent", "child"], default="parent",
                    help="Return the whole parent passage or only the matched chunk")
    ps.add_argument("--min-score", type=float, default=None, help="Drop rerank scores below this")
    ps.add_argument("--max-gap", type=float, default=4.0,
                    help="Drop passages scoring this far below the best one (default 4)")
    ps.add_argument("--max-chars", type=int, default=24000,
                    help="Character budget for passage text (default 24000)")
    ps.add_argument("--no-cutoffs", action="store_true",
                    help="Ignore --min-score, --max-gap and --max-chars: return all k passages")
    ps.add_argument("--collection", default=None, help="Pin an exact collection name")
    ps.set_defaults(func=cmd_search)

    pf = sub.add_parser("facts", help="Exact reported financials from SEC XBRL (no LLM, no index)")
    pf.add_argument("ticker", nargs="?")
    pf.add_argument("metric_names", nargs="*", metavar="metric",
                    help="Metric alias (see --metrics) or a raw us-gaap tag")
    pf.add_argument("--metrics", action="store_true", help="List metric aliases and exit")
    pf.add_argument("--form", default="10-K", type=_form)
    pf.add_argument("--fy", type=int, default=None, help="Fiscal year of the filing (default: latest)")
    pf.add_argument("--periods", type=int, default=3, help="Filings to return per metric (default 3)")
    pf.add_argument("--refresh", action="store_true", help="Ignore the 24h on-disk cache")
    pf.set_defaults(func=cmd_facts)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "k", 1) < 1:
        args.k = 1
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    for noisy in ("httpx", "httpcore", "huggingface_hub", "sentence_transformers", "chromadb"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    real_stdout = sys.stdout
    try:
        # Anything a library prints goes to stderr; stdout is JSON only.
        with contextlib.redirect_stdout(sys.stderr):
            payload, code = args.func(args)
    except Exception as exc:  # surface as JSON so the calling agent can read it
        logging.getLogger(__name__).exception("command failed")
        payload, code = {"error": type(exc).__name__, "message": str(exc)}, EXIT_ERROR

    real_stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    real_stdout.flush()
    return code


if __name__ == "__main__":
    sys.exit(main())
