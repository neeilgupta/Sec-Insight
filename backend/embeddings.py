"""
Embedding backends.

Two interchangeable embedders share one tiny interface:

    embedder.name                  -> "local" | "openai"
    embedder.model                 -> model id, recorded on the collection
    embedder.embed_documents(list) -> list[list[float]]
    embedder.embed_query(str)      -> list[float]

Every collection records which embedder built it (collection metadata key
``embedder``). The query path always looks that up instead of trusting the
current EMBEDDING_BACKEND setting, so a query vector can never be compared
against an index built by a different model. Collections created before this
metadata existed were all built with OpenAI, so a missing key means "openai".

Both backends construct their heavy clients lazily: importing this module never
needs OPENAI_API_KEY and never loads torch.
"""

from __future__ import annotations

import time
from typing import Any, Protocol

from backend import config

# Collections without an "embedder" key predate local embeddings and were all
# built with text-embedding-3-small.
LEGACY_EMBEDDER = "openai"

# BGE v1.5 retrieval convention: instruction prefix on queries only, never on
# the passages being indexed.
BGE_QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "

OPENAI_BATCH_SIZE = 100


class Embedder(Protocol):
    name: str
    model: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class LocalEmbedder:
    """sentence-transformers embedder (default BAAI/bge-small-en-v1.5, 384-d)."""

    name = "local"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or config.LOCAL_EMBED_MODEL
        self._st: Any = None

    def _load(self) -> Any:
        if self._st is None:
            from sentence_transformers import SentenceTransformer

            self._st = SentenceTransformer(self.model)
        return self._st

    def _query_prefix(self) -> str:
        return BGE_QUERY_INSTRUCTION if "bge" in self.model.lower() else ""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vecs = self._load().encode(
            texts, batch_size=32, normalize_embeddings=True, show_progress_bar=False
        )
        return [list(map(float, v)) for v in vecs]

    def embed_query(self, text: str) -> list[float]:
        vec = self._load().encode(
            [self._query_prefix() + text], normalize_embeddings=True, show_progress_bar=False
        )[0]
        return list(map(float, vec))


class OpenAIEmbedder:
    """OpenAI text-embedding-3-small (1536-d). Needs OPENAI_API_KEY."""

    name = "openai"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or config.OPENAI_EMBED_MODEL
        self._client: Any = None

    def _load(self) -> Any:
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI()  # reads OPENAI_API_KEY
        return self._client

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), OPENAI_BATCH_SIZE):
            resp = self._load().embeddings.create(
                model=self.model, input=texts[i : i + OPENAI_BATCH_SIZE]
            )
            out.extend(d.embedding for d in resp.data)
            if i + OPENAI_BATCH_SIZE < len(texts):
                time.sleep(1)  # stay well under rate limits
        return out

    def embed_query(self, text: str) -> list[float]:
        resp = self._load().embeddings.create(model=self.model, input=[text])
        return resp.data[0].embedding


_BACKENDS: dict[str, type] = {"local": LocalEmbedder, "openai": OpenAIEmbedder}
_CACHE: dict[tuple[str, str | None], Embedder] = {}


def get_embedder(name: str | None = None, model: str | None = None) -> Embedder:
    """Return a cached embedder for ``name`` (defaults to EMBEDDING_BACKEND)."""
    name = (name or config.EMBEDDING_BACKEND).strip().lower()
    if name not in _BACKENDS:
        raise ValueError(f"Unknown embedding backend {name!r}; expected one of {sorted(_BACKENDS)}")
    key = (name, model)
    if key not in _CACHE:
        _CACHE[key] = _BACKENDS[name](model)
    return _CACHE[key]


def collection_metadata(embedder: Embedder) -> dict[str, str]:
    """Metadata stamped onto a new Chroma collection."""
    return {"embedder": embedder.name, "embed_model": embedder.model, "hnsw:space": "cosine"}


def embedder_for_collection(collection: Any) -> Embedder:
    """Return the embedder that built ``collection`` (legacy → openai)."""
    meta = getattr(collection, "metadata", None)
    meta = meta if isinstance(meta, dict) else {}
    return get_embedder(meta.get("embedder", LEGACY_EMBEDDER), meta.get("embed_model"))
