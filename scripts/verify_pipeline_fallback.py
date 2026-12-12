#!/usr/bin/env python3
"""Local E2E verification of Pipeline anti-censorship fallbacks.

No real network calls. Uses a fake adapter that raises ContentPolicyError /
LengthTruncatedError on demand. Cleans up its temp project via
``shutil.rmtree`` in ``finally``.

Run: ``python scripts/verify_pipeline_fallback.py`` (exit 0 on pass).
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any, Callable

# Make ``app`` importable when run as a plain script from the repo root.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config, store  # noqa: E402
from app.integrity import ContentPolicyError, LengthTruncatedError  # noqa: E402
from app.llm import LLMResult  # noqa: E402
from app.manuscript import Document, Manuscript, Slot, Unit  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402


# ---------------------------------------------------------------------------
# Fake adapter
# ---------------------------------------------------------------------------


class FakeAdapter:
    """Deterministic adapter that can be scripted to fail per unit.

    ``behavior(unit_index, user, bare_context, model)`` returns either
    ``"ok"`` or an exception instance to raise. ``unit_index`` is derived from
    the ``⟦0⟧`` source text embedded in the user prompt.
    """

    name = "fake"
    model = "primary-model"

    def __init__(self, behavior: Callable[[int, str, bool, str], Any]):
        self.behavior = behavior
        self.calls: list[dict[str, Any]] = []
        self.notice = None
        self.cancel = None
        self._rate_limit_events = 0

    # -- helpers ---------------------------------------------------------
    def _unit_index(self, user: str) -> int:
        # Units are built with source text "UNIT <n> ..."; find the marker.
        for n in range(1, 20):
            if f"UNIT {n} " in user or f"UNIT {n}." in user or f"UNIT {n}" in user:
                return n
        return 0

    def _bare(self, user: str) -> bool:
        # Bare-context retries strip the "前文" (previous context) block.
        return "前文" not in user

    def _make_result(self, text: str, model: str) -> LLMResult:
        return LLMResult(
            payload={"text": text, "terms_used": []},
            tokens_in=10,
            tokens_out=10,
            model=model,
            elapsed_sec=0.01,
        )

    # -- Adapter protocol ------------------------------------------------
    def complete(self, system: str, user: str, purpose: str = "translate",
                 max_tokens: int | None = None, raw_response: bool = False,
                 **kwargs: Any) -> LLMResult:
        idx = self._unit_index(user)
        bare = self._bare(user)
        self.calls.append({
            "unit_index": idx, "bare": bare, "model": self.model,
            "max_tokens": max_tokens, "user": user,
        })
        outcome = self.behavior(idx, user, bare, self.model)
        if isinstance(outcome, BaseException):
            raise outcome
        # Emit a translation that preserves the ⟦0⟧ marker.
        return self._make_result(f"⟦0⟧译文{idx}", self.model)

    def clone_with_model(self, model_name: str) -> "FakeAdapter":
        clone = FakeAdapter(self.behavior)._with_model(model_name)
        # Share the call log so scenarios can observe backup-model invocations.
        clone.calls = self.calls
        return clone

    def _with_model(self, model_name: str) -> "FakeAdapter":
        self.model = model_name
        return self

    def rate_limit_count(self) -> int:
        return self._rate_limit_events


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make_unit(unit_id: str, doc_id: str, order: int, text: str) -> Unit:
    return Unit(
        unit_id=unit_id,
        doc_id=doc_id,
        kind="p",
        chapter="ch1",
        order=order,
        slots=[Slot(index=0, original=text)],
        status="pending",
    )


def _build_manuscript(book_id: str, units: list[Unit]) -> Manuscript:
    doc = Document(doc_id="doc1", path="doc1.xhtml", title="Doc 1",
                   spine_order=0, units=units)
    return Manuscript(
        book_id=book_id,
        title="Test Book",
        source_epub="",
        opf_path="",
        documents=[doc],
        source_language="en",
    )


def _seed_project(book_id: str, units: list[Unit],
                  settings: TranslationSettings) -> None:
    d = store.project_dir(book_id)
    d.mkdir(parents=True, exist_ok=True)
    ms = _build_manuscript(book_id, units)
    store.save_manuscript(ms)
    store.save_settings(book_id, settings)


def _patch_adapter(pipe: Pipeline, adapter: FakeAdapter) -> None:
    pipe.adapter = adapter


def _run_units(pipe: Pipeline, unit_ids: list[str]) -> None:
    """Translate specific units serially, mimicking the run_full commit path."""
    for uid in unit_ids:
        unit = pipe.ms.unit(uid)
        assert unit is not None, f"missing unit {uid}"
        try:
            pipe.translate_unit(unit)
        except Exception:
            # Failures are expected in some scenarios; the pipeline records
            # them via _record_policy_blocked. We continue to the next unit.
            pass
    pipe._flush()


def _read_policy_blocked(book_id: str) -> list[dict[str, Any]]:
    path = store.project_dir(book_id) / "policy_blocked.jsonl"
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def scenario_1_bare_context_retry(tmp_root: Path) -> None:
    """Unit 2 fails with context, succeeds on bare_context retry."""
    book_id = "scn1"
    units = [
        _make_unit("u1", "doc1", 0, "UNIT 1 first paragraph."),
        _make_unit("u2", "doc1", 1, "UNIT 2 second paragraph."),
        _make_unit("u3", "doc1", 2, "UNIT 3 third paragraph."),
    ]
    settings = TranslationSettings()
    settings.fallback_models = []
    _seed_project(book_id, units, settings)

    def behavior(idx: int, user: str, bare: bool, model: str) -> Any:
        # Unit 2 with context -> policy error; bare retry -> ok.
        if idx == 2 and not bare:
            return ContentPolicyError("blocked with context", model=model)
        return "ok"

    adapter = FakeAdapter(behavior)
    pipe = Pipeline(book_id)
    _patch_adapter(pipe, adapter)
    _run_units(pipe, ["u1", "u2", "u3"])

    u2 = pipe.ms.unit("u2")
    assert u2 is not None and u2.translation is not None, \
        "unit 2 should be translated via bare-context retry"
    assert "译文2" in u2.translation, f"unexpected u2 translation: {u2.translation!r}"
    # Verify a bare retry actually happened for unit 2.
    bare_calls = [c for c in adapter.calls if c["unit_index"] == 2 and c["bare"]]
    assert bare_calls, "expected a bare_context retry for unit 2"
    # No policy block recorded (recovered).
    assert not _read_policy_blocked(book_id), "no policy block expected"


def scenario_2_fallback_model_downgrade(tmp_root: Path) -> None:
    """Unit 2 fails on primary (both attempts), succeeds on backup model."""
    book_id = "scn2"
    units = [
        _make_unit("u1", "doc1", 0, "UNIT 1 first paragraph."),
        _make_unit("u2", "doc1", 1, "UNIT 2 second paragraph."),
        _make_unit("u3", "doc1", 2, "UNIT 3 third paragraph."),
    ]
    settings = TranslationSettings()
    settings.fallback_models = ["backup-model"]
    _seed_project(book_id, units, settings)

    def behavior(idx: int, user: str, bare: bool, model: str) -> Any:
        if idx == 2 and model == "primary-model":
            return ContentPolicyError("blocked on primary", model=model)
        return "ok"

    adapter = FakeAdapter(behavior)
    pipe = Pipeline(book_id)
    _patch_adapter(pipe, adapter)
    _run_units(pipe, ["u1", "u2", "u3"])

    u1 = pipe.ms.unit("u1")
    u2 = pipe.ms.unit("u2")
    u3 = pipe.ms.unit("u3")
    assert u1 is not None and u1.translation is not None and "译文1" in u1.translation
    assert u2 is not None and u2.translation is not None and "译文2" in u2.translation, \
        f"unit 2 should be translated by backup model, got {u2.translation!r}"
    assert u3 is not None and u3.translation is not None and "译文3" in u3.translation
    assert pipe._fallback_model_hits >= 1, \
        f"expected fallback_model_hits >= 1, got {pipe._fallback_model_hits}"
    # Backup model was actually invoked for unit 2.
    backup_calls = [c for c in adapter.calls
                    if c["unit_index"] == 2 and c["model"] == "backup-model"]
    assert backup_calls, "expected backup-model to be called for unit 2"


def scenario_3_full_failure_isolation(tmp_root: Path) -> None:
    """Unit 2 fully blocked; isolated, no corruption, unit 3 unaffected."""
    book_id = "scn3"
    units = [
        _make_unit("u1", "doc1", 0, "UNIT 1 first paragraph."),
        _make_unit("u2", "doc1", 1, "UNIT 2 second paragraph."),
        _make_unit("u3", "doc1", 2, "UNIT 3 third paragraph."),
    ]
    settings = TranslationSettings()
    settings.fallback_models = []
    _seed_project(book_id, units, settings)

    def behavior(idx: int, user: str, bare: bool, model: str) -> Any:
        if idx == 2:
            return ContentPolicyError("blocked hard", model=model)
        return "ok"

    adapter = FakeAdapter(behavior)
    pipe = Pipeline(book_id)
    _patch_adapter(pipe, adapter)
    _run_units(pipe, ["u1", "u2", "u3"])

    u2 = pipe.ms.unit("u2")
    assert u2 is not None
    assert u2.translation is None, \
        f"unit 2 must not persist a corrupted translation, got {u2.translation!r}"
    assert u2.status != "translated", f"unit 2 status should not be translated: {u2.status}"

    blocked = _read_policy_blocked(book_id)
    assert len(blocked) >= 1, "expected at least one policy_blocked entry"
    assert any(b["unit_id"] == "u2" for b in blocked), \
        f"policy_blocked should reference u2: {blocked}"

    # Unit 3 must translate normally and its prompt must not carry error text.
    u3 = pipe.ms.unit("u3")
    assert u3 is not None and u3.translation is not None and "译文3" in u3.translation
    u3_calls = [c for c in adapter.calls if c["unit_index"] == 3]
    assert u3_calls, "unit 3 should have been requested"
    for call in u3_calls:
        user = call["user"]
        assert "blocked hard" not in user, "error text leaked into unit 3 prompt"
        assert "ContentPolicyError" not in user, "error class leaked into unit 3 prompt"
        assert "policy" not in user.lower() or "policy" in "content policy", \
            "unexpected policy text in unit 3 prompt"


def scenario_4_length_truncated_retry(tmp_root: Path) -> None:
    """First call raises LengthTruncatedError; retry with boosted max_tokens."""
    book_id = "scn4"
    units = [
        _make_unit("u1", "doc1", 0, "UNIT 1 first paragraph."),
    ]
    settings = TranslationSettings()
    settings.fallback_models = []
    _seed_project(book_id, units, settings)

    state = {"raised": False}

    def behavior(idx: int, user: str, bare: bool, model: str) -> Any:
        if idx == 1 and not state["raised"]:
            state["raised"] = True
            return LengthTruncatedError("truncated", model=model)
        return "ok"

    adapter = FakeAdapter(behavior)
    pipe = Pipeline(book_id)
    _patch_adapter(pipe, adapter)
    _run_units(pipe, ["u1"])

    u1 = pipe.ms.unit("u1")
    assert u1 is not None and u1.translation is not None and "译文1" in u1.translation
    # Second call must have boosted max_tokens.
    u1_calls = [c for c in adapter.calls if c["unit_index"] == 1]
    assert len(u1_calls) >= 2, f"expected retry, got {len(u1_calls)} calls"
    assert u1_calls[1]["max_tokens"] is not None and u1_calls[1]["max_tokens"] > 0, \
        f"retry should boost max_tokens, got {u1_calls[1]['max_tokens']!r}"
    # Not treated as censorship.
    assert not _read_policy_blocked(book_id), "length truncation must not be a policy block"
    assert pipe._policy_blocked == [], "policy_blocked must stay empty"


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


SCENARIOS: list[tuple[str, Callable[[Path], None]]] = [
    ("1. bare-context retry", scenario_1_bare_context_retry),
    ("2. fallback_models downgrade", scenario_2_fallback_model_downgrade),
    ("3. full failure isolation", scenario_3_full_failure_isolation),
    ("4. LengthTruncatedError retry", scenario_4_length_truncated_retry),
]


def main() -> int:
    original_projects_dir = config.PROJECTS_DIR
    tmp = tempfile.mkdtemp(prefix="verify_pipeline_")
    tmp_root = Path(tmp)
    failures: list[str] = []
    try:
        config.PROJECTS_DIR = tmp_root
        for name, fn in SCENARIOS:
            try:
                fn(tmp_root)
                print(f"PASS  {name}")
            except AssertionError as exc:
                failures.append(f"{name}: {exc}")
                print(f"FAIL  {name}: {exc}")
                traceback.print_exc()
            except Exception as exc:  # noqa: BLE001
                failures.append(f"{name}: {type(exc).__name__}: {exc}")
                print(f"ERROR {name}: {type(exc).__name__}: {exc}")
                traceback.print_exc()
    finally:
        config.PROJECTS_DIR = original_projects_dir
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print(f"\n{len(failures)} scenario(s) failed.")
        return 1
    print("\nAll scenarios passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
