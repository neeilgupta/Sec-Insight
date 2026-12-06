from backend.ingestion.chunker import Chunk, _count
from scripts.chunk_stats import chunk_stats


def _chunk(parent_id, item="1A", child="risk text", parent="x" * 10):
    return Chunk(child_text=child, parent_text=parent,
                 metadata={"section_item": item}, parent_id=parent_id)


def test_stats_counts_chunks_and_parents():
    stats = chunk_stats([_chunk("a"), _chunk("a"), _chunk("b")])
    assert stats["n_chunks"] == 3
    assert stats["n_parents"] == 2


def test_stats_section_item_coverage():
    stats = chunk_stats([_chunk("a", "1"), _chunk("b", "1A"), _chunk("c", "1A"), _chunk("d", "")])
    assert stats["section_item_pct"] == 75.0
    assert stats["chunks_per_item"] == {"1": 1, "1A": 2, "": 1}


def test_stats_parent_sizes():
    # parents of 10, 20, 100 chars; the repeated parent must count once.
    # nearest-rank: p50 = 2nd of 3 = 20, p90 = 3rd of 3 = 100
    chunks = [_chunk("a", parent="x" * 10), _chunk("a", parent="x" * 10),
              _chunk("a", parent="x" * 10), _chunk("b", parent="x" * 20),
              _chunk("c", parent="x" * 100)]
    stats = chunk_stats(chunks)
    assert stats["parent_chars"] == {"p50": 20, "p90": 100, "max": 100}
    assert stats["child_tokens"] == {"p50": _count("risk text"), "max": _count("risk text")}


def test_stats_heading_coverage():
    with_heading = _chunk("a")
    with_heading.metadata["heading"] = "Gross Margin"

    assert chunk_stats([with_heading, _chunk("b")])["heading_pct"] == 50.0
