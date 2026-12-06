"""Pin-accounting arms of build_recovery_context (issue #2232).

``context.py`` is at 95.9% coverage; the six untested lines are the two
pin-accounting blocks inside :func:`build_recovery_context`:

- line 414: the advisory-flag rebuild in the unbounded (``token_budget is
  None``) branch, taken when accounting reports a flag.
- lines 486-487: the render + accounting call in the budgeted branch, taken
  whenever the state has pins.
- lines 490-492: the flag list, the ``if flags`` guard, and the rebuild in
  the budgeted branch; 492 is taken only when a flag is raised.

The budgeted block is exercised through real construction: a tiny budget
drops ACTIVE CONSTRAINTS, which makes the pin unverifiable, and an old
``pinned_at`` puts it past grace. The unbounded block's flag arm (line 414)
is only reachable when accounting reports a flag, and the builder's own
render always contains the pin markers, so it is covered with a stubbed
``account_pins_in_context``; see that test's docstring.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from unittest.mock import patch

from continuum.checkpoint.context import build_recovery_context
from continuum.models import (
    ConstraintPin,
    Goal,
    Progress,
    SemanticState,
    utcnow,
)

#: A pin pinned long ago: any grace window used below is exceeded by years,
#: so "past grace" does not depend on the clock at test time.
_OLD_PINNED_AT = datetime(2020, 1, 1, tzinfo=UTC)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _state(pinned_at: datetime) -> SemanticState:
    pin = ConstraintPin(
        constraint_id="confirm-before-send",
        sha256=_digest("do not send without confirmation"),
        pinned_at=pinned_at,
    )
    return SemanticState(
        run_id="run_4821",
        goal=Goal(description="Analyze 10,000 documents", version=3),
        progress=Progress(total=10_000, completed=3421, pending=6576, failed=3),
        pins={"confirm-before-send": pin},
    )


# --- unbounded branch ------------------------------------------------------ #


def test_unbounded_context_with_pins_reports_no_flags_when_markers_present() -> None:
    """Success path: pins present in the render means no advisory flags.

    The assertion checks the complete hash-tagged marker, not just the ID
    prefix: a render emitting the right ID with a wrong hash must fail here.
    A fresh pin within grace raises no accounting flag, so ``notes == ()``
    alone would not catch it.
    """
    context = build_recovery_context(_state(utcnow()), pin_grace_seconds=3600)

    assert "[pin:confirm-before-send:4cc0cefe]" in context.render()
    assert context.notes == ()


def test_unbounded_flag_arm_appends_accounting_flags_to_notes() -> None:
    """Line 414: a reported flag is appended to notes, nothing else changes.

    The builder's own render always contains the pin markers (the pins
    section emits them), so accounting can only report a flag here if a
    future accounting rule says so -- the branch is defensive today. The
    stub pins the branch contract: flags land in ``notes`` and the sections,
    dropped list and truncation flag are carried over unchanged.
    """
    state = _state(utcnow())
    flag = "pin confirm-before-send:6d4acffd absent past grace (100s > 60s)"
    stubbed = {"confirm-before-send": {"flag": flag}}

    with patch(
        "continuum.checkpoint.context.account_pins_in_context",
        return_value=stubbed,
    ) as accounting:
        flagged = build_recovery_context(state, pin_grace_seconds=60)
    plain = build_recovery_context(state, pin_grace_seconds=60)

    assert flagged.notes == (flag,)
    assert flagged.sections == plain.sections
    assert flagged.dropped_sections == plain.dropped_sections
    assert flagged.truncated == plain.truncated
    assert accounting.call_count == 1
    assert "[pin:confirm-before-send:" in accounting.call_args.args[1]


# --- budgeted branch ------------------------------------------------------- #


def test_budgeted_context_with_pins_kept_reports_no_flags() -> None:
    """Success path (lines 486-487, 490-491): pins kept, no flags raised."""
    context = build_recovery_context(_state(utcnow()), token_budget=10_000, pin_grace_seconds=3600)

    assert not context.truncated
    assert "ACTIVE CONSTRAINTS" in context.render()
    # Same full-marker check as the unbounded success path: the ID prefix
    # alone would pass with a wrong hash, and a fresh pin within grace
    # raises no accounting flag to catch it.
    assert "[pin:confirm-before-send:4cc0cefe]" in context.render()
    assert context.notes == ()


def test_budgeted_pin_kept_in_context_is_not_flagged_even_past_grace() -> None:
    """A present pin is never flagged, however old it is (lines 486-491)."""
    context = build_recovery_context(
        _state(_OLD_PINNED_AT), token_budget=10_000, pin_grace_seconds=60
    )

    assert "[pin:confirm-before-send:" in context.render()
    assert context.notes == ()


def test_budgeted_dropped_pin_past_grace_is_flagged_unverifiable() -> None:
    """Fallback path (lines 486-492): a dropped pin past grace is flagged.

    A tiny budget drops ACTIVE CONSTRAINTS, so the render is truncated and
    the pin's marker is absent; with an old ``pinned_at`` the pin is past
    grace, so accounting flags it as unverifiable and the flag lands in
    ``notes``.
    """
    context = build_recovery_context(_state(_OLD_PINNED_AT), token_budget=1, pin_grace_seconds=60)

    assert context.truncated
    assert "ACTIVE CONSTRAINTS" in context.dropped_sections
    assert "[pin:confirm-before-send:" not in context.render()
    assert len(context.notes) == 1
    assert "confirm-before-send" in context.notes[0]
    assert "unverifiable past grace" in context.notes[0]


def test_budgeted_dropped_pin_within_grace_is_not_flagged() -> None:
    """Boundary: dropped but within grace means unverifiable, unflagged."""
    context = build_recovery_context(_state(utcnow()), token_budget=1, pin_grace_seconds=3600)

    assert context.truncated
    assert "ACTIVE CONSTRAINTS" in context.dropped_sections
    assert context.notes == ()


def test_budgeted_dropped_pin_without_grace_is_not_flagged() -> None:
    """Boundary: with no grace configured, a dropped pin is never past it."""
    context = build_recovery_context(_state(_OLD_PINNED_AT), token_budget=1)

    assert context.truncated
    assert "ACTIVE CONSTRAINTS" in context.dropped_sections
    assert context.notes == ()


def test_budgeted_dropped_pin_with_zero_grace_is_flagged() -> None:
    """Boundary: grace 0 means any positive age is past grace."""
    context = build_recovery_context(_state(_OLD_PINNED_AT), token_budget=1, pin_grace_seconds=0)

    assert context.truncated
    assert len(context.notes) == 1
    assert "unverifiable past grace" in context.notes[0]
    assert "> 0s" in context.notes[0]


def test_budgeted_dropped_pin_past_grace_stays_advisory_in_strict_mode() -> None:
    """Strict mode does not change the flag: escalation is the caller's job.

    The accounting block only appends the advisory flag; ``pin_strict``
    is threaded through to accounting but strict escalation is handled by
    the caller (see the comment at the accounting site in ``context.py``).
    """
    context = build_recovery_context(
        _state(_OLD_PINNED_AT), token_budget=1, pin_grace_seconds=60, pin_strict=True
    )

    assert context.truncated
    assert len(context.notes) == 1
    assert "unverifiable past grace" in context.notes[0]
