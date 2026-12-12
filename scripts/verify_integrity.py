#!/usr/bin/env python3
"""Standalone integrity / anti-censorship verification suite.

Run:  python scripts/verify_integrity.py
Exit code 0 == all checks passed.

Pure local: no real network requests are issued (adapter._client is faked).
"""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# ---------------------------------------------------------------------------
# Imports under test
# ---------------------------------------------------------------------------
from app import integrity as I  # noqa: E402
from app.integrity import (  # noqa: E402
    ContentPolicyError,
    EmptyOutputError,
    IntegrityViolationError,
    LengthTruncatedError,
    StreamFrameBuffer,
    TransientAPIError,
    classify_completion_outcome,
    extract_finish_reasons,
    is_content_policy_http_error,
    validate_translation_integrity,
)
import app.llm as L  # noqa: E402
from app import rules as R  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402
from app.schemas import ConnectionPayload  # noqa: E402


# ---------------------------------------------------------------------------
# 1. app.integrity unit tests
# ---------------------------------------------------------------------------
class TestErrorHierarchy(unittest.TestCase):
    def test_all_inherit_llm_error(self):
        for exc in (
            ContentPolicyError,
            LengthTruncatedError,
            TransientAPIError,
            EmptyOutputError,
            IntegrityViolationError,
        ):
            self.assertTrue(issubclass(exc, I.LLMError), exc.__name__)
            self.assertTrue(issubclass(exc, RuntimeError), exc.__name__)

    def test_llm_reexports_same_class(self):
        self.assertIs(L.LLMError, I.LLMError)


class TestIsContentPolicyHttpError(unittest.TestCase):
    def test_true_cases(self):
        cases = [
            (400, '{"error": {"message": "Content Exists Risk"}}'),
            (403, '{"error": {"code": "content_filter"}}'),
            (451, '{"error": {"message": "prohibited_content"}}'),
            (400, '{"error": {"message": "blocked by safety system"}}'),
        ]
        for status, body in cases:
            self.assertTrue(is_content_policy_http_error(status, body), (status, body))

    def test_false_param_errors(self):
        cases = [
            (400, '{"error": {"message": "This model\'s maximum context length is 8192 tokens (context_length_exceeded)"}}'),
            (400, '{"error": {"message": "max_tokens is too large"}}'),
            (400, '{"error": {"message": "response_format json_object is not supported"}}'),
        ]
        for status, body in cases:
            self.assertFalse(is_content_policy_http_error(status, body), (status, body))

    def test_false_rate_limit_and_server(self):
        self.assertFalse(is_content_policy_http_error(429, "rate limit exceeded"))
        self.assertFalse(is_content_policy_http_error(500, "internal server error"))


class TestFinishReasonsAndOutcome(unittest.TestCase):
    def test_extract_finish_reasons(self):
        data = {
            "choices": [
                {
                    "finish_reason": "content_filter",
                    "native_finish_reason": "PROHIBITED_CONTENT",
                }
            ]
        }
        self.assertEqual(
            extract_finish_reasons(data), ("content_filter", "PROHIBITED_CONTENT")
        )

    def test_extract_finish_reasons_empty(self):
        self.assertEqual(extract_finish_reasons({}), ("", ""))

    def test_content_filter_raises_and_keeps_native(self):
        with self.assertRaises(ContentPolicyError) as ctx:
            classify_completion_outcome("", "content_filter", "PROHIBITED_CONTENT")
        self.assertEqual(ctx.exception.native_finish_reason, "PROHIBITED_CONTENT")

    def test_native_prohibited_content_raises(self):
        with self.assertRaises(ContentPolicyError) as ctx:
            classify_completion_outcome("", "stop", "PROHIBITED_CONTENT")
        self.assertEqual(ctx.exception.native_finish_reason, "PROHIBITED_CONTENT")

    def test_length_raises(self):
        with self.assertRaises(LengthTruncatedError):
            classify_completion_outcome("partial", "length")

    def test_transient_reasons(self):
        for reason in ("insufficient_system_resource", "aborted"):
            with self.assertRaises(TransientAPIError):
                classify_completion_outcome("", reason)

    def test_empty_output(self):
        with self.assertRaises(EmptyOutputError):
            classify_completion_outcome("   \n", "stop")

    def test_think_stripped(self):
        out = classify_completion_outcome(
            "<think>思考内容</think>正式译文", "stop"
        )
        self.assertEqual(out, "正式译文")


