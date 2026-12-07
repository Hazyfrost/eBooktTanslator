"""Command line entry point: doctor / init / version.

The GUI (phase 7) uses the same application services; the CLI exists so every
stage can be verified without a display and so failures are reproducible.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path

from . import __version__
from .config import Config
from .doctor import render_text, run_doctor
from .logging_setup import setup_logging

EXIT_OK, EXIT_FAIL, EXIT_USAGE = 0, 1, 2


def _utf8_stdio() -> None:
    """When output is redirected, emit UTF-8 so logs and CI captures are readable.

    An interactive Windows console uses the Unicode API already; reconfiguring
    it would break the code page, so only redirected streams are touched.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "isatty") and not stream.isatty() and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ip2e", description="Intelligent PDF to EPUB")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", help="配置文件路径（默认 ./config.yaml）")
    sub = parser.add_subparsers(dest="command")

    doctor = sub.add_parser("doctor", help="检查运行环境（不安装任何东西）")
    doctor.add_argument("--json", action="store_true", help="输出 JSON 报告")
    doctor.add_argument("--no-log", action="store_true", help="不写日志文件")

    init = sub.add_parser("init", help="生成 config.yaml 与工作目录")
    init.add_argument("--dir", default=".", help="项目根目录，默认当前目录")
    init.add_argument("--force", action="store_true", help="覆盖已有 config.yaml")

    prepare = sub.add_parser("prepare", help="M1：导入 PDF、修复、渲染、质量分析")
    prepare.add_argument("--pdf", required=True, help="输入 PDF")
    prepare.add_argument("--project", required=True, help="输出项目目录")
    prepare.add_argument("--dpi", type=int, default=400, help="渲染 DPI，默认 400")
    prepare.add_argument("--max-pages", type=int, default=0, help="只处理前 N 页（0=全部）")
    prepare.add_argument("--no-preprocess", action="store_true", help="只分析，不生成处理图")
    prepare.add_argument("--profile", choices=["light", "old_book", "aggressive"],
                         default=None, help="预处理强度，默认取配置")
    prepare.add_argument("--json", action="store_true", help="输出 JSON 摘要")

    parse = sub.add_parser("parse", help="M2：MinerU 版面 + PP-OCRv6 OCR + 融合")
    parse.add_argument("--project", required=True, help="M1 生成的项目目录")
    parse.add_argument("--max-pages", type=int, default=0, help="只处理前 N 页（0=全部）")
    parse.add_argument("--no-mineru", action="store_true", help="不运行 MinerU（仅 OCR/退化布局）")
    parse.add_argument("--no-ocr", action="store_true", help="不运行 OCR（仅 MinerU 版面）")
    parse.add_argument("--no-reocr", action="store_true", help="关闭低置信行二次识别")
    parse.add_argument("--resume", action="store_true", help="复用未变化的页面 layout.json")
    parse.add_argument("--json", action="store_true", help="输出 JSON 摘要")

    reocr = sub.add_parser("reocr", help="单页或局部区域重新 OCR")
    reocr.add_argument("--project", required=True, help="项目目录")
    reocr.add_argument("--page", type=int, required=True, help="页码（从 1 开始）")
    reocr.add_argument("--bbox", help="局部区域像素坐标 x0,y0,x1,y1（省略则整页）")
    reocr.add_argument("--json", action="store_true", help="输出 JSON")

    structure = sub.add_parser("structure", help="M4：段落/章节/脚注结构重建")
    structure.add_argument("--project", required=True, help="项目目录")
    structure.add_argument("--json", action="store_true", help="输出 JSON")

    correct = sub.add_parser("correct", help="M5：AI 校对（默认 mock，不联网）")
    correct.add_argument("--project", required=True, help="项目目录")
    correct.add_argument("--provider", choices=["mock", "openai"], default="mock")
    correct.add_argument("--max-paragraphs", type=int, default=0, help="只处理前 N 段")
    correct.add_argument("--round2", action="store_true", help="额外跑上下文轮")
    correct.add_argument("--round3", action="store_true", help="术语一致性轮（读 terms.json）")
    correct.add_argument("--round4", action="store_true", help="视觉复核轮（需 vision 模型）")
    correct.add_argument("--json", action="store_true", help="输出 JSON")

    spread = sub.add_parser("spread", help="双页扫描检测与分割（OCR 之前）")
    spread.add_argument("--project", required=True, help="项目目录")
    spread.add_argument("--force", action="store_true", help="忽略缓存重新检测")
    spread.add_argument("--manual", default="",
                        help="人工指定：页码:中缝比例 或 页码:single，逗号分隔，如 3:0.48,5:single")
    spread.add_argument("--json", action="store_true", help="输出 JSON")
    apply_cmd = sub.add_parser("apply", help="把 auto revisions 应用到结构层")
    apply_cmd.add_argument("--project", required=True, help="项目目录")
    apply_cmd.add_argument("--json", action="store_true", help="输出 JSON")
    epub = sub.add_parser("epub", help="生成 EPUB 3 并自检/EPUBCheck")
    epub.add_argument("--project", required=True, help="项目目录")
    epub.add_argument("--output", default="", help="EPUB 输出路径")
    epub.add_argument("--skip-epubcheck", action="store_true", help="跳过 EPUBCheck")
    epub.add_argument("--preserve-pdf-layout", action="store_true",
                      help="保留原 PDF 页码、页眉与分页边界")
    epub.add_argument("--json", action="store_true", help="输出 JSON")
    audit = sub.add_parser("audit-spreads", help="审计 42 页疑似双页（OCR 中缝判定）")
    audit.add_argument("--project", required=True, help="项目目录")
    audit.add_argument("--pages", default="", help="只审计指定物理页，逗号分隔")
    audit.add_argument("--limit", type=int, default=0, help="最多审计 N 页")
    audit.add_argument("--json", action="store_true", help="输出 JSON")
    asset_audit = sub.add_parser("audit-assets", help="A4：独立页面视觉资产巡检")
    asset_audit.add_argument("--project", required=True, help="项目目录")
    asset_audit.add_argument("--json", action="store_true", help="输出 JSON")
    cache_backfill = sub.add_parser("cache-backfill", help="B2：为历史 layout 补内容 hash/cache_key")
    cache_backfill.add_argument("--project", required=True, help="项目目录")
    cache_backfill.add_argument("--json", action="store_true", help="输出 JSON")
    migrate_ids = sub.add_parser("migrate-ids", help="B1：旧顺序段落 ID → 稳定 provenance ID")
    migrate_ids.add_argument("--project", required=True, help="项目目录")
    migrate_ids.add_argument("--old-structure", required=True, help="旧 structure.json 备份")
    migrate_ids.add_argument("--json", action="store_true", help="输出 JSON")
    artifact_audit = sub.add_parser("audit-artifacts", help="A2：artifact/orphan 可追溯审计")
    artifact_audit.add_argument("--project", required=True, help="项目目录")
    artifact_audit.add_argument("--apply", action="store_true", help="回填 classification_reason")
    artifact_audit.add_argument("--json", action="store_true", help="输出 JSON")
    final_audit = sub.add_parser("audit-spreads-final", help="A1：208 页最终双页审计")
    final_audit.add_argument("--project", required=True, help="项目目录")
    final_audit.add_argument("--json", action="store_true", help="输出 JSON")
    apply_audit = sub.add_parser("apply-spreads-audit", help="把审计为双页的页面写回并重建逻辑页")
    apply_audit.add_argument("--project", required=True, help="项目目录")
    apply_audit.add_argument("--json", action="store_true", help="输出 JSON")
    assets = sub.add_parser("assets", help="M8.2：提取图片/表格/公式/封面")
    assets.add_argument("--project", required=True, help="项目目录")
    assets.add_argument("--json", action="store_true", help="输出 JSON")
    audit_notes = sub.add_parser("audit-notes", help="M8.3：审计脚注匹配")
    audit_notes.add_argument("--project", required=True, help="项目目录")
    audit_notes.add_argument("--json", action="store_true", help="输出 JSON")
    apply_notes = sub.add_parser("apply-notes-audit", help="把脚注审计结果写回 structure.json")
    apply_notes.add_argument("--project", required=True, help="项目目录")
    metadata = sub.add_parser("metadata", help="M8.4：识别/修改 EPUB 元数据")
    metadata.add_argument("--project", required=True, help="项目目录")
    metadata.add_argument("--title", default="", help="覆盖书名")
    metadata.add_argument("--author", default="", help="覆盖作者（可重复用逗号分隔）")
    metadata.add_argument("--language", default="", help="覆盖语言，如 en / zh")
    metadata.add_argument("--publisher", default="", help="出版社")
    metadata.add_argument("--year", default="", help="出版年份")
    metadata.add_argument("--json", action="store_true", help="输出 JSON")
    db = sub.add_parser("db", help="M10：同步项目 SQLite 数据库")
    db.add_argument("--project", required=True, help="项目目录")
    db.add_argument("--json", action="store_true", help="输出 JSON")
    orphans = sub.add_parser("resolve-orphans", help="M10.2：归类/重绑已有文档的孤立行")
    orphans.add_argument("--project", required=True, help="项目目录")
    orphans.add_argument("--apply", action="store_true", help="写回 document.json（保留备份）")
    orphans.add_argument("--json", action="store_true", help="输出 JSON")
    merges = sub.add_parser("audit-merges", help="M10.4：审计跨页段落合并")
    merges.add_argument("--project", required=True, help="项目目录")
    merges.add_argument("--json", action="store_true", help="输出 JSON")

    sub.add_parser("version", help="打印版本")
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_stdio()
    args = build_parser().parse_args(argv)
    if args.command in (None, "version"):
        print(f"Intelligent PDF to EPUB {__version__}")
        return EXIT_OK if args.command == "version" else EXIT_USAGE

    try:
        cfg = Config.load(args.config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"配置错误: {exc}", file=sys.stderr)
        return EXIT_USAGE

    if args.command == "init":
        return _init(cfg, Path(args.dir), force=args.force)
    if args.command == "doctor":
        return _doctor(cfg, as_json=args.json, log=not args.no_log)
    if args.command == "prepare":
        return _prepare(cfg, args)
    if args.command == "parse":
        return _parse(cfg, args)
    if args.command == "reocr":
        return _reocr(cfg, args)
    if args.command == "structure":
        return _structure(cfg, args)
    if args.command == "correct":
        return _correct(cfg, args)
    if args.command == "spread":
        return _spread(cfg, args)
    if args.command == "apply":
        return _apply(cfg, args)
    if args.command == "epub":
        return _epub(cfg, args)
    if args.command == "audit-spreads":
        return _audit_spreads(cfg, args)
    if args.command == "audit-spreads-final":
        return _audit_spreads_final(cfg, args)
    if args.command == "audit-artifacts":
        return _audit_artifacts(cfg, args)
    if args.command == "migrate-ids":
        return _migrate_ids(cfg, args)
    if args.command == "cache-backfill":
        return _cache_backfill(cfg, args)
    if args.command == "audit-assets":
        return _audit_assets(cfg, args)
    if args.command == "apply-spreads-audit":
        return _apply_spreads_audit(cfg, args)
    if args.command == "assets":
        return _assets(cfg, args)
    if args.command == "audit-notes":
        return _audit_notes(cfg, args)
    if args.command == "apply-notes-audit":
        return _apply_notes_audit(cfg, args)
    if args.command == "metadata":
        return _metadata(cfg, args)
    if args.command == "db":
        return _db(cfg, args)
    if args.command == "resolve-orphans":
        return _resolve_orphans(cfg, args)
    if args.command == "audit-merges":
        return _audit_merges(cfg, args)
    return EXIT_USAGE


