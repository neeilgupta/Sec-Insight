"""
Corpus migration — re-indexes every target filing onto the 1b chunk schema
(section_item, section_title, parent_id) via the current chunker.

Runs in four phases:
    1. Preflight  — resolve every TARGETS entry against EDGAR (no writes, no
                     spend). Any unresolvable target aborts the whole run
                     before the first embedding call.
    2. Reconcile  — diff resolved collection names against what's already in
                     Chroma. Report what will be rebuilt, what's new, and
                     delete orphans (existing collections outside the target
                     set, e.g. the AAPL_10-K_2024-09-28 fixture).
    3. Run        — ingest each target in order. A per-target failure is
                     recorded and the run continues, but the process exits
                     non-zero and the summary names what failed.
    4. Assert     — verify every target collection is non-empty, has >= 50
                     chunks, has parent_id on 100% of chunks, and report the
                     section_item distribution.

Usage (from the project root):
    python scripts/reingest_all.py --dry-run   # phases 1-2 only, no spend
    python scripts/reingest_all.py             # full migration, ~45-75 min
"""

import argparse
import asyncio
import collections
import logging
import os
import sys
from pathlib import Path

# Ensure project root is on the path when running as a script
sys.path.insert(0, str(Path(__file__).parent.parent))

import chromadb
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)

from backend import config  # noqa: E402

CHROMA_PATH = config.CHROMA_PATH  # same DB the indexer writes to
MIN_CHUNKS = 50

# (ticker, filing date) for every collection the corpus should contain. Pinned by
# date because recency indexes shift when a company files a newer 10-K, and
# _reconcile deletes any collection that is no longer a target.
TARGETS: list[tuple[str, str]] = [
    ("AAPL", "2024-11-01"),
    ("AAPL", "2025-10-31"),
    ("AMZN", "2026-02-06"),
    ("GOOGL", "2026-02-05"),
    ("JPM", "2026-02-13"),
    ("LLY", "2026-02-12"),
    ("MA", "2026-02-11"),
    ("META", "2026-01-29"),
    ("MSFT", "2025-07-30"),
    ("MSFT", "2026-07-29"),
    ("NFLX", "2026-01-23"),
    ("NVDA", "2026-02-25"),
    ("TSLA", "2026-01-29"),
    ("V", "2025-11-06"),
    ("WMT", "2026-03-13"),
    ("XOM", "2026-02-18"),
]
MAX_INDEX = 4  # how far back preflight searches for a target date


async def _preflight(user_agent: str) -> dict[tuple[str, int], str]:
    """Resolve every target date to (ticker, index) -> collection name. Aborts on any failure."""
    from backend.ingestion.edgar_fetcher import get_filing_info

    resolved: dict[tuple[str, int], str] = {}
    failures: list[tuple[str, str, Exception]] = []

    for ticker, filing_date in TARGETS:
        try:
            for index in range(MAX_INDEX + 1):
                filing = await get_filing_info(ticker, "10-K", user_agent, index=index)
                if filing.filing_date == filing_date:
                    resolved[(ticker, index)] = f"{ticker}_10-K_{filing_date}"
                    break
            else:
                raise ValueError(f"not found at indexes 0-{MAX_INDEX}")
        except Exception as exc:
            failures.append((ticker, filing_date, exc))

    logger.info("Preflight — resolved targets:")
    for (ticker, index), name in resolved.items():
        logger.info("  %-6s index=%d  →  %s", ticker, index, name)

    if failures:
        for ticker, filing_date, exc in failures:
            logger.error("PREFLIGHT FAILED: %s filed %s: %s", ticker, filing_date, exc)
        logger.error("Aborting before any embedding call — %d target(s) unresolved.", len(failures))
        sys.exit(1)

    return resolved


def _reconcile(resolved: dict[tuple[str, int], str], dry_run: bool) -> None:
    """Report rebuild/new/orphan collections. Deletes orphans unless dry_run."""
    db = chromadb.PersistentClient(path=CHROMA_PATH)
    existing = {c.name for c in db.list_collections()}
    target_names = set(resolved.values())

    rebuild = sorted(target_names & existing)
    new = sorted(target_names - existing)
    orphans = sorted(existing - target_names)

    logger.info("Reconcile — %d to rebuild, %d new, %d orphan(s):", len(rebuild), len(new), len(orphans))
    for name in rebuild:
        logger.info("  rebuild: %s", name)
    for name in new:
        logger.info("  new:     %s", name)
    for name in orphans:
        if dry_run:
            logger.info("  orphan:  %s (would delete — dry run)", name)
        else:
            logger.info("  orphan:  %s (deleting)", name)
            db.delete_collection(name=name)