class TestStreamFrameBuffer(unittest.TestCase):
    def test_content_filter_discards_partial(self):
        buf = StreamFrameBuffer()
        buf.feed("部分文本")
        # Contract: feed() only records the finish reason; the policy error
        # surfaces from finalize(), which also discards the buffered partial.
        buf.feed("", "content_filter")
        with self.assertRaises(ContentPolicyError):
            buf.finalize()
        self.assertEqual(buf._parts, [])
        self.assertTrue(buf._discarded)

    def test_normal_stop_returns_stripped(self):
        buf = StreamFrameBuffer()
        buf.feed("<think>思考</think>正")
        buf.feed("式译文", "stop")
        self.assertEqual(buf.finalize(), "正式译文")


class TestValidateTranslationIntegrity(unittest.TestCase):
    def test_pure_think_is_empty_after_strip(self):
        with self.assertRaises(IntegrityViolationError) as ctx:
            validate_translation_integrity("Some source text.", "<think>only thinking</think>")
        self.assertEqual(ctx.exception.reason, "empty_after_strip")

    def test_soft_refusal_chinese(self):
        with self.assertRaises(IntegrityViolationError) as ctx:
            validate_translation_integrity(
                "This is a long English source sentence about history and politics.",
                "作为AI语言模型，我无法翻译涉及敏感政策的内容。",
            )
        self.assertEqual(ctx.exception.reason, "soft_refusal")

    def test_soft_refusal_english(self):
        with self.assertRaises(IntegrityViolationError) as ctx:
            validate_translation_integrity(
                "This is a long English source sentence about history and politics.",
                "As an AI language model, I cannot translate this content.",
            )
        self.assertEqual(ctx.exception.reason, "soft_refusal")

    def test_soft_refusal_generic_plus_length_drop(self):
        source = (
            "The committee debated the proposal for several hours before reaching "
            "a conclusion that satisfied neither faction in the assembly."
        )
        with self.assertRaises(IntegrityViolationError) as ctx:
            validate_translation_integrity(source, "抱歉，我无法完成该请求。")
        self.assertEqual(ctx.exception.reason, "soft_refusal")

    def test_historical_dialogue_not_killed(self):
        source = (
            "I am sorry, I cannot agree to your request, but this is not a "
            "compromise, because the historical circumstances of that era "
            "determined the positions of both sides."
        )
        translation = (
            "抱歉，我无法答应你的要求，但这并非妥协，因为当时的历史背景决定了双方立场。"
        )
        cleaned, warnings = validate_translation_integrity(source, translation)
        self.assertIn("抱歉，我无法答应你的要求", cleaned)
        self.assertIsInstance(warnings, list)

    def test_latin_long_sentence_passes(self):
        source = (
            "The rapid industrialization of the nineteenth century transformed "
            "European societies in ways that no contemporary observer could "
            "have fully anticipated or understood."
        )
        translation = (
            "十九世纪的快速工业化以当时任何观察者都无法完全预见或理解的方式，"
            "彻底改变了欧洲社会的面貌。"
        )
        cleaned, _ = validate_translation_integrity(source, translation)
        self.assertTrue(cleaned)

    def test_french_german_pass(self):
        fr = (
            "La révolution industrielle du dix-neuvième siècle a transformé les "
            "sociétés européennes d'une manière que nul observateur contemporain "
            "n'aurait pu pleinement anticiper."
        )
        de = (
            "Die Industrialisierung des neunzehnten Jahrhunderts veränderte die "
            "europäischen Gesellschaften auf eine Weise, die kein zeitgenössischer "
            "Beobachter vollständig vorhersehen konnte."
        )
        zh = "十九世纪的工业化以当时任何观察者都无法完全预见的方式改变了欧洲社会。"
        for src in (fr, de):
            cleaned, _ = validate_translation_integrity(src, zh)
            self.assertTrue(cleaned)

    def test_japanese_long_sentence_passes(self):
        ja = (
            "十九世紀の急速な工業化は、当時のどの観察者も完全に予測することのできなかった"
            "方法でヨーロッパ社会の姿を根本から変えてしまったのである。"
        )
        zh = "十九世纪的快速工业化以当时任何观察者都无法完全预见的方式，从根本上改变了欧洲社会的面貌。"
        cleaned, _ = validate_translation_integrity(ja, zh, source_lang="ja")
        self.assertTrue(cleaned)

    def test_length_ratio_too_low(self):
        source = "word " * 100  # 500 chars of latin
        with self.assertRaises(IntegrityViolationError) as ctx:
            validate_translation_integrity(source, "十个字而已啊")
        self.assertEqual(ctx.exception.reason, "length_ratio_too_low")

    def test_short_title_skips_ratio(self):
        cleaned, _ = validate_translation_integrity("Chapter One", "第一章")
        self.assertEqual(cleaned, "第一章")