def _doctor(cfg: Config, *, as_json: bool, log: bool) -> int:
    if log:
        setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level)
    report = run_doctor(cfg)
    if as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    return EXIT_OK if not report.failures else EXIT_FAIL


def _prepare(cfg: Config, args: argparse.Namespace) -> int:
    from .pdf.stage import prepare_pdf

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    profile = args.profile or cfg.image.profile

    def progress(message: str, done: int, total: int) -> None:
        if done in (0, total) or total <= 12 or done % max(1, total // 10) == 0:
            print(f"[{done}/{total}] {message}", flush=True)

    try:
        result = prepare_pdf(
            args.pdf, args.project, dpi=args.dpi,
            preprocess_images=not args.no_preprocess, profile=profile,
            limit=args.max_pages or None, progress=progress,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"处理失败: {exc}", file=sys.stderr)
        return EXIT_FAIL

    issues = sum(len(page.quality.get("issues", [])) for page in result.pages)
    processed = sum(1 for page in result.pages if page.processed)
    payload = {
        "project": str(result.project_dir),
        "kind": result.info.get("kind"),
        "pages": len(result.pages),
        "repaired": result.repair.repaired,
        "repair_method": result.repair.method,
        "issues": issues,
        "processed_pages": processed,
        "elapsed_sec": round(result.elapsed_sec, 2),
        "report": str(result.report_path),
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"项目: {payload['project']}")
        print(f"类型: {payload['kind']}  页数: {payload['pages']}  "
              f"修复: {payload['repair_method']}")
        print(f"问题: {issues} 处  生成处理图: {processed} 页  "
              f"耗时: {payload['elapsed_sec']}s")
        print(f"报告: {payload['report']}")
    return EXIT_OK


def _parse(cfg: Config, args: argparse.Namespace) -> int:
    from .document.stage import build_layout

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)

    def progress(message: str, done: int, total: int) -> None:
        if done in (0, total) or total <= 12 or done % max(1, total // 10) == 0:
            print(f"[{done}/{total}] {message}", flush=True)

    try:
        result = build_layout(
            args.project, cfg, max_pages=args.max_pages or None,
            use_mineru=not args.no_mineru, use_ocr=not args.no_ocr,
            reocr=not getattr(args, "no_reocr", False),
            progress=progress, resume=getattr(args, "resume", False),
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"处理失败: {exc}", file=sys.stderr)
        return EXIT_FAIL

    payload = result.to_dict()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        stats = payload["stats"]
        print(f"文档: {payload['document']}")
        print(f"页数: {stats['pages']} 块: {stats['blocks']} 行: {stats['lines']} "
              f"平均置信度: {stats['avg_score']} 孤立行: {stats['orphan_lines']}")
        print(f"MinerU: {stats['mineru_version'] or '未使用'} "
              f"({payload['mineru_elapsed_sec']}s)  OCR: {stats['ocr_model'] or '未使用'}")
        print(f"总耗时: {stats['elapsed_sec']}s")
    return EXIT_OK


def _reocr(cfg: Config, args: argparse.Namespace) -> int:
    from .document.stage import reocr_page

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    bbox = None
    if args.bbox:
        try:
            bbox = [float(part) for part in args.bbox.split(",")]
            if len(bbox) != 4:
                raise ValueError
        except ValueError:
            print("--bbox 需要 4 个数字: x0,y0,x1,y1", file=sys.stderr)
            return EXIT_USAGE
    try:
        result = reocr_page(args.project, cfg, args.page, bbox=bbox)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"重识别失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"第 {args.page} 页: {len(result['lines'])} 行，"
              f"平均置信度 {result['avg_score']}")
    return EXIT_OK


