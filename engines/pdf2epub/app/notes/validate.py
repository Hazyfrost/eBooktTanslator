"""Validate line-level note annotations and sample directories."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .metrics import LINE_ROLES, REGION_TYPES


def validate_annotation(data: dict) -> list[str]:
    problems: list[str] = []
    if data.get("schema_version") != 1:
        problems.append("schema_version 必须为 1")
    line_ids = [str(line.get("line_id", "")) for line in data.get("lines", [])]
    if any(not value for value in line_ids):
        problems.append("存在空 line_id")
    if len(line_ids) != len(set(line_ids)):
        problems.append("line_id 不唯一")
    for line in data.get("lines", []):
        bbox = line.get("bbox_px")
        if not isinstance(bbox, list) or len(bbox) != 4:
            problems.append(f"line {line.get('line_id')} bbox 非法")
    known = set(line_ids)
    note_ids = [str(note.get("note_id", "")) for note in data.get("notes", [])]
    if any(not value for value in note_ids):
        problems.append("存在空 note_id")
    if len(note_ids) != len(set(note_ids)):
        problems.append("note_id 不唯一")
    for note in data.get("notes", []):
        if not note.get("note_system_id"):
            problems.append(f"{note.get('note_id')} 缺少 note_system_id")
        marker = str(note.get("marker", ""))
        marker_status = note.get("marker_status", "")
        if not marker and marker_status not in ("missing", "ocr_error", "unknown"):
            problems.append(f"{note.get('note_id')} 缺少 marker/marker_status")
        if (data.get("annotation_status") == "human_confirmed"
                and re.fullmatch(r"n\d+", marker)
                and marker_status != "literal"
                and not note.get("synthetic_marker_allowed")):
            problems.append(f"{note.get('note_id')} 仍使用合成 marker {marker}")
        if marker_status == "missing" and marker:
            problems.append(f"{note.get('note_id')} marker_status=missing 但 marker 非空")
        if not note.get("line_ids"):
            problems.append(f"{note.get('note_id')} 缺少 line_ids")
        if len(note.get("line_roles", [])) != len(note.get("line_ids", [])):
            problems.append(f"{note.get('note_id')} line_ids/line_roles 长度不一致")
        missing = set(note.get("line_ids", [])) - known
        if missing:
            problems.append(f"{note.get('note_id')} 引用未知 line_id")
        for role in note.get("line_roles", []):
            if role not in LINE_ROLES:
                problems.append(f"非法 line_role: {role}")
        if data.get("region_type") and data["region_type"] not in REGION_TYPES:
            problems.append(f"非法 region_type: {data['region_type']}")
    return problems


def validate_sample_dir(path: str | Path) -> list[str]:
    root = Path(path)
    problems: list[str] = []
    manifest = root / "manifest.json"
    annotation = root / "annotation.json"
    if not manifest.is_file():
        return ["缺少 manifest.json"]
    if not annotation.is_file():
        return ["缺少 annotation.json"]
    data = json.loads(annotation.read_text(encoding="utf-8"))
    problems.extend(validate_annotation(data))
    for name in ("page.png", "ocr.json"):
        if not (root / name).is_file():
            problems.append(f"缺少 {name}")
    return problems
