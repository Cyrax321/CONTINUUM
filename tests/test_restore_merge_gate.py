"""Route restore and merge through the same precondition gate (#408).

One parametrised suite covers fork, restore and merge so the three edits
enforce and refuse symmetrically. Falsifiable: restore skipping an unsettled
claim refuses exactly like fork, and reconcile makes the same restore pass.
Per-edit-type semantics for depended_results (restore reactivates history) are
asserted separately and documented in gate.py.
"""

from __future__ import annotations

import pytest

from continuum.actions import ActionLedger
from continuum.checkpoint import CheckpointManager
from continuum.events import Event, EventType
from continuum.models import Run
from continuum.recovery.fork import ForkPreconditionError, approve_fork
from continuum.recovery.gate import EditPreconditionError, check_preconditions
from continuum.recovery.merge import MergePreconditionError, approve_merge
from continuum.recovery.restore import RestorePreconditionError, approve_restore
from continuum.storage import SQLiteStorage


def _make_storage(run_id: str = "run_1") -> SQLiteStorage:
    storage = SQLiteStorage(":memory:")
    storage.create_run(Run(run_id=run_id, goal="g"))
    storage.append_event(run_id, EventType.RUN_STARTED, {"goal": "g"})
    return storage


def _anchor_zero(storage: SQLiteStorage, run_id: str = "run_1") -> int:
    return 0


def _edit_callables():
    """Map edit_type to a callable that attempts the edit and returns the run.

    Each callable has signature (storage, run_id, reason, carry_forward) and
    internally chooses the anchor the same way the real approval functions do
    for a fresh run with no checkpoint, so the parametrised tests drive the
    same span for every edit type.
    """

    def _fork(storage: SQLiteStorage, run_id: str, reason: str, carry_forward=None):
        return approve_fork(storage, run_id, reason=reason, carry_forward=carry_forward)

    def _restore(storage: SQLiteStorage, run_id: str, reason: str, carry_forward=None):
        # Use anchor 0 (before any history) so the span is (0, head] for all edits.
        # This makes the parametrised refusal symmetric: an uncertain slot in
        # (0, head] blocks every edit type the same way.
        return approve_restore(
            storage, run_id, reason=reason, anchor_sequence=0, carry_forward=carry_forward
        )

    def _merge(storage: SQLiteStorage, run_id: str, reason: str, carry_forward=None):
        return approve_merge(
            storage, run_id, reason=reason, anchor_sequence=0, carry_forward=carry_forward
        )

    return {
        "fork": _fork,
        "restore": _restore,
        "merge": _merge,
    }


EDIT_TYPES = ["fork", "restore", "merge"]
EDIT_CALLS = _edit_callables()
# Each edit type must raise its own subclass, not the shared base class, so a
# caller can tell a merge refusal from a restore refusal by exception type.
EDIT_ERRORS = {
    "fork": ForkPreconditionError,
    "restore": RestorePreconditionError,
    "merge": MergePreconditionError,
}


