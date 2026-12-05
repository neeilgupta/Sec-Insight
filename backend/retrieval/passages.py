"""Passage-level helpers shared by the CLI and the retrieval eval (no heavy imports)."""

from __future__ import annotations


def distinct_parents(ranked: list[dict], k: int) -> list[dict]:
    """First hit per parent passage, in rank order, at most ``k``.

    Several child chunks often share one parent, and the reader should get
    k different passages rather than the same passage k times.
    """
    out: list[dict] = []
    seen: set[str] = set()
    for hit in ranked:
        if len(out) >= k:
            break
        key = hit["metadata"].get("parent_id") or hit["text"]
        if key not in seen:
            seen.add(key)
            out.append(hit)
    return out
