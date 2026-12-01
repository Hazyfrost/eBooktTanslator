"""Verify the new add-ons without any network access.

Covers: runtime connection config, provider presets / model names, key masking,
model-list fallback, image inventory, selective image-text translation, alt
rewriting, the exported ''图片文字译文'' appendix, link stability and re-import.

Run:  ET_LLM_MOCK=1 .venv/Scripts/python.exe scripts/verify_addons.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-addons-"))))

from app import config, connections, epub_io, images as image_mod, store  # noqa: E402
from app.pipeline import Pipeline, import_book  # noqa: E402
from app.schemas import ConnectionPayload, TranslationSettings  # noqa: E402
from scripts.make_sample_epub import build  # noqa: E402


def check(failures: list[str], ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        failures.append(label)


def main() -> int:
    failures: list[str] = []

    # ---- 1. connection configuration -------------------------------------
    fake_key = "sk-or-v1-abcdefghijklmnopqrstuvwxyz123456"
    connections.save({
        "provider": "openrouter", "base_url": "https://openrouter.ai/api/v1",
        "api_key": fake_key, "model": "openai/gpt-4o-mini",
        "vision_model": "openai/gpt-4o", "site_url": "https://example.org",
        "site_title": "ebook-translator", "mock": False, "timeout": 90,
        "local_enabled": True, "local_base_url": "http://127.0.0.1:11434/v1",
        "local_model": "qwen3:8b", "local_timeout": 45,
        "local_auto_review": True,
    })
    e = connections.effective()
    check(failures, e["provider"] == "openrouter" and e["base_url"].endswith("openrouter.ai/api/v1"),
          "OpenRouter 预设地址生效")
    check(failures, e["model"] == "openai/gpt-4o-mini" and e["vision_model"] == "openai/gpt-4o",
          "主模型与视觉模型可分别指定并保存")
    pub = connections.public_config()
    check(failures, pub["api_key"] == "" and fake_key not in json.dumps(pub, ensure_ascii=False),
          "密钥不回显给界面")
    check(failures, connections.extra_headers(e).get("HTTP-Referer") == "https://example.org",
          "OpenRouter 可选请求头已生成")
    check(failures, ConnectionPayload(provider="local").provider == "local"
          and ConnectionPayload(provider="anthropic").provider == "anthropic",
          "本地部署与新服务商能通过连接保存请求的校验")
    presets = {p["id"]: p for p in connections.status()["presets"]}
    expected_providers = {"anthropic", "gemini", "xai", "mistral", "moonshot", "zhipu",
                          "qwen", "siliconflow", "groq", "together", "fireworks",
                          "cerebras", "github"}
    check(failures, expected_providers <= set(presets),
          "服务商预设包含 Claude / Gemini / Grok / Kimi / GLM / Qwen / SiliconFlow / Groq 等")
    check(failures, all(p.get("group") for p in presets.values()),
          "服务商预设带有分组，界面可按组展示")
    local = connections.local_effective()
    check(failures, local["enabled"] and local.get("auto_review")
          and local["base_url"].endswith(":11434/v1")
          and local["model"] == "qwen3:8b",
          "本地模型与联网服务商可同时保存并独立读取")
    ui_js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    check(failures, "optgroup label='" in ui_js and "grouped[group]" in ui_js,
          "连接设置按服务商分组渲染预设")
    anthropic_headers = connections.extra_headers({
        "provider": "anthropic", "api_key": "sk-ant-test", "site_url": "", "site_title": ""})
    check(failures, anthropic_headers.get("anthropic-version") == "2023-06-01",
          "Anthropic OpenAI 兼容接口带 anthropic-version 头")
    check(failures, "Gemini" in connections.provider_model_hint("gemini", "gpt-4o")
          and not connections.provider_model_hint("gemini", "gemini-2.5-pro"),
          "新服务商对错配模型名给出提示，匹配模型不误报")
    check(failures, connections.is_mock() is True, "ET_LLM_MOCK=1 时强制离线，不发网络请求")
    t = connections.test_connection(False)
    check(failures, (not t["ok"]) and "离线模拟" in t["error"], "离线模式下连通性测试拒绝联网")
    m = connections.fetch_models(True)
    check(failures, m["source"] == "presets" and len(m["models"]) > 0,
          "无网络时模型列表回退为内置常用模型名")

    # ---- 1b. Batch-only variants are unusable for synchronous translation --
    check(failures, connections.batch_only_model("openai/gpt-6-sol:batch")
          and not connections.batch_only_model("openai/gpt-6-sol")
          and "批量" in connections.model_warning("openai/gpt-6-sol:batch"),
          "识别 OpenRouter 的 :batch 异步批量变体并给出可操作提示")
    parsed = connections._models_from_payload(
        {"data": [{"id": "openai/gpt-6-sol:batch"}, {"id": "openai/gpt-6-sol"}]})
    check(failures, any(x["batch_only"] for x in parsed)
          and any(not x["batch_only"] for x in parsed),
          "模型目录同时标注可用与仅批量两类模型")
    os.environ["ET_LLM_MOCK"] = "0"
    try:
        connections.save({"provider": "openrouter", "api_key": fake_key,
                          "model": "openai/gpt-6-sol:batch", "mock": False})
        bt = connections.test_connection(False)
        check(failures, (not bt["ok"]) and "batch" in bt["error"].lower(),
              "连通性测试在发出请求前拒绝批量变体")
        st = connections.status()
        check(failures, bool(st["model_warning"]) and st["mode"] == "live",
              "状态接口常显模型不可用的警告")
        from fastapi import HTTPException  # noqa: E402
        from app.main import _require_live_model  # noqa: E402
        try:
            _require_live_model()
            blocked = False
        except HTTPException as exc:
            blocked = "batch" in str(exc.detail).lower()
        check(failures, blocked, "翻译与试译前明确拦截批量变体")
    finally:
        os.environ["ET_LLM_MOCK"] = "1"
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    check(failures, 'id="connModelWarn"' in html and "batch_only" in js
          and "仅批量" in js and "!m.batch_only" in js,
          "界面常显模型警告、目录标注并不再推荐批量变体")
    check(failures, "btnFixBatchModel" in js and "replace(/:batch$/i" in js,
          "提供一键改用同名实时模型的修复入口")

    # Custom endpoint with no model name -> must be detected as missing.
    connections.save({"provider": "custom", "base_url": "http://127.0.0.1:9/v1",
                      "model": "", "api_key": "sk-x", "mock": False})
    e2 = connections.effective()
    check(failures, e2["model"] == "", "自定义端点未指定模型时可被明确拦截")
    from fastapi import HTTPException  # noqa: E402
    from app import main as main_app  # noqa: E402
    saved_mock_env = os.environ.pop("ET_LLM_MOCK", None)  # temporarily allow live mode
    try:
        blocked = False
        try:
            main_app._require_live_model()
        except HTTPException as exc:
            blocked = exc.status_code == 400 and "模型" in str(exc.detail)
        check(failures, blocked, "联网且未指定模型时，翻译入口被明确拦截（不发请求）")
    finally:
        if saved_mock_env is not None:
            os.environ["ET_LLM_MOCK"] = saved_mock_env
    # Restore a sane OpenRouter config for the rest of the run.
    connections.save({"provider": "openrouter", "base_url": "https://openrouter.ai/api/v1",
                      "api_key": fake_key, "model": "openai/gpt-4o-mini", "mock": False})

    # ---- 2. image inventory ----------------------------------------------
    src = ROOT / "data" / "sample" / "sample.epub"
    build(src)
    ms, rep = import_book(src)
    recs = store.load_images(ms.book_id)
    check(failures, len(recs) >= 2, f"扫描到 EPUB 图片（{len(recs)} 张）")
    big = next((r for r in recs if r["filename"] == "figure2.png"), None)
    check(failures, big is not None and big["mime"] == "image/png" and big["size"] > 1000,
          "含英文文字的样例 PNG 可展示（有真实字节与 MIME）")
    if big is None:
        print(json.dumps({"ok": False, "failures": failures}, ensure_ascii=False))
        return 1
    check(failures, "Figure 2" in big.get("caption", ""), "图注与图片建立了关联")

    # ---- 3. selective image-text translation -------------------------------
    image_mod.select(ms.book_id, [big["image_id"]])
    task = image_mod.translate_selected(ms.book_id, [big["image_id"]])
    check(failures, task["state"] == "done" and task["done"] >= 1, "选中的图片完成翻译流程")
    recs = store.load_images(ms.book_id)
    big = next(r for r in recs if r["image_id"] == big["image_id"])
    other = next((r for r in recs if r["image_id"] != big["image_id"]), None)
    check(failures, big["status"] == "translated" and bool(big["translation"]),
          "图内原文与中文译文已写入项目记录")
    check(failures, other is not None and other["status"] == "pending",
          "未勾选的图片保持原状（按图选择生效）")
    check(failures, "离线模拟" in big["note"] or "模拟" in big["translation"],
          "离线模式明确标注为占位结果")

    # ---- 4. export with appendix, links untouched --------------------------
    store.save_settings(ms.book_id, TranslationSettings(
        image_policy="translate_selected_images", image_confirmed=True,
        include_image_appendix=True))
    p = Pipeline(ms.book_id)
    p.run_full()
    exported = p.export("附加功能验证.epub")
    check(failures, bool(exported["ok"]), "加入图片附录后结构校验仍通过")
    check(failures, bool(exported["images"]["appendix_written"]), "报告标记图片文字附录已写入")
    epub_path = Path(exported["export_path"])
    entries = epub_io.read_entries(epub_path)
    check(failures, any(n.endswith(epub_io.IMAGE_APPENDIX_NAME) for n in entries),
          "导出 EPUB 内含独立「图片文字译文」文档")
    appendix = epub_io.read_image_appendix(epub_path)
    check(failures, big["image_id"] in appendix and bool(appendix[big["image_id"]]["translation"]),
          "附录内容可被重新读取")
    chapter = entries["OEBPS/chapter1.xhtml"].decode("utf-8", "replace")
    check(failures, big["translation"][:12] in chapter, "图片 alt 已更新为译文（原图未改）")
    v = epub_io.verify_epub(epub_path, p.ms)
    check(failures, v["note_links"] == v["valid_links"] and not v["broken_links"],
          "新增附录没有破坏注释链接")
    back = epub_io.read_exported_units(epub_path)
    matched = sum(1 for uid, text in back["units"].items()
                  if (u := p.ms.unit(uid)) and text.replace("↩", "").strip() == u.translation_plain().strip())
    check(failures, matched >= 19, f"附录未打乱原有单元编号（重新读取匹配 {matched} 个）")

    # OPF must declare the new document exactly once.
    opf = entries["OEBPS/content.opf"].decode("utf-8", "replace")
    check(failures, opf.count('id="et-image-notes"') == 1 and 'idref="et-image-notes"' in opf,
          "OPF manifest/spine 已登记附录且无重复")

    # ---- 5. external edits to the appendix come back -----------------------
    revised = epub_path.with_name("appendix_edited.epub")
    appendix_path = next(n for n in entries if n.endswith(epub_io.IMAGE_APPENDIX_NAME))
    edited = re.sub(r'(<p class="et-zh">).*?(</p>)', r'\1【外部修订】价值形式的循环\2',
                    entries[appendix_path].decode("utf-8"), count=1, flags=re.S)
    with zipfile.ZipFile(revised, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            z.writestr(name, edited.encode("utf-8") if name == appendix_path else data)
    sync = Pipeline(ms.book_id).sync_external(revised)
    check(failures, sync["image_edit_count"] >= 1, "生成文件中的图片译文修订可回写项目")

    result = {"ok": not failures, "failures": failures,
              "connection": {"provider": "openrouter", "model": "openai/gpt-4o-mini",
                             "mode": config.llm_status()["mode"]},
              "images": {"total": len(recs), "translated": exported["images"]["translated"]},
              "appendix": True, "note_links": v["note_links"], "valid_links": v["valid_links"],
              "reimport_matched": matched}
    print("result:", json.dumps(result, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