@pytest.mark.parametrize("edit_type", EDIT_TYPES)
def test_uncertain_slot_refused_symmetrically(edit_type: str) -> None:
    storage = _make_storage()
    try:
        ledger = ActionLedger(storage, "run_1")
        outcome = ledger.claim("slack.notify", {"channel": "#ops"}, key="k1")
        claimed_seq = storage.last_sequence("run_1")

        # All three edits over (0, head] must refuse the open slot, each with
        # its own exception type.
        with pytest.raises(EDIT_ERRORS[edit_type]) as exc:
            EDIT_CALLS[edit_type](storage, "run_1", reason=f"try {edit_type}")

        err = exc.value
        assert err.rationale["uncertain_slots"]
        slot = err.rationale["uncertain_slots"][0]
        assert slot["sequence"] == claimed_seq
        assert slot["action_id"] == outcome.action.action_id
        assert str(claimed_seq) in str(err) or str(claimed_seq) in str(err.rationale)
        assert outcome.action.action_id in str(err)
        # Identical refusal shape: required keys present for every edit type
        for key in (
            "unsettled_authorizations",
            "depended_results",
            "uncertain_slots",
            "carry_forward",
        ):
            assert key in err.rationale
        assert err.rationale["edit_type"] == edit_type
        # Anchor naming is present for both fork and restore/merge
        assert "anchor_sequence" in err.rationale
        assert "divergence_sequence" in err.rationale

        # carry_forward honoured: same edit passes when the slot is carried
        carried = EDIT_CALLS[edit_type](
            storage, "run_1", reason="carry slot", carry_forward=[outcome.action.action_id]
        )
        assert carried is not None
        events = storage.read_events("run_1")
        # lineage stamping is identical in shape: find the lineage event for this edit type
        lineage_types = {EventType.RUN_FORKED, EventType.RUN_RESTORED, EventType.RUN_MERGED}
        lineage = [e for e in events if e.type in lineage_types]
        assert lineage
        last = lineage[-1]
        assert "preconditions" in last.payload
        assert "precondition_summary" in last.payload
        assert "derivation" in last.payload
        assert last.payload["carry_forward"] == [outcome.action.action_id]
        assert last.payload["edit_type"] == edit_type

        # reconcile path: completing the slot clears the precondition
        storage2 = _make_storage()
        try:
            ledger2 = ActionLedger(storage2, "run_1")
            outcome2 = ledger2.claim("slack.notify", {"channel": "#ops"}, key="k1")
            ledger2.complete(outcome2.key, external_id="done")
            # No uncertain slot, no depended reference, so every edit type is benign
            for et in EDIT_TYPES:
                check_preconditions(storage2, "run_1", 0, edit_type=et)  # should not raise
            carried2 = EDIT_CALLS[edit_type](storage2, "run_1", reason="after settle")
            assert carried2 is not None
        finally:
            storage2.close()
    finally:
        storage.close()


@pytest.mark.parametrize("edit_type", EDIT_TYPES)
def test_unsettled_authorization_refused_symmetrically(edit_type: str) -> None:
    storage = _make_storage()
    try:
        granted = storage.append_event(
            "run_1",
            EventType.APPROVAL_GRANTED,
            {"approval_id": "ap-1", "subject": "ship it"},
        )
        with pytest.raises(EDIT_ERRORS[edit_type]) as exc:
            EDIT_CALLS[edit_type](storage, "run_1", reason="try branch")
        err = exc.value
        assert err.rationale["unsettled_authorizations"][0]["approval_id"] == "ap-1"
        assert err.rationale["unsettled_authorizations"][0]["sequence"] == granted.sequence
        assert "ap-1" in str(err)

        # carry by approval_id passes and is auditable
        carried = EDIT_CALLS[edit_type](
            storage, "run_1", reason="carry auth", carry_forward=["ap-1"]
        )
        assert carried is not None
        events = storage.read_events("run_1")
        lineage = [
            e
            for e in events
            if e.type in {EventType.RUN_FORKED, EventType.RUN_RESTORED, EventType.RUN_MERGED}
        ][-1]
        assert "ap-1" in lineage.payload["carry_forward"]
        assert (
            lineage.payload["preconditions"]["unsettled_authorizations"][0]["approval_id"] == "ap-1"
        )

        # revoke clears the precondition for every edit type
        storage2 = _make_storage()
        try:
            storage2.append_event(
                "run_1", EventType.APPROVAL_GRANTED, {"approval_id": "ap-2", "subject": "s"}
            )
            storage2.append_event("run_1", EventType.APPROVAL_REVOKED, {"approval_id": "ap-2"})
            for et in EDIT_TYPES:
                check_preconditions(storage2, "run_1", 0, edit_type=et)
            carried2 = EDIT_CALLS[edit_type](storage2, "run_1", reason="clean after revoke")
            assert carried2 is not None
        finally:
            storage2.close()
    finally:
        storage.close()


@pytest.mark.parametrize("edit_type", EDIT_TYPES)
def test_benign_edit_passes_with_lineage_payload(edit_type: str) -> None:
    storage = _make_storage()
    try:
        # No outstanding authorizations, depended results or uncertain slots
        result = EDIT_CALLS[edit_type](storage, "run_1", reason="benign")
        assert result is not None
        events = storage.read_events("run_1")
        lineage = [
            e
            for e in events
            if e.type in {EventType.RUN_FORKED, EventType.RUN_RESTORED, EventType.RUN_MERGED}
        ][-1]
        payload = lineage.payload
        assert payload["edit_type"] == edit_type
        for key in ("preconditions", "precondition_summary", "derivation", "derivation_summary"):
            assert key in payload
            assert payload[key]["unsettled_authorizations"] == []
            assert payload[key]["depended_results"] == []
            assert payload[key]["uncertain_slots"] == []
        assert payload["carry_forward"] == []
    finally:
        storage.close()


