"""
Collection catalog — what is indexed, and which collection answers a
(ticker, form) question.

Shared by the FastAPI ``/collections`` endpoint and the CLI. Deliberately
imports nothing that needs an API key or torch, so listing stays instant.

Collection names follow ``{TICKER}_{FORM}_{FILING_DATE}``, e.g.
``AAPL_10-K_2025-10-31``.
"""

from __future__ import annotations

from typing import Any

import chromadb

from backend import config
from backend.embeddings import LEGACY_EMBEDDER


def _client() -> Any:
    return chromadb.PersistentClient(path=config.CHROMA_PATH)


def parse_name(name: str) -> tuple[str, str, str]:
    """Split ``"AAPL_10-K_2025-10-31"`` into ``("AAPL", "10-K", "2025-10-31")``."""
    parts = name.split("_", 2)
    if len(parts) < 3:
        return name, "", ""
    return parts[0], parts[1], parts[2]


def list_collections(client: Any = None) -> list[dict]:
    """Every indexed collection, sorted by name.

    Each dict: ``name``, ``ticker``, ``form``, ``filing_date``, ``embedder``.
    Collections built before embedder tagging report ``"openai"``.
    """
    client = client if client is not None else _client()
    out = []
    for col in client.list_collections():
        ticker, form, filing_date = parse_name(col.name)
        meta = getattr(col, "metadata", None)
        meta = meta if isinstance(meta, dict) else {}
        out.append(
            {
                "name": col.name,
                "ticker": ticker,
                "form": form,
                "filing_date": filing_date,
                "embedder": meta.get("embedder", LEGACY_EMBEDDER),
            }
        )
    return sorted(out, key=lambda c: c["name"])


def resolve_collection(ticker: str, form: str, client: Any = None) -> str | None:
    """Name of the most recent filing indexed for ``ticker``/``form``, or None."""
    ticker, form = ticker.upper(), form.upper()
    matches = [
        c for c in list_collections(client) if c["ticker"] == ticker and c["form"] == form
    ]
    if not matches:
        return None
    return max(matches, key=lambda c: c["filing_date"])["name"]
