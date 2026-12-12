"""Offline checks for provider model discovery and reasoning-model calls.

Bug being pinned: the connection had the model name pasted into the API-key
field, so DeepSeek's /models returned 401 and the workbench showed a generic
failure. The catalog now explains auth/key/model problems, accepts the several
shapes model endpoints return (OpenAI, Ollama, gateways), and the translator
retries once when a reasoning model spends the whole budget on hidden tokens.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-models-"))))

from app import connections, llm  # noqa: E402

FAILURES: list[str] = []
STATE = {"mode": "ok", "calls": [], "chat_calls": 0}


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        STATE["calls"].append({"path": self.path, "auth": self.headers.get("authorization")})
        mode = STATE["mode"]
        if not self.path.endswith("/models"):
            self._json(404, {"error": "not found"})
            return
        if mode == "401":
            self._json(401, {"error": {"message": "Authentication Fails"}})
            return
        if mode == "404":
            self._json(404, {"error": "no model list"})
            return
        if mode == "empty":
            self._json(200, {"data": []})
            return
        if mode == "ollama":
            self._json(200, {"models": [{"name": "llama3:8b", "details": {}}]})
            return
        if mode == "items":
            self._json(200, {"items": [{"model": "gateway/one"},
                                       {"slug": "gateway/two"}]})
            return
        self._json(200, {"data": [
            {"id": "alpha", "name": "Alpha", "pricing": {"prompt": "0.000001",
                                                         "completion": "0.000002"}},
            {"id": "beta", "name": "Beta",
             "architecture": {"input_modalities": ["text", "image"]},
             "reasoning": {"mandatory": False},
             "supported_parameters": ["reasoning", "max_tokens"]},
        ]})

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        STATE["calls"].append({"path": self.path, "body": body})
        STATE["chat_calls"] += 1
        mode = STATE["mode"]
        if mode == "reasoning_400" and STATE["chat_calls"] == 2 and body.get("reasoning"):
            self._json(400, {"error": {"message": "unsupported parameter: reasoning"}})
            return
        if mode in ("reasoning_twice", "reasoning_400") and STATE["chat_calls"] == 1:
            self._json(200, {
                "model": body.get("model"), "choices": [{
                    "message": {"content": "", "reasoning": "thinking hard about the unit"},
                    "finish_reason": "length"}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 64,
                          "completion_tokens_details": {"reasoning_tokens": 64}}})
            return
        content = json.dumps({"text": "国家自行消亡。"}, ensure_ascii=False)
        self._json(200, {"model": body.get("model"), "choices": [{
            "message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 12}})


def configure(provider: str, base: str, key: str = "sk-test-123456789",
              model: str = "x") -> None:
    connections.save({"provider": provider, "base_url": base, "api_key": key,
                      "model": model, "mock": False, "timeout": 10})


def main() -> int:
    # This suite exercises the real network branch against a local fake server,
    # so it must not run under the global ET_LLM_MOCK=1 flag.
    os.environ["ET_LLM_MOCK"] = "0"
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}/v1"

    try:
        print("---------- 1. 模型列表解析 ----------")
        checks = [
            ({"data": [{"id": "a"}]}, ["a"]),
            ({"models": [{"name": "llama3:8b"}]}, ["llama3:8b"]),
            ({"items": [{"model": "g/one"}, {"slug": "g/two"}]}, ["g/one", "g/two"]),
            ({"result": {"data": [{"id": "r1"}]}}, ["r1"]),
            (["plain-a", "plain-b"], ["plain-a", "plain-b"]),
        ]
        for payload, expected in checks:
            got = [m["id"] for m in connections._models_from_payload(payload)]
            check(got == expected, f"解析 {str(payload)[:40]} → {got}")
        rich = connections._models_from_payload({"data": [
            {"id": "v1", "architecture": {"input_modalities": ["text", "image"]}},
            {"id": "r1", "reasoning": {"mandatory": True}},
            {"id": "s1", "supported_parameters": ["reasoning_effort"]},
            {"id": "dup"}, {"id": "dup"}]})
        ids = [m["id"] for m in rich]
        check(ids.count("dup") == 1, "重复模型 ID 去重")
        by_id = {m["id"]: m for m in rich}
        check(by_id["v1"]["vision"] and not by_id["dup"]["vision"], "视觉能力从模态推断")
        check(by_id["r1"]["reasoning"] and by_id["s1"]["reasoning"],
              "推理能力从 reasoning 字段/参数推断")

        print("---------- 2. 地址与配置检查 ----------")
        check(connections.normalize_base_url("https://x/v1/") == "https://x/v1",
              "去掉尾斜杠")
        check(connections.normalize_base_url("https://x/v1/chat/completions") == "https://x/v1",
              "误填 /chat/completions 时自动纠正")
        check(connections.normalize_base_url("https://x/v1/models") == "https://x/v1",
              "误填 /models 时自动纠正")
        check(connections.key_warning("DeepSeek-V4.1-Flash-1017",
                                      "DeepSeek-V4.1-Flash-1017").startswith("API key 与模型名"),
              "识别把模型名填进密钥栏")
        check(connections.key_warning("short", "model"), "识别过短的 key")
        check(not connections.key_warning("sk-" + "a" * 40, "model"), "正常 key 不误报")
        hint = connections.provider_model_hint("deepseek", "DeepSeek-V4.1-Flash-1017")
        check("deepseek/deepseek-v4.1-flash-1017" in hint,
              f"DeepSeek 官方 + OpenRouter 模型名给出正确写法：{hint[:60]}")
        check(not connections.provider_model_hint("deepseek", "deepseek-chat"),
              "官方模型名不误报")
        check("厂商前缀" in connections.provider_model_hint("openrouter", "gpt-4.1-mini"),
              "OpenRouter 裸模型名提示加前缀")

        print("---------- 3. 在线拉取（多种返回形状与错误） ----------")
        for mode, expected_ids in (("ok", ["alpha", "beta"]), ("ollama", ["llama3:8b"]),
                                   ("items", ["gateway/one", "gateway/two"])):
            STATE["mode"] = mode
            configure("custom", base)
            r = connections.fetch_models(force=True)
            check(r["source"] == "live" and [m["id"] for m in r["models"]] == expected_ids,
                  f"在线拉取 {mode} 形状：{r['source']} {[m['id'] for m in r['models']]}")
        STATE["mode"] = "ok"
        configure("custom", base)
        first = connections.fetch_models(force=True)
        cached = connections.fetch_models(force=False)
        check(first["source"] == "live" and cached["source"] == "cache",
              "成功结果会缓存，非强制刷新读缓存")

        for mode, needle in (("401", "密钥"), ("404", "不提供"), ("empty", "为空")):
            STATE["mode"] = mode
            configure("custom", base)
            r = connections.fetch_models(force=True)
            check(r["source"] == "presets" and needle in r["error"],
                  f"{mode} 时给出可读错误：{r['error'][:60]}")

        STATE["mode"] = "401"
        configure("deepseek", "https://api.deepseek.com/v1",
                  key="DeepSeek-V4.1-Flash-1017", model="DeepSeek-V4.1-Flash-1017")
        r = connections.fetch_models(force=True)
        check("API key 与模型名完全相同" in (r.get("key_warning") or ""),
              "拉取失败时同时提示密钥问题")
        check("deepseek/deepseek-v4.1-flash-1017" in (r.get("hint") or ""),
              "拉取失败时提示正确的 OpenRouter 模型名")

        st = connections.status()
        check(st["key_warning"] and "OpenRouter" in st["model_hint"],
              "状态接口暴露密钥与模型提示")

        print("---------- 4. 测试连接遇到填错的密钥 ----------")
        tested = connections.test_connection(with_chat=True)
        check(tested["ok"] is False and "密钥" in tested["error"],
              f"填错密钥时直接给出原因，不盲发请求：{tested['error'][:50]}")
        check(not STATE["chat_calls"], "填错密钥时没有发出 chat 请求")

        print("---------- 5. 推理模型的空回复重试 ----------")
        STATE["mode"] = "reasoning_twice"
        STATE["chat_calls"] = 0
        configure("openrouter", base)
        adapter = llm.get_adapter("deepseek/deepseek-v4.1-flash-1017")
        result = adapter.complete("system", "translate this")
        check(result.payload.get("text") == "国家自行消亡。",
              f"空可见回复后重试拿到译文：{result.payload}")
        check(STATE["chat_calls"] == 2, f"恰好重试一次（{STATE['chat_calls']} 次请求）")
        retry_body = STATE["calls"][-1]["body"]
        check(int(retry_body.get("max_tokens") or 0) >= 4096,
              "重试时给推理模型留足输出额度")
        check((retry_body.get("reasoning") or {}).get("effort") == "low",
              "OpenRouter 上对推理模型使用 low effort")

        STATE["mode"] = "plain"
        STATE["chat_calls"] = 0
        configure("openrouter", base)
        adapter = llm.get_adapter("plain-model")
        result = adapter.complete("system", "translate")
        check(result.payload.get("text") == "国家自行消亡。" and STATE["chat_calls"] == 1,
              "普通模型不会触发推理重试")

        STATE["mode"] = "reasoning_400"
        STATE["chat_calls"] = 0
        configure("openrouter", base)
        adapter = llm.get_adapter("strict-gateway-model")
        result = adapter.complete("system", "translate")
        check(result.payload.get("text") == "国家自行消亡。",
              "网关拒绝 reasoning 参数时回退重试成功")
        check(STATE["chat_calls"] >= 2, "参数不兼容时确实重试")

        print("---------- 5b. 本地部署端点（无密钥） ----------")
        connections.save({"provider": "local", "base_url": base,
                          "model": "alpha", "mock": False, "clear_key": True})
        check(not connections.is_mock(), "本地端点没有 API key 也视为联网可用")
        headers = connections.extra_headers(connections.effective())
        check("Authorization" not in headers, "本地端点不发送空的 Authorization 头")
        connections.save({"provider": "local", "base_url": base,
                          "model": "alpha", "api_key": "sk-cloud-secret",
                          "mock": False})
        headers2 = connections.extra_headers(connections.effective())
        check("Authorization" not in headers2,
              "已保存的云端密钥不会发送到本地端点")
        fresh = connections.fetch_models(force=True)
        check(fresh["source"] == "live" and [m["id"] for m in fresh["models"]] == ["alpha", "beta"],
              "本地端点可直接拉取模型列表")
        tested_local = connections.test_connection(with_chat=True)
        check(tested_local["ok"] is True and tested_local.get("chat_ok") is True,
              f"本地端点测试连接可用：{tested_local.get('error', '')[:80]}")

        import app.connections as conn_mod
        original_candidates = conn_mod.LOCAL_CANDIDATES
        conn_mod.LOCAL_CANDIDATES = [(port, "FakeLocal")]
        try:
            scanned = conn_mod.scan_local(timeout=2)
            check(scanned["found"] and scanned["found"][0]["count"] == 2,
                  f"扫描本机端口发现 {len(scanned['found'])} 个端点")
        finally:
            conn_mod.LOCAL_CANDIDATES = original_candidates

        print("---------- 6. 界面提示接线 ----------")
        js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
        for token in ('l.key_warning', 'l.model_hint', 'r.key_warning', 'r.hint',
                      "st.key_warning", "function scanLocalModels", "function useLocalEndpoint",
                      "btnScanLocal", "localScanSelect", "key_optional"):
            check(token in js, f"前端显示 {token}")
    finally:
        server.shutdown()

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "catalog shapes / auth errors / key hints / "
                                           "provider hints / reasoning retry / UI"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
