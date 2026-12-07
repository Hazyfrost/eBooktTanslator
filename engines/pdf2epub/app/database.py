"""M10 项目数据库（SQLite）：把 JSON 阶段结果同步成可查询的项目库。

当前实现是“真实可用”的最小版本：项目、页、块、段落、章节、注释、修订、
阶段运行记录、缓存表、模型调用表。断点续传的调度逻辑后续在此之上实现。
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
  version INTEGER PRIMARY KEY, applied_at TEXT
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, root TEXT NOT NULL, title TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS source_files (
  project_id TEXT, path TEXT, sha256 TEXT, page_count INTEGER, kind TEXT
);
CREATE TABLE IF NOT EXISTS physical_pages (
  project_id TEXT, pdf_index INTEGER, source_pdf_page INTEGER,
  image_path TEXT, width_px INTEGER, height_px INTEGER, dpi INTEGER
);
CREATE TABLE IF NOT EXISTS logical_pages (
  project_id TEXT, logical_id TEXT, source_pdf_page INTEGER, image_path TEXT,
  width_px INTEGER, height_px INTEGER, status TEXT, split_confidence REAL
);
CREATE TABLE IF NOT EXISTS text_blocks (
  project_id TEXT, page_index INTEGER, block_id TEXT, type TEXT,
  bbox_json TEXT, text TEXT, confidence REAL, reading_order INTEGER
);
CREATE TABLE IF NOT EXISTS paragraphs (
  project_id TEXT, id TEXT, text TEXT, type TEXT, chapter_id TEXT,
  page_start INTEGER, page_end INTEGER, source_pdf_page INTEGER,
  confidence REAL, merged INTEGER, original_text TEXT, normalized_text TEXT,
  text_source TEXT, text_changes TEXT, review_required INTEGER, merge_reason TEXT
);
CREATE TABLE IF NOT EXISTS chapters (
  project_id TEXT, id TEXT, title TEXT, level INTEGER, page INTEGER,
  source_pdf_page INTEGER, parent_id TEXT, printed_page INTEGER,
  toc_page INTEGER, toc_confidence REAL, entry_type TEXT, match_status TEXT
);
CREATE TABLE IF NOT EXISTS notes (
  project_id TEXT, id TEXT, marker TEXT, page INTEGER, text TEXT,
  matched INTEGER, score REAL, match_status TEXT, decision_id TEXT,
  review_status TEXT
);
CREATE TABLE IF NOT EXISTS note_decisions (
  project_id TEXT, decision_id TEXT, note_id TEXT, target_paragraph_id TEXT,
  algorithm_confidence REAL, final_status TEXT, source TEXT, confirmed_at TEXT,
  fingerprint TEXT, rule_version TEXT
);
CREATE TABLE IF NOT EXISTS review_items (\n  id TEXT PRIMARY KEY, project_id TEXT, issue_type TEXT, status TEXT,\n  source_page_id INTEGER, source_object_id TEXT, original_text TEXT,\n  candidate_text TEXT, context_text TEXT, confidence REAL,\n  confidence_source TEXT, source_fingerprint TEXT, algorithm_version TEXT,\n  rule_version TEXT, created_at TEXT, updated_at TEXT,\n  UNIQUE(project_id, issue_type, source_object_id, source_fingerprint, rule_version)\n);\nCREATE INDEX IF NOT EXISTS review_items_status ON review_items(project_id, status, issue_type);\nCREATE TABLE IF NOT EXISTS review_decisions (\n  id TEXT PRIMARY KEY, review_item_id TEXT, action TEXT,\n  selected_candidate_id TEXT, corrected_text TEXT, previous_value TEXT,\n  new_value TEXT, reviewer TEXT, reason TEXT, created_at TEXT, payload_json TEXT\n);\nCREATE INDEX IF NOT EXISTS review_decisions_item ON review_decisions(review_item_id, created_at);\nCREATE TABLE IF NOT EXISTS revisions (
  project_id TEXT, paragraph_id TEXT, status TEXT, round TEXT, model TEXT,
  confidence REAL, original TEXT, proposed TEXT, reason TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS stage_runs (
  project_id TEXT, stage TEXT, status TEXT, input_hash TEXT, output_hash TEXT,
  started_at TEXT, finished_at TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS cache_entries (
  project_id TEXT, stage TEXT, cache_key TEXT, path TEXT, created_at TEXT,
  PRIMARY KEY (project_id, stage, cache_key)
);
CREATE TABLE IF NOT EXISTS model_calls (
  project_id TEXT, model TEXT, purpose TEXT, tokens_in INTEGER,
  tokens_out INTEGER, cost_usd REAL, created_at TEXT
);
CREATE TABLE IF NOT EXISTS ai_calls (
  project_id TEXT, paragraph_id TEXT, round TEXT, requested_model TEXT,
  actual_model TEXT, base_url TEXT, tokens_in INTEGER, tokens_out INTEGER,
  cost_usd REAL, latency_sec REAL, status TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS review_tasks (
  project_id TEXT, task_type TEXT, item_id TEXT, page INTEGER,
  reason TEXT, status TEXT DEFAULT 'open'
);
"""