@pytest.mark.parametrize("edit_type", EDIT_TYPES)
def test_gate_is_deterministic_and_pure(edit_type: str) -> None:
    storage = _make_storage()
    try:
        ledger = ActionLedger(storage, "run_1")
        outcome = ledger.claim("mail.send", {"to": "a@example.com"}, key="k1")
        ledger.complete(outcome.key, external_id="m1")
        storage.append_event(
            "run_1",
            EventType.WORK_ADDED,
            {"task_id": "w1", "prerequisite": [outcome.key]},
        )
        # For fork and merge this depended result is stranded (completion and
        # dependent both inside span). For restore, survivors are empty (anchor 0
        # has only RUN_STARTED), so restore would not consider it stranded under
        # the per-edit-type rule. To keep determinism test symmetric we use a
        # scenario that blocks every edit type: an uncertain slot.
        # Replace with uncertain slot for determinism
        storage2 = _make_storage(run_id="run_2")
        try:
            ledger2 = ActionLedger(storage2, "run_2")
            ledger2.claim("slack.notify", {"channel": "#ops"}, key="k1")
            with pytest.raises(EDIT_ERRORS[edit_type]) as e1:
                check_preconditions(storage2, "run_2", 0, edit_type=edit_type)
            with pytest.raises(EDIT_ERRORS[edit_type]) as e2:
                check_preconditions(storage2, "run_2", 0, edit_type=edit_type)
            assert e1.value.rationale == e2.value.rationale
            assert e1.value.unaccounted == e2.value.unaccounted
        finally:
            storage2.close()
    finally:
        storage.close()


def test_restore_reactivates_history_depended_differs_from_fork() -> None:
    """Per-edit-type semantics: depended set for restore differs from fork.

    A result completed inside the span that is only referenced inside the same
    span strands a fork (child would miss the result) but not a restore
    (both will be discarded and recomputed). Restore only blocks when the
    surviving prefix still references the result.
    """
    storage = _make_storage()
    try:
        ledger = ActionLedger(storage, "run_1")
        outcome = ledger.claim("github.create_issue", {"title": "t"}, key="k1")
        ledger.complete(outcome.key, external_id="42")
        storage.append_event(
            "run_1",
            EventType.WORK_ADDED,
            {"task_id": "w1", "description": "notify", "prerequisite": [outcome.key]},
        )
        # Anchor 0: span (0, head] contains both completion and dependent.
        # Fork must refuse; restore with empty survivors must not.
        with pytest.raises(ForkPreconditionError):
            check_preconditions(storage, "run_1", 0, edit_type="fork")
        # Restore sees no survivor referencing k1 (anchor 0 only has RUN_STARTED),
        # so it should allow the same span.
        # Use gate directly to assert the filtered depended set is empty.
        from continuum.recovery.gate import check_preconditions as gate_check

        # This should not raise for restore
        gate_check(storage, "run_1", 0, edit_type="restore")
        # And a merge (fork semantics) should still refuse
        with pytest.raises(MergePreconditionError):
            gate_check(storage, "run_1", 0, edit_type="merge")

        # Now create a survivor reference: a WORK_ADDED before the completion
        # that already declares the prerequisite. Put it at sequence 2 before
        # the claim/complete, then the completion inside span is still required
        # by surviving history.
        storage2 = _make_storage(run_id="run_2")
        try:
            from continuum.actions.idempotency import idempotency_key

            expected_key = idempotency_key(
                "github.create_issue", {"title": "t"}, scope="run_2", key="k1"
            )
            storage2.append_event(
                "run_2",
                EventType.WORK_ADDED,
                {"task_id": "w0", "description": "early need", "prerequisite": [expected_key]},
            )
            ledger2 = ActionLedger(storage2, "run_2")
            outcome2 = ledger2.claim("github.create_issue", {"title": "t"}, key="k1")
            ledger2.complete(outcome2.key, external_id="42")
            # Anchor at 2 (after the early WORK_ADDED, before the completion)
            # Span (2, head] contains the completion but survivor prefix at 2
            # references the hashed key, so restore must now refuse as well.
            anchor = 2
            with pytest.raises(RestorePreconditionError) as exc:
                gate_check(storage2, "run_2", anchor, edit_type="restore")
            assert exc.value.rationale["depended_results"]
            assert exc.value.rationale["depended_results"][0]["key"] == expected_key
            # Fork over the same span also refuses, but for a different reason
            # (dependent inside span). Both refuse, but the depended set came
            # from different signals.
        finally:
            storage2.close()
    finally:
        storage.close()