def _structure(cfg: Config, args: argparse.Namespace) -> int:
    from .document.structure import structure_project

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    try:
        result, path = structure_project(args.project)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"结构重建失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    payload = {**result.stats, "path": str(path)}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        stats = result.stats
        print(f"结构: {path}")
        print(f"章节: {stats['chapters']}  段落: {stats['paragraphs']} "
              f"(跨页合并 {stats['merged_paragraphs']})")
        print(f"脚注: {stats['notes']}（匹配 {stats['notes_matched']}，"
              f"未匹配 {stats['notes_unmatched']}）")
        print(f"剔除页眉页脚: {stats['headers_removed']}  "
              f"阅读顺序问题: {stats['reading_order_issues']}")
    return EXIT_OK


def _correct(cfg: Config, args: argparse.Namespace) -> int:
    from .ai.provider import provider_from_config
    from .ai.stage import correct_project

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    try:
        provider = provider_from_config(cfg, mock=args.provider == "mock")
    except Exception as exc:  # noqa: BLE001 - config/provider error
        print(f"AI 初始化失败: {exc}", file=sys.stderr)
        return EXIT_FAIL

    def progress(message: str, done: int, total: int) -> None:
        if done in (0, total) or total <= 12 or done % max(1, total // 10) == 0:
            print(f"[{done}/{total}] {message}", flush=True)

    rounds_list = ["round1"]
    if args.round2:
        rounds_list.append("round2")
    if args.round3:
        rounds_list.append("round3")
    if args.round4:
        rounds_list.append("round4")
    rounds = tuple(rounds_list)
    try:
        result = correct_project(
            args.project, cfg, provider=provider,
            max_paragraphs=args.max_paragraphs or None,
            rounds=rounds, progress=progress)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"AI 校对失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    finally:
        provider.close()

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        stats = result.report
        print(f"段落: {stats['paragraphs_processed']}/{stats['paragraphs_total']}  "
              f"调用: {stats['calls']}  成本: ${stats['cost_usd']}")
        print(f"自动通过: {stats['auto']}  待复核: {stats['review']}  "
              f"拒绝: {stats['rejected']}  未修改: {stats['unchanged']}")
        print(f"复核队列: {stats['queue']} 条  ->  {result.queue_path}")
        print(f"修改记录: {result.revisions_path}")
    return EXIT_OK


def _spread(cfg: Config, args: argparse.Namespace) -> int:
    from .spread.stage import split_project

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    manual: dict[int, float | str] = {}
    if args.manual:
        for part in args.manual.split(","):
            part = part.strip()
            if not part:
                continue
            try:
                page_text, value = part.split(":", 1)
                page = int(page_text)
                manual[page] = "single" if value == "single" else float(value)
            except ValueError:
                print(f"--manual 格式错误: {part}", file=sys.stderr)
                return EXIT_USAGE

    def progress(message: str, done: int, total: int) -> None:
        if done in (0, total) or total <= 12 or done % max(1, total // 10) == 0:
            print(f"[{done}/{total}] {message}", flush=True)

    try:
        result = split_project(args.project, cfg, force=args.force,
                               manual=manual, progress=progress)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"双页分割失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        stats = result.stats
        print(f"物理页: {stats['physical_pages']} -> 逻辑页: {stats['logical_pages']}  "
              f"分割: {stats['spreads_split']}  保留单页: {stats['kept_single']}")
        print(f"清单: {result.manifest_path}")
        print(f"逻辑 PDF: {result.logical_pdf}")
    return EXIT_OK


def _apply(cfg: Config, args: argparse.Namespace) -> int:
    from .ai.apply import apply_auto_revisions

    try:
        result = apply_auto_revisions(args.project)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"应用修改失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"已应用 {result['applied']}/{result['total_revisions']} 条 auto 修改")
        print(f"输出: {result['path']}")
    return EXIT_OK


def _epub(cfg: Config, args: argparse.Namespace) -> int:
    from .epub.stage import build_project_epub

    if args.skip_epubcheck:
        cfg.epub.run_epubcheck = False
    if getattr(args, "preserve_pdf_layout", False):
        cfg.epub.preserve_pdf_layout = True
    try:
        result = build_project_epub(args.project, cfg,
                                    args.output or None)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"EPUB 生成失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"EPUB: {result['path']}")
        print(f"章节: {result['chapters']}  脚注: {result['notes']}")
        print(f"结构自检: {'通过' if result['validation']['ok'] else '失败'}")
        if result["validation"]["problems"]:
            for problem in result["validation"]["problems"][:10]:
                print(f"  - {problem}")
        epubcheck = result.get("epubcheck")
        if epubcheck:
            status = "通过" if epubcheck.get("ok") else "未通过"
            print(f"EPUBCheck: {status}（ran={epubcheck.get('ran')}）")
            for error in (epubcheck.get("errors") or [])[:10]:
                print(f"  - {error}")
    return EXIT_OK if result["validation"]["ok"] else EXIT_FAIL


def _audit_assets(cfg: Config, args: argparse.Namespace) -> int:
    from .document.page_assets import audit_page_assets

    try:
        result = audit_page_assets(args.project)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"页面资产巡检失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"检查逻辑页 {result['pages_checked']}；候选 {result['candidates']}；已有资产 {result['existing_assets']}")
        print(f"报告: {Path(args.project) / 'assets_final_audit.json'}")
    return EXIT_OK

def _cache_backfill(cfg: Config, args: argparse.Namespace) -> int:
    from .document.cache import backfill_layout_cache

    try:
        result = backfill_layout_cache(args.project, cfg)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"缓存回填失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"更新 layout {result['updated']}；cache_entries {result['cache_entries']}")
    return EXIT_OK

def _migrate_ids(cfg: Config, args: argparse.Namespace) -> int:
    from .document.id_migration import migrate_ids

    try:
        result = migrate_ids(args.project, args.old_structure)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"ID 迁移失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"旧/新段落 {result['old_paragraphs']}/{result['new_paragraphs']}；映射 {result['mapped']}；无法唯一匹配 {result['ambiguous']}")
        print(f"revisions 更新 {result['revisions_updated']}；review_queue 更新 {result['queue_updated']}")
    return EXIT_OK

def _audit_artifacts(cfg: Config, args: argparse.Namespace) -> int:
    from .document.artifact_audit import audit_artifacts

    try:
        result = audit_artifacts(args.project, apply=args.apply)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"artifact 审计失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"artifact {result['artifact_total']}（有文本 {result['artifact_with_text']} / 空 {result['artifact_empty']}）")
        print(f"需人工复核 {result['artifact_needs_review']}；orphan {result['orphan_total']} 块 / {result['orphan_lines']} 行")
        print(f"报告: {Path(args.project) / 'artifacts_final_audit.json'}")
    return EXIT_OK

def _audit_spreads_final(cfg: Config, args: argparse.Namespace) -> int:
    from .spread.final_audit import audit_final_spreads

    try:
        result = audit_final_spreads(args.project)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"最终双页审计失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    summary = {key: result[key] for key in ("pages_total", "split", "single",
                                           "mapping_ok", "ocr_audited",
                                           "mapping_only", "needs_manual_review")}
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"物理页 {result['pages_total']} / split {result['split']} / single {result['single']}")
        print(f"映射正确 {result['mapping_ok']} / OCR 审计 {result['ocr_audited']} / 仅映射 {result['mapping_only']}")
        print(f"需人工复核 {result['needs_manual_review']}")
        print(f"报告: {Path(args.project) / 'spreads_final_audit.json'}")
    return EXIT_OK

