"""Create a clean Linux-ready source + scripts tarball with LF line endings and +x bits."""
from __future__ import annotations

import os
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "release"
OUT_FILE = OUT_DIR / "ebook-translator-linux-src.tar.gz"

EXCLUDE_DIRS = {
    ".git",
    ".venv",
    ".pytest_cache",
    "__pycache__",
    "artifacts",
    "build",
    "data",
    "dist",
    "mobile",
    "mobile-offline",
    "native_window",
    "release",
    "docs",
    "handoff",
    ".github",
    "_antigravity-bridge",
}

EXCLUDE_SUFFIXES = {".exe", ".apk", ".bat", ".cmd", ".ps1", ".pyc", ".zip", ".tar.gz", ".key", ".pem"}
LF_SUFFIXES = {".sh", ".py", ".yml", ".yaml", ".txt", ".md", ".html", ".js", ".css", ".toml"}


def _should_skip(rel: Path) -> bool:
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return True
    name = rel.name
    if any(name.endswith(suf) for suf in EXCLUDE_SUFFIXES):
        return True
    if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
        return True
    if name in ("AGENTS.md", "HANDOFF.md", "launcher.py", "build_exe.py"):
        return True
    if name.startswith("run_native"):
        return True
    if name.endswith((".bak", ".tmp", ".log")):
        return True
    # scripts/: ship only the end-user installer, never dev tooling.
    if "scripts" in rel.parts:
        return name != "install_linux.sh"
    return False


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # Also normalize .sh files in workspace to LF
    for sh in ROOT.rglob("*.sh"):
        rel = sh.relative_to(ROOT)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        raw = sh.read_bytes()
        lf = raw.replace(b"\r\n", b"\n")
        if lf != raw:
            sh.write_bytes(lf)

    count = 0
    with tarfile.open(OUT_FILE, "w:gz") as tf:
        for path in sorted(ROOT.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT)
            if _should_skip(rel):
                continue
            data = path.read_bytes()
            if path.suffix in LF_SUFFIXES or path.name == "Dockerfile":
                data = data.replace(b"\r\n", b"\n")
            info = tarfile.TarInfo(name=f"ebook-translator/{rel.as_posix()}")
            info.size = len(data)
            info.mode = 0o755 if path.suffix == ".sh" else 0o644
            import io
            tf.addfile(info, io.BytesIO(data))
            count += 1

    print(f"[OK] Packed {count} files -> {OUT_FILE} ({OUT_FILE.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