def connect(project_dir: str | Path) -> sqlite3.Connection:
    project = Path(project_dir).expanduser().resolve()
    db = project / "project.sqlite3"
    connection = sqlite3.connect(db)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(SCHEMA)
    connection.execute(
        "INSERT OR IGNORE INTO schema_meta(version,applied_at) VALUES(?,?)",
        (1, time.strftime("%Y-%m-%dT%H:%M:%S")))
    _ensure_columns(connection)
    return connection

def _ensure_columns(connection: sqlite3.Connection) -> None:
    wanted = {
        "paragraphs": {"original_text": "TEXT", "normalized_text": "TEXT",
                       "text_source": "TEXT", "text_changes": "TEXT",
                       "review_required": "INTEGER", "merge_reason": "TEXT"},
        "chapters": {"parent_id": "TEXT", "printed_page": "INTEGER",
                     "toc_page": "INTEGER", "toc_confidence": "REAL",
                     "entry_type": "TEXT", "match_status": "TEXT"},
        "review_decisions": {"payload_json": "TEXT"},
        "notes": {"match_status": "TEXT", "decision_id": "TEXT",
                  "review_status": "TEXT"},
    }
    for table, columns in wanted.items():
        existing = {row[1] for row in connection.execute(
            f"PRAGMA table_info({table})")}
        for name, kind in columns.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def _load(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def sync_project(project_dir: str | Path) -> dict:
    project = Path(project_dir).expanduser().resolve()
    project_id = project.name
    report = _load(project / "report.json", {})
    document = _load(project / "document.json", {})
    structure = _load(project / "structure_corrected.json", None) or _load(
        project / "structure.json", {})
    revisions = _load(project / "revisions.json", {}).get("revisions", [])
    spreads = _load(project / "spreads.json", {}).get("pages", [])
    logical = _load(project / "logical_pages.json", {}).get("pages", [])
    decisions = _load(project / "note_decisions.json", {}).get("decisions", [])

    connection = connect(project)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        with connection:  # transaction
            connection.execute("DELETE FROM projects WHERE id=?", (project_id,))
            for table in ("source_files", "physical_pages", "logical_pages", "text_blocks",
                          "paragraphs", "chapters", "notes", "note_decisions",
                          "revisions", "stage_runs", "model_calls", "review_tasks"):
                connection.execute(f"DELETE FROM {table} WHERE project_id=?", (project_id,))
            connection.execute(
                "INSERT INTO projects(id, root, title, created_at) VALUES(?,?,?,?)",
                (project_id, str(project), project_id, now))
            info = report.get("info", {})
            connection.execute(
                "INSERT INTO source_files(project_id,path,sha256,page_count,kind) VALUES(?,?,?,?,?)",
                (project_id, report.get("source", ""), info.get("sha256", ""),
                 int(info.get("page_count", 0) or 0), info.get("kind", "")))

            for item in logical:
                connection.execute(
                    "INSERT INTO logical_pages(project_id,logical_id,source_pdf_page,"
                    "image_path,width_px,height_px,status,split_confidence)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (project_id, item.get("logical_id", ""),
                     int(item.get("source_pdf_page", 0)), item.get("image_path", ""),
                     int(item.get("width_px", 0)), int(item.get("height_px", 0)),
                     item.get("status", ""), float(item.get("split_confidence", 0) or 0)))

            for page in spreads:
                connection.execute(
                    "INSERT INTO physical_pages(project_id,pdf_index,source_pdf_page,"
                    "image_path,width_px,height_px,dpi) VALUES(?,?,?,?,?,?,?)",
                    (project_id, int(page.get("source_pdf_page", 0)) - 1,
                     int(page.get("source_pdf_page", 0)),
                     (page.get("split") or {}).get("left", ""), 0, 0, 0))

            for page in document.get("pages", []):
                page_index = int(page.get("pdf_index", 0))
                if not page.get("logical_id"):
                    connection.execute(
                        "INSERT INTO physical_pages(project_id,pdf_index,source_pdf_page,"
                        "image_path,width_px,height_px,dpi) VALUES(?,?,?,?,?,?,?)",
                        (project_id, page_index, int(page.get("source_pdf_page", page_index + 1)),
                         "", int(page.get("width_px", 0)), int(page.get("height_px", 0)),
                         int(page.get("dpi", 0) or 0)))
                for block in page.get("blocks", []):
                    connection.execute(
                        "INSERT INTO text_blocks(project_id,page_index,block_id,type,"
                        "bbox_json,text,confidence,reading_order) VALUES(?,?,?,?,?,?,?,?)",
                        (project_id, page_index, block.get("id", ""), block.get("type", ""),
                         json.dumps(block.get("bbox_px", []), ensure_ascii=False),
                         block.get("text", ""), float(block.get("confidence", 0) or 0),
                         int(block.get("order", 0) or 0)))

            for chapter in structure.get("chapters", []):
                connection.execute(
                    "INSERT INTO chapters(project_id,id,title,level,page,source_pdf_page,"
                    "parent_id,printed_page,toc_page,toc_confidence,entry_type,match_status)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (project_id, chapter.get("id", ""), chapter.get("title", ""),
                     int(chapter.get("level", 1)), int(chapter.get("page", 0)),
                     int(chapter.get("source_pdf_page", 0)),
                     chapter.get("parent_id", ""), chapter.get("printed_page"),
                     int(chapter.get("toc_page", 0) or 0),
                     float(chapter.get("toc_confidence", 0) or 0),
                     chapter.get("entry_type", ""), chapter.get("match_status", "")))
            for paragraph in structure.get("paragraphs", []):
                connection.execute(
                    "INSERT INTO paragraphs(project_id,id,text,type,chapter_id,"
                    "page_start,page_end,source_pdf_page,confidence,merged,"
                    "original_text,normalized_text,text_source,text_changes,"
                    "review_required,merge_reason)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (project_id, paragraph.get("id", ""), paragraph.get("text", ""),
                     paragraph.get("type", ""), paragraph.get("chapter_id", ""),
                     int(paragraph.get("page_start", 0)), int(paragraph.get("page_end", 0)),
                     int(paragraph.get("source_pdf_page", 0)),
                     float(paragraph.get("confidence", 0) or 0),
                     1 if paragraph.get("merged") else 0,
                     paragraph.get("original_text", ""),
                     paragraph.get("normalized_text", ""),
                     paragraph.get("text_source", ""),
                     json.dumps(paragraph.get("text_changes", []), ensure_ascii=False),
                     1 if paragraph.get("review_required") else 0,
                     paragraph.get("merge_reason", "")))
            for note in structure.get("notes", []):
                connection.execute(
                    "INSERT INTO notes(project_id,id,marker,page,text,matched,score,"
                    "match_status,decision_id,review_status)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (project_id, note.get("id", ""), note.get("marker", ""),
                     int(note.get("page", 0)), note.get("text", ""),
                     1 if note.get("matched") else 0,
                     float(note.get("match_confidence", 0) or 0),
                     note.get("match_status", "unmatched"),
                     note.get("decision_id", ""),
                     note.get("review_status", "unmatched")))
            for decision in decisions:
                connection.execute(
                    "INSERT INTO note_decisions(project_id,decision_id,note_id,"
                    "target_paragraph_id,algorithm_confidence,final_status,source,"
                    "confirmed_at,fingerprint,rule_version)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (project_id, decision.get("decision_id", ""),
                     decision.get("note_id", ""),
                     decision.get("target_paragraph_id", ""),
                     float(decision.get("algorithm_confidence", 0) or 0),
                     decision.get("final_status", ""),
                     decision.get("source", ""),
                     decision.get("confirmed_at", ""),
                     decision.get("fingerprint", ""),
                     decision.get("rule_version", "")))
            for revision in revisions:
                connection.execute(
                    "INSERT INTO revisions(project_id,paragraph_id,status,round,model,"
                    "confidence,original,proposed,reason,created_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (project_id, revision.get("paragraph_id", ""),
                     revision.get("status", ""), revision.get("round", ""),
                     revision.get("model", ""), float(revision.get("confidence", 0) or 0),
                     revision.get("original", ""), revision.get("proposed", ""),
                     revision.get("reason", ""), now))

            stages = [("prepare", report), ("document", document), ("structure", structure),
                      ("revisions", revisions)]
            for stage, payload in stages:
                connection.execute(
                    "INSERT INTO stage_runs(project_id,stage,status,input_hash,output_hash,"
                    "started_at,finished_at,detail) VALUES(?,?,?,?,?,?,?,?)",
                    (project_id, stage, "completed" if payload else "missing",
                     "", "", now, now, ""))
    finally:
        connection.close()

    return {"database": str(project / "project.sqlite3"),
            "tables": _counts(project)}