def _audit_spreads(cfg: Config, args: argparse.Namespace) -> int:
    from .spread.audit import audit_suspect_pages

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    pages = None
    if args.pages:
        try:
            pages = [int(part) for part in args.pages.split(",") if part.strip()]
        except ValueError:
            print("--pages 需要逗号分隔的页码", file=sys.stderr)
            return EXIT_USAGE

    def progress(message: str, done: int, total: int) -> None:
        if done in (0, total) or total <= 12 or done % max(1, total // 5) == 0:
            print(f"[{done}/{total}] {message}", flush=True)

    try:
        result = audit_suspect_pages(args.project, cfg, pages=pages,
                                     limit=args.limit or None, progress=progress)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"审计失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"审计页数: {result['pages_total']}  "
              f"判定双页: {result['split']}  单页: {result['single']}  "
              f"无法判断: {result['uncertain']}")
        print(f"报告: {result['path']}")
    return EXIT_OK


def _apply_spreads_audit(cfg: Config, args: argparse.Namespace) -> int:
    from .spread.audit import apply_audit

    setup_logging(cfg.resolve(cfg.app.log_dir), cfg.app.log_level, console=False)
    try:
        result = apply_audit(args.project, cfg)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"应用审计失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"写回双页: {result['applied']}  逻辑页: {result['logical_pages']}")
        print(f"分割: {result['stats']['spreads_split']}  "
              f"保留单页: {result['stats']['kept_single']}")
    return EXIT_OK


