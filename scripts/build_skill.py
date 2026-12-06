"""
Assemble the self-contained agent-skill bundle.

    python scripts/build_skill.py            # -> dist/sec-insight/ and dist/sec-insight.zip

The bundle = skill/ (SKILL.md, scripts/, requirements.txt) + only the backend
modules the CLI needs. The web app (backend/api), evals, tests and frontend are
left out. The script fails if anything bundled imports a module that wasn't
bundled, so a stale file list can't ship a broken skill.
"""

from __future__ import annotations

import ast
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_SRC = ROOT / "skill"
DIST = ROOT / "dist"
NAME = "sec-insight"

BACKEND_FILES = [
    "backend/__init__.py",
    "backend/config.py",
    "backend/embeddings.py",
    "backend/catalog.py",
    "backend/facts.py",
    "backend/cli.py",
    "backend/ingestion/__init__.py",
    "backend/ingestion/chunker.py",
    "backend/ingestion/edgar_fetcher.py",
    "backend/ingestion/indexer.py",
    "backend/ingestion/parser.py",
    "backend/ingestion/pipeline.py",
    "backend/retrieval/__init__.py",
    "backend/retrieval/hybrid_search.py",
    "backend/retrieval/passages.py",
    "backend/retrieval/reranker.py",
]


def _backend_imports(path: Path) -> set[str]:
    """Absolute ``backend.*`` modules imported by a source file."""
    mods: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("backend"):
            mods.add(node.module)
            mods.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            mods.update(a.name for a in node.names if a.name.startswith("backend"))
    return mods


def _check_closed(out: Path) -> None:
    missing = []
    for py in out.rglob("*.py"):
        for mod in _backend_imports(py):
            rel = Path(*mod.split("."))
            if not ((out / rel).with_suffix(".py").exists() or (out / rel / "__init__.py").exists()):
                # `from backend import config` yields "backend.config" — a module;
                # `from backend.x import name` yields "backend.x.name" — a symbol.
                parent = Path(*mod.split(".")[:-1])
                if not (out / parent).with_suffix(".py").exists():
                    missing.append(f"{py.relative_to(out)} imports {mod}")
    if missing:
        sys.exit("bundle is missing modules:\n  " + "\n  ".join(missing))


def build() -> Path:
    out = DIST / NAME
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SKILL_SRC, out, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))

    for rel in BACKEND_FILES:
        src = ROOT / rel
        if not src.exists():  # ingestion/ has no __init__.py today: namespace pkg
            continue
        dst = out / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    _check_closed(out)

    archive = DIST / f"{NAME}.zip"
    archive.unlink(missing_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(out.rglob("*")):
            if f.is_file():
                info = zipfile.ZipInfo.from_file(f, arcname=f"{NAME}/{f.relative_to(out)}")
                with open(f, "rb") as fh:
                    zf.writestr(info, fh.read(), zipfile.ZIP_DEFLATED)  # keeps +x bits
    return archive


if __name__ == "__main__":
    path = build()
    files = sum(1 for f in (DIST / NAME).rglob("*") if f.is_file())
    print(f"Built {DIST / NAME} ({files} files) and {path} ({path.stat().st_size // 1024} KB)")
