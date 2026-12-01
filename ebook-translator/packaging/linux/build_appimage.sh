#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
if [ ! -x "$PYTHON_BIN" ]; then
  echo "请先运行 bash scripts/install_linux.sh 创建 .venv" >&2
  exit 1
fi

"$PYTHON_BIN" -m pip install --upgrade pyinstaller

rm -rf build/linux dist/ebook-translator build/AppDir
"$PYTHON_BIN" -m PyInstaller \
  --noconfirm \
  --onedir \
  --name ebook-translator \
  --add-data "app/static:app/static" \
  --hidden-import "uvicorn.logging" \
  --hidden-import "uvicorn.loops.auto" \
  --hidden-import "uvicorn.protocols.http.auto" \
  --hidden-import "uvicorn.lifespan.on" \
  packaging/linux/ebook_translator_linux.py

APPDIR="build/AppDir"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a dist/ebook-translator/* "$APPDIR/usr/bin/"
cp packaging/linux/ebook-translator.desktop "$APPDIR/ebook-translator.desktop"
cp packaging/linux/ebook-translator.desktop "$APPDIR/usr/share/applications/ebook-translator.desktop"

if [ -f "app/static/app-icon.png" ]; then
  cp app/static/app-icon.png "$APPDIR/ebook-translator.png"
  cp app/static/app-icon.png "$APPDIR/usr/share/icons/hicolor/256x256/apps/ebook-translator.png"
fi

cat > "$APPDIR/AppRun" <<'EOF'
#!/usr/bin/env bash
HERE="$(dirname "$(readlink -f "$0")")"
exec "$HERE/usr/bin/ebook-translator" "$@"
EOF
chmod +x "$APPDIR/AppRun"

if command -v appimagetool >/dev/null 2>&1; then
  mkdir -p release
  ARCH="${ARCH:-x86_64}" appimagetool "$APPDIR" "release/EbookTranslator-${ARCH:-x86_64}.AppImage"
  echo "[OK] AppImage generated: release/EbookTranslator-${ARCH:-x86_64}.AppImage"
else
  echo "[INFO] appimagetool 未安装，已生成可运行的 AppDir: $APPDIR"
  echo "       安装 appimagetool 后运行: ARCH=x86_64 appimagetool $APPDIR release/EbookTranslator-x86_64.AppImage"
fi
