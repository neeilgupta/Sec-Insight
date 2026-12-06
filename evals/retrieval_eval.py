"""Retrieval eval: recall@k and MRR at the parent-passage level, no LLM.

A passage is relevant if its parent text contains one of the question's
``evidence`` strings (verbatim from the filing) after normalization.

    python evals/retrieval_eval.py check-labels [--gt FILE]
    python evals/retrieval_eval.py run --label openai --out FILE
    python evals/retrieval_eval.py run --label local --chroma-path DIR --out FILE
    python evals/retrieval_eval.py table FILE...
    python evals/retrieval_eval.py ranks --label openai --out FILE

Token cost (cutoffs tuned on one question set, reported on another):

    python evals/retrieval_eval.py dump --label openai --gt FILE --out CACHE
    python evals/retrieval_eval.py sweep --cache CACHE... --gt FILE --out FILE
    python evals/retrieval_eval.py report --cache CACHE... --gt FILE --tune FILE --out FILE

``backend`` is imported lazily: SEC_INSIGHT_CHROMA_PATH is read at import time,
so it has to be set first.
"""

from __future__ import annotations

import argparse
import datetime
import itertools
import json
import math
import os
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO_CHROMA = ROOT / "chroma_db"
GROUND_TRUTH = ROOT / "evals" / "ground_truth.json"

# arm -> (hybrid_search mode, cross-encoder rerank). "hybrid+rerank" is the CLI path.
ARMS: dict[str, tuple[str, bool]] = {
    "bm25": ("bm25", False),
    "vector": ("vector", False),
    "hybrid": ("hybrid", False),
    "vector+rerank": ("vector", True),
    "hybrid+rerank": ("hybrid", True),
}
RERANK_POOL = 50  # the CLI's candidate pool for k <= 25
PLAIN_POOL = 50  # children fetched so that k distinct parents survive dedup
KS = (1, 3, 5, 10)

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', " ": " "})


def normalize(s: str) -> str:
    return " ".join(s.translate(_QUOTES).lower().split())


def is_relevant(passage_text: str, evidence: list[str]) -> bool:
    text = normalize(passage_text)
    return any(normalize(e) in text for e in evidence)


def first_relevant_rank(passages: list[str], evidence: list[str]) -> int | None:
    for rank, text in enumerate(passages, 1):
        if is_relevant(text, evidence):
            return rank
    return None


def first_relevant_child_rank(hits: list[dict], evidence: list[str]) -> int | None:
    """Rank of the first child hit whose parent passage is relevant."""
    return first_relevant_rank(
        [h["metadata"].get("parent_text") or h["text"] for h in hits], evidence
    )


def child_ranks(questions, search_fn, n: int = 300) -> list[dict]:
    """Per question, where the first relevant child sits in each candidate list."""
    rows = []
    for q in questions:
        row = {"id": q["id"]}
        for name, mode in (("bm25", "bm25"), ("vector", "vector"), ("fused", "hybrid")):
            # the fused list holds up to n ids from each retriever
            top_k = 2 * n if mode == "hybrid" else n
            hits = search_fn(q["question"], q["collection"], top_k=top_k, mode=mode, n_candidates=n)
            row[name] = first_relevant_child_rank(hits, q["evidence"])
        rows.append(row)
    return rows


def summarize(ranks: list[int | None], ks: tuple[int, ...] = KS) -> dict:
    n = len(ranks)
    out: dict = {"n": n}
    for k in ks:
        out[f"recall@{k}"] = sum(r is not None and r <= k for r in ranks) / n
    out["mrr@10"] = sum(1 / r for r in ranks if r is not None and r <= 10) / n
    return out


def bootstrap_ci(hits: list, n_resamples: int = 2000, seed: int = 0) -> tuple[float, float]:
    """95% percentile bootstrap interval for the mean of ``hits``."""
    rng = random.Random(seed)
    n = len(hits)
    means = sorted(sum(rng.choices(hits, k=n)) / n for _ in range(n_resamples))
    return float(means[int(0.025 * n_resamples)]), float(means[int(0.975 * n_resamples) - 1])


