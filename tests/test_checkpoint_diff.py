"""Tests for semantic checkpoint diffing and rewind-impact preview (issue #2169)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from continuum.actions import ActionLedger
from continuum.checkpoint import CheckpointManager
from continuum.checkpoint.diff import compare_checkpoints, render_checkpoint_diff
from continuum.cli import ExitCode, main
from continuum.events import EventType
from continuum.models import Run
from continuum.storage import SQLiteStorage


def _run_cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_compare_two_checkpoints_and_live_rewind_impact(tmp_path: Path) -> None:
    db = str(tmp_path / "cp_diff.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_cp", goal="ship feature"))
        store.append_event(
            "run_cp", EventType.WORK_ADDED, {"task_id": "t1", "description": "step 1"}
        )
        store.append_event("run_cp", EventType.WORK_COMPLETED, {"task_id": "t1"})
        store.append_event(
            "run_cp",
            EventType.DECISION_CREATED,
            {"decision_id": "d1", "decision": "use sqlite", "reason": "embedded"},
        )
        mgr = CheckpointManager(store)
        cp1 = mgr.checkpoint("run_cp", reason="before risky action")

        store.append_event(
            "run_cp",
            EventType.EVIDENCE_ADDED,
            {"evidence_id": "ev1", "summary": "integration benchmark"},
        )
        store.append_event(
            "run_cp",
            EventType.FINDING_ADDED,
            {"finding_id": "f1", "claim": "latency ok", "confidence": 0.9},
        )
        ledger = ActionLedger(store, "run_cp")
        claim = ledger.claim("deploy_prod", {"env": "prod"}, key="deploy:prod")
        ledger.fail(claim.key, "network drop after send", certain=False)
        cp2 = mgr.checkpoint("run_cp", reason="after uncertain action")

        # 1. Checkpoint-to-checkpoint comparison.
        diff = compare_checkpoints(store, "run_cp", cp1.checkpoint_id, cp2.checkpoint_id)
        assert diff.before.checkpoint_id == cp1.checkpoint_id
        assert diff.after.checkpoint_id == cp2.checkpoint_id
        assert diff.before.trigger == cp1.trigger
        assert diff.before.integrity_hash == cp1.integrity_hash
        changed_ids = {e.component_id for e in diff.semantic_diff.entries}
        assert "ev1" in changed_ids
        assert "f1" in changed_ids

        # Rewinding to cp1 would clear the post-cp1 UNKNOWN action and move
        # resume mode back from REQUEST_HUMAN -> RESUME (though gate reports
        # the open slot blocker for audit).
        assert diff.rewind_impact.current_mode == "request_human"
        assert diff.rewind_impact.projected_mode == "resume"
        assert diff.rewind_impact.current_safe is False
        assert diff.rewind_impact.projected_safe is True
        assert diff.rewind_impact.mode_changed is True
        assert len(diff.rewind_impact.cleared_uncertain_actions) == 1
        assert diff.rewind_impact.repair_plan_changed is True
        assert diff.rewind_impact.rewind_allowed is False
        assert diff.rewind_impact.precondition_blockers

        rendered = render_checkpoint_diff(diff)
        assert "Checkpoint comparison for run run_cp" in rendered
        assert "Resume mode: request_human -> resume" in rendered
        assert "Cleared uncertain actions (1):" in rendered

        # 2. Single-checkpoint comparison against live state (pure read-only).
        before_count = len(store.read_all_events("run_cp"))
        live_diff = compare_checkpoints(store, "run_cp", cp1.checkpoint_id)
        assert live_diff.after.checkpoint_id is None
        assert live_diff.after.trigger == "live"
        assert len(store.read_all_events("run_cp")) == before_count


def test_cli_diff_checkpoint_json_and_legacy_version_diff(tmp_path: Path) -> None:
    db = str(tmp_path / "cli_diff.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_42", goal="compare"))
        mgr = CheckpointManager(store)
        cp1 = mgr.checkpoint("run_42", reason="first")
        store.append_event(
            "run_42",
            EventType.DECISION_CREATED,
            {"decision_id": "d2", "decision": "keep modular", "reason": "clarity"},
        )
        cp2 = mgr.checkpoint("run_42", reason="second")

    # 1. Existing version-to-version diff still works identically.
    code_v, out_v, err_v = _run_cli(
        "--db", db, "--json", "diff", "run_42", str(cp1.version), str(cp2.version)
    )
    assert code_v == ExitCode.OK, err_v
    v_data = json.loads(out_v)
    assert v_data["from_version"] == cp1.version
    assert v_data["to_version"] == cp2.version
    assert any(e["component_id"] == "d2" for e in v_data["entries"])

    # 2. `continuum diff <run_id> --checkpoint <id1> <id2>` JSON output.
    code_cp, out_cp, err_cp = _run_cli(
        "--db",
        db,
        "--json",
        "diff",
        "run_42",
        "--checkpoint",
        cp1.checkpoint_id,
        cp2.checkpoint_id,
    )
    assert code_cp == ExitCode.OK, err_cp
    cp_data = json.loads(out_cp)
    assert cp_data["before"]["checkpoint_id"] == cp1.checkpoint_id
    assert cp_data["after"]["checkpoint_id"] == cp2.checkpoint_id
    assert cp_data["rewind_impact"]["projected_mode"] == "resume"
    assert cp_data["rewind_impact"]["rewind_allowed"] is True
    assert any(e["component_id"] == "d2" for e in cp_data["semantic_diff"]["entries"])

    # 3. `continuum diff --checkpoint <id1> <id2>` without explicit run_id resolves run from checkpoint_id.
    code_auto, out_auto, err_auto = _run_cli(
        "--db",
        db,
        "--json",
        "diff",
        "--checkpoint",
        cp1.checkpoint_id,
        cp2.checkpoint_id,
    )
    assert code_auto == ExitCode.OK, err_auto
    assert json.loads(out_auto)["run_id"] == "run_42"

    # 4. Unknown checkpoint returns NOT_FOUND cleanly.
    code_miss, _, err_miss = _run_cli(
        "--db",
        db,
        "diff",
        "run_42",
        "--checkpoint",
        "cp_does_not_exist",
    )
    assert code_miss == ExitCode.NOT_FOUND
    assert "no checkpoint" in err_miss
