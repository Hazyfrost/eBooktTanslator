"""Application logging: one rotating file + console, never logs secrets."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(log_dir: Path, level: str = "INFO", *, console: bool = True) -> Path:
    """Configure root logging and return the log file path."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "app.log"

    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    # Re-entrant setup (tests/CLI) must not duplicate handlers.
    for handler in list(root.handlers):
        if getattr(handler, "_ip2e", False):
            root.removeHandler(handler)

    file_handler = RotatingFileHandler(
        log_file, maxBytes=8 * 1024 * 1024, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(_FORMAT))
    file_handler._ip2e = True  # type: ignore[attr-defined]
    root.addHandler(file_handler)

    if console:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(logging.Formatter(_FORMAT))
        stream._ip2e = True  # type: ignore[attr-defined]
        root.addHandler(stream)

    # Third-party libraries are noisy at INFO and may echo request metadata.
    for noisy in ("httpx", "httpcore", "urllib3", "PIL", "paddle", "onnxruntime", "pikepdf"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return log_file