def retrieve(question, collection, arm, k=10, search_fn=None, rerank_fn=None, pool=RERANK_POOL) -> dict:
    """Top-k distinct parent passages for one arm.

    Returns ``{"passages": [...], "pool": [...] | None}``; ``pool`` holds the
    text of every candidate parent the reranker saw (its recall ceiling).
    """
    from backend.retrieval.passages import distinct_parents

    mode, use_rerank = ARMS[arm]
    if search_fn is None:
        from backend.retrieval.hybrid_search import hybrid_search as search_fn
    candidates = search_fn(
        question, collection, top_k=pool if use_rerank else PLAIN_POOL, mode=mode
    )
    # BM25 can legitimately match nothing; the other modes can't on a real index.
    if not candidates and mode != "bm25":
        raise RuntimeError(f"No candidates from collection {collection!r}; is it indexed?")

    seen = None
    if use_rerank:
        if rerank_fn is None:
            from backend.retrieval.reranker import rerank as rerank_fn
        ranked = rerank_fn(question, candidates, collection, top_k=len(candidates))
        seen = [h["text"] for h in distinct_parents(ranked, len(ranked))]
    else:
        ranked = [{**c, "text": c["metadata"].get("parent_text") or c["text"]} for c in candidates]
    return {"passages": distinct_parents(ranked, k), "pool": seen}


def run(questions, arms, k=10, search_fn=None, rerank_fn=None, pool=RERANK_POOL) -> dict:
    rows = []
    for arm in arms:
        for q in questions:
            out = retrieve(q["question"], q["collection"], arm, k, search_fn, rerank_fn, pool)
            seen = out["pool"]
            rows.append(
                {
                    "id": q["id"],
                    "arm": arm,
                    "rank": first_relevant_rank([p["text"] for p in out["passages"]], q["evidence"]),
                    "pool_hit": None if seen is None else any(is_relevant(t, q["evidence"]) for t in seen),
                    "top3": [
                        [p["metadata"].get("section_item"), p.get("rerank_score")]
                        for p in out["passages"][:3]
                    ],
                }
            )
    summaries = {}
    for arm in arms:
        mine = [r for r in rows if r["arm"] == arm]
        ranks = [r["rank"] for r in mine]
        s = summarize(ranks)
        for kk in KS:
            s[f"recall@{kk}_ci"] = list(bootstrap_ci([int(r is not None and r <= kk) for r in ranks]))
        pools = [r["pool_hit"] for r in mine if r["pool_hit"] is not None]
        s["pool_hit"] = sum(pools) / len(pools) if pools else None
        summaries[arm] = s
    return {"rows": rows, "summaries": summaries}


def paired(rows, arm_a: str, arm_b: str, k: int = 5) -> dict:
    """Per-question wins/losses of ``arm_a`` over ``arm_b`` on hit@k."""
    hit = {(r["id"], r["arm"]): r["rank"] is not None and r["rank"] <= k for r in rows}
    diffs = [int(hit[i, arm_a]) - int(hit[i, arm_b]) for i, arm in hit if arm == arm_a]
    return {"wins": diffs.count(1), "losses": diffs.count(-1), "ties": diffs.count(0)}


def render_table(results_files: list[str]) -> str:
    lines = [
        "| Embedder | Arm | R@1 | R@3 | R@5 (95% CI) | R@10 | MRR@10 | Pool hit |",
        "|---|---|---|---|---|---|---|---|",
    ]
    bm25_done = False
    for path in results_files:
        data = json.loads(Path(path).read_text())
        for arm, s in data["summaries"].items():
            label = data["label"]
            if arm == "bm25":  # no embeddings involved
                if bm25_done:
                    continue
                bm25_done, label = True, "none"
            lo, hi = s["recall@5_ci"]
            pool = "—" if s["pool_hit"] is None else f"{s['pool_hit']:.0%}"
            lines.append(
                f"| {label} | {arm} | {s['recall@1']:.0%} | {s['recall@3']:.0%} "
                f"| {s['recall@5']:.0%} [{lo * 100:.0f}–{hi * 100:.0f}] | {s['recall@10']:.0%} "
                f"| {s['mrr@10']:.3f} | {pool} |"
            )
    return "\n".join(lines)


