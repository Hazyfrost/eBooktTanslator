#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

export ET_HOST="${ET_HOST:-127.0.0.1}"
export ET_PORT="${ET_PORT:-8765}"
export ET_NO_BROWSER="${ET_NO_BROWSER:-0}"

for arg in "$@"; do
  case "$arg" in
    --lan)
      export ET_HOST="0.0.0.0"
      ;;
    --headless)
      export ET_HOST="0.0.0.0"
      export ET_NO_BROWSER="1"
      ;;
    --no-browser)
      export ET_NO_BROWSER="1"
      ;;
  esac
done

if [ ! -x ".venv/bin/python" ]; then
  echo "未检测到 .venv，请先运行: bash scripts/install_linux.sh" >&2
  exit 1
fi

exec .venv/bin/python run.py