def _assets(cfg: Config, args: argparse.Namespace) -> int:
    from .document.assets import extract_assets

    try:
        result = extract_assets(args.project)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"资源提取失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result["counts"], ensure_ascii=False, indent=2))
    else:
        counts = result["counts"]
        print(f"图片: {counts['image']}  表格: {counts['table']}  "
              f"公式: {counts['formula']}  封面: {counts['cover']}")
        print(f"清单: {Path(args.project) / 'assets_manifest.json'}")
    return EXIT_OK


def _audit_notes(cfg: Config, args: argparse.Namespace) -> int:
    from .document.footnotes import audit_notes

    try:
        result = audit_notes(args.project)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"脚注审计失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps({k: result[k] for k in ("notes_total", "matched", "unmatched", "path")},
                         ensure_ascii=False, indent=2))
    else:
        print(f"脚注: {result['notes_total']}  匹配: {result['matched']}  "
              f"未匹配: {result['unmatched']}")
        print(f"报告: {result['path']}")
    return EXIT_OK


def _apply_notes_audit(cfg: Config, args: argparse.Namespace) -> int:
    from .document.footnotes import apply_notes_audit

    try:
        result = apply_notes_audit(args.project)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"写回脚注失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    print(f"写回匹配脚注: {result['applied']}/{result['notes_total']}")
    return EXIT_OK