def check_labels(questions, texts_for, children_for=None) -> list[dict]:
    """Per question: how many parents are relevant, and which strings hit none.

    ``texts_for(collection)`` returns that collection's parent texts. With ``children_for``
    (child chunk texts), each row also carries ``child_count``: child chunks matching evidence.
    """
    cache: dict[str, list[str]] = {}
    kid_cache: dict[str, list[str]] = {}
    report = []
    for q in questions:
        name = q["collection"]
        if name not in cache:
            cache[name] = [normalize(t) for t in set(texts_for(name))]
        needles = {e: normalize(e) for e in q["evidence"]}
        row = {
            "id": q["id"],
            "parents": sum(any(n in t for n in needles.values()) for t in cache[name]),
            "missing": [e for e, n in needles.items() if not any(n in t for t in cache[name])],
        }
        if children_for is not None:
            if name not in kid_cache:
                kid_cache[name] = [normalize(t) for t in children_for(name)]
            row["child_count"] = sum(any(n in t for n in needles.values()) for t in kid_cache[name])
        report.append(row)
    return report


def resolve_chroma_path(label: str, chroma_path: str | None) -> str:
    path = chroma_path or str(REPO_CHROMA)
    if label == "local" and os.path.realpath(path) == os.path.realpath(REPO_CHROMA):
        sys.exit("The local arm needs a scratch index: pass --chroma-path (never the repo chroma_db).")
    return path


def recorded_path(path: str) -> str:
    """The index path as written to results files: no machine-specific parents."""
    if os.path.realpath(path) == os.path.realpath(REPO_CHROMA):
        return "./chroma_db"
    return f"<scratch>/{Path(path).name}"


# ---------------------------------------------------------------------------
# Token cost: sweep output cutoffs over cached rerank results
# ---------------------------------------------------------------------------

GRID = {
    "k": (1, 2, 3, 4, 5, 6, 8, 10, 12),
    "text": ("parent", "child"),
    "max_gap": (None, 2, 3, 4, 6, 8),
    "min_score": (None, 0, -2),
    "max_chars": (None, 4000, 8000, 12000, 16000, 20000, 24000),
}
BASELINE = {"k": 8, "text": "parent", "max_gap": None, "min_score": None, "max_chars": None}
MAX_LOST = 1  # tuning questions a config may lose against BASELINE


def default_grid() -> list[dict]:
    return [dict(zip(GRID, values)) for values in itertools.product(*GRID.values())]


def dump(questions, search_fn, rerank_fn) -> dict:
    """Every reranked candidate per question, from the CLI's candidate pool."""
    out = {}
    for q in questions:
        candidates = search_fn(q["question"], q["collection"], top_k=RERANK_POOL)
        if not candidates:
            raise RuntimeError(f"No candidates from collection {q['collection']!r}; is it indexed?")
        ranked = rerank_fn(q["question"], candidates, q["collection"], top_k=len(candidates))
        out[q["id"]] = [
            {
                "chunk_id": h["chunk_id"],
                "parent_id": h["metadata"].get("parent_id"),
                "child_text": h["child_text"],
                "text": h["text"],
                "rerank_score": h["rerank_score"],
            }
            for h in ranked
        ]
    return out


def sweep(cache, questions, grid, count_tokens=None) -> list[dict]:
    """One row per config: which questions it answers and how much text it returns."""
    from backend.retrieval.passages import select_passages

    relevant: dict[tuple[str, str], bool] = {}
    tokens: dict[str, int] = {}
    pools = {
        q["id"]: [
            {**c, "metadata": {"parent_id": c["parent_id"]}} for c in cache["questions"][q["id"]]
        ]
        for q in questions
    }
    rows = []
    for config in grid:
        hits, chars, toks = [], [], []
        cut = {key: v for key, v in config.items() if key != "k"}
        for q in questions:
            kept, _ = select_passages(pools[q["id"]], config["k"], **cut)
            texts = [h["text"] for h in kept]
            hit = False
            for t in texts:
                if (q["id"], t) not in relevant:
                    relevant[q["id"], t] = is_relevant(t, q["evidence"])
                hit = hit or relevant[q["id"], t]
            hits.append(hit)
            chars.append(sum(map(len, texts)))
            if count_tokens:
                for t in texts:
                    if t not in tokens:
                        tokens[t] = count_tokens(t)
                toks.append(sum(tokens[t] for t in texts))
        ordered = sorted(chars)
        row = {
            "config": config,
            "hits": hits,
            "hit_rate": sum(hits) / len(hits),
            "chars": chars,
            "mean_chars": sum(chars) / len(chars),
            "p90_chars": ordered[math.ceil(0.9 * len(ordered)) - 1],  # nearest rank
            "max_chars_returned": ordered[-1],
        }
        if count_tokens:
            row["mean_tokens"] = sum(toks) / len(toks)
        rows.append(row)
    return rows