@pytest.mark.parametrize("undo", ["compensate", "reconcile"])
def test_completion_undone_in_span_does_not_strand_restore(undo: str) -> None:
    """An undone completion is not a live depended result for restore (#1505).

    The restore branch of ``_filtered_depended_for_edit`` kept the first
    COMPLETED entry for a key, so a later compensate, or a reconcile that
    confirmed the effect never happened, left a phantom depended result behind
    and a safe restore was refused. Newest status must win, as in ``derive()``.
    """
    from continuum.actions.idempotency import idempotency_key

    storage = _make_storage(run_id="run_undone")
    try:
        expected_key = idempotency_key(
            "github.create_issue", {"title": "t"}, scope="run_undone", key="k1"
        )
        # Surviving prefix: a step at sequence 2 already needs the result.
        storage.append_event(
            "run_undone",
            EventType.WORK_ADDED,
            {"task_id": "w0", "description": "early need", "prerequisite": [expected_key]},
        )
        # Span (2, head]: the completion the survivor depends on, then its undo.
        ledger = ActionLedger(storage, "run_undone")
        outcome = ledger.claim("github.create_issue", {"title": "t"}, key="k1")
        ledger.complete(outcome.key, external_id="42")
        anchor = 2
        # Control: the live completion still strands the restore.
        with pytest.raises(RestorePreconditionError) as exc:
            check_preconditions(storage, "run_undone", anchor, edit_type="restore")
        assert exc.value.rationale["depended_results"]
        assert exc.value.rationale["depended_results"][0]["key"] == expected_key

        if undo == "compensate":
            ledger.compensate(outcome.key)
        else:
            ledger.reconcile(outcome.key, occurred=False)
        # The effect is gone, so reactivating history strands nothing.
        check_preconditions(storage, "run_undone", anchor, edit_type="restore")
    finally:
        storage.close()


def test_falsifiable_restore_skipping_unsettled_claim_refuses_like_fork() -> None:
    """Falsifiable from #389/#408: checkpoint mid-run after intercept.

    Checkpoint mid-run, claim an uncertain action, attempt restore that skips
    past the claim: it must refuse naming the action_id, just like fork.
    After reconcile the same restore passes.
    """
    storage = _make_storage()
    try:
        manager = CheckpointManager(storage)
        # Checkpoint at RUN_STARTED (sequence 1)
        manager.checkpoint("run_1", trigger="test")
        anchor = storage.latest_checkpoint("run_1").state.source_sequence
        assert anchor == 1

        ledger = ActionLedger(storage, "run_1")
        outcome = ledger.claim("slack.notify", {"channel": "#ops"}, key="k1")
        claimed_seq = storage.last_sequence("run_1")
        # Fork over (anchor, head] must refuse the uncertain slot
        with pytest.raises(ForkPreconditionError) as fe:
            approve_fork(storage, "run_1", reason="fork over open slot")
        assert outcome.action.action_id in str(fe.value)
        assert fe.value.rationale["uncertain_slots"][0]["sequence"] == claimed_seq

        # Restore to the same anchor must refuse symmetrically, naming the same id
        with pytest.raises(RestorePreconditionError) as re:
            approve_restore(
                storage, "run_1", reason="restore over open slot", anchor_sequence=anchor
            )
        assert re.value.edit_type == "restore"
        assert re.value.rationale["uncertain_slots"][0]["action_id"] == outcome.action.action_id
        assert outcome.action.action_id in str(re.value)
        assert re.value.rationale["uncertain_slots"][0]["sequence"] == claimed_seq

        # Merge must also refuse symmetrically
        with pytest.raises(MergePreconditionError) as me:
            approve_merge(storage, "run_1", reason="merge over open slot", anchor_sequence=anchor)
        assert me.value.rationale["uncertain_slots"][0]["action_id"] == outcome.action.action_id

        # Reconcile the slot: complete it, then every edit type must pass
        ledger.complete(outcome.key, external_id="done")
        # Fork now passes (no uncertain, no depended reference)
        child = approve_fork(
            storage, "run_1", reason="after settle", child_run_id="run_1_fork_after"
        )
        assert child.run_id == "run_1_fork_after"
        # Restore now passes
        restored = approve_restore(storage, "run_1", reason="after settle", anchor_sequence=anchor)
        assert restored.run_id == "run_1"
        events = storage.read_events("run_1")
        assert any(e.type is EventType.RUN_RESTORED for e in events)
        # Merge now passes
        merged = approve_merge(storage, "run_1", reason="after settle", anchor_sequence=anchor)
        assert merged.run_id == "run_1"
        assert any(e.type is EventType.RUN_MERGED for e in storage.read_events("run_1"))
    finally:
        storage.close()