async def _run(resolved: dict[tuple[str, int], str]) -> dict[tuple[str, int], Exception]:
    """Ingest each target in order. Returns failures encountered."""
    from backend.ingestion.pipeline import ingest

    failures: dict[tuple[str, int], Exception] = {}
    total = len(resolved)
    for i, ((ticker, index), collection_name) in enumerate(resolved.items(), 1):
        logger.info("=" * 60)
        logger.info("[%d/%d] Ingesting %s index=%d (expect %s) …", i, total, ticker, index, collection_name)
        try:
            # Pinned: the eval index is OpenAI-embedded; never let the
            # EMBEDDING_BACKEND default silently swap models under the benchmark.
            actual_name = await ingest(ticker, "10-K", index=index, embedding_backend="openai")
            logger.info("[%d/%d] Done: %s index=%d → %s", i, total, ticker, index, actual_name)
        except Exception as exc:
            failures[(ticker, index)] = exc
            logger.error("[%d/%d] FAILED for %s index=%d: %s", i, total, ticker, index, exc)

    return failures


def _assert_all(resolved: dict[tuple[str, int], str]) -> bool:
    """Verify every target collection meets the 1b schema bar. Returns overall success."""
    db = chromadb.PersistentClient(path=CHROMA_PATH)
    all_ok = True
    total_chunks = 0

    logger.info("=" * 60)
    logger.info("Assert — per-collection checks:")
    for (ticker, index), collection_name in resolved.items():
        try:
            col = db.get_collection(collection_name)
        except Exception:
            logger.error("  %-30s MISSING", collection_name)
            all_ok = False
            continue

        count = col.count()
        total_chunks += count
        if count == 0:
            logger.error("  %-30s EMPTY", collection_name)
            all_ok = False
            continue

        metas = col.get(include=["metadatas"])["metadatas"]
        parent_id_frac = sum(1 for m in metas if m.get("parent_id")) / len(metas)
        section_frac = sum(1 for m in metas if m.get("section_item")) / len(metas)

        ok = count >= MIN_CHUNKS and parent_id_frac == 1.0
        all_ok = all_ok and ok
        status = "OK" if ok else "FAILED"
        logger.info(
            "  %-30s %-6s chunks=%-5d parent_id=%5.1f%% section_item=%5.1f%%",
            collection_name, status, count, parent_id_frac * 100, section_frac * 100,
        )
        if count < MIN_CHUNKS:
            logger.error("    chunk count %d is below the %d minimum", count, MIN_CHUNKS)
        if parent_id_frac != 1.0:
            logger.error("    parent_id populated on only %.1f%% of chunks (must be 100%%)", parent_id_frac * 100)

        dist = collections.Counter(m.get("section_item") or "-" for m in metas)
        for item, n in sorted(dist.items()):
            logger.info("      item %3s: %d", item, n)

    logger.info("=" * 60)
    logger.info("Corpus total: %d chunks across %d collections", total_chunks, len(resolved))
    return all_ok


async def _main(dry_run: bool) -> int:
    user_agent = os.environ["SEC_USER_AGENT"]

    resolved = await _preflight(user_agent)
    _reconcile(resolved, dry_run)

    if dry_run:
        logger.info("Dry run — stopping after preflight and reconcile. No writes, no spend.")
        return 0

    failures = await _run(resolved)
    assert_ok = _assert_all(resolved)

    if failures:
        logger.error("Run had %d failure(s): %s", len(failures), sorted(failures))
    if not assert_ok:
        logger.error("One or more post-run assertions failed — see above.")

    return 1 if (failures or not assert_ok) else 0


if __name__ == "__main__":
    _parser = argparse.ArgumentParser(description="Re-ingest the corpus onto the 1b chunk schema.")
    _parser.add_argument(
        "--dry-run", action="store_true",
        help="Run preflight and reconcile only. No writes, no spend.",
    )
    _args = _parser.parse_args()

    sys.exit(asyncio.run(_main(_args.dry_run)))
