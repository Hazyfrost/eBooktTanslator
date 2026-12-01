"""Model-result cache for template learning."""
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
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-mcache-"))))

from app import model_cache, studio  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


class FakeResult:
    def __init__(self, payload):
        self.payload = payload


class FakeAdapter:
    name = "fake-model"
    calls = 0

    def complete(self, system, user, purpose):
        FakeAdapter.calls += 1
        return FakeResult({
            "method": ["复杂长句按中文逻辑重组", "保留因果链"],
            "avoid": ["不照抄参考译文"],
            "terms": [{"source": "capital", "target": "资本"}],
        })


def main() -> int:
    key = model_cache.key({"x": 1})
    model_cache.put(key, {"profile": {"method": ["a"]}})
    check(model_cache.get(key) == {"profile": {"method": ["a"]}},
          "模型结果可按内容键缓存")
    check(model_cache.get("missing") is None, "未命中返回 None")

    samples = [{"unit_id": "u1", "source": "This capital is a long source sentence.",
                "target": "这个资本是一个很长的中文句子。", "confidence": "high"}]
    first = studio.learn(samples, [], adapter=FakeAdapter())
    second = studio.learn(samples, [], adapter=FakeAdapter())
    check(first["learned_by"] == "model", "首次调用模型")
    check(second["learned_by"] == "model-cache", "相同样例第二次命中缓存")
    check(FakeAdapter.calls == 1, f"模型只调用一次（实际 {FakeAdapter.calls}）")
    check(second["profile"]["method"], "缓存返回完整方法")
    check(second["profile"].get("terms") == [{"source": "capital", "target": "资本"}],
          "同一次调用返回的术语也被保留")

    other = studio.learn([{"unit_id": "u2", "source": "Different source.",
                           "target": "不同的中文。", "confidence": "high"}],
                         [], adapter=FakeAdapter())
    check(other["learned_by"] == "model" and FakeAdapter.calls == 2,
          "不同样例不会误命中缓存")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "cache get/put / model reuse / invalidation"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
