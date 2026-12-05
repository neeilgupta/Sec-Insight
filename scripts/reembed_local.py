"""Copy collections into a scratch index, re-embedded with the local model.

    python scripts/reembed_local.py --dst DIR --collections NAME [NAME ...]

Chunk ids, text and metadata are copied unchanged, so only the embeddings
differ between the two indexes. The source is only read.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("ANONYMIZED_TELEMETRY", "False")

import chromadb  # noqa: E402

from backend.embeddings import collection_metadata, get_embedder  # noqa: E402

REPO_CHROMA = ROOT / "chroma_db"
BATCH = 256


def reembed(src: str, dst: str, collections: list[str]) -> dict[str, int]:
    """Returns {collection name: chunks written to ``dst``}."""
    if os.path.realpath(dst) == os.path.realpath(src):
        raise ValueError("--dst is the source index")
    if os.path.realpath(dst) == os.path.realpath(REPO_CHROMA):
        raise ValueError("--dst is the repo chroma_db (the eval index)")

    source = chromadb.PersistentClient(path=src)
    target = chromadb.PersistentClient(path=dst)
    embedder = get_embedder("local")
    counts = {}
    for name in collections:
        data = source.get_collection(name).get(include=["documents", "metadatas"])
        if name in [c.name for c in target.list_collections()]:
            target.delete_collection(name)
        col = target.create_collection(name, metadata=collection_metadata(embedder))
        for i in range(0, len(data["ids"]), BATCH):
            docs = data["documents"][i : i + BATCH]
            col.upsert(
                ids=data["ids"][i : i + BATCH],
                documents=docs,
                metadatas=data["metadatas"][i : i + BATCH],
                embeddings=embedder.embed_documents(docs),
            )
        counts[name] = col.count()
        print(f"{name}: {counts[name]} chunks", file=sys.stderr, flush=True)
    return counts


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--src", default=str(REPO_CHROMA))
    p.add_argument("--dst", required=True)
    p.add_argument("--collections", nargs="+", required=True)
    a = p.parse_args()
    reembed(a.src, a.dst, a.collections)
    return 0


if __name__ == "__main__":
    sys.exit(main())
