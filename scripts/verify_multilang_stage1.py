"""Stage 1 verification: multi-language + asymmetric Chinese script conversion.

Covers Contract v1 Sections 0 and 1.1-1.5:
  1. languages  (12 built-ins, custom BCP-47, detect, chinese helpers, prompts, numbers, recall)
  2. schemas    (TranslationSettings: target_language / source_language / legacy syntax_mode / ...)
  3. chinese + script_convert (directional defaults, pure-script OpenCC, marker safety, prompts)
  4. end-to-end Pipeline 0-Token OpenCC run (zh-TW -> zh-Hans, 0 LLM calls / 0 tokens)
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-ml1-"))))

from app import chinese, languages  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

try:  # Stage 1 new module (Contract v1 §1.4)
    from app import script_convert  # noqa: E402
except Exception as _exc:  # pragma: no cover - reported as a failure below
    script_convert = None  # type: ignore[assignment]
    _SCRIPT_CONVERT_IMPORT_ERROR = repr(_exc)
else:
    _SCRIPT_CONVERT_IMPORT_ERROR = ""

FAILURES: list[str] = []


def _emit(line: str) -> None:
    """Console-safe print (Windows GBK consoles cannot render ⟦⟧ etc.)."""
    try:
        print(line)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, "encoding", None) or "utf-8"
        print(line.encode(enc, "backslashreplace").decode(enc, "replace"))


def check(ok: bool, label: str) -> None:
    _emit(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def section(title: str) -> None:
    print(f"---------- {title} ----------")


def has(obj, name: str) -> bool:
    """Contract item presence probe: missing attributes are reported, never raised."""
    if hasattr(obj, name):
        return True
    check(False, f"缺少契约项 {getattr(obj, '__name__', obj)}.{name}")
    return False


def safe(label: str, fn, default=None):
    """Run fn(); on exception record a FAIL and return default."""
    try:
        return fn()
    except Exception as exc:  # pragma: no cover - contract not implemented yet
        check(False, f"{label} 抛出异常：{exc!r}")
        return default


# --------------------------------------------------------------------------- 1
def test_languages() -> None:
    section("1. 语言清单 / 自定义 BCP-47 / 检测 / 中文辅助 / 提示词 / 数字 / 回查")

    expected = ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK",
                "en", "ja", "ko", "fr", "de", "es", "it", "ru")
    if has(languages, "BUILTIN_LANGUAGES"):
        check(tuple(languages.BUILTIN_LANGUAGES) == expected,
              f"12 种内置语言：{languages.BUILTIN_LANGUAGES}")
    if has(languages, "CHINESE_VARIANTS"):
        check(tuple(languages.CHINESE_VARIANTS) == ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK"),
              f"中文变体清单：{languages.CHINESE_VARIANTS}")
    if has(languages, "SUPPORTED"):
        check(tuple(languages.SUPPORTED) == expected, "SUPPORTED 与内置语言一致")
    if has(languages, "LEGACY_SOURCE_SUPPORTED"):
        check(tuple(languages.LEGACY_SOURCE_SUPPORTED) == ("en", "fr", "de", "ru", "ja", "it", "es"),
              "LEGACY_SOURCE_SUPPORTED 保持七语言")

    required_keys = ("bcp47", "name_zh", "native_name", "wiki_code", "script_class",
                     "rtl", "sentence_end_re", "char_ratio_vs_en", "opencc_variant")
    for code in expected:
        p = safe(f"profile({code})", lambda c=code: languages.profile(c), {}) or {}
        missing = [k for k in required_keys if k not in p]
        check(not missing, f"{code} 配置含全部新键（缺：{missing}）")
        check(p.get("name_zh") == p.get("label"), f"{code} name_zh == label")
        check(isinstance(p.get("rtl"), bool), f"{code} rtl 为布尔值")
        check(isinstance(p.get("char_ratio_vs_en"), float), f"{code} char_ratio_vs_en 为浮点")
        if code in ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK"):
            check(bool(p.get("opencc_variant")), f"{code} opencc_variant 非空")
        else:
            check(p.get("opencc_variant") == "", f"{code} opencc_variant 为空")

    # 别名归一化
    aliases = {
        "zh": "zh-Hans", "zh-cn": "zh-Hans", "zh_cn": "zh-Hans", "zh-sg": "zh-Hans",
        "zh-hans": "zh-Hans", "ZH-HANS": "zh-Hans", "zh-hant": "zh-Hant",
        "zh-tw": "zh-TW", "zh_tw": "zh-TW", "zh-hk": "zh-HK", "zh_hk": "zh-HK",
        "zh-mo": "zh-HK", "en": "en", "ja": "ja", "ko": "ko",
    }
    if has(languages, "normalize_code"):
        for raw, want in aliases.items():
            got = safe(f"normalize_code({raw!r})", lambda r=raw: languages.normalize_code(r), None)
            check(got == want, f"normalize_code({raw!r}) -> {got}（期望 {want}）")
        check(safe("normalize_code auto", lambda: languages.normalize_code("auto", allow_auto=True)) == "auto",
              "allow_auto 接受 auto")
        check(safe("normalize_code auto fallback", lambda: languages.normalize_code("auto")) == "en",
              "未开 allow_auto 时 auto 回退 en")
        check(safe("normalize_code ''", lambda: languages.normalize_code("")) == "en", "空串回退 en")
        check(safe("normalize_code '!!!'", lambda: languages.normalize_code("!!!")) == "en",
              "非法串回退 en")

        # 自定义 BCP-47
        check(safe("normalize_code pt-BR", lambda: languages.normalize_code("pt-BR")) == "pt-BR",
              "自定义 pt-BR 保留")
        check(safe("normalize_code pt-br", lambda: languages.normalize_code("pt-br")) == "pt-BR",
              "自定义 pt-br 归一化为 pt-BR")
        check(safe("normalize_code nl", lambda: languages.normalize_code("nl")) == "nl", "自定义 nl 保留")
        check(safe("normalize_code vi", lambda: languages.normalize_code("vi")) == "vi", "自定义 vi 保留")
        check(safe("normalize_code ar", lambda: languages.normalize_code("ar")) == "ar", "自定义 ar 保留")
        check(safe("normalize_code pt-BR no custom",
                   lambda: languages.normalize_code("pt-BR", allow_custom=False)) == "en",
              "allow_custom=False 时自定义码回退 en")

    pt = safe("profile(pt-BR)", lambda: languages.profile("pt-BR"), {}) or {}
    check(pt.get("code") == "pt-BR" and pt.get("label") == "pt-BR" and pt.get("name_zh") == "pt-BR",
          "自定义 pt-BR 合成回退配置")
    check(pt.get("char_ratio_vs_en") == 1.0, "自定义配置 char_ratio_vs_en=1.0")
    check(pt.get("rtl") is False, "pt-BR 非 RTL")
    check(isinstance(pt.get("stopwords"), (set, frozenset)) and bool(pt.get("candidate")) and bool(pt.get("recall")),
          "自定义配置含安全 stopwords/candidate/recall")

    ar = safe("profile(ar)", lambda: languages.profile("ar"), {}) or {}
    check(ar.get("rtl") is True and ar.get("script_class") == "arabic",
          f"ar 推断为 RTL/arabic（得到 rtl={ar.get('rtl')} script={ar.get('script_class')}）")
    if has(languages, "target_profile"):
        check((safe("target_profile(ar)", lambda: languages.target_profile("ar"), {}) or {}).get("code") == "ar",
              "target_profile 支持自定义 ar")
        check((safe("target_profile(zh-TW)", lambda: languages.target_profile("zh-TW"), {}) or {}).get("code") == "zh-TW",
              "target_profile 支持内置 zh-TW")

    # detect()
    detect_cases = [
        ("This is a short English sentence about capital and value.", "en"),
        ("Ceci est un texte français sur le capital et la valeur.", "fr"),
        ("Das ist ein deutscher Text über das Kapital und den Wert.", "de"),
        ("Это русский текст о капитале и стоимости.", "ru"),
        ("これは日本語のテストです。資本と価値について書かれています。", "ja"),
        ("Questo è un testo italiano sul capitale e sul valore.", "it"),
        ("Este es un texto español sobre el capital y el valor.", "es"),
        ("이것은 자본과 가치에 관한 한국어 테스트 문장입니다.", "ko"),
        ("这是一个关于资本和价值的简体中文测试句子。", "zh-Hans"),
        ("這是一個關於資本和價值的繁體中文測試句子。", "zh-Hant"),
    ]
    for text, want in detect_cases:
        got = safe(f"detect({want})", lambda t=text: languages.detect(t), {}) or {}
        check(got.get("suggested") == want,
              f"detect -> {want}（得到 {got.get('suggested')}）")
        missing = [k for k in ("suggested", "confidence", "scores", "label") if k not in got]
        check(not missing, f"detect 返回键齐全（缺：{missing}）")

    # 中文辅助
    if has(languages, "is_chinese_variant"):
        for code in ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK"):
            check(safe(f"is_chinese_variant({code})",
                       lambda c=code: languages.is_chinese_variant(c)) is True,
                  f"is_chinese_variant({code})")
        for code in ("en", "ja", "ko", "pt-BR"):
            check(safe(f"is_chinese_variant({code})",
                       lambda c=code: languages.is_chinese_variant(c)) is False,
                  f"is_chinese_variant({code}) 为假")

    if has(languages, "is_chinese_script_pair"):
        pairs_true = [("zh-Hans", "zh-TW"), ("zh-TW", "zh-Hans"), ("zh-Hant", "zh-HK"),
                      ("zh-HK", "zh-Hant"), ("zh", "zh-TW")]
        for src, tgt in pairs_true:
            check(safe(f"pair({src},{tgt})",
                       lambda s=src, t=tgt: languages.is_chinese_script_pair(s, t)) is True,
                  f"is_chinese_script_pair({src}, {tgt}) 为真")
        pairs_false = [("zh-Hans", "zh-Hans"), ("zh", "zh-cn"), ("zh-TW", "zh-tw"),
                       ("en", "zh-Hans"), ("zh-Hans", "en"), ("ja", "zh-Hant")]
        for src, tgt in pairs_false:
            check(safe(f"pair({src},{tgt})",
                       lambda s=src, t=tgt: languages.is_chinese_script_pair(s, t)) is False,
                  f"is_chinese_script_pair({src}, {tgt}) 为假")

    # list_languages
    if has(languages, "list_languages"):
        listed = safe("list_languages()", lambda: languages.list_languages(), []) or []
        check(len(listed) == 12, f"list_languages 返回 12 项（得到 {len(listed)}）")
        meta_keys = ("code", "bcp47", "label", "native_name", "script_class", "rtl",
                     "is_chinese_variant")
        check(bool(listed) and all(all(k in item for k in meta_keys) for item in listed),
              "list_languages 元数据键齐全")
        check([i.get("code") for i in listed] == list(expected), "list_languages 顺序与内置一致")
        check((safe("list_languages(ui_language=en)",
                    lambda: languages.list_languages(ui_language="en"), []) or [{}])[0].get("code") == "zh-Hans",
              "list_languages 接受 ui_language")

    # system_block / term_system
    if has(languages, "system_block"):
        blk = safe("system_block(en,ja)", lambda: languages.system_block("en", "ja"), "") or ""
        check("Target output language" in blk and "ja" in blk,
              "system_block 渲染目标语言（en -> ja）")
        check("日本語" in blk, "system_block 含目标语言 native_name")
        blk_zh = safe("system_block(en,zh-TW)", lambda: languages.system_block("en", "zh-TW"), "") or ""
        check("zh-TW" in blk_zh, "system_block 渲染 zh-TW")
        blk_legacy = safe("system_block(en)", lambda: languages.system_block("en"), "") or ""
        check("zh-Hans" in blk_legacy, "system_block 单参向后兼容（默认 zh-Hans）")
        blk_custom = safe("system_block(en,pt-BR)", lambda: languages.system_block("en", "pt-BR"), "") or ""
        check("pt-BR" in blk_custom, "system_block 支持自定义目标 pt-BR")
    if has(languages, "term_system"):
        check(bool(safe("term_system(en,ko)", lambda: languages.term_system("en", "ko"), "")),
              "term_system 可调用（en -> ko）")
        check("ko" in (safe("term_system(en,ko)", lambda: languages.term_system("en", "ko"), "") or ""),
              "term_system 渲染目标语言")
        check(bool(safe("term_system(en)", lambda: languages.term_system("en"), "")),
              "term_system 单参向后兼容")

    # numbers()
    if has(languages, "numbers"):
        def nums(text: str, lang: str) -> set:
            return safe(f"numbers({lang})", lambda: languages.numbers(text, lang), set()) or set()

        # numbers() 返回归一化后的浮点字符串（如 "1234.0" / "3.14"）
        check("1234.0" in nums("Total 1,234 units.", "en"), "en 千分位 1,234 -> 1234.0")
        check("3.14" in nums("Pi is 3.14 roughly.", "en"), "en 小数 3.14")
        check("1234.0" in nums("Total 1 234 unités.", "fr"), "fr 空格千分位 1 234 -> 1234.0")
        check("3.14" in nums("Pi ist 3,14 ungefähr.", "de"), "de 逗号小数 3,14 -> 3.14")
        check("1234.0" in nums("Insgesamt 1.234 Stück.", "de"), "de 点千分位 1.234 -> 1234.0")
        check("1234.0" in nums("Всего 1 234 штуки.", "ru"), "ru 空格千分位 1 234 -> 1234.0")
        check("1234.0" in nums("合計 1,234 個です。", "ja"), "ja 千分位 1,234 -> 1234.0")
        check("1234.0" in nums("총 1,234 개입니다.", "ko"), "ko 千分位 1,234 -> 1234.0")
        check("1234.0" in nums("共 1,234 个。", "zh-Hans"), "zh-Hans 千分位 1,234 -> 1234.0")
        check("3.14" in nums("圆周率约 3.14。", "zh-Hant"), "zh-Hant 小数 3.14")
        check(isinstance(nums("Total 1,234 units.", "pt-BR"), set), "numbers 支持自定义 pt-BR")

    # recall_patterns()
    if has(languages, "recall_patterns"):
        for code in ("zh-Hans", "zh-Hant", "zh-TW", "zh-HK", "ko", "pt-BR", "ar", "en", "ja"):
            try:
                pats = languages.recall_patterns(code)
                check(bool(pats), f"recall_patterns({code}) 非空")
            except KeyError as exc:  # pragma: no cover
                check(False, f"recall_patterns({code}) KeyError: {exc}")
            except Exception as exc:  # pragma: no cover
                check(False, f"recall_patterns({code}) 异常: {exc!r}")

    # term_pattern 对 CJK 安全
    if has(languages, "term_pattern"):
        def tp(term: str, lang: str, hay: str) -> bool:
            pat = safe(f"term_pattern({lang})", lambda: languages.term_pattern(term, lang), None)
            return bool(pat is not None and pat.search(hay) is not None)

        check(tp("资本", "zh-Hans", "资本形态"), "zh-Hans 术语子串匹配")
        check(tp("자본", "ko", "자본주의"), "ko 术语子串匹配")
        check(tp("資本", "ja", "資本形態"), "ja 术语子串匹配")


# --------------------------------------------------------------------------- 2
def test_schemas() -> None:
    section("2. TranslationSettings")

    def cfg(**kw):
        return safe(f"TranslationSettings({kw})", lambda: TranslationSettings(**kw), None)

    def field(name: str, **kw):
        obj = cfg(**kw)
        return getattr(obj, name, "<missing>") if obj is not None else "<error>"

    for tgt in ("en", "ja", "zh-TW", "pt-BR"):
        check(field("target_language", target_language=tgt) == tgt,
              f"target_language 接受 {tgt}")

    check(field("target_language") == "zh-Hans", "默认 target_language=zh-Hans")
    check(field("target_language", target_language="zh-tw") == "zh-TW",
          "target_language 归一化 zh-tw -> zh-TW")
    check(field("target_language", target_language="auto") == "zh-Hans",
          "target_language='auto' 回退 zh-Hans")
    check(field("target_language", target_language="pt-br") == "pt-BR",
          "target_language 归一化 pt-br -> pt-BR")

    check(field("source_language") == "en", "默认 source_language=en")
    check(field("source_language", source_language="auto") == "auto",
          "source_language 接受 auto")
    check(field("source_language", source_language="zh-tw") == "zh-TW",
          "source_language 归一化 zh-tw -> zh-TW")
    check(field("source_language", source_language="pt-BR") == "pt-BR",
          "source_language 接受自定义 pt-BR")

    check(field("ui_language") == "zh-Hans", "默认 ui_language=zh-Hans")
    check(field("ui_language", ui_language="en") == "en", "ui_language 可设置")

    check(field("syntax_mode") == "target_idiomatic", "默认 syntax_mode=target_idiomatic")
    check(field("syntax_mode", syntax_mode="chinese") == "target_idiomatic",
          "legacy 'chinese' -> target_idiomatic")
    check(field("syntax_mode", syntax_mode="source") == "source_faithful",
          "legacy 'source' -> source_faithful")
    check(field("syntax_mode", syntax_mode="source_faithful") == "source_faithful",
          "source_faithful 原样保留")

    check(field("script_convert_mode") == "auto", "默认 script_convert_mode=auto")
    for mode in ("auto", "llm", "opencc"):
        check(field("script_convert_mode", script_convert_mode=mode) == mode,
              f"script_convert_mode 接受 {mode}")

    check(field("preserve_source_terms") is None,
          "默认 preserve_source_terms=None（方向性默认）")
    check(field("preserve_source_terms", preserve_source_terms=True) is True,
          "preserve_source_terms=True 可设置")
    check(field("preserve_source_terms", preserve_source_terms=False) is False,
          "preserve_source_terms=False 可设置")

    check(field("chinese_variant") == "none", "legacy chinese_variant 保留")

    helper = getattr(TranslationSettings, "is_idiomatic_syntax", None)
    if helper is None:
        check(False, "TranslationSettings.is_idiomatic_syntax 缺失")
    else:
        check(helper("target_idiomatic") is True and helper("chinese") is True,
              "is_idiomatic_syntax 对 target_idiomatic/chinese 为真")
        check(helper("source_faithful") is False and helper("source") is False,
              "is_idiomatic_syntax 对 source_faithful/source 为假")


# --------------------------------------------------------------------------- 3
def test_chinese_and_script_convert() -> None:
    section("3. chinese.MODES / script_convert 方向性策略")

    if script_convert is None:
        check(False, f"app.script_convert 不可导入（Contract v1 §1.4 未实现）：{_SCRIPT_CONVERT_IMPORT_ERROR}")
        return

    modes = getattr(chinese, "MODES", {}) or {}
    for mode in ("none", "s2t", "s2twp", "s2hk", "t2s", "tw2sp", "hk2s"):
        check(mode in modes, f"chinese.MODES 保留 {mode}")
    for mode in ("s2tw", "tw2s", "t2tw", "t2hk"):
        check(mode in modes, f"chinese.MODES 新增纯字形 {mode}")

    # convert_preserving_markers
    if has(chinese, "convert_preserving_markers"):
        marked = "記憶體⟦0⟧與軟體⟪1⟫"
        out = safe("convert_preserving_markers",
                   lambda: chinese.convert_preserving_markers(marked, "tw2s"), "") or ""
        check("⟦0⟧" in out and "⟪1⟫" in out, f"convert_preserving_markers 保留标记：{out}")
        check("记忆体" in out and "软体" in out, f"convert_preserving_markers 转换正文：{out}")

    # --- 繁 -> 简 默认：preserve_source_terms=True & engine=opencc
    for src in ("zh-TW", "zh-Hant", "zh-HK"):
        plan = script_convert.resolve_plan(src, "zh-Hans")
        check(plan.active is True, f"{src} -> zh-Hans plan.active")
        check(plan.direction == "t2s", f"{src} -> zh-Hans direction=t2s（得到 {plan.direction}）")
        check(plan.preserve_source_terms is True,
              f"{src} -> zh-Hans 默认 preserve_source_terms=True")
        check(plan.engine == "opencc", f"{src} -> zh-Hans 默认 engine=opencc（得到 {plan.engine}）")
        check(plan.opencc_char_config in ("t2s", "tw2s", "hk2s"),
              f"{src} -> zh-Hans opencc_char_config 纯字形（得到 {plan.opencc_char_config}）")
        check(plan.opencc_char_config != "tw2sp",
              f"{src} -> zh-Hans 绝不使用 tw2sp")
        check(plan.source_lang == src and plan.target_lang == "zh-Hans",
              f"{src} -> zh-Hans plan 记录语言")

        text = "記憶體不足，請更新軟體。⟦0⟧"
        conv = script_convert.convert_text_opencc(text, plan)
        check("记忆体" in conv, f"{src} -> zh-Hans 记忆体 -> 记忆体（得到 {conv}）")
        check("软体" in conv, f"{src} -> zh-Hans 軟體 -> 软体（得到 {conv}）")
        check("⟦0⟧" in conv, f"{src} -> zh-Hans 标记完整保留（得到 {conv}）")

    # 显式 preserve_source_terms=False -> engine=llm，且绝不 tw2sp
    for src in ("zh-TW", "zh-Hant", "zh-HK"):
        plan = script_convert.resolve_plan(src, "zh-Hans", preserve_source_terms=False)
        check(plan.preserve_source_terms is False,
              f"{src} -> zh-Hans 显式 False 生效")
        check(plan.engine == "llm", f"{src} -> zh-Hans 显式 False 走 llm（得到 {plan.engine}）")
        check(plan.opencc_char_config != "tw2sp",
              f"{src} -> zh-Hans 显式 False 仍不用 tw2sp（得到 {plan.opencc_char_config}）")
        check(plan.opencc_char_config in ("t2s", "tw2s", "hk2s", "s2tw", "s2hk", "s2t",
                                          "t2tw", "t2hk"),
              f"{src} -> zh-Hans 显式 False 纯字形配置（得到 {plan.opencc_char_config}）")

    # --- 简 -> 繁 默认：preserve_source_terms=False & engine=llm
    for tgt in ("zh-TW", "zh-HK", "zh-Hant"):
        plan = script_convert.resolve_plan("zh-Hans", tgt)
        check(plan.active is True, f"zh-Hans -> {tgt} plan.active")
        check(plan.direction == "s2t", f"zh-Hans -> {tgt} direction=s2t（得到 {plan.direction}）")
        check(plan.preserve_source_terms is False,
              f"zh-Hans -> {tgt} 默认 preserve_source_terms=False")
        check(plan.engine == "llm", f"zh-Hans -> {tgt} 默认 engine=llm（得到 {plan.engine}）")
        check(plan.opencc_char_config not in ("s2twp", "tw2sp"),
              f"zh-Hans -> {tgt} 绝不使用 s2twp/tw2sp（得到 {plan.opencc_char_config}）")

        prompt = script_convert.build_system_prompt(plan)
        check("海内存知己" in prompt or "海內存知己" in prompt,
              f"zh-Hans -> {tgt} 系统提示引用 海内存知己")
        check("电脑内存" in prompt or "電腦記憶體" in prompt,
              f"zh-Hans -> {tgt} 系统提示引用 电脑内存")
        check("海記憶體知己" in prompt,
              f"zh-Hans -> {tgt} 系统提示明确禁止 海記憶體知己")
        check("⟦" in prompt, f"zh-Hans -> {tgt} 系统提示要求保留 ⟦数字⟧ 标记")
        check(any(k in prompt for k in ("禁止", "不得", "绝不", "NEVER", "forbid")),
              f"zh-Hans -> {tgt} 系统提示含禁止性表述")
        check(any(k in prompt for k in ("机械", "机械替换", "逐字", "substitut", "替换")),
              f"zh-Hans -> {tgt} 系统提示禁止机械替换")

    # script_convert_mode='opencc' -> 纯字形 s2tw/s2hk/s2t，标记完整
    for tgt, allowed in (("zh-TW", "s2tw"), ("zh-HK", "s2hk"), ("zh-Hant", "s2t")):
        plan = script_convert.resolve_plan("zh-Hans", tgt, script_convert_mode="opencc")
        check(plan.engine == "opencc",
              f"zh-Hans -> {tgt} opencc 模式 engine=opencc（得到 {plan.engine}）")
        check(plan.opencc_char_config == allowed,
              f"zh-Hans -> {tgt} opencc 模式使用 {allowed}（得到 {plan.opencc_char_config}）")
        check(plan.opencc_char_config not in ("s2twp", "tw2sp"),
              f"zh-Hans -> {tgt} opencc 模式不用 s2twp/tw2sp")

        text = "海内存知己⟦0⟧"
        conv = script_convert.convert_text_opencc(text, plan)
        check("海內存知己" in conv,
              f"zh-Hans -> {tgt} 海内存知己 -> 海內存知己（得到 {conv}）")
        check("海記憶體知己" not in conv,
              f"zh-Hans -> {tgt} 绝不产生 海記憶體知己（得到 {conv}）")
        check("⟦0⟧" in conv, f"zh-Hans -> {tgt} 标记 ⟦0⟧ 完整保留（得到 {conv}）")

    # 非中文脚本对：plan 不激活
    for src, tgt in (("en", "zh-Hans"), ("zh-Hans", "en"), ("ja", "zh-TW"), ("en", "ja")):
        plan = script_convert.resolve_plan(src, tgt)
        check(plan.active is False, f"{src} -> {tgt} plan.active=False")
        check(plan.engine == "none", f"{src} -> {tgt} engine=none（得到 {plan.engine}）")
        check(plan.direction == "none", f"{src} -> {tgt} direction=none（得到 {plan.direction}）")

    # 同变体中文对：不激活
    plan = script_convert.resolve_plan("zh-Hans", "zh-Hans")
    check(plan.active is False, "zh-Hans -> zh-Hans plan.active=False")

    # script_convert_mode='llm' 强制 LLM
    plan = script_convert.resolve_plan("zh-TW", "zh-Hans", script_convert_mode="llm")
    check(plan.engine == "llm", "script_convert_mode='llm' 强制 engine=llm")
    check(plan.opencc_char_config != "tw2sp", "强制 llm 时仍不用 tw2sp")

    # build_user_prompt
    plan = script_convert.resolve_plan("zh-Hans", "zh-TW")
    up = script_convert.build_user_prompt("海内存知己⟦0⟧", plan, prev_source="上一段")
    check("海内存知己⟦0⟧" in up, "build_user_prompt 含待转换原文")
    check("⟦0⟧" in up, "build_user_prompt 保留标记")
    check(bool(script_convert.build_user_prompt("文本", plan, extra_instruction="保持语气")),
          "build_user_prompt 接受 extra_instruction")

    # 自定义指令注入系统提示
    plan = script_convert.resolve_plan("zh-TW", "zh-Hans", preserve_source_terms=False)
    prompt = script_convert.build_system_prompt(plan, custom_instructions="术语表：記憶體=内存")
    check("术语表" in prompt, "build_system_prompt 接受 custom_instructions")


# --------------------------------------------------------------------------- 4
def test_pipeline_zero_token() -> None:
    section("4. 端到端 Pipeline 0-Token OpenCC（zh-TW -> zh-Hans）")

    data_dir = Path(tempfile.mkdtemp(prefix="et-ml1-pipe-"))
    os.environ["ET_DATA_DIR"] = str(data_dir)
    os.environ["ET_LLM_MOCK"] = "1"

    try:
        from app import pipeline, store  # noqa: WPS433
    except Exception as exc:  # pragma: no cover
        check(False, f"导入 app.pipeline / app.store 失败：{exc!r}")
        return

    book = data_dir / "tw_book.txt"
    book.write_text(
        "第一章 記憶體與軟體\n\n"
        "這台電腦的記憶體不足，請先更新軟體再重新啟動。\n\n"
        "第二章 網路連線\n\n"
        "網路連線不穩定時，請檢查硬體與驅動程式。\n",
        encoding="utf-8",
    )

    settings = TranslationSettings(
        source_language="zh-TW",
        target_language="zh-Hans",
        script_convert_mode="auto",
    )
    check(settings.source_language == "zh-TW" and settings.target_language == "zh-Hans",
          "设置 zh-TW -> zh-Hans")

    try:
        ms_imp, _ = pipeline.import_book(book)
        store.save_settings(ms_imp.book_id, settings)
        pipe = pipeline.Pipeline(ms_imp.book_id)
    except Exception as exc:  # pragma: no cover
        check(False, f"import_book / 构造 Pipeline 失败：{exc!r}")
        return
    check(True, "import_book 成功导入临时 txt ���籍")

    # plan 解析
    try:
        plan = pipe._script_convert_plan()
        check(plan.active is True and plan.engine == "opencc",
              f"pipeline._script_convert_plan -> active={plan.active} engine={plan.engine}")
    except Exception as exc:  # pragma: no cover
        check(False, f"_script_convert_plan 失败：{exc!r}")

    try:
        pipe.run_full()
    except Exception as exc:  # pragma: no cover
        check(False, f"run_full 失败：{exc!r}")
        return
    check(True, "run_full 完成")

    # 0 LLM 调用 / 0 token
    ms = getattr(pipe, "ms", None)
    usage = getattr(ms, "usage", None) if ms is not None else None
    if usage is None:
        check(False, "ms.usage 缺失，无法校验 0 token")
    else:
        def _num(name: str) -> int:
            val = usage.get(name, 0) if isinstance(usage, dict) else getattr(usage, name, 0)
            if isinstance(val, dict):
                return int(sum(v for v in val.values() if isinstance(v, (int, float))))
            try:
                return int(val or 0)
            except (TypeError, ValueError):
                return 0

        total = _num("total_tokens")
        inp = _num("input_tokens")
        out = _num("output_tokens")
        check(total == 0, f"usage.total_tokens == 0（得到 {total}）")
        check(inp == 0, f"usage.input_tokens == 0（得到 {inp}）")
        check(out == 0, f"usage.output_tokens == 0（得到 {out}）")

    calls = getattr(ms, "llm_calls", None) if ms is not None else None
    if calls is not None:
        check(int(calls) == 0, f"0 次 LLM 调用（得到 {calls}）")
    else:
        check(True, "ms.llm_calls 未暴露，跳过调用计数（token 已为 0）")

    # 译文已转为简体且保留 记忆体/软体
    units = list(ms.all_units()) if ms is not None and hasattr(ms, "all_units") else []

    texts: list[str] = []
    for unit in units:
        for key in ("target", "target_text", "translation", "text_target", "out"):
            val = unit.get(key) if isinstance(unit, dict) else getattr(unit, key, None)
            if isinstance(val, str) and val.strip():
                texts.append(val)
                break
    joined = "\n".join(texts)
    check(bool(texts), f"存在已翻译单元（{len(texts)} 条）")
    if texts:
        check("记忆体" in joined, f"译文含简体 记忆体（{joined[:80]!r}）")
        check("软体" in joined, f"译文含简体 软体（{joined[:80]!r}）")
        check("記憶體" not in joined, "译文不含繁体 記憶體")
        check("軟體" not in joined, "译文不含繁体 軟體")
        check("网路" in joined or "网络" in joined or "網路" in joined, "译文含 网路/网络/網路 相关词")

    # zh-Hans -> zh-TW 应走 LLM 路由（非 OpenCC 0-token）
    try:
        store.save_settings(
            ms_imp.book_id,
            TranslationSettings(source_language="zh-Hans", target_language="zh-TW"),
        )
        pipe2 = pipeline.Pipeline(ms_imp.book_id)
        plan2 = pipe2._script_convert_plan()
        check(plan2.engine == "llm",
              f"zh-Hans -> zh-TW 路由 engine=llm（得到 {plan2.engine}）")
        sys_text2 = pipe2._system_text() or ""
        check("海内存知己" in sys_text2, "zh-Hans -> zh-TW system_text 含 海内存知己")
    except Exception as exc:  # pragma: no cover
        check(False, f"zh-Hans -> zh-TW LLM 路由校验失败：{exc!r}")


def main() -> int:
    print(f"ET_DATA_DIR={os.environ.get('ET_DATA_DIR')}  ET_LLM_MOCK={os.environ.get('ET_LLM_MOCK')}")
    test_languages()
    test_schemas()
    test_chinese_and_script_convert()
    test_pipeline_zero_token()
    _emit("result: " + json.dumps(
        {"ok": not FAILURES, "failures": FAILURES,
         "checks": "12 languages / custom BCP-47 / detect / schemas / asymmetric script policy / 0-token pipeline"},
        ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
