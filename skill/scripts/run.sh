#!/usr/bin/env bash
# Entry point for the sec-insight skill.
#
#   run.sh config "Full Name email@example.com"   save SEC contact string
#   run.sh config                                  show current settings
#   run.sh list | ingest ... | search ...          see SKILL.md
#
# All filings are indexed under $SEC_INSIGHT_HOME (default ~/.sec-insight),
# outside the skill folder, so they survive skill updates.
set -euo pipefail

SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOME_DIR="${SEC_INSIGHT_HOME:-$HOME/.sec-insight}"
VENV="$HOME_DIR/venv"
CONFIG="$HOME_DIR/config.env"

if [ "${1:-}" = "config" ]; then
  mkdir -p "$HOME_DIR"
  if [ $# -ge 2 ]; then
    ua="$2"
    # SEC wants "Name email"; refuse anything that would break the env file.
    if ! printf '%s' "$ua" | grep -Eq '^[^"'"'"'$`\\]+ [^ @"'"'"'$`\\]+@[^ @"'"'"'$`\\]+\.[^ @"'"'"'$`\\]+$'; then
      echo '{"error": "invalid_user_agent", "message": "Expected: \"Full Name email@example.com\""}'
      exit 1
    fi
    printf "export SEC_USER_AGENT='%s'\n" "$ua" > "$CONFIG"
    chmod 600 "$CONFIG"
    echo '{"ok": true, "config": "'"$CONFIG"'"}'
  else
    if [ -f "$CONFIG" ]; then
      echo '{"configured": true, "config": "'"$CONFIG"'"}'
    else
      echo '{"configured": false, "config": "'"$CONFIG"'"}'
    fi
  fi
  exit 0
fi

if [ ! -x "$VENV/bin/python" ]; then
  echo '{"error": "not_installed", "message": "Run scripts/setup.sh first."}'
  exit 1
fi

# shellcheck disable=SC1090
[ -f "$CONFIG" ] && . "$CONFIG"

# In the packaged bundle, backend/ sits next to SKILL.md. When run from the
# source repo (skill/scripts/run.sh), fall back to the repo root.
if [ -d "$SKILL_DIR/backend" ]; then CODE_DIR="$SKILL_DIR"; else CODE_DIR="$(cd "$SKILL_DIR/.." && pwd)"; fi

export SEC_INSIGHT_CHROMA_PATH="${SEC_INSIGHT_CHROMA_PATH:-$HOME_DIR/chroma_db}"
export SEC_INSIGHT_FACTS_CACHE="${SEC_INSIGHT_FACTS_CACHE:-$HOME_DIR/facts_cache}"
export EMBEDDING_BACKEND="${EMBEDDING_BACKEND:-local}"
export ANONYMIZED_TELEMETRY=False
export UNSTRUCTURED_DISABLE_NOTICE=1
export PYTHONPATH="$CODE_DIR${PYTHONPATH:+:$PYTHONPATH}"

exec "$VENV/bin/python" -m backend.cli "$@"
