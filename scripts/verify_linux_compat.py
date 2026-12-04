from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import calibre, pdf_ocr, system_open


def test_pdf_ocr_venv_python() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "app").mkdir()
        (root / "app" / "cli.py").write_text("# cli\n", encoding="utf-8")
        bin_py = root / ".venv" / "bin" / "python"
        bin_py.parent.mkdir(parents=True)
        bin_py.write_text("#!/usr/bin/env python3\n", encoding="utf-8")

        assert pdf_ocr._venv_python(root) == bin_py
        with mock.patch.dict(os.environ, {"ET_PDF2EPUB_DIR": str(root)}):
            assert pdf_ocr.pdf2epub_root() == root
    print("[OK] pdf_ocr._venv_python & pdf2epub_root Linux layout")


def test_calibre_posix_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        fake_bin = Path(tmp)
        conv = fake_bin / "ebook-convert"
        conv.write_text("", encoding="utf-8")
        with mock.patch.object(calibre, "CONVERT_EXE", "ebook-convert"), \
             mock.patch.object(calibre, "VIEWER_EXE", "ebook-viewer"), \
             mock.patch.object(calibre, "DEFAULT_DIRS", [fake_bin]), \
             mock.patch("app.calibre.shutil.which", return_value=None):
            res = calibre.probe()
            assert res["installed"] is True, res
            assert Path(res["convert"]) == conv, res
    print("[OK] calibre.probe POSIX binary detection")


def test_system_open_linux_headless_and_xdg() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "out.epub"
        target.write_text("x", encoding="utf-8")

        with mock.patch.object(system_open.sys, "platform", "linux"), \
             mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}, clear=False):
            try:
                system_open.open_folder(target)
                raise AssertionError("Expected OSError in headless Linux")
            except OSError as exc:
                assert "无图形桌面环境" in str(exc)

        with mock.patch.object(system_open.sys, "platform", "linux"), \
             mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False), \
             mock.patch("app.system_open.shutil.which", side_effect=lambda cmd: "/usr/bin/xdg-open" if cmd == "xdg-open" else None), \
             mock.patch("app.system_open.subprocess.Popen") as popen_mock:
            system_open.open_folder(target, select=False)
            popen_mock.assert_called_once()
            args = popen_mock.call_args[0][0]
            assert args[0] == "/usr/bin/xdg-open"
    print("[OK] system_open Linux headless fallback & xdg-open")


def main() -> None:
    test_pdf_ocr_venv_python()
    test_calibre_posix_paths()
    test_system_open_linux_headless_and_xdg()


if __name__ == "__main__":
    main()