@pytest.mark.parametrize("edit_type", EDIT_TYPES)
def test_unreadable_action_row_does_not_crash_the_gate(edit_type: str) -> None:
    """An unreadable action payload is skipped, so the gate still decides.

    A non-dict ``action`` row is writable through the public append seam and
    every consumer of the ledger tolerates it. Before #2090 the same row made
    ``approve_restore``/``approve_fork`` (and the restore and rewind paths
    behind them) raise a raw pydantic ``ValidationError`` out of the read-only
    fold -- neither a refusal nor a derivation. The gate now evaluates the
    edit, and since the ledger tracks no slot for the row, nothing is
    derivable from it, so the edit is benign.
    """
    storage = _make_storage()
    try:
        storage.append_event(
            "run_1",
            EventType.ACTION_RECORDED,
            {"key": "k1", "action": "not-a-dict"},
        )
        # The fold skips the row, so every edit type evaluates the span.
        for et in EDIT_TYPES:
            check_preconditions(storage, "run_1", 0, edit_type=et)  # should not raise
        result = EDIT_CALLS[edit_type](storage, "run_1", reason="unreadable row")
        assert result is not None
        events = storage.read_events("run_1")
        lineage = [
            e
            for e in events
            if e.type in {EventType.RUN_FORKED, EventType.RUN_RESTORED, EventType.RUN_MERGED}
        ][-1]
        for key in ("preconditions", "precondition_summary", "derivation", "derivation_summary"):
            assert lineage.payload[key]["uncertain_slots"] == []
    finally:
        storage.close()


@pytest.mark.parametrize("edit_type", EDIT_TYPES)
def test_refusal_raises_edit_type_specific_subclass(edit_type: str) -> None:
    """The gate raises the subclass matching ``edit_type``, never the base (#1114).

    A caller must be able to tell a merge refusal from a restore refusal by
    exception type -- that is the whole point of the per-edit-type subclasses
    -- so the raised exception is exactly ``EDIT_ERRORS[edit_type]``, not the
    shared ``EditPreconditionError``.
    """
    storage = _make_storage()
    try:
        ledger = ActionLedger(storage, "run_1")
        ledger.claim("slack.notify", {"channel": "#ops"}, key="k1")

        expected = EDIT_ERRORS[edit_type]
        with pytest.raises(expected) as exc:
            check_preconditions(storage, "run_1", 0, edit_type=edit_type)  # type: ignore[arg-type]

        err = exc.value
        # Exactly the subclass, not the base class: the types are distinguishable.
        assert type(err) is expected
        assert err.edit_type == edit_type
        # ...while remaining a base-class instance for callers that catch broadly.
        assert isinstance(err, EditPreconditionError)
    finally:
        storage.close()