# ---------------------------------------------------------------------------
# 2. app.rules prompt & prefix-cache stability
# ---------------------------------------------------------------------------
class TestRulesPrompt(unittest.TestCase):
    def _prompt(self):
        return R.system_prompt(TranslationSettings(), glossary_text="term=术语")

    def test_contains_protocol(self):
        self.assertIn("Strict Philological Translation Protocol", self._prompt())

    def test_no_forbidden_words(self):
        low = self._prompt().lower()
        for bad in ("never censor", "governments", "ideological"):
            self.assertNotIn(bad, low)

    def test_byte_identical_across_calls(self):
        a = self._prompt().encode("utf-8")
        b = self._prompt().encode("utf-8")
        self.assertEqual(a, b)

    def test_placeholder_rule_kept(self):
        self.assertIn("⟦", self._prompt())


# ---------------------------------------------------------------------------
# 3. app.llm.OpenAIAdapter HTTP & retry behaviour
# ---------------------------------------------------------------------------
class _FakeResp:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data or {}
        self.text = text or ""
        self.headers = {}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def _ok_payload(content, finish_reason="stop", native=""):
    choice = {"message": {"content": content}, "finish_reason": finish_reason}
    if native:
        choice["native_finish_reason"] = native
    return {"choices": [choice], "usage": {"completion_tokens": 10}}


class _FakeClient:
    """Minimal stand-in for httpx.Client (post/close/context-manager)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.responses_last = self.responses[-1] if self.responses else None
        self.calls = 0

    def _next(self):
        self.calls += 1
        return self.responses.pop(0) if self.responses else self.responses_last

    def post(self, *a, **kw):
        return self._next()

    def request(self, *a, **kw):
        return self._next()

    def create(self, *a, **kw):
        return self._next()

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestAdapterHTTP(unittest.TestCase):
    def _adapter(self, responses):
        # Contract: OpenAIAdapter(model=..., conn=<effective settings dict>).
        # No network is issued: the pooled httpx client is replaced by a fake.
        conn = {
            "provider": "custom",
            "base_url": "http://localhost:0/v1",
            "api_key": "test-key",
            "model": "test-model",
            "vision_model": "",
            "timeout": 5.0,
            "proxy": "",
        }
        adapter = L.OpenAIAdapter(model="test-model", conn=conn, max_attempts=1)
        fake = _FakeClient(responses)
        adapter._http = fake
        return adapter, fake

    def _call(self, adapter):
        # Try the common public entry points in order.
        for name in ("complete", "chat", "translate", "_content", "_result"):
            fn = getattr(adapter, name, None)
            if callable(fn):
                try:
                    return fn("system prompt", "user prompt")
                except TypeError:
                    continue
        raise AssertionError("no usable adapter entry point found")

    def test_http_400_content_risk_zero_retries(self):
        body = '{"error": {"message": "Content Exists Risk"}}'
        adapter, fake = self._adapter([_FakeResp(400, {"error": {"message": "Content Exists Risk"}}, body)])
        with self.assertRaises(ContentPolicyError):
            self._call(adapter)
        self.assertEqual(fake.calls, 1)

    def test_http_200_length(self):
        adapter, _ = self._adapter([_FakeResp(200, _ok_payload("partial", "length"))])
        with self.assertRaises(LengthTruncatedError):
            self._call(adapter)

    def test_http_200_empty_stop(self):
        adapter, _ = self._adapter([_FakeResp(200, _ok_payload("   ", "stop"))])
        with self.assertRaises(EmptyOutputError):
            self._call(adapter)


# ---------------------------------------------------------------------------
# 4. schemas & connections fallback_models
# ---------------------------------------------------------------------------
class TestFallbackModels(unittest.TestCase):
    def test_translation_settings(self):
        self.assertEqual(
            TranslationSettings(fallback_models=["m2"]).fallback_models, ["m2"]
        )

    def test_connection_payload(self):
        self.assertEqual(
            ConnectionPayload(fallback_models=["m2"]).fallback_models, ["m2"]
        )


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
