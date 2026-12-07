"""API Key 的 Windows DPAPI 存储。

密钥不写入 config.yaml / 仓库；默认保存到
`%APPDATA%\\pdf2epub\\credentials.dat`，由当前 Windows 用户 DPAPI 保护。
非 Windows 环境不支持保存；可继续用环境变量。
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from pathlib import Path

_ENTROPY = b"pdf2epub-v1"

# DPAPI (and therefore ``ctypes.wintypes``) only exists on Windows. Guarding the
# import keeps ``import app.secrets`` working on Linux/macOS, where the module
# degrades to "no secure store" instead of raising ImportError at import time.
if sys.platform == "win32":
    from ctypes import wintypes

    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD),
                    ("pbData", ctypes.POINTER(ctypes.c_char))]
else:  # pragma: no cover - non-Windows fallback
    _DataBlob = None  # type: ignore[assignment]


def _blob(data: bytes):
    if _DataBlob is None:
        raise RuntimeError("DPAPI is only available on Windows")
    buffer = ctypes.create_string_buffer(data)
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _crypt32():
    if sys.platform != "win32":
        raise RuntimeError("DPAPI 仅在 Windows 上可用")
    return ctypes.windll.crypt32


def _protect(value: str) -> bytes:
    crypt32 = _crypt32()
    data_in, _buffer = _blob(value.encode("utf-8"))
    entropy, _entropy_buffer = _blob(_ENTROPY)
    data_out = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(data_in), "pdf2epub API key", ctypes.byref(entropy),
        None, None, 0, ctypes.byref(data_out))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(data_out.pbData)


def _unprotect(value: bytes) -> str:
    crypt32 = _crypt32()
    data_in, _buffer = _blob(value)
    entropy, _entropy_buffer = _blob(_ENTROPY)
    data_out = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(data_in), None, ctypes.byref(entropy),
        None, None, 0, ctypes.byref(data_out))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(data_out.pbData, data_out.cbData).decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(data_out.pbData)


def _path() -> Path:
    override = os.environ.get("PDF2EPUB_SECRETS", "").strip()
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    candidates = [base / "pdf2epub" / "credentials.dat",
                  Path.cwd() / ".pdf2epub" / "credentials.dat"]
    for candidate in candidates:
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            probe = candidate.parent / ".write_probe"
            probe.write_text("x", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return candidate
        except OSError:
            continue
    return candidates[-1]


def _load_map() -> dict[str, str]:
    path = _path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_secret(name: str, value: str) -> None:
    if not name.strip():
        raise ValueError("环境变量名为空")
    if not value:
        raise ValueError("密钥为空")
    mapping = _load_map()
    mapping[name] = base64.b64encode(_protect(value)).decode("ascii")
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_secret(name: str) -> str | None:
    mapping = _load_map()
    value = mapping.get(name)
    if not value:
        return None
    try:
        return _unprotect(base64.b64decode(value))
    except (OSError, ValueError):
        return None


def delete_secret(name: str) -> None:
    mapping = _load_map()
    if name in mapping:
        mapping.pop(name, None)
        path = _path()
        path.write_text(json.dumps(mapping, ensure_ascii=False, indent=2),
                        encoding="utf-8")