def _active_knobs(config: dict) -> int:
    cutoffs = sum(config[key] is not None for key in ("max_gap", "min_score", "max_chars"))
    return cutoffs + (config["text"] != "parent")


def combine(rows_by_label: dict[str, list[dict]]) -> list[dict]:
    """Per config, across embedders: questions lost vs BASELINE, mean chars and hit rate."""
    out = []
    n = len(rows_by_label)
    bases = {
        label: next(r for r in rows if r["config"] == BASELINE)
        for label, rows in rows_by_label.items()
    }
    for group in zip(*rows_by_label.values()):
        by_label = dict(zip(rows_by_label, group))
        out.append(
            {
                "config": group[0]["config"],
                "lost": {
                    label: sum(b and not h for b, h in zip(bases[label]["hits"], r["hits"]))
                    for label, r in by_label.items()
                },
                "mean_chars": sum(r["mean_chars"] for r in group) / n,
                "hit_rate": sum(r["hit_rate"] for r in group) / n,
            }
        )
    return out


def choose(rows_by_label: dict[str, list[dict]], parent_only: bool = False) -> dict:
    """The selection rule: cheapest config losing at most MAX_LOST on every embedder.

    Ties go to fewer active knobs, then the smaller k. ``parent_only`` skips child-text configs.
    """
    ok = [
        p
        for p in combine(rows_by_label)
        if max(p["lost"].values()) <= MAX_LOST and not (parent_only and p["config"]["text"] != "parent")
    ]
    return min(ok, key=lambda p: (p["mean_chars"], _active_knobs(p["config"]), p["config"]["k"]))


def picks(rows_by_label: dict[str, list[dict]]) -> dict[str, dict]:
    """Two tune picks: ``chosen`` (best overall) and ``chosen_parent`` (best parent-only)."""
    return {"chosen": choose(rows_by_label), "chosen_parent": choose(rows_by_label, parent_only=True)}


def ship_decision(results: dict[str, dict[str, dict]]) -> dict:
    """Held-out verdict. ``results[pick][label]`` is a ``compare`` output.

    A pick passes if it loses at most MAX_LOST questions on every embedder. The cheaper passing
    pick (mean chars across embedders) ships; if none passes, ``ship`` is None.
    """
    passes = {
        pick: all(len(r["lost_ids"]) <= MAX_LOST for r in by_label.values())
        for pick, by_label in results.items()
    }
    mean_chars = {
        pick: sum(r["chosen"]["mean_chars"] for r in by_label.values()) / len(by_label)
        for pick, by_label in results.items()
    }
    passing = [pick for pick in results if passes[pick]]
    ship = min(passing, key=lambda pick: mean_chars[pick]) if passing else None
    return {"passes": passes, "mean_chars": mean_chars, "ship": ship}


def pareto(points: list[dict]) -> list[dict]:
    """Points no cheaper point matches on hit rate, cheapest first."""
    out: list[dict] = []
    for p in sorted(points, key=lambda p: (p["mean_chars"], -p["hit_rate"])):
        if not out or p["hit_rate"] > out[-1]["hit_rate"]:
            out.append(p)
    return out


def compare(cache, questions, config, count_tokens=None) -> dict:
    """BASELINE vs one config on one question set."""
    base, new = sweep(cache, questions, [BASELINE, config], count_tokens)
    for row in (base, new):
        row["hit_rate_ci"] = list(bootstrap_ci([int(h) for h in row["hits"]]))
    ids = [q["id"] for q in questions]
    rows = [
        {"id": i, "arm": arm, "rank": 1 if hit else None}
        for arm, row in (("chosen", new), ("baseline", base))
        for i, hit in zip(ids, row["hits"])
    ]
    return {
        "baseline": base,
        "chosen": new,
        "paired": paired(rows, "chosen", "baseline"),
        "lost_ids": [i for i, b, h in zip(ids, base["hits"], new["hits"]) if b and not h],
    }


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _use_index(path: str) -> None:
    os.environ["SEC_INSIGHT_CHROMA_PATH"] = path
    os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    sys.path.insert(0, str(ROOT))


