"""Opening a sandbox-low-integrity export folder must fall back to explorer.exe."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import system_open  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="et-open-"))
FAILS = []


def check(ok, label):
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILS.append(label)


with patch.object(system_open.os, "startfile",
                  side_effect=PermissionError(13, "拒绝访问。"), create=True), \
     patch.object(system_open.sys, "platform", "win32"), \
     patch.object(system_open.subprocess, "Popen") as popen:
    system_open.open_folder(TMP)
    check(popen.called, "os.startfile 被拒时回退到 explorer.exe")
    args = popen.call_args[0][0]
    check(args[0].lower().startswith("explorer"), "回退命令使用资源管理器")

with patch.object(system_open.os, "startfile", create=True) as startfile, \
     patch.object(system_open.sys, "platform", "win32"):
    system_open.open_folder(TMP)
    check(startfile.called, "正常环境仍使用系统默认打开方式")

import shutil
shutil.rmtree(TMP, ignore_errors=True)
print("result:", {"ok": not FAILS, "failures": FAILS})
raise SystemExit(0 if not FAILS else 1)
