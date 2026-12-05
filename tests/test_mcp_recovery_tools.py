"""Integration tests for MCP recovery workflow tools (issue #2173)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from continuum.actions import ActionLedger
from continuum.events import EventType
from continuum.mcp.authz import AuthorizationPolicy
from continuum.mcp.server import build_server
from continuum.models import Origin, Run
from continuum.storage import SQLiteStorage
from tests.mcp_helpers import fake_context


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SQLiteStorage]:
    db_path = str(tmp_path / "mcp_recovery.db")
    with SQLiteStorage(db_path) as s:
        yield s


@pytest.fixture
def server(store: SQLiteStorage) -> Any:
    srv, _ = build_server(storage=store, policy=AuthorizationPolicy(["claude-code"]))
    return srv


@pytest.mark.asyncio
async def test_all_six_recovery_tools_are_registered(server: Any) -> None:
    tools = await server.list_tools()
    by_name = {t.name: t for t in tools}
    for name in (
        "continuum_assess_recovery",
        "continuum_recovery_advisory",
        "continuum_fork",
        "continuum_restore",
        "continuum_rewind",
        "continuum_amend",
    ):
        assert name in by_name
    assert by_name["continuum_assess_recovery"].annotations.read_only_hint is True
    assert by_name["continuum_recovery_advisory"].annotations.read_only_hint is True
    for mut_name in (
        "continuum_fork",
        "continuum_restore",
        "continuum_rewind",
        "continuum_amend",
    ):
        assert by_name[mut_name].annotations.read_only_hint is False


@pytest.mark.asyncio
async def test_assess_recovery_and_advisory_read_only_workflow(
    server: Any, store: SQLiteStorage
) -> None:
    await server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_r", "completed": 2, "total": 5, "goal": "Ship v1"},
        context=fake_context("claude-code"),
    )
    await server.call_tool(
        "continuum_checkpoint",
        {"run_id": "run_r", "env": {"python": "3.12"}},
        context=fake_context("claude-code"),
    )

    # Read-only tools succeed even from a non-allowlisted caller.
    assess_res = await server.call_tool(
        "continuum_assess_recovery",
        {"run_id": "run_r", "environment": {"python": "3.11"}},
        context=fake_context("observer"),
    )
    assess_data = json.loads(assess_res.content[0].text)
    assert assess_data["run_id"] == "run_r"
    assert assess_data["mode"] == "repair_and_resume" or assess_data["safe"] is False
    assert "contract" in assess_data
    assert "plan" in assess_data
    assert "human_steps" in assess_data

    adv_res = await server.call_tool(
        "continuum_recovery_advisory",
        {"run_id": "run_r"},
        context=fake_context("observer"),
    )
    adv_data = json.loads(adv_res.content[0].text)
    assert adv_data["run_id"] == "run_r"
    assert "trust_score" in adv_data["advisory"]
    assert "liveness" in adv_data
    assert "reviewer_fatigue" in adv_data


@pytest.mark.asyncio
async def test_fork_restore_and_precondition_refusal_over_mcp(
    server: Any, store: SQLiteStorage
) -> None:
    store.create_run_started(Run(run_id="run_edit", goal="Handle branch"))
    cp_res = await server.call_tool(
        "continuum_checkpoint",
        {"run_id": "run_edit", "reason": "cp1"},
        context=fake_context("claude-code"),
    )
    anchor_seq = json.loads(cp_res.content[0].text)["source_sequence"]
    ledger = ActionLedger(store, "run_edit")
    ledger.claim("send_invoice", {"invoice": "INV-9"}, key="invoice:INV-9")

    # Precondition gate blocks fork when an uncertain action sits after checkpoint.
    blocked_fork = await server.call_tool(
        "continuum_fork",
        {"run_id": "run_edit", "reason": "try branch", "child_run_id": "run_edit_b"},
        context=fake_context("claude-code"),
    )
    blocked_data = json.loads(blocked_fork.content[0].text)
    assert blocked_data["refused"] is True

    # Settle uncertain action then fork cleanly; Origin.HUMAN recorded.
    ledger.complete("invoice:INV-9")
    ok_fork = await server.call_tool(
        "continuum_fork",
        {"run_id": "run_edit", "reason": "clean branch", "child_run_id": "run_edit_clean"},
        context=fake_context("claude-code"),
    )
    fork_data = json.loads(ok_fork.content[0].text)
    assert fork_data["child"] == "run_edit_clean"
    fork_events = [e for e in store.read_events("run_edit") if e.type is EventType.RUN_FORKED]
    assert fork_events and fork_events[-1].source is Origin.HUMAN

    # Restore to explicit anchor sequence records RUN_RESTORED with Origin.HUMAN.
    ok_restore = await server.call_tool(
        "continuum_restore",
        {"run_id": "run_edit", "reason": "back to cp1", "anchor": anchor_seq},
        context=fake_context("claude-code"),
    )
    restore_data = json.loads(ok_restore.content[0].text)
    assert restore_data["anchor_sequence"] == anchor_seq
    restored_events = [
        e for e in store.read_events("run_edit") if e.type is EventType.RUN_RESTORED
    ]
    assert restored_events and restored_events[-1].source is Origin.HUMAN


@pytest.mark.asyncio
async def test_rewind_dry_run_and_amend_behavior(
    server: Any, store: SQLiteStorage, tmp_path: Path
) -> None:
    store.create_run_started(Run(run_id="run_rw", goal="Workspace rewind"))
    target_file = tmp_path / "work.txt"
    target_file.write_text("v1", encoding="utf-8")
    cp_res = await server.call_tool(
        "continuum_checkpoint",
        {"run_id": "run_rw", "reason": "cp1"},
        context=fake_context("claude-code"),
    )
    cp1_version = json.loads(cp_res.content[0].text)["version"]

    dry_res = await server.call_tool(
        "continuum_rewind",
        {"run_id": "run_rw", "to_checkpoint": str(cp1_version), "dry_run": True},
        context=fake_context("claude-code"),
    )
    dry_data = json.loads(dry_res.content[0].text)
    assert dry_data["dry_run"] is True
    assert dry_data["target_version"] == cp1_version

    # Mutating recovery tools enforce allowlist authorization.
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="not permitted"):
        await server.call_tool(
            "continuum_amend",
            {"run_id": "run_rw", "operation": "remove", "target_event_id": "ev_1"},
            context=fake_context("stranger"),
        )

    # Authorized invalid operation fails loudly.
    with pytest.raises(ToolError, match="invalid amendment operation"):
        await server.call_tool(
            "continuum_amend",
            {"run_id": "run_rw", "operation": "truncate", "target_event_id": "ev_1"},
            context=fake_context("claude-code"),
        )

    # Valid call returns structured response whether or not amend engine is installed.
    amend_res = await server.call_tool(
        "continuum_amend",
        {"run_id": "run_rw", "operation": "remove", "target_event_id": "ev_missing"},
        context=fake_context("claude-code"),
    )
    amend_data = json.loads(amend_res.content[0].text)
    assert amend_data["run_id"] == "run_rw"
    assert "amended" in amend_data
