"""Connection API-key history: keep old keys, switch and delete individually."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = tempfile.mkdtemp(prefix="et-keys-")
os.environ["ET_DATA_DIR"] = TMP
os.environ["ET_LLM_MOCK"] = "1"

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import connections  # noqa: E402

FAILS = []


def check(ok, label):
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILS.append(label)


base = {"provider": "openai", "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini", "api_key": "sk-old-111111"}
connections.save(base)
check(len(connections.public_config()["keys"]) == 1, "旧单密钥自动迁移为一条历史")

connections.save({**base, "api_key": "sk-new-222222"})
pub = connections.public_config()
check(len(pub["keys"]) == 2, "输入新密钥后旧密钥仍保留")
check(sum(1 for k in pub["keys"] if k["active"]) == 1, "始终只有一枚当前密钥")
check(next(k for k in pub["keys"] if k["active"])["masked"].endswith("2222"), "新密钥成为当前密钥")
check("sk-old-111111" not in str(pub), "公开配置不返回明文密钥")

old_id = next(k["id"] for k in pub["keys"] if k["masked"].endswith("1111"))
connections.activate_key(old_id)
pub = connections.public_config()
check(next(k for k in pub["keys"] if k["active"])["id"] == old_id, "可点击切换回旧密钥")

connections.save({**base, "api_key": "sk-new-222222"})
check(len(connections.public_config()["keys"]) == 2, "重复保存同一密钥不产生重复项")
connections.delete_key(old_id)
pub = connections.public_config()
check(len(pub["keys"]) == 1 and pub["keys"][0]["masked"].endswith("2222"), "可单独删除指定密钥")
check(pub["keys"][0]["active"], "删除当前密钥后自动切到剩余的密钥")

connections.delete_key(pub["keys"][0]["id"])
check(connections.public_config()["keys"] == [], "可删除最后一枚密钥")

shutil.rmtree(TMP, ignore_errors=True)
print("result:", {"ok": not FAILS, "failures": FAILS})
raise SystemExit(0 if not FAILS else 1)
