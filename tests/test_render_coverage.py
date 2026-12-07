"""Coverage pins for render_decision's risk and family-block sections (#2278)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from continuum.events import EventType
from continuum.models import Origin, Run
from continuum.recovery import RecoveryEngine
from continuum.recovery.render import render_decision
from continuum.storage import SQLiteStorage


def _assess_with_risk(db: str) -> Any:
    with SQLiteStorage(db) as store:
        store.create_run(Run(run_id="r1", goal="do X"))
        store.append_event(
            "r1", EventType.RUN_STARTED, {"goal": "do X"}, source=Origin.EXTERNAL_AGENT
        )
        store.append_event(
            "r1",
            EventType.RISK_OBSERVED,
            {"risk_id": "risk-1", "trigger": "meltdown"},
            source=Origin.EXTERNAL_MONITOR,
        )
        return RecoveryEngine(store).assess("r1")


def test_web_render_lists_triggering_risks(tmp_path: Path) -> None:
    """The web branch renders the triggering-risks paragraph (#2278)."""
    decision = _assess_with_risk(str(tmp_path / "risks.db"))
    rendered = render_decision(decision, style="web")
    assert "Triggering risks:" in rendered
    assert decision.contract.triggering_risks[0] in rendered


def test_web_render_omits_risk_section_when_none(tmp_path: Path) -> None:
    """With no risk-driven verdict the web branch has no risk paragraph."""
    db = str(tmp_path / "plain.db")
    with SQLiteStorage(db) as store:
        store.create_run(Run(run_id="r2", goal="do Y"))
        store.append_event(
            "r2", EventType.RUN_STARTED, {"goal": "do Y"}, source=Origin.EXTERNAL_AGENT
        )
        decision = RecoveryEngine(store).assess("r2")
    rendered = render_decision(decision, style="web")
    assert "Triggering risks:" not in rendered


def test_web_render_family_block_section(tmp_path: Path) -> None:
    """family_blocked + family_rationale render the blocked-family block (#2278)."""
    decision = _assess_with_risk(str(tmp_path / "family.db"))
    rendered = render_decision(
        decision,
        style="web",
        family_blocked=True,
        family_rationale=["parent run failed"],
    )
    assert "FAMILY BLOCKED" in rendered
    assert "parent run failed" in rendered
