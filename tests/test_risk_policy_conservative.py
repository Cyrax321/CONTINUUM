"""Branch coverage for risk_policy.is_more_conservative (issue #2231)."""

from __future__ import annotations

import pytest

from continuum.recovery import risk_policy
from continuum.recovery.risk_policy import is_more_conservative


@pytest.mark.parametrize("new_mode", ["annotate", "resume", "abort", "not-a-mode"])
def test_anything_is_at_least_as_conservative_as_annotate(new_mode: str) -> None:
    assert is_more_conservative(new_mode, "annotate") is True


@pytest.mark.parametrize("old_mode", ["resume", "wait", "abort"])
def test_annotate_is_never_more_conservative_than_a_real_mode(old_mode: str) -> None:
    assert is_more_conservative("annotate", old_mode) is False


def test_equal_known_modes_count_as_at_least_as_conservative() -> None:
    assert is_more_conservative("wait", "wait") is True


def test_known_modes_follow_the_severity_order() -> None:
    assert is_more_conservative("abort", "rollback") is True
    assert is_more_conservative("rollback", "abort") is False


@pytest.mark.parametrize(
    ("new_mode", "old_mode"),
    [("bogus", "wait"), ("wait", "bogus"), ("bogus", "other-bogus")],
)
def test_an_unknown_mode_is_never_treated_as_more_conservative(
    new_mode: str, old_mode: str
) -> None:
    assert is_more_conservative(new_mode, old_mode) is False


def test_falls_back_to_the_engine_severity_when_the_local_table_lacks_a_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(risk_policy, "_SEVERITY_ORDER", {})
    assert is_more_conservative("abort", "wait") is True
    assert is_more_conservative("wait", "abort") is False
