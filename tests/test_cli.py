"""Tests for backend.cli — real tmp Chroma for the catalog, search stages stubbed."""

import json
import sys
import types

import chromadb
import pytest

from backend import catalog, cli


@pytest.fixture
def db(tmp_path, monkeypatch):
    client = chromadb.PersistentClient(path=str(tmp_path))
    monkeypatch.setattr(catalog, "_client", lambda: client)
    return client


def _make(client, name, embedder=None, n=1):
    meta = {"embedder": embedder} if embedder else None
    col = client.create_collection(name=name, metadata=meta)
    col.add(ids=[f"{name}-{i}" for i in range(n)], embeddings=[[0.0, 1.0]] * n,
            documents=["x"] * n)
    return col


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out)


# --- catalog -------------------------------------------------------------


def test_parse_name():
    assert catalog.parse_name("AAPL_10-K_2025-10-31") == ("AAPL", "10-K", "2025-10-31")
    assert catalog.parse_name("weird") == ("weird", "", "")


def test_resolve_picks_latest_filing_for_ticker_and_form(db):
    _make(db, "AAPL_10-K_2024-11-01")
    _make(db, "AAPL_10-K_2025-10-31")
    _make(db, "AAPL_10-Q_2026-01-30")
    _make(db, "AAPLX_10-K_2027-01-01")
    assert catalog.resolve_collection("aapl", "10-k") == "AAPL_10-K_2025-10-31"
    assert catalog.resolve_collection("MSFT", "10-K") is None


# --- list ----------------------------------------------------------------


def test_list_reports_embedder_with_legacy_default(db, capsys):
    _make(db, "MSFT_10-K_2025-07-30", embedder="local")
    _make(db, "AAPL_10-K_2025-10-31")  # untagged legacy collection

    code, out = _run(capsys, "list")

    assert code == 0
    assert [c["name"] for c in out["collections"]] == ["AAPL_10-K_2025-10-31", "MSFT_10-K_2025-07-30"]
    assert [c["embedder"] for c in out["collections"]] == ["openai", "local"]
    assert out["collections"][1]["filing_date"] == "2025-07-30"


def test_list_empty(db, capsys):
    assert _run(capsys, "list") == (0, {"collections": []})


# --- search --------------------------------------------------------------


def test_search_missing_collection_exits_2_with_hint(db, capsys):
    code, out = _run(capsys, "search", "NVDA", "10-K", "risk factors")
    assert code == 2
    assert out["error"] == "not_indexed"
    assert "ingest NVDA 10-K" in out["hint"]


def _stub_retrieval(monkeypatch, ranked, seen=None):
    hs = types.ModuleType("backend.retrieval.hybrid_search")

    def hybrid_search(q, name, top_k=20):
        if seen is not None:
            seen.update(query=q, name=name, top_k=top_k)
        return [{"chunk_id": r["chunk_id"]} for r in ranked]

    hs.hybrid_search = hybrid_search
    rr = types.ModuleType("backend.retrieval.reranker")
    rr.rerank = lambda q, cands, name, top_k=5: ranked[:top_k]
    monkeypatch.setitem(sys.modules, "backend.retrieval.hybrid_search", hs)
    monkeypatch.setitem(sys.modules, "backend.retrieval.reranker", rr)


def _hit(chunk_id, parent_id, score, heading="Item 1A. Risk Factors"):
    return {
        "chunk_id": chunk_id,
        "text": f"parent text {parent_id}",
        "rerank_score": score,
        "rrf_score": 0.0312,
        "metadata": {
            "parent_id": parent_id, "heading": heading, "section_item": "1A",
            "ticker": "AAPL", "filing_type": "10-K", "filing_date": "2025-10-31",
            "is_table": False,
        },
    }