def _cmd_check_labels(args) -> int:
    _use_index(args.chroma_path or str(REPO_CHROMA))
    from backend import catalog

    def texts_for(name):
        metas = catalog._client().get_collection(name=name).get(include=["metadatas", "documents"])
        return [m.get("parent_text") or d for m, d in zip(metas["metadatas"], metas["documents"])]

    def children_for(name):
        return catalog._client().get_collection(name=name).get(include=["documents"])["documents"]

    report = check_labels(
        json.loads(Path(args.gt).read_text()), texts_for, children_for if args.children else None
    )
    for r in report:
        extra = f"  MISSING {r['missing']}" if r["missing"] else ""
        kids = f"  children={r['child_count']}" if "child_count" in r else ""
        print(f"{r['id']}  parents={r['parents']}{kids}{extra}")
    bad = any(r["missing"] or r.get("child_count") == 0 for r in report)
    return 1 if bad else 0


def _git_info() -> dict:
    git = lambda *a: subprocess.check_output(["git", *a], cwd=ROOT, text=True).strip()  # noqa: E731
    return {
        "git_sha": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain", "--untracked-files=no")),
    }


def _wrong_embedders(names, label) -> tuple[dict, dict]:
    from backend import catalog
    from backend.embeddings import embedder_for_collection

    embedders = {}
    for name in names:
        emb = embedder_for_collection(catalog._client().get_collection(name=name))
        embedders[name] = {"embedder": emb.name, "model": emb.model}
    return embedders, {n: e["embedder"] for n, e in embedders.items() if e["embedder"] != label}


def _cmd_run(args) -> int:
    path = resolve_chroma_path(args.label, args.chroma_path)
    _use_index(path)

    questions = json.loads(Path(args.gt).read_text())
    embedders, wrong = _wrong_embedders(sorted({q["collection"] for q in questions}), args.label)
    if wrong:
        sys.exit(f"--label {args.label} but these collections differ: {wrong}")

    out = run(questions, args.arms, pool=args.pool)
    result = {
        "date": datetime.date.today().isoformat(),
        **_git_info(),
        "label": args.label,
        "gt": Path(args.gt).name,
        "pool": args.pool,
        "chroma_path": recorded_path(path),
        "collections": embedders,
        **out,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=1) + "\n")
    print(render_table([args.out]))
    return 0


def _cmd_dump(args) -> int:
    path = resolve_chroma_path(args.label, args.chroma_path)
    _use_index(path)
    from backend.retrieval.hybrid_search import hybrid_search
    from backend.retrieval.reranker import rerank

    questions = json.loads(Path(args.gt).read_text())
    _, wrong = _wrong_embedders(sorted({q["collection"] for q in questions}), args.label)
    if wrong:
        sys.exit(f"--label {args.label} but these collections differ: {wrong}")
    cache = {
        "label": args.label,
        "gt": Path(args.gt).name,
        "chroma_path": recorded_path(path),
        **_git_info(),
        "questions": dump(questions, hybrid_search, rerank),
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(cache))
    print(f"{len(cache['questions'])} questions -> {args.out}")
    return 0


def _cmd_ranks(args) -> int:
    path = resolve_chroma_path(args.label, args.chroma_path)
    _use_index(path)
    from backend.retrieval.hybrid_search import hybrid_search

    questions = json.loads(Path(args.gt).read_text())
    _, wrong = _wrong_embedders(sorted({q["collection"] for q in questions}), args.label)
    if wrong:
        sys.exit(f"--label {args.label} but these collections differ: {wrong}")
    rows = child_ranks(questions, hybrid_search, args.depth)
    _write_result(
        args.out,
        {
            "date": datetime.date.today().isoformat(),
            **_git_info(),
            "label": args.label,
            "gt": Path(args.gt).name,
            "chroma_path": recorded_path(path),
            "depth": args.depth,
            "rows": rows,
        },
    )
    for r in rows:
        print(json.dumps(r))
    return 0


def _load_caches(paths, gt) -> dict[str, dict]:
    caches = {}
    for path in paths:
        cache = json.loads(Path(path).read_text())
        if cache["gt"] != Path(gt).name:
            sys.exit(f"{path} was dumped from {cache['gt']}, not {Path(gt).name}")
        caches[cache["label"]] = cache
    return caches


def _token_counter():
    import tiktoken

    encoding = tiktoken.get_encoding("o200k_base")
    return lambda text: len(encoding.encode(text, disallowed_special=()))


def _result_header(gt, caches) -> dict:
    sys.path.insert(0, str(ROOT))
    return {
        "date": datetime.date.today().isoformat(),
        **_git_info(),
        "gt": Path(gt).name,
        "n": len(json.loads(Path(gt).read_text())),
        "dumps": {
            label: {k: c[k] for k in ("git_sha", "git_dirty", "chroma_path")}
            for label, c in caches.items()
        },
    }


