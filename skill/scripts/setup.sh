#!/usr/bin/env bash
# One-time setup for the sec-insight skill. Safe to re-run.
#
# Creates a private virtualenv under $SEC_INSIGHT_HOME (default ~/.sec-insight),
# installs the slim requirements, and pre-downloads the models so the first
# real query is fast. Nothing is installed globally.
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="${SEC_INSIGHT_HOME:-$HOME/.sec-insight}"
VENV="$HOME_DIR/venv"

pick_python() {
  for cand in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$cand" >/dev/null 2>&1 &&
       "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$cand"; return 0
    fi
  done
  return 1
}

PY="$(pick_python)" || { echo "error: Python 3.10+ is required (python3 not found or too old)" >&2; exit 1; }
echo "==> Using $($PY --version) at $(command -v "$PY")"

mkdir -p "$HOME_DIR"
if [ ! -x "$VENV/bin/python" ]; then
  echo "==> Creating virtualenv at $VENV"
  "$PY" -m venv "$VENV"
fi

"$VENV/bin/python" -m pip install --quiet --upgrade pip

# On Linux without an NVIDIA GPU, install the CPU-only torch wheel first;
# the default wheel pulls ~2 GB of CUDA libraries the skill never uses.
if [ "$(uname -s)" = "Linux" ] && ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "==> Installing CPU-only PyTorch"
  "$VENV/bin/python" -m pip install --quiet torch --index-url https://download.pytorch.org/whl/cpu
fi

echo "==> Installing dependencies (first run takes a few minutes)"
"$VENV/bin/python" -m pip install --quiet -r "$SKILL_DIR/requirements.txt"

echo "==> Pre-downloading models (embedding, reranker, tokenizer data)"
UNSTRUCTURED_DISABLE_NOTICE=1 ANONYMIZED_TELEMETRY=False "$VENV/bin/python" - <<'PY'
import tiktoken
from sentence_transformers import CrossEncoder, SentenceTransformer
from unstructured.partition.html import partition_html

SentenceTransformer("BAAI/bge-small-en-v1.5")
CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
tiktoken.get_encoding("cl100k_base")
partition_html(text="<p>Warm-up paragraph so NLTK data downloads now.</p>")
PY

echo
echo "Setup complete. Data directory: $HOME_DIR"
if [ ! -f "$HOME_DIR/config.env" ]; then
  echo "Next: set the SEC contact string, e.g."
  echo "  $SKILL_DIR/scripts/run.sh config \"Jane Doe jane@example.com\""
fi
