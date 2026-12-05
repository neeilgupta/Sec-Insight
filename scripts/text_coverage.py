"""
How much of a filing's visible text survives parsing. Compares the parser's
element text with the text of the raw HTML. Never touches Chroma.

Usage (from the project root):
    python scripts/text_coverage.py PATH_TO_HTML

Prints one JSON document to stdout. Logs go to stderr.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import sys
from importlib.metadata import version
from pathlib import Path

from bs4 import BeautifulSoup

# Ensure project root is on the path when running as a script
sys.path.insert(0, str(Path(__file__).parent.parent))

_HIDDEN = re.compile(r"display\s*:\s*none", re.IGNORECASE)
_MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)? (?:million|billion|trillion)\b")


def visible_text(html: str) -> str:
    """Text of the HTML without the inline-XBRL header and display:none elements."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all("ix:header") + soup.find_all(style=_HIDDEN):
        tag.extract()
    # no separator: inline XBRL tags split numbers and words mid-token
    return soup.get_text()


def _chars(text: str) -> int:
    return len("".join(text.split()))


def coverage(element_texts: list[str], visible: str) -> float:
    """Non-whitespace characters in the elements over those visible in the HTML."""
    total = _chars(visible)
    return round(sum(map(_chars, element_texts)) / total, 4) if total else 0.0


def _collapse(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def money_amounts(text: str) -> set[str]:
    return set(_MONEY.findall(_collapse(text)))


def money_found(amounts: set[str], element_texts: list[str]) -> tuple[int, int]:
    parsed = _collapse(" ".join(element_texts))
    return sum(amount in parsed for amount in amounts), len(amounts)


def main(path: str | None = None) -> None:
    if path is None:
        ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
        ap.add_argument("path", help="local HTML filing")
        path = ap.parse_args().path

    with contextlib.redirect_stdout(sys.stderr):
        # imported here so the pure helpers don't need unstructured
        from backend.ingestion.parser import parse_filing

        element_texts = [el.text for el in asyncio.run(parse_filing(path, ""))]
        visible = visible_text(Path(path).read_text(encoding="utf-8", errors="replace"))
        found, total = money_found(money_amounts(visible), element_texts)
        report = {
            "unstructured_version": version("unstructured"),
            "visible_chars": _chars(visible),
            "element_chars": sum(map(_chars, element_texts)),
            "coverage": coverage(element_texts, visible),
            "money_found": found,
            "money_total": total,
        }

    print(json.dumps(report))


if __name__ == "__main__":
    main()