def _metadata(cfg: Config, args: argparse.Namespace) -> int:
    from .metadata import detect_metadata

    project = Path(args.project).expanduser().resolve()
    path = project / "metadata_override.json"
    existing = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            existing = {}
    for key in ("title", "language", "publisher", "year"):
        value = getattr(args, key, "")
        if value:
            existing[key] = value
    if args.author:
        existing["authors"] = [part.strip() for part in args.author.split(",") if part.strip()]
    if any((args.title, args.author, args.language, args.publisher, args.year)):
        path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    result = detect_metadata(project)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"书名: {result['title']}")
        print(f"作者: {', '.join(result['authors']) or '(未知)'}")
        print(f"语言: {result['language']}  来源: {result['sources']}")
        print(f"清单: {path}")
    return EXIT_OK


def _db(cfg: Config, args: argparse.Namespace) -> int:
    from .database import sync_project

    try:
        result = sync_project(args.project)
    except (sqlite3.Error, OSError, ValueError) as exc:
        print(f"数据库同步失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"数据库: {result['database']}")
        print("  " + "  ".join(f"{key}={value}"
                               for key, value in result["tables"].items()))
    return EXIT_OK


def _resolve_orphans(cfg: Config, args: argparse.Namespace) -> int:
    from .document.repair import resolve_project_orphans

    try:
        result = resolve_project_orphans(args.project, apply=args.apply)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"孤立行处理失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"孤立行: {result['before_orphan_lines']} -> {result['after_orphan_lines']}")
        print(f"重绑: {result['rebound']}  页码: {result['page_numbers']}  "
              f"页眉页脚: {result['headers']}  图注: {result['captions']}  扫描伪影: {result['artifacts']}  "
              f"未解决: {result['unresolved']}")
        print("已写回 document.json（备份 document_pre_orphans.json）" if args.apply
              else "演练模式，未写回；加 --apply 写回")
    return EXIT_OK


def _audit_merges(cfg: Config, args: argparse.Namespace) -> int:
    from .document.merge_audit import audit_merges

    try:
        result = audit_merges(args.project)
    except (FileNotFoundError, OSError, ValueError) as exc:
        print(f"合并审计失败: {exc}", file=sys.stderr)
        return EXIT_FAIL
    if args.json:
        print(json.dumps({key: result[key] for key in ("merged_total", "good", "suspect")},
                         ensure_ascii=False, indent=2))
    else:
        print(f"跨页合并: {result['merged_total']}  正常: {result['good']}  "
              f"可疑: {result['suspect']}")
        print(f"报告: {Path(args.project) / 'merge_audit.json'}")
    return EXIT_OK


def _init(cfg: Config, target: Path, *, force: bool) -> int:
    target = target.expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    cfg.base_dir = target
    cfg.ensure_dirs()
    config_path = target / "config.yaml"
    example = Path(__file__).resolve().parent.parent / "config.example.yaml"
    if config_path.exists() and not force:
        print(f"已存在 {config_path}（用 --force 覆盖）")
    elif example.is_file():
        shutil.copyfile(example, config_path)
        print(f"已写入 {config_path}")
    else:
        config_path.write_text("# 见 docs/PLAN.md\n", encoding="utf-8")
        print(f"已写入最小配置 {config_path}")
    print(f"工作目录: {target}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