def test_search_returns_distinct_parent_passages_as_json(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31", embedder="local")
    ranked = [_hit("c1", "p1", 5.0), _hit("c2", "p1", 4.0), _hit("c3", "p2", 3.0),
              _hit("c4", "p3", 2.0)]
    seen = {}
    _stub_retrieval(monkeypatch, ranked, seen)

    code, out = _run(capsys, "search", "AAPL", "10-K", "main risk factors?", "--k", "2")

    assert code == 0
    assert out["collection"] == "AAPL_10-K_2025-10-31"
    assert seen == {"query": "main risk factors?", "name": "AAPL_10-K_2025-10-31", "top_k": 50}
    assert [r["source"]["chunk_id"] for r in out["results"]] == ["c1", "c3"]  # c2 dup parent
    first = out["results"][0]
    assert first["rank"] == 1
    assert first["section"] == "Item 1A. Risk Factors"
    assert first["section_item"] == "1A"
    assert first["text"] == "parent text p1"
    assert first["rerank_score"] == 5.0
    assert first["source"]["filing_date"] == "2025-10-31"


def test_search_widens_candidate_pool_for_large_k(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31")
    seen = {}
    _stub_retrieval(monkeypatch, [_hit("c1", "p1", 1.0)], seen)
    _run(capsys, "search", "AAPL", "10-K", "q", "--k", "40")
    assert seen["top_k"] == 80


def test_search_collection_flag_pins_exact_collection(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2024-11-01")
    _make(db, "AAPL_10-K_2025-10-31")
    seen = {}
    _stub_retrieval(monkeypatch, [_hit("c1", "p1", 1.0)], seen)
    _run(capsys, "search", "AAPL", "10-K", "q", "--collection", "AAPL_10-K_2024-11-01")
    assert seen["name"] == "AAPL_10-K_2024-11-01"


def test_search_empty_candidates_is_not_indexed(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31")
    _stub_retrieval(monkeypatch, [])
    code, out = _run(capsys, "search", "AAPL", "10-K", "q")
    assert code == 2 and out["error"] == "not_indexed"


def test_stdout_is_json_only_even_if_libraries_print(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31")
    _stub_retrieval(monkeypatch, [_hit("c1", "p1", 1.0)])
    stub = sys.modules["backend.retrieval.reranker"]
    quiet_rerank = stub.rerank

    def noisy_rerank(*a, **k):
        print("Batches: 100%|██████████|")  # e.g. a library progress line
        return quiet_rerank(*a, **k)

    stub.rerank = noisy_rerank

    code = cli.main(["search", "AAPL", "10-K", "q"])
    captured = capsys.readouterr()

    assert code == 0
    assert json.loads(captured.out)["results"]  # stdout parses as one JSON doc
    assert "Batches" in captured.err


# --- ingest --------------------------------------------------------------


def test_ingest_requires_user_agent(db, monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "")
    code, out = _run(capsys, "ingest", "AAPL")
    assert code == 1 and out["error"] == "missing_sec_user_agent"


def test_ingest_reports_collection_embedder_and_chunks(db, monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "Test test@example.com")
    calls = {}

    async def fake_ingest(ticker, form, index=0, embedding_backend=None):
        calls.update(ticker=ticker, form=form, index=index, backend=embedding_backend)
        _make(db, "AAPL_10-Q_2026-01-30", embedder="local", n=3)
        return "AAPL_10-Q_2026-01-30"

    pipeline = types.ModuleType("backend.ingestion.pipeline")
    pipeline.ingest = fake_ingest
    monkeypatch.setitem(sys.modules, "backend.ingestion.pipeline", pipeline)

    code, out = _run(capsys, "ingest", "AAPL", "10-q", "--index", "1", "--backend", "local")

    assert code == 0
    assert calls == {"ticker": "AAPL", "form": "10-Q", "index": 1, "backend": "local"}
    assert out == {"collection": "AAPL_10-Q_2026-01-30", "embedder": "local", "chunks": 3}


def test_unexpected_error_is_reported_as_json(db, monkeypatch, capsys):
    monkeypatch.setattr(catalog, "list_collections", lambda client=None: 1 / 0)
    code, out = _run(capsys, "list")
    assert code == 1 and out["error"] == "ZeroDivisionError"


def test_rejects_bad_form():
    with pytest.raises(SystemExit):
        cli.main(["search", "AAPL", "8-K", "q"])


def test_search_defaults_drop_passages_far_below_the_best(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31")
    _stub_retrieval(monkeypatch, [_hit("c1", "p1", 5.0), _hit("c2", "p2", 2.0), _hit("c3", "p3", -4.0)])
    _, out = _run(capsys, "search", "AAPL", "10-K", "q")
    assert [r["source"]["chunk_id"] for r in out["results"]] == ["c1", "c2"] and out["omitted"] == 1


def test_search_defaults_are_the_shipped_cutoffs():
    args = cli.build_parser().parse_args(["search", "AAPL", "10-K", "q"])
    assert (args.k, args.text, args.min_score, args.max_gap, args.max_chars) == (8, "parent", None, 4.0, 24000)


def test_search_no_cutoffs_returns_everything(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31")
    _stub_retrieval(monkeypatch, [_hit("c1", "p1", 5.0), _hit("c2", "p2", -4.0)])
    _, out = _run(capsys, "search", "AAPL", "10-K", "q", "--no-cutoffs")
    assert out["omitted"] == 0 and len(out["results"]) == 2


@pytest.mark.parametrize("flags", [["--min-score", "0"], ["--max-gap", "2"], ["--max-chars", "20"]])
def test_search_cutoff_flags_drop_passages_and_count_them(db, monkeypatch, capsys, flags):
    _make(db, "AAPL_10-K_2025-10-31")
    _stub_retrieval(monkeypatch, [_hit("c1", "p1", 5.0), _hit("c2", "p2", -4.0)])
    code, out = _run(capsys, "search", "AAPL", "10-K", "q", *flags)
    assert code == 0 and out["omitted"] == 1
    assert [r["source"]["chunk_id"] for r in out["results"]] == ["c1"]


def test_search_text_child_returns_matched_chunks(db, monkeypatch, capsys):
    _make(db, "AAPL_10-K_2025-10-31")
    ranked = [{**_hit("c1", "p1", 5.0), "child_text": "child one"},
              {**_hit("c2", "p1", 4.0), "child_text": "child two"}]
    _stub_retrieval(monkeypatch, ranked)
    _, out = _run(capsys, "search", "AAPL", "10-K", "q", "--text", "child")
    assert [r["text"] for r in out["results"]] == ["child one", "child two"]


# --- facts ---------------------------------------------------------------

_FACTS_FIXTURE = {
    "cik": 320193,
    "entityName": "Apple Inc.",
    "facts": {"us-gaap": {
        "Assets": {"label": "Assets", "units": {"USD": [
            {"end": "2024-09-28", "val": 364980000000, "accn": "A24", "fy": 2024, "fp": "FY",
             "form": "10-K", "filed": "2024-11-01"}]}},
    }},
}


def _stub_facts(monkeypatch, data=None, exc=None, seen=None):
    from backend import facts

    async def fake_fetch(ticker, user_agent, cache_dir, *, refresh=False, client=None, max_age_s=86400):
        if seen is not None:
            seen.update(ticker=ticker, ua=user_agent, cache_dir=cache_dir, refresh=refresh)
        if exc:
            raise exc
        return data

    monkeypatch.setattr(facts, "fetch_company_facts", fake_fetch)


def test_facts_lists_metrics_without_network(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "")
    _stub_facts(monkeypatch, exc=AssertionError("network used"))
    code, out = _run(capsys, "facts", "--metrics")
    assert code == 0 and out["metrics"]["revenue"][0] == "Revenues"


def test_facts_requires_user_agent(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "")
    code, out = _run(capsys, "facts", "AAPL", "total_assets")
    assert code == 1 and out["error"] == "missing_sec_user_agent"


def test_facts_returns_values_and_missing(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "Test Bot test@example.com")
    seen: dict = {}
    _stub_facts(monkeypatch, data=_FACTS_FIXTURE, seen=seen)
    code, out = _run(capsys, "facts", "aapl", "total_assets", "revenue", "--fy", "2024", "--refresh")
    assert code == 0
    assert out["ticker"] == "AAPL" and out["cik"] == 320193 and out["entity"] == "Apple Inc."
    assert out["form"] == "10-K"
    assert out["facts"][0]["values"][0]["value"] == 364980000000
    assert out["missing"] == ["revenue"]
    assert seen["ticker"] == "aapl" and seen["refresh"] is True and seen["ua"] == "Test Bot test@example.com"


def test_facts_unknown_ticker_is_json_error(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "Test Bot test@example.com")
    _stub_facts(monkeypatch, exc=ValueError("Ticker 'ZZZZ' not found in SEC EDGAR."))
    code, out = _run(capsys, "facts", "ZZZZ", "revenue")
    assert code == 1 and out["error"] == "unknown_ticker" and "ZZZZ" in out["message"]


def test_facts_stdout_is_one_json_doc(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "Test Bot test@example.com")

    async def noisy(*a, **k):
        print("library chatter")
        return _FACTS_FIXTURE

    from backend import facts
    monkeypatch.setattr(facts, "fetch_company_facts", noisy)
    code = cli.main(["facts", "AAPL", "total_assets"])
    json.loads(capsys.readouterr().out)  # raises if anything but one JSON doc
    assert code == 0


def test_facts_periods_zero_is_json_error(monkeypatch, capsys):
    monkeypatch.setenv("SEC_USER_AGENT", "Test Bot test@example.com")
    _stub_facts(monkeypatch, exc=AssertionError("network used"))
    code, out = _run(capsys, "facts", "AAPL", "revenue", "--periods", "0")
    assert code == 1 and out["error"] == "usage" and "periods" in out["message"]
