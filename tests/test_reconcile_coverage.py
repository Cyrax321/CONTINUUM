"""Targeted coverage tests for continuum.plugins.reconcile.settle_with_reconcilers (issue #2302)."""

from __future__ import annotations

from pathlib import Path

from continuum.actions import ActionLedger
from continuum.models import Action, Run
from continuum.plugins import Reconciliation, settle_with_reconcilers
from continuum.storage import SQLiteStorage


class _StubReconciler:
    def __init__(self, name: str, occurred: bool | None, note: str = "") -> None:
        self.name = name
        self._occurred = occurred
        self._note = note

    def reconcile(self, action: Action) -> Reconciliation:
        return Reconciliation(occurred=self._occurred, note=self._note)


def test_settle_with_reconcilers_dry_run_not_occurred_does_not_mutate_ledger(
    tmp_path: Path,
) -> None:
    db = str(tmp_path / "reconcile_dry_false.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_rec_1", goal="Dry run false"))
        ledger = ActionLedger(store, "run_rec_1")
        ledger.claim("send_invoice", {"invoice": "INV-1"}, key="invoice:INV-1")

        report = settle_with_reconcilers(
            store,
            "run_rec_1",
            [_StubReconciler("stub_false", occurred=False, note="not found")],
            dry_run=True,
        )

        assert len(report.settled_false) == 1
        assert report.settled_false[0].startswith("send_invoice:")
        assert report.settled_true == []
        assert report.escalated == []
        pending = ActionLedger(store, "run_rec_1").pending()
        assert len(pending) == 1


def test_settle_with_reconcilers_dry_run_unavailable_escalates_without_mutating(
    tmp_path: Path,
) -> None:
    db = str(tmp_path / "reconcile_dry_esc.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_rec_2", goal="Dry run escalate"))
        ledger = ActionLedger(store, "run_rec_2")
        claimed = ledger.claim("send_invoice", {"invoice": "INV-2"}, key="invoice:INV-2")

        report = settle_with_reconcilers(
            store,
            "run_rec_2",
            [_StubReconciler("stub_unknown", occurred=None, note="upstream 503")],
            dry_run=True,
        )

        assert report.settled_true == []
        assert report.settled_false == []
        assert report.escalated == [(claimed.action.action_id, "unavailable_evidence")]
        pending = ActionLedger(store, "run_rec_2").pending()
        assert len(pending) == 1
