"""Facts eval: exact reported financials (SEC XBRL) vs text retrieval of the same number.

For each question in evals/facts_questions.json (labels read off the filing text, never the API):
- facts arm: select_facts(companyfacts, metric, fy=fy, periods=1) must equal expected_value exactly
  (EPS to the cent). Misses are tagged no_tag / wrong_value / wrong_period.
- text arm: the CLI search path (k=4 distinct parents) on the eval index; a hit means a returned
  passage contains the `evidence` string. This measures whether retrieval surfaces the number,
  not whether an agent then reads the right one.

    SEC_INSIGHT_FACTS_CACHE=<scratch>/fc python evals/facts_eval.py run --split tune --out FILE [--no-text]
    python evals/facts_eval.py table FILE...
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.facts import select_facts  # noqa: E402
from evals.retrieval_eval import _git_info, _use_index, is_relevant  # noqa: E402

QUESTIONS = ROOT / "evals" / "facts_questions.json"
TEXT_K = 4


def values_match(value, expected, metric: str) -> bool:
    if value is None:
        return False
    if metric.startswith("eps"):
        return round(value, 2) == round(expected, 2)
    return value == expected


def score_question(q: dict, companyfacts: dict) -> dict:
    metric, expected = q["metric"], q["expected_value"]
    sel = select_facts(companyfacts, metric, fy=q["fy"], periods=1)
    top = sel["values"][0] if sel else None
    value = top["value"] if top else None
    exact = values_match(value, expected, metric)
    reason = None
    if not exact:
        any_period = select_facts(companyfacts, metric, periods=50)
        elsewhere = any_period and any(values_match(v["value"], expected, metric) for v in any_period["values"])
        if elsewhere:
            reason = "wrong_period"
        else:
            reason = "wrong_value" if top else "no_tag"
    return {
        "exact": exact,
        "tag": top["tag"] if top else None,
        "accn": top["accn"] if top else None,
        "value": value,
        "miss_reason": reason,
    }


def select_split(questions: list[dict], split: str) -> list[dict]:
    return list(questions) if split == "all" else [q for q in questions if q["split"] == split]


def run(questions: list[dict], fetch, text_search=None) -> dict:
    """fetch(ticker) -> companyfacts; text_search(question_dict) -> list of passage texts (or None to skip)."""
    cache: dict[str, dict] = {}
    records = []
    for q in questions:
        data = cache.setdefault(q["ticker"], fetch(q["ticker"]))
        rec = {k: q[k] for k in ("id", "ticker", "collection", "fy", "metric", "expected_value", "scale", "evidence")}
        rec["facts"] = score_question(q, data)
        if text_search is None:
            rec["text"] = None
        else:
            passages = text_search(q)
            rec["text"] = {"hit": is_relevant_any(passages, q["evidence"]), "passages": len(passages)}
        records.append(rec)
    return {"records": records}


def is_relevant_any(passages: list[str], evidence: str) -> bool:
    return any(is_relevant(p, [evidence]) for p in passages)


def summarize(records: list[dict]) -> dict:
    out: dict[str, dict] = {}
    for r in records:
        m = out.setdefault(r["metric"], {"n": 0, "facts_exact": 0, "text_hit": 0})
        m["n"] += 1
        m["facts_exact"] += bool(r["facts"]["exact"])
        m["text_hit"] += bool(r["text"] and r["text"]["hit"])
    return out


def render_table(paths: list[str]) -> str:
    lines = []
    for p in paths:
        res = json.loads(Path(p).read_text())
        has_text = any(r["text"] for r in res["records"])
        lines.append(f"{Path(p).name}  split={res.get('split')} date={res.get('date')} sha={str(res.get('git_sha'))[:7]}")
        lines.append(f"{'metric':<22}{'n':>3}  {'facts exact':>12}  {'text hit':>10}")
        by = summarize(res["records"])
        total = {"n": 0, "facts_exact": 0, "text_hit": 0}
        for metric, m in sorted(by.items()):
            for k in total:
                total[k] += m[k]
            lines.append(_row(metric, m, has_text))
        lines.append(_row("ALL", total, has_text))
        lines.append("")
    return "\n".join(lines)


def _row(name: str, m: dict, has_text: bool) -> str:
    n = m["n"]
    pct = lambda x: f"{x}/{n} {100 * x // n:>3}%"  # noqa: E731
    text = pct(m["text_hit"]) if has_text else "-"
    return f"{name:<22}{n:>3}  {pct(m['facts_exact']):>12}  {text:>10}"


def _cmd_run(args) -> int:
    questions = select_split(json.loads(Path(args.questions).read_text()), args.split)
    if not os.environ.get("SEC_INSIGHT_FACTS_CACHE"):
        sys.exit("Set SEC_INSIGHT_FACTS_CACHE to a scratch dir (experiments never use ~/.sec-insight).")
    _use_index(args.chroma_path)  # read-only text arm; default is the repo eval index
    from backend import cli, config, facts

    ua = os.environ.get("SEC_USER_AGENT", "").strip()
    if not ua:
        sys.exit("SEC_USER_AGENT is not set.")

    def fetch(ticker: str) -> dict:
        return asyncio.run(facts.fetch_company_facts(ticker, ua, config.FACTS_CACHE_PATH))

    text_search = None
    if not args.no_text:

        def text_search(q: dict) -> list[str]:
            ns = argparse.Namespace(ticker=q["ticker"], form="10-K", question=q["question"], k=TEXT_K,
                                    text="parent", min_score=None, max_gap=None, max_chars=None,
                                    collection=q["collection"])
            payload, _ = cli.cmd_search(ns)
            return [r["text"] for r in payload.get("results", [])]

    result = {
        "date": datetime.date.today().isoformat(),
        **_git_info(),
        "split": args.split,
        "questions": Path(args.questions).name,
        "text_arm": not args.no_text,
        "text_k": TEXT_K,
        "facts_cache": "scratch",
        **run(questions, fetch, text_search),
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=1) + "\n")
    print(render_table([args.out]))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("run")
    pr.add_argument("--split", choices=["tune", "test", "all"], required=True)
    pr.add_argument("--out", required=True)
    pr.add_argument("--questions", default=str(QUESTIONS))
    pr.add_argument("--no-text", action="store_true")
    pr.add_argument("--chroma-path", default=str(ROOT / "chroma_db"), help="Index for the text arm (default ./chroma_db)")
    pr.set_defaults(func=_cmd_run)
    pt = sub.add_parser("table")
    pt.add_argument("paths", nargs="+")
    pt.set_defaults(func=lambda a: print(render_table(a.paths)) or 0)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
