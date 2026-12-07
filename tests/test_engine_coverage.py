from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from continuum.actions import ActionLedger
from continuum.events import EventType
from continuum.models import Origin, RecoveryMode, Run
from continuum.recovery import MemoryLedgerBackend, RecoveryEngine, RecoveryLedger
from continuum.storage import SQLiteStorage


@pytest.fixture
def store() -> Iterator[SQLiteStorage]:
    storage = SQLiteStorage(":memory:")
    storage.create_run_started(Run(run_id="run_1", goal="coverage"))
    yield storage
    storage.close()


def _append_risk(store: SQLiteStorage, trigger: str) -> None:
    store.append_event(
        "run_1",
        EventType.RISK_OBSERVED,
        {"trigger": trigger},
        source=Origin.EXTERNAL_MONITOR,
    )


def test_lower_severity_risk_does_not_replace_the_winner(store: SQLiteStorage) -> None:
    _append_risk(store, "meltdown")
    _append_risk(store, "error_cascade")

    decision = RecoveryEngine(store).assess("run_1", replay=False)

    assert decision.mode is RecoveryMode.ROLLBACK
    assert decision.contract.reason == "risk meltdown triggers rollback"


@pytest.mark.parametrize("dep_scope", ["dataset", None])
def test_uncertain_action_dependency_scope_is_checked(
    store: SQLiteStorage, monkeypatch: pytest.MonkeyPatch, dep_scope: str | None
) -> None:
    ActionLedger(store, "run_1").claim("package.install", {}, dep_scope=dep_scope)
    ledger = RecoveryLedger(MemoryLedgerBackend())
    checked_dependencies: list[str] = []
    original = ledger.requires_human

    def track_dependency(run_id: str, *args: Any, **kwargs: Any) -> bool:
        dependency = kwargs.get("dependency")
        if isinstance(dependency, str):
            checked_dependencies.append(dependency)
        return original(run_id, *args, **kwargs)

    monkeypatch.setattr(ledger, "requires_human", track_dependency)

    RecoveryEngine(store, ledger=ledger).assess("run_1", replay=False)

    assert ("dataset" in checked_dependencies) is (dep_scope == "dataset")


def test_confirmation_survives_an_unreadable_registry(
    store: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    from continuum.security.constraints import load_constraints_or_none

    store.append_event(
        "run_1",
        EventType.REVIEW_CONFIRMED,
        {"components": ["goal"], "registry_digest": "old-digest", "predicate_digests": {}},
        source=Origin.HUMAN,
    )
    original = load_constraints_or_none
    calls = 0

    def fail_first_read(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("registry unavailable")
        return original(*args, **kwargs)

    monkeypatch.setattr("continuum.security.constraints.load_constraints_or_none", fail_first_read)

    decision = RecoveryEngine(store).assess("run_1", replay=False)

    assert decision.run_id == "run_1"
    assert calls >= 2


def test_invalid_policy_metric_failure_keeps_default_risk_handling(
    store: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    from continuum.recovery.risk import RiskPolicyError

    _append_risk(store, "error_cascade")

    def reject_policy() -> None:
        raise RiskPolicyError("invalid test policy")

    class BrokenMetrics:
        def increment(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("metrics unavailable")

    monkeypatch.setattr("continuum.recovery.risk.load_risk_policy", reject_policy)
    monkeypatch.setattr("continuum.observability.get_metrics", lambda: BrokenMetrics())

    decision = RecoveryEngine(store).assess("run_1", replay=False)

    assert decision.mode is RecoveryMode.WAIT
    assert decision.contract.reason == "risk error_cascade triggers wait"


def test_risk_evaluation_failure_is_advisory(
    store: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    _append_risk(store, "error_cascade")

    def fail_evaluation(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("risk evaluator unavailable")

    monkeypatch.setattr("continuum.recovery.risk.evaluate_risk_action", fail_evaluation)

    decision = RecoveryEngine(store).assess("run_1", replay=False)

    assert not decision.contract.triggering_risks
    assert "risk error_cascade triggers wait" not in decision.contract.reason


def test_unreadable_archive_iteration_degrades_risk_and_liveness_scans(
    store: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FailsAfterValidation:
        def __init__(self, events: list[Any]) -> None:
            self.events = events
            self.iterations = 0

        def __iter__(self) -> Iterator[Any]:
            self.iterations += 1
            if self.iterations > 2:
                raise RuntimeError("archive scan failed")
            return iter(self.events)

    original = store.read_all_events
    histories: list[FailsAfterValidation] = []

    def read_with_late_failure(*args: Any, **kwargs: Any) -> FailsAfterValidation:
        history = FailsAfterValidation(list(original(*args, **kwargs)))
        histories.append(history)
        return history

    monkeypatch.setattr(
        "continuum.recovery.health.advisory_for_storage",
        lambda *_args, **_kwargs: {
            "breached": False,
            "silence_seconds": 0,
            "threshold_seconds": 60,
            "phase": "active",
        },
    )
    monkeypatch.setattr(store, "read_all_events", read_with_late_failure)

    decision = RecoveryEngine(store).assess("run_1", replay=False)

    assert decision.run_id == "run_1"
    assert histories and histories[0].iterations >= 5


def test_non_string_risk_trigger_in_archive_is_ignored(
    store: SQLiteStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    original = store.read_all_events

    class MalformedRiskHistory:
        def __init__(self, events: list[Any]) -> None:
            self.events = events
            self.iterations = 0

        def __iter__(self) -> Iterator[Any]:
            self.iterations += 1
            if self.iterations == 3:
                malformed_event = SimpleNamespace(
                    sequence=0,
                    type=EventType.RISK_OBSERVED,
                    payload={"trigger": None},
                )
                return iter([malformed_event])
            return iter(self.events)

    histories: list[MalformedRiskHistory] = []

    def read_with_malformed_risk(*args: Any, **kwargs: Any) -> MalformedRiskHistory:
        history = MalformedRiskHistory(list(original(*args, **kwargs)))
        histories.append(history)
        return history

    monkeypatch.setattr(store, "read_all_events", read_with_malformed_risk)

    decision = RecoveryEngine(store).assess("run_1", replay=False)

    assert decision.run_id == "run_1"
    assert histories and histories[0].iterations >= 3
    assert not decision.contract.triggering_risks
