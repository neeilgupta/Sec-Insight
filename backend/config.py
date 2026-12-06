"""
Runtime settings, read once from the environment (and .env, if present).

EMBEDDING_BACKEND
    Embedder used when *building* a new collection: "local" (default,
    sentence-transformers, no API key) or "openai" (text-embedding-3-small).
    Queries never read this — they use whatever embedder the collection was
    built with (see backend.embeddings.embedder_for_collection).
LOCAL_EMBED_MODEL
    sentence-transformers model id for the local backend.
SEC_INSIGHT_CHROMA_PATH
    Where the Chroma database lives. Defaults to ./chroma_db so the web app
    and eval scripts behave exactly as before; the agent skill points it at
    ~/.sec-insight/chroma_db.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

EMBEDDING_BACKEND: str = os.environ.get("EMBEDDING_BACKEND", "local").strip().lower()
LOCAL_EMBED_MODEL: str = os.environ.get("LOCAL_EMBED_MODEL", "BAAI/bge-small-en-v1.5")
OPENAI_EMBED_MODEL: str = "text-embedding-3-small"
CHROMA_PATH: str = os.path.expanduser(os.environ.get("SEC_INSIGHT_CHROMA_PATH", "./chroma_db"))
FACTS_CACHE_PATH: str = os.path.expanduser(os.environ.get("SEC_INSIGHT_FACTS_CACHE", "~/.sec-insight/facts_cache"))

# Children handed to the reranker. Measured in README "Candidate pool".
RERANK_CANDIDATES = 50
