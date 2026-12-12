"""Representative sampling + symbolic template output."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-sampling-"))))

from app import sampling, studio  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    paras = [f"普通段落{i}，记录一项常规事实。" for i in range(300)]
    paras[0] = "第一章 导论：" + "经济史研究必须同时处理价格、人口、技术与制度。" * 4
    paras[1] = "本章从长时段结构出发，讨论人口、价格与制度之间的相互作用。"
    paras[2] = (
        "正如布罗代尔所言，长时段结构与短时段事件并非彼此隔绝：一方面，"
        "人口增长会通过价格与工资影响制度；另一方面，制度又会反过来改变"
        "人口与技术的走向。因此，如果只看单一变量，就会把复杂的逻辑链条"
        "误读为线性的因果关系。")
    paras[3] = (
        "“人口—价格—制度”三重关系并不是比喻，而是当时欧洲社会与经济"
        "结构的真实写照；这一修辞同时提示我们，不能把局部经验概括为普遍规律。")
    paras[4] = (
        "Carlo M. Cipolla 在《工业革命前的欧洲社会与经济》中指出，"
        "1350—1700 年间的人口、价格与制度变化必须放在具体历史时期中考察，"
        "不能把 1500 年前后的经验直接套用于 1700 年。")
    for i in (5, 6, 7):
        paras[i] = (
            f"第{i}段讨论经济史中的复杂逻辑：因为人口增长改变了价格，所以"
            "工资与地租随之变化；但是制度惯性又使这种变化呈现出明显的地区差异，"
            "因而不能用一个统一模型解释全部经验。")
    paras[-1] = "结论：经济史研究必须在长时段结构与短期事件之间保持张力。"

    selected = sampling.select_paragraphs(paras, max_count=40)
    chosen = selected["paragraphs"]
    joined = "\n".join(chosen)
    check(selected["total"] == 300 and selected["selected"] <= 40,
          f"抽样数量受限：{selected['selected']}/{selected['total']}")
    check(paras[0] in chosen and paras[-1] in chosen, "开头与结尾保留")
    check(any("人口" in x and "价格" in x for x in chosen), "高频主题段入选")
    check(any("正如" in x or "一方面" in x for x in chosen), "修辞/复杂逻辑段入选")
    check(any("《" in x or "Cipolla" in x for x in chosen), "专有名词密集段入选")
    idx = selected["indices"]
    check(idx == sorted(idx), "抽样后仍保持原文顺序")
    check(selected["reasons"].get("opening_closing", 0) >= 2, "抽样原因记录开头/结尾")

    session = {
        "id": "st-test", "kind": "reference", "name": "经济史模板",
        "notes": "关注长时段结构。",
        "origin": {"original_title": "工业革命前的欧洲社会与经济"},
        "method": ["保留因果链", "复杂长句不断裂"],
        "avoid": ["不把版本差异当译法"],
        "glossary": [{"source": "population", "target": "人口"}],
        "stats": {"pairs": 78, "high": 6, "medium": 41, "low": 31,
                  "sampled_paragraphs": 40, "source_paragraphs": 300,
                  "sampling": selected["reasons"]},
        "differences": [{"kind": "source_only", "count": 2}],
        "excluded": [{"side": "reference", "voice": "translator"}],
    }
    fields = studio.fields(session)
    custom = fields["custom_instructions"]
    for token in ("§TEMPLATE v1", "§NOTE:", "§RULE:", "§AVOID:", "§TERM:",
                  "§EVIDENCE:", "§SAMPLE:", "§EDITION:"):
        check(token in custom, f"符号化模板包含 {token}")
    check("population => 人口" in custom, "术语用 source => target 表达")
    check("pairs=78" in custom and "sampled=40" in custom, "证据行写入配对/抽样规模")
    check(len(custom) <= 1800, "模板指令长度受限")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "sampling / ordering / reasons / symbolic template"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
