"""Find which parent passages of one collection contain a string (for GT labeling).

    python scripts/find_evidence.py COLLECTION PATTERN [--regex] [--chroma-path P]

Read-only. Matches on normalized text (see evals.retrieval_eval.normalize), so
snippets are shown lowercased; copy evidence strings as printed in the filing.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import chromadb  # noqa: E402

from evals.retrieval_eval import normalize  # noqa: E402


def find(chroma_path: str, collection: str, pattern: str, regex: bool = False) -> list[dict]:
    col = chromadb.PersistentClient(path=chroma_path).get_collection(collection)
    data = col.get(include=["documents", "metadatas"])
    rx = re.compile(pattern if regex else re.escape(normalize(pattern)), re.IGNORECASE)
    out: dict[str, dict] = {}
    for doc, meta in zip(data["documents"], data["metadatas"]):
        raw = meta.get("parent_text") or doc
        key = meta.get("parent_id") or raw
        if key in out:
            continue
        text = normalize(raw)
        matches = list(rx.finditer(text))
        if matches:
            out[key] = {
                "parent_id": key,
                "section_item": meta.get("section_item"),
                "count": len(matches),
                "snippets": [text[max(0, m.start() - 100) : m.end() + 100] for m in matches[:3]],
            }
    return list(out.values())


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("collection")
    p.add_argument("pattern")
    p.add_argument("--regex", action="store_true")
    p.add_argument("--chroma-path", default=str(ROOT / "chroma_db"))
    a = p.parse_args()
    hits = find(a.chroma_path, a.collection, a.pattern, a.regex)
    print(f"{len(hits)} parent(s)")
    for h in hits:
        print(f"\n[{h['parent_id']}] item={h['section_item']} count={h['count']}")
        for s in h["snippets"]:
            print(f"    …{s}…")
    return 0


if __name__ == "__main__":
    sys.exit(main())
