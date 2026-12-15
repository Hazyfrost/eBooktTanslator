"""MinerU 4.x 适配器：只取版面/阅读顺序/类型，不把它的 OCR 文本当主识别。

MinerU 4.2.3 的 ``middle_json`` 结构为 ``schema=docvortex.middle``：
``{"pages":[{"page_idx":0,"blocks":[{"type":"text","index":0,"bbox":[x0,y0,x1,y1],
"content":[{"type":"text","content":"..."}]}]}]}``，bbox 为页面归一化坐标。
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# MinerU 的块类型 → 我们的结构类型。未知类型保留原值并标记，避免静默丢块。
_TYPE_MAP = {
    "text": "body", "paragraph": "body", "list": "list",
    "title": "heading", "doc_title": "title", "paragraph_title": "heading",
    "table": "table", "image": "figure", "figure": "figure",
    "caption": "caption", "table_caption": "caption", "image_caption": "caption",
    "footnote": "footnote", "page_footnote": "footnote", "endnote": "endnote",
    "header": "header", "footer": "footer", "page_number": "page_number",
    "formula": "formula", "equation": "formula", "interline_equation": "formula",
    "reference": "reference", "index": "index", "aside_text": "aside",
}

_IDLE_TIMEOUT_ENV = "IP2E_PARSER__IDLE_TIMEOUT"
_TAIL_LIMIT = 4000
_POLL_INTERVAL = 0.5


class MineruError(RuntimeError):
    pass


@dataclass
class MineruBlock:
    type: str              # our normalized type
    source_type: str       # original MinerU type
    index: int
    bbox_norm: list[float]  # [x0,y0,x1,y1] in [0,1]
    text: str = ""
    spans: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"type": self.type, "source_type": self.source_type,
                "index": self.index, "bbox_norm": [round(v, 5) for v in self.bbox_norm],
                "text": self.text, "spans": self.spans}


@dataclass
class MineruPage:
    page_idx: int
    blocks: list[MineruBlock]

    def to_dict(self) -> dict:
        return {"page_idx": self.page_idx,
                "blocks": [block.to_dict() for block in self.blocks]}


@dataclass
class MineruResult:
    json_path: Path
    pages: list[MineruPage]
    version: str = ""
    page_count: int = 0
    elapsed_sec: float = 0.0
    command: list[str] = field(default_factory=list)

    def page(self, page_idx: int) -> MineruPage | None:
        return next((page for page in self.pages if page.page_idx == page_idx), None)


def _block_text(block: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    spans = block.get("content") or []
    if not isinstance(spans, list):
        return "", []
    texts: list[str] = []
    clean: list[dict[str, Any]] = []
    for span in spans:
        if not isinstance(span, dict):
            continue
        value = span.get("content")
        if isinstance(value, str):
            texts.append(value)
        clean.append({k: v for k, v in span.items() if k != "content"} |
                     {"content": value if isinstance(value, str) else ""})
    return "".join(texts).strip(), clean


def parse_middle_json(path: str | Path) -> MineruResult:
    target = Path(path)
    data = json.loads(target.read_text(encoding="utf-8"))
    pages: list[MineruPage] = []
    for raw_page in data.get("pages", []):
        blocks: list[MineruBlock] = []
        for raw in raw_page.get("blocks", []):
            source_type = str(raw.get("type", "text"))
            text, spans = _block_text(raw)
            bbox = [float(v) for v in raw.get("bbox", [0, 0, 0, 0])]
            blocks.append(MineruBlock(
                type=_TYPE_MAP.get(source_type, source_type),
                source_type=source_type,
                index=int(raw.get("index", len(blocks))),
                bbox_norm=[max(0.0, min(1.0, value)) for value in bbox],
                text=text, spans=spans,
            ))
        blocks.sort(key=lambda block: block.index)
        pages.append(MineruPage(page_idx=int(raw_page.get("page_idx", len(pages))),
                                blocks=blocks))
    producer = (data.get("metadata") or {}).get("producer") or {}
    return MineruResult(
        json_path=target, pages=pages,
        version=str(producer.get("version", "")),
        page_count=int((data.get("metadata") or {}).get("document", {}).get("page_count", 0) or 0),
    )


def _resolve_idle_timeout(default: float) -> float:
    """Apply ``IP2E_PARSER__IDLE_TIMEOUT`` override, clamped to [15, 600]."""
    raw = os.environ.get(_IDLE_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return max(15.0, min(600.0, value))


def _snapshot(out: Path) -> tuple[int, int, float]:
    """Cheap progress fingerprint: (file count, total size, newest mtime)."""
    count = 0
    total = 0
    newest = 0.0
    try:
        for entry in out.rglob("*"):
            try:
                if not entry.is_file():
                    continue
                stat = entry.stat()
            except OSError:
                continue
            count += 1
            total += stat.st_size
            if stat.st_mtime > newest:
                newest = stat.st_mtime
    except OSError:
        pass
    return count, total, newest


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill the whole process tree, best-effort and never raising."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, check=False,
            )
        else:
            try:
                os.killpg(os.getpgid(proc.pid), 9)
            except (ProcessLookupError, PermissionError, OSError):
                pass
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def run_mineru(cli: str | Path, pdf: str | Path, out_dir: str | Path, *,
               tier: str = "basic", ocr_mode: str = "ocr",
               pages: str | None = None, timeout: float = 1800.0,
               home: str | Path | None = None,
               idle_timeout: float = 90.0) -> MineruResult:
    cli_path = Path(cli)
    if not cli_path.is_file():
        raise MineruError(f"MinerU CLI 不存在: {cli_path}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    idle_timeout = _resolve_idle_timeout(idle_timeout)
    command = [str(cli_path), "parse", str(pdf), "-o", str(out),
               "-f", "middle_json", "--tier", tier, "--ocr-mode", ocr_mode]
    if pages:
        command += ["--pages", pages]
    env = dict(os.environ)
    if home and Path(home).is_dir():
        # Keep the model cache and its file locks inside the project workspace.
        env["MINERU_HOME"] = str(Path(home))

    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": env,
    }
    if os.name == "nt":
        # New process group so taskkill /T can reach grandchildren.
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    started = time.monotonic()
    proc = subprocess.Popen(command, **popen_kwargs)

    tail_parts: list[str] = []
    tail_size = 0
    activity = {"last": started}
    lock = threading.Lock()

    def _reader() -> None:
        nonlocal tail_size
        stream = proc.stdout
        if stream is None:
            return
        try:
            while True:
                chunk = stream.readline()
                if not chunk:
                    break
                with lock:
                    tail_parts.append(chunk)
                    tail_size += len(chunk)
                    while tail_size > _TAIL_LIMIT and tail_parts:
                        removed = tail_parts.pop(0)
                        tail_size -= len(removed)
                    activity["last"] = time.monotonic()
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    reader = threading.Thread(target=_reader, name="mineru-stdout", daemon=True)
    reader.start()

    last_snapshot = _snapshot(out)
    try:
        while True:
            if proc.poll() is not None:
                break
            now = time.monotonic()
            current = _snapshot(out)
            if current != last_snapshot:
                last_snapshot = current
                with lock:
                    activity["last"] = now
            with lock:
                last_activity = activity["last"]
            if now - last_activity >= idle_timeout:
                _kill_tree(proc)
                raise MineruError(
                    f"MinerU 启动或解析无响应（{idle_timeout:.0f}s 无输出与进度），已终止")
            if now - started >= timeout:
                _kill_tree(proc)
                raise MineruError(f"MinerU 解析超时（{timeout:.0f}s）")
            time.sleep(_POLL_INTERVAL)
    finally:
        if proc.poll() is None:
            _kill_tree(proc)
        reader.join(timeout=2)

    returncode = proc.returncode
    if returncode != 0:
        with lock:
            tail = "".join(tail_parts).strip()
        raise MineruError(
            f"MinerU 失败（exit {returncode}）: {tail[-800:]}")

    candidates = sorted(out.glob("*.json"), key=lambda item: item.stat().st_mtime,
                        reverse=True)
    if not candidates:
        raise MineruError(f"MinerU 未生成 middle_json: {out}")
    result = parse_middle_json(candidates[0])
    result.elapsed_sec = time.monotonic() - started
    result.command = command
    return result