def _write_result(path, result) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(result, indent=1) + "\n")


def _cmd_sweep(args) -> int:
    caches = _load_caches(args.cache, args.gt)
    header = _result_header(args.gt, caches)
    questions = json.loads(Path(args.gt).read_text())
    rows = {label: sweep(c, questions, default_grid()) for label, c in caches.items()}
    chosen_picks = picks(rows)
    count = _token_counter()
    detail = {
        pick: {
            label: compare(c, questions, chosen["config"], count) for label, c in caches.items()
        }
        for pick, chosen in chosen_picks.items()
    }
    frontier = pareto(combine(rows))
    _write_result(
        args.out,
        {**header, "max_lost": MAX_LOST, **chosen_picks, "detail": detail, "pareto": frontier},
    )
    print(json.dumps(chosen_picks))
    return 0


def _cmd_report(args) -> int:
    caches = _load_caches(args.cache, args.gt)
    header = _result_header(args.gt, caches)
    questions = json.loads(Path(args.gt).read_text())
    tune = json.loads(Path(args.tune).read_text())
    configs = {pick: tune[pick]["config"] for pick in ("chosen", "chosen_parent")}
    count = _token_counter()
    results = {
        pick: {label: compare(c, questions, config, count) for label, c in caches.items()}
        for pick, config in configs.items()
    }
    decision = ship_decision(results)
    _write_result(args.out, {**header, "configs": configs, "results": results, "decision": decision})
    for pick, by_label in results.items():
        print(f"== {pick} {configs[pick]}")
        for label, r in by_label.items():
            for name in ("baseline", "chosen"):
                row = r[name]
                lo, hi = row["hit_rate_ci"]
                print(
                    f"{label:7} {name:8} hit {row['hit_rate']:.0%} [{lo * 100:.0f}-{hi * 100:.0f}]  "
                    f"chars mean {row['mean_chars']:.0f} p90 {row['p90_chars']} "
                    f"max {row['max_chars_returned']}  tokens {row['mean_tokens']:.0f}"
                )
            print(f"{label:7} {r['paired']} lost={r['lost_ids']}")
    print(f"ship: {decision['ship']}  passes={decision['passes']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check-labels")
    c.add_argument("--chroma-path")
    c.add_argument("--gt", default=str(GROUND_TRUTH))
    c.add_argument("--children", action="store_true", help="also count matching child chunks")
    c.set_defaults(func=_cmd_check_labels)
    r = sub.add_parser("run")
    r.add_argument("--label", required=True, choices=["openai", "local"])
    r.add_argument("--chroma-path")
    r.add_argument("--arms", nargs="+", choices=list(ARMS), default=list(ARMS))
    r.add_argument("--out", required=True)
    r.add_argument("--gt", default=str(GROUND_TRUTH))
    r.add_argument("--pool", type=int, default=RERANK_POOL, help="children the reranker sees")
    r.set_defaults(func=_cmd_run)
    d = sub.add_parser("dump", help="cache reranked candidates (holds filing text: keep in scratch)")
    d.add_argument("--label", required=True, choices=["openai", "local"])
    d.add_argument("--chroma-path")
    d.add_argument("--gt", default=str(GROUND_TRUTH))
    d.add_argument("--out", required=True)
    d.set_defaults(func=_cmd_dump)
    for name, func in (("sweep", _cmd_sweep), ("report", _cmd_report)):
        s = sub.add_parser(name)
        s.add_argument("--cache", nargs="+", required=True)
        s.add_argument("--gt", required=True)
        s.add_argument("--out", required=True)
        if name == "report":
            s.add_argument("--tune", required=True, help="sweep result holding the chosen config")
        s.set_defaults(func=func)
    k = sub.add_parser("ranks", help="rank of the first relevant child per retriever")
    k.add_argument("--label", required=True, choices=["openai", "local"])
    k.add_argument("--chroma-path")
    k.add_argument("--gt", default=str(GROUND_TRUTH))
    k.add_argument("--depth", type=int, default=300)
    k.add_argument("--out", required=True)
    k.set_defaults(func=_cmd_ranks)
    t = sub.add_parser("table")
    t.add_argument("files", nargs="+")
    t.set_defaults(func=lambda a: print(render_table(a.files)) or 0)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