def record_ai_calls(project_dir: str | Path, calls: list[dict]) -> int:
    if not calls:
        return 0
    connection = connect(project_dir)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    project_id = Path(project_dir).expanduser().resolve().name
    try:
        with connection:
            for call in calls:
                connection.execute(
                    "INSERT INTO ai_calls(project_id,paragraph_id,round,requested_model,"
                    "actual_model,base_url,tokens_in,tokens_out,cost_usd,latency_sec,"
                    "status,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (project_id, call.get("paragraph_id", ""), call.get("round", ""),
                     call.get("requested_model", ""), call.get("actual_model", ""),
                     call.get("base_url", ""), int(call.get("tokens_in", 0) or 0),
                     int(call.get("tokens_out", 0) or 0),
                     float(call.get("cost_usd", 0) or 0),
                     float(call.get("latency_sec", 0) or 0),
                     call.get("call_status", "ok"), now))
    finally:
        connection.close()
    return len(calls)

def record_cache_entries(project_dir: str | Path, entries: list[dict]) -> int:
    if not entries:
        return 0
    connection = connect(project_dir)
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    try:
        with connection:
            for entry in entries:
                connection.execute(
                    "INSERT OR REPLACE INTO cache_entries(project_id,stage,cache_key,path,"
                    "created_at) VALUES(?,?,?,?,?)",
                    (Path(project_dir).expanduser().resolve().name,
                     entry.get("stage", ""), entry.get("key", ""),
                     entry.get("path", ""), now))
    finally:
        connection.close()
    return len(entries)

def _counts(project: Path) -> dict:
    connection = connect(project)
    try:
        tables = ("projects", "source_files", "physical_pages", "logical_pages",
                  "text_blocks", "paragraphs", "chapters", "notes", "revisions",
                  "stage_runs")
        return {table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in tables}
    finally:
        connection.close()
