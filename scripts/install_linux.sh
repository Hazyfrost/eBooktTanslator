#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
echo "[ebook-translator] Using python: $PYTHON_BIN"

if [ ! -d ".venv" ]; then
  "$PYTHON_BIN" -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

chmod +x "$ROOT/start_linux.sh" || true

# Install desktop menu entry if running in a graphical user session
if [ -n "${HOME:-}" ] && [ -d "$HOME/.local/share" ]; then
  APP_DIR="$HOME/.local/share/applications"
  mkdir -p "$APP_DIR"
  cat > "$APP_DIR/ebook-translator.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=电子书翻译台
GenericName=Ebook Translator
Comment=本地 AI 电子书翻译与 PDF 识别工作台
Exec=$ROOT/start_linux.sh
Path=$ROOT
Terminal=false
Categories=Office;Education;Utility;
EOF
  echo "[ebook-translator] Desktop entry installed: $APP_DIR/ebook-translator.desktop"
fi

echo "[ebook-translator] Setup complete. Start with: ./start_linux.sh"
