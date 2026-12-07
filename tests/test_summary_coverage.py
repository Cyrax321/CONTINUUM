"""Targeted coverage tests for continuum.recovery.summary.build_attempt_lesson (issue #2305)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from continuum.recovery import summary as summary_mod
from continuum.recovery.summary import build_attempt_lesson
from continuum.security import hashing as hashing_mod


def test_build_attempt_lesson_empty_hash_falls_back_to_attempt_1(monkeypatch) -> None:
    monkeypatch.setattr(hashing_mod, "stable_hash", lambda _obj: "")
    decision = SimpleNamespace(run_id="run_sum_1", rationale=["failed check"])

    lesson = build_attempt_lesson(decision, now=datetime(2026, 12, 7, tzinfo=UTC))

    assert lesson.attempt_id == "attempt_1"
    assert lesson.falsified == "failed check"


def test_build_attempt_lesson_breaks_when_all_fields_already_empty(monkeypatch) -> None:
    monkeypatch.setattr(summary_mod, "_lesson_total_bytes", lambda _lesson: 9999)
    monkeypatch.setattr(summary_mod, "_truncate", lambda _text, _cap: "")
    decision = SimpleNamespace(run_id="run_sum_2", rationale=[])

    lesson = build_attempt_lesson(decision, now=datetime(2026, 12, 7, tzinfo=UTC))

    assert lesson.attempt_id == "attempt_1"
    assert lesson.falsified == ""
    assert lesson.source_evidence == []
    assert lesson.scar_action_ids == []


def test_build_attempt_lesson_breaks_after_shrinking_last_nonempty_field(monkeypatch) -> None:
    monkeypatch.setattr(summary_mod, "_lesson_total_bytes", lambda _lesson: 9999)
    decision = SimpleNamespace(run_id="run_sum_3", rationale=["x"])

    lesson = build_attempt_lesson(decision, now=datetime(2026, 12, 7, tzinfo=UTC))

    assert lesson.falsified == ""
    assert lesson.env_delta == ""
    assert lesson.next_avoid == ""
