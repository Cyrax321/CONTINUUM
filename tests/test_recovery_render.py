"""Tests for shared recovery presentation components (issue #2172)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from continuum.actions import ActionLedger
from continuum.analysis.trajectory_report import analyze_trajectory
from continuum.cli import main
from continuum.dashboard.app import render_run_detail_html
from continuum.events import EventType
from continuum.models import Origin, Run
from continuum.recovery import RecoveryEngine
from continuum.recovery.render import (
    human_steps_for_decision,
    render_attempt_lessons,
    render_constraint_pins,
    render_contract,
    render_decision,
    render_fatigue_advisory,
    render_human_steps,
    render_informed_retry,
    render_liveness_advisory,
    render_prefix_trust,
    render_trajectory_report,
)
from continuum.storage import SQLiteStorage
from continuum.tui import model as tui_model


def _cli(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_render_rejects_unknown_style(tmp_path: Path) -> None:
    db = str(tmp_path / "render.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_1", goal="Test style"))
        decision = RecoveryEngine(store).assess("run_1")

    with pytest.raises(ValueError, match="unsupported render style"):
        render_decision(decision, style="markdown")
    with pytest.raises(ValueError, match="unsupported render style"):
        render_contract(decision.contract, style="pdf")


def test_same_run_renders_consistently_across_cli_tui_and_web(tmp_path: Path) -> None:
    db = str(tmp_path / "unified.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_u", goal="Reconcile billing"))
        ActionLedger(store, "run_u").claim(
            "send_invoice", {"invoice": "INV-1"}, key="invoice:INV-1"
        )
        store.append_event(
            "run_u",
            EventType.ATTEMPT_LESSON,
            {
                "attempt_id": "att_1",
                "falsified": "invoice timeout assumed safe to retry blindly",
                "env_delta": "billing api degraded",
                "scar_action_ids": [],
                "next_avoid": "avoid resending before reconcile",
                "source_evidence": ["action:invoice"],
            },
            source=Origin.DETERMINISTIC,
        )
        decision = RecoveryEngine(store).assess("run_u")
        steps = human_steps_for_decision(decision, "run_u")

        cli_view = render_decision(decision, style="cli", steps=steps)
        tui_view = render_decision(decision, style="tui", steps=steps)
        web_view = render_decision(decision, style="web", steps=steps)

        assert cli_view == tui_view
        assert "run_u" in cli_view and "run_u" in web_view
        assert "REQUEST_HUMAN" in cli_view and "REQUEST_HUMAN" in web_view
        assert "send_invoice" in cli_view and "send_invoice" in web_view
        assert "Next steps:" in cli_view and "Next steps:" in web_view

        # Surface integration: CLI resume, TUI recovery_lines, and Dashboard HTML
        _, cli_out, _ = _cli("--db", db, "resume", "run_u")
        tui_out = "\n".join(tui_model.recovery_lines(store, "run_u"))
        web_html = render_run_detail_html(store, "run_u")

        for expected in (
            "run_u",
            "REQUEST_HUMAN",
            "send_invoice",
            "reconcile",
        ):
            assert expected in cli_out
            assert expected in tui_out
            assert expected in web_html


def test_all_render_helpers_support_cli_tui_and_web_with_escaping(tmp_path: Path) -> None:
    db = str(tmp_path / "helpers.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_h", goal="Check helpers"))
        ledger = ActionLedger(store, "run_h")
        claim = ledger.claim("charge", {"id": "c1"}, key="charge:c1")
        ledger.fail(claim.key, "gateway timeout", certain=True)
        store.append_event(
            "run_h",
            EventType.ATTEMPT_LESSON,
            {
                "attempt_id": "att_h",
                "falsified": "gateway returned timeout",
                "env_delta": "none",
                "scar_action_ids": [],
                "next_avoid": "back off <script>x</script>",
                "source_evidence": ["action:charge"],
            },
            source=Origin.DETERMINISTIC,
        )
        decision = RecoveryEngine(store).assess("run_h")
        report = analyze_trajectory(store, "run_h")

    contract_cli = render_contract(decision.contract, style="cli")
    contract_web = render_contract(decision.contract, style="web")
    assert "run_h" in contract_cli and "run_h" in contract_web

    steps_cli = render_human_steps(["inspect <tag>"], style="cli")
    steps_web = render_human_steps(["inspect <tag>"], style="web")
    assert "1. inspect <tag>" in steps_cli
    assert "<li>inspect &lt;tag&gt;</li>" in steps_web
    assert render_human_steps([], style="web") == ""

    lessons_cli = render_attempt_lessons(decision.state.attempt_lessons, style="cli")
    lessons_web = render_attempt_lessons(decision.state.attempt_lessons, style="web")
    assert "att_h" in lessons_cli and "att_h" in lessons_web
    assert "<script>" not in lessons_web
    assert "&lt;script&gt;" in lessons_web

    if decision.informed_retry:
        retry_cli = render_informed_retry(decision.informed_retry, style="cli")
        retry_web = render_informed_retry(decision.informed_retry, style="web")
        assert "informed retry" in retry_cli.lower()
        assert "informed retry" in retry_web.lower()

    traj_cli = render_trajectory_report(report, style="cli")
    traj_web = render_trajectory_report(report, style="web")
    assert traj_cli and traj_web
    assert "trajectory report" in traj_cli and "trajectory report" in traj_web
    assert "charge" in traj_cli and "charge" in traj_web

    liveness = {
        "breached": True,
        "silence_seconds": 120.0,
        "threshold_seconds": 60,
        "phase": "recovering",
    }
    assert "BREACHED" in render_liveness_advisory(liveness, style="cli")
    assert "<b>Liveness:</b>" in render_liveness_advisory(liveness, style="web")

    fatigue = {
        "batches_approved": 3,
        "median_decision_seconds": 0.4,
        "threshold_seconds": 2.0,
        "fatigue_signals": 2,
        "fatigued": True,
    }
    assert "WARNING" in render_fatigue_advisory(fatigue, style="cli")
    assert "<b>Reviewer fatigue:</b>" in render_fatigue_advisory(fatigue, style="web")

    pins_block = {
        "pins": {"p1": {"status": "absent", "sha256_prefix": "deadbeef", "flag": "missing"}},
        "flagged": ["p1"],
    }
    assert "[!!] p1:deadbeef" in render_constraint_pins(pins_block, style="cli")
    assert "flagged: p1" in render_constraint_pins(pins_block, style="web")

    trust = {"trust_score": 0.9, "breakdown": {"role": 1.0, "goal": 0.9, "evidence": 0.8}}
    assert "0.900" in render_prefix_trust(trust, style="cli")
    assert "<b>Advisory prefix trust:</b>" in render_prefix_trust(trust, style="web")


def test_tui_and_dashboard_import_render_module() -> None:
    tui_src = (
        Path(__file__).resolve().parent.parent / "src" / "continuum" / "tui" / "model.py"
    ).read_text(encoding="utf-8")
    dash_src = (
        Path(__file__).resolve().parent.parent / "src" / "continuum" / "dashboard" / "app.py"
    ).read_text(encoding="utf-8")
    assert "continuum.recovery.render" in tui_src
    assert "continuum.recovery.render" in dash_src
