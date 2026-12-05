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


def select_passages(
    ranked: list[dict],
    k: int,
    *,
    text: str = "parent",
    min_score: float | None = None,
    max_gap: float | None = None,
    max_chars: int | None = None,
) -> tuple[list[dict], int]:
    """The first k passages that survive the cutoffs, and how many did not.

    ``ranked`` is sorted by ``rerank_score``, best first. Rank 1 is always
    kept. ``text="child"`` returns the matched chunk instead of its parent.
    ``max_chars`` stops at the first passage that would overflow the budget.
    """
    if text == "child":
        seen: set[str] = set()
        top = []
        for hit in ranked:
            if len(top) >= k:
                break
            if hit["chunk_id"] not in seen:
                seen.add(hit["chunk_id"])
                top.append({**hit, "text": hit["child_text"]})
    else:
        top = distinct_parents(ranked, k)

    kept: list[dict] = []
    total = 0
    for hit in top:
        if kept:
            score = hit["rerank_score"]
            if min_score is not None and score < min_score:
                continue
            if max_gap is not None and score < top[0]["rerank_score"] - max_gap:
                continue
            if max_chars is not None and total + len(hit["text"]) > max_chars:
                break
        kept.append(hit)
        total += len(hit["text"])
    return kept, len(top) - len(kept)
