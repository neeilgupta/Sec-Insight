"""
Fingerprint of the parser + chunker output for one filing. Used to compare
dependency versions: same filing in, same numbers out. Never touches Chroma.

Usage (from the project root):
    python scripts/chunk_stats.py PATH_OR_URL --ticker MSFT --form 10-K --date 2026-07-29

Prints one JSON document to stdout. Logs go to stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import contextlib
import json
import math
import os
import sys
from importlib.metadata import version
from pathlib import Path

# Ensure project root is on the path when running as a script
sys.path.insert(0, str(Path(__file__).parent.parent))

from backend.ingestion.chunker import Chunk, _count, chunk_elements


def _percentile(values: list[int], pct: int) -> int:
    """Nearest-rank percentile; 0 for an empty list."""
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[math.ceil(pct * len(ordered) / 100) - 1]


def chunk_stats(chunks: list[Chunk]) -> dict:
    parents = {c.parent_id: len(c.parent_text) for c in chunks}
    parent_chars = list(parents.values())
    child_tokens = [_count(c.child_text) for c in chunks]
    items = collections.Counter(c.metadata.get("section_item") or "" for c in chunks)
    with_item = len(chunks) - items[""]
    with_heading = sum(bool(c.metadata.get("heading")) for c in chunks)
    return {
        "n_chunks": len(chunks),
        "n_parents": len(parents),
        "section_item_pct": round(100 * with_item / len(chunks), 1) if chunks else 0.0,
        "heading_pct": round(100 * with_heading / len(chunks), 1) if chunks else 0.0,
        "chunks_per_item": {item: n for item, n in items.items() if n},
        "parent_chars": {
            "p50": _percentile(parent_chars, 50),
            "p90": _percentile(parent_chars, 90),
            "max": max(parent_chars, default=0),
        },
        "child_tokens": {
            "p50": _percentile(child_tokens, 50),
            "max": max(child_tokens, default=0),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("source", help="filing URL or local HTML file")
    ap.add_argument("--ticker", required=True)
    ap.add_argument("--form", required=True, choices=["10-K", "10-Q"])
    ap.add_argument("--date", required=True, help="filing date, YYYY-MM-DD")
    args = ap.parse_args()

    from dotenv import load_dotenv

    load_dotenv()
    with contextlib.redirect_stdout(sys.stderr):
        # imported here so the pure stats function doesn't need unstructured
        from backend.ingestion.parser import parse_filing
        from backend.ingestion.pipeline import _to_dicts

        user_agent = os.environ.get("SEC_USER_AGENT", "")
        if args.source.startswith("http") and not user_agent:
            sys.exit("error: SEC_USER_AGENT is required to fetch a URL")
        elements = _to_dicts(asyncio.run(parse_filing(args.source, user_agent)))
        chunks = chunk_elements(
            elements,
            ticker=args.ticker.upper(),
            filing_type=args.form,
            filing_date=args.date,
        )
        stats = chunk_stats(chunks)
        stats["n_elements"] = len(elements)
        stats["element_types"] = dict(collections.Counter(e["type"] for e in elements))
        stats["unstructured_version"] = version("unstructured")

    print(json.dumps(stats))


if __name__ == "__main__":
    main()