def test_merged_stream_completion_scan_and_validation_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise merged archive and live stream scans, filter branches, and malformed skips."""
    from continuum.models import Action, ActionStatus
    from continuum.recovery.gate import (
        _all_strings_up_to,
        _collect_completions,
        _filtered_depended_for_edit,
    )
    from continuum.recovery.preconditions import DerivationResult

    storage = _make_storage(run_id="run_stream")
    try:
        # Prefix event containing surviving string and non-string payload fields (branch 244->238)
        storage.append_event(
            "run_stream",
            EventType.RUN_STARTED,
            {"goal": "g", "ref": "surviving_key", "flag": True, "count": 1},
        )
        storage.append_event("run_stream", EventType.RUN_STARTED, {"note": "anchor_point"})

        # Archived events:
        # Seq 1: <= anchor (continue, line 293 / 398)
        # Seq 2: <= anchor
        # Seq 3: type not in ACTION_* (continue, line 301 / 406)
        # Seq 4: payload has no key (continue, line 304 / 409)
        # Seq 5: payload action fails validation (except Exception, lines 308 / 413)
        ev_archived = [
            Event(
                run_id="run_stream",
                sequence=1,
                type=EventType.RUN_STARTED,
                payload={"ref": "surviving_key", "count": 10},
            ),
            Event(run_id="run_stream", sequence=2, type=EventType.RUN_STARTED, payload={}),
            Event(run_id="run_stream", sequence=3, type=EventType.WORK_COMPLETED, payload={}),
            Event(run_id="run_stream", sequence=4, type=EventType.ACTION_RECORDED, payload={}),
            Event(
                run_id="run_stream",
                sequence=5,
                type=EventType.ACTION_RECORDED,
                payload={"key": "k_bad", "action": "malformed_not_dict"},
            ),
        ]

        # Live events:
        # Seq 6: ACTION_RECORDED status COMPLETED
        # Seq 7: ACTION_COMPENSATED status COMPENSATED (flips out of completed, pops k_flip at lines 315 / 420)
        # Seq 8: ACTION_RECORDED status COMPLETED with key matching surviving prefix
        # Seq 9: sequence > head (breaks at lines 295 / 378 / 400)
        action_flip_completed = Action(
            run_id="run_stream",
            action_id="act_flip",
            action_type="op_flip",
            status=ActionStatus.COMPLETED,
        ).model_dump(mode="json")
        action_flip_compensated = Action(
            run_id="run_stream",
            action_id="act_flip",
            action_type="op_flip",
            status=ActionStatus.COMPENSATED,
        ).model_dump(mode="json")
        action_surviving = Action(
            run_id="run_stream",
            action_id="act_surv",
            action_type="op_surv",
            status=ActionStatus.COMPLETED,
        ).model_dump(mode="json")
        action_past = Action(
            run_id="run_stream",
            action_id="act_past",
            action_type="op_past",
            status=ActionStatus.COMPLETED,
        ).model_dump(mode="json")

        ev_live = [
            Event(
                run_id="run_stream",
                sequence=6,
                type=EventType.ACTION_RECORDED,
                payload={"key": "k_flip", "action": action_flip_completed},
            ),
            Event(
                run_id="run_stream",
                sequence=7,
                type=EventType.ACTION_COMPENSATED,
                payload={"key": "k_flip", "action": action_flip_compensated},
            ),
            Event(
                run_id="run_stream",
                sequence=8,
                type=EventType.ACTION_RECORDED,
                payload={"key": "surviving_key", "action": action_surviving},
            ),
            Event(
                run_id="run_stream",
                sequence=9,
                type=EventType.ACTION_RECORDED,
                payload={"key": "k_past", "action": action_past},
            ),
        ]

        monkeypatch.setattr(storage, "read_archived_events", lambda run_id: ev_archived)
        monkeypatch.setattr(storage, "read_events", lambda run_id: ev_live)
        monkeypatch.setattr(storage, "last_sequence", lambda run_id: 8)

        raw_derivation = DerivationResult(
            unsettled_authorizations=frozenset(),
            depended_results=frozenset(),
            uncertain_slots=frozenset(),
        )

        # 1. _filtered_depended_for_edit across the archive boundary
        filtered = _filtered_depended_for_edit(
            raw_derivation, storage, "run_stream", anchor=2, edit_type="restore"
        )
        assert len(filtered) == 1
        dep_item = next(iter(filtered))
        assert dep_item.key == "surviving_key"
        assert dep_item.action_id == "act_surv"
        assert dep_item.sequence == 8

        # 2. _collect_completions across the archive boundary
        completions = _collect_completions(storage, "run_stream", anchor=2, head=8)
        assert "surviving_key" in completions
        assert "k_flip" not in completions
        assert "k_bad" not in completions
        assert "k_past" not in completions

        # 3. _all_strings_up_to breaking past head (line 378)
        strings = _all_strings_up_to(storage, "run_stream", head=8)
        assert "surviving_key" in strings
        assert "k_past" not in strings
    finally:
        storage.close()


def test_cross_run_precondition_transfer_action_id_match() -> None:
    """Drive cross-run transfer where a completion matches by action_id, not key (lines 454-455)."""
    from continuum.models import Action, ActionStatus
    from continuum.recovery.gate import _cross_depended_for_merge

    storage = _make_storage(run_id="run_target")
    try:
        storage.create_run(Run(run_id="run_source", goal="g"))
        storage.append_event("run_source", EventType.RUN_STARTED, {"goal": "g"})

        # Source run references target's action_id, but NOT target's key
        storage.append_event(
            "run_source",
            EventType.TOOL_COMPLETED,
            {"external_ref": "target_act_uuid_456"},
        )
        source_head = storage.last_sequence("run_source")

        # Target run has completed action inside (target_anchor, target_head]
        storage.append_event(
            "run_target",
            EventType.ACTION_RECORDED,
            {
                "key": "unique_target_key_never_in_source",
                "action": Action(
                    run_id="run_target",
                    action_id="target_act_uuid_456",
                    action_type="export_result",
                    status=ActionStatus.COMPLETED,
                ).model_dump(mode="json"),
            },
        )
        # Second target completion whose key and action_id are NOT in source (branch 455->454)
        storage.append_event(
            "run_target",
            EventType.ACTION_RECORDED,
            {
                "key": "unrelated_target_key",
                "action": Action(
                    run_id="run_target",
                    action_id="unrelated_act_id",
                    action_type="export_result",
                    status=ActionStatus.COMPLETED,
                ).model_dump(mode="json"),
            },
        )
        target_head = storage.last_sequence("run_target")

        cross = _cross_depended_for_merge(
            storage,
            target_run_id="run_target",
            target_anchor=1,
            target_head=target_head,
            source_run_id="run_source",
            source_anchor=0,
            source_head=source_head,
        )

        assert len(cross) == 1
        item = next(iter(cross))
        assert item.action_id == "target_act_uuid_456"
        assert item.key == "unique_target_key_never_in_source"
    finally:
        storage.close()


def test_render_refusal_text_all_blocks_empty_and_idempotency() -> None:
    """Render refusal text with all item types, empty rationale, and verify byte-identical output."""
    from continuum.recovery.gate import render_refusal_text

    full_rationale = {
        "edit_type": "restore",
        "anchor_sequence": 2,
        "candidate_sequence": 10,
        "unsettled_authorizations": [
            {"approval_id": "app_99", "sequence": 4, "subject": "admin_deploy"}
        ],
        "depended_results": [
            {
                "key": "k_depended",
                "action_id": "act_depended_123",
                "action_type": "storage_write",
                "sequence": 5,
            }
        ],
        "uncertain_slots": [
            {
                "key": "k_uncertain",
                "action_id": "act_uncertain_789",
                "action_type": "api_call",
                "status": "started",
                "sequence": 6,
            }
        ],
        "carry_forward": ["k_depended", "app_99"],
    }

    # 1. Output with run_id
    text_run = render_refusal_text(full_rationale, run_id="run_refusal_1")
    # Verify byte-identical between calls
    assert text_run == render_refusal_text(full_rationale, run_id="run_refusal_1")

    # Assert header and all three blocks
    assert "for run run_refusal_1" in text_run
    assert "1 unsettled authorization(s):" in text_run
    assert "- app_99 at sequence 4 subject 'admin_deploy'" in text_run
    assert "revoke with APPROVAL_REVOKED or carry with --carry-forward" in text_run

    assert "1 depended result(s) would be stranded:" in text_run
    assert "- act_depended_123 (key k_depended, type storage_write) at sequence 5" in text_run
    assert "carry with --carry-forward <key|action_id|sequence>" in text_run

    assert "1 uncertain slot(s) still open:" in text_run
    assert (
        "- act_uncertain_789 (key k_uncertain, type api_call, status started) at sequence 6"
        in text_run
    )
    assert "reconcile with `continuum reconcile run_refusal_1`" in text_run
    assert "carried forward so far: k_depended, app_99" in text_run

    # 2. Output without run_id
    text_no_run = render_refusal_text(full_rationale)
    assert "for run" not in text_no_run
    assert "reconcile with `continuum reconcile` or carry" in text_no_run

    # 3. Empty rationale (line 854)
    empty_rationale = {
        "edit_type": "fork",
        "anchor_sequence": 1,
        "candidate_sequence": 1,
    }
    empty_text = render_refusal_text(empty_rationale)
    assert "(no unaccounted items, rationale present for audit)" in empty_text
    assert (
        "[!!] fork refused: preconditions in (anchor 1, head 1] are unaccounted for" in empty_text
    )


def test_render_preserved_and_precondition_text_variants() -> None:
    """Exercise render_preserved_summary and render_precondition_text anchor and edit_type branches."""
    from continuum.recovery.gate import render_precondition_text, render_preserved_summary

    summary = {
        "unsettled_authorizations": ["a1"],
        "depended_results": ["d1", "d2"],
        "uncertain_slots": [],
    }

    # 1. Anchor and edit_type provided (line 785)
    t1 = render_preserved_summary(summary, anchor=5, edit_type="fork", carry_set={"c1", "c2"})
    assert (
        t1
        == "fork preserved preconditions: 1 unsettled, 2 depended, 0 uncertain; carried forward: c1, c2 at anchor 5"
    )

    # 2. Anchor provided without edit_type (lines 786-787)
    t2 = render_preserved_summary(summary, anchor=5, edit_type=None)
    assert (
        t2
        == "preserved preconditions: 1 unsettled, 2 depended, 0 uncertain; carried forward: none at anchor 5"
    )

    # 3. Neither anchor nor edit_type provided (line 782)
    t3 = render_preserved_summary(summary, anchor=None, edit_type=None)
    assert (
        t3 == "preserved preconditions: 1 unsettled, 2 depended, 0 uncertain; carried forward: none"
    )

    # 4. render_precondition_text alias points to the same implementation
    t4 = render_precondition_text(summary, anchor=12, edit_type="restore")
    assert t4 == render_preserved_summary(summary, anchor=12, edit_type="restore")


def test_gate_internals_and_anchor_conversion(monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise check_merge_preconditions AssertionError guard, anchor conversion, and stamp_lineage extra."""
    from continuum.actions import ActionLedger
    from continuum.recovery import gate as gate_mod
    from continuum.recovery.gate import (
        _derive_single,
        check_merge_preconditions,
        check_preconditions,
        stamp_lineage,
    )

    storage = _make_storage(run_id="run_merge_internals")
    try:
        ledger = ActionLedger(storage, "run_merge_internals")
        ledger.claim("op.mutate", {"param": 1}, key="k_mutate")

        # 1. Line 507: check_merge_preconditions AssertionError guard when check_preconditions does not raise
        monkeypatch.setattr(gate_mod, "check_preconditions", lambda *args, **kwargs: None)
        with pytest.raises(AssertionError, match="check_preconditions should have raised"):
            check_merge_preconditions(
                storage, "run_merge_internals", target_anchor=0, source_run_id=None
            )

        # 2. String source_anchor conversion and check_merge_preconditions
        storage2 = _make_storage(run_id="run_t")
        try:
            while storage2.last_sequence("run_t") < 20:
                storage2.append_event("run_t", EventType.RUN_STARTED, {"goal": "g"})
            storage2.create_run(Run(run_id="run_s", goal="g"))
            while storage2.last_sequence("run_s") < 15:
                storage2.append_event("run_s", EventType.RUN_STARTED, {"goal": "g"})

            # String source_anchor conversion with anchors inside log history
            res = check_merge_preconditions(
                storage2, "run_t", target_anchor=20, source_run_id="run_s", source_anchor="15"
            )
            assert res[0].unsettled_authorizations == frozenset()

            # 3. check_preconditions at head and _derive_single inverted span
            res_fork = check_preconditions(storage2, "run_t", anchor=20, edit_type="fork")
            assert res_fork[0].unsettled_authorizations == frozenset()
            res_single = _derive_single(storage2, "run_t", anchor=25, candidate=5)
            assert res_single.unsettled_authorizations == frozenset()

            # 4. stamp_lineage with extra payload update (line 894) and without extra (branch 896->898)
            stamp_lineage(
                storage2,
                "run_t",
                edit_type="fork",
                anchor=1,
                summary={},
                carry_set=set(),
            )
            stamp_lineage(
                storage2,
                "run_t",
                edit_type="fork",
                anchor=1,
                summary={},
                carry_set=set(),
                extra={"audit_marker": "custom_audit_value"},
            )
            latest_ev = list(storage2.read_events("run_t"))[-1]
            assert latest_ev.payload.get("audit_marker") == "custom_audit_value"
        finally:
            storage2.close()
    finally:
        storage.close()
