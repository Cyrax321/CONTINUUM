"""Plan upsert (issue #312) - 7 tests plus property."""

from __future__ import annotations

import json
from pathlib import Path

from continuum.events import EventType
from continuum.interchange import export_semantic_state, import_semantic_state
from continuum.models import Origin, Run, StateStatus
from continuum.state.semantic import project
from continuum.state.validator import StateValidator
from continuum.storage import SQLiteStorage


def _run(tmp_path: Path, run_id: str = "run_1") -> SQLiteStorage:
    storage = SQLiteStorage(":memory:")
    storage.create_run(Run(run_id=run_id, goal="g"))
    storage.append_event(run_id, EventType.RUN_STARTED, {"goal": "g"})
    return storage


def test_latest_write_wins_for_same_plan_id_unit_id(tmp_path: Path) -> None:
    storage = _run(tmp_path)
    storage.append_event(
        "run_1",
        EventType.PLAN_UPSERT,
        {
            "plan_id": "p1",
            "units": [{"id": "u1", "title": "first", "status": "pending", "depends_on": []}],
        },
    )
    storage.append_event(
        "run_1",
        EventType.PLAN_UPSERT,
        {
            "plan_id": "p1",
            "units": [{"id": "u1", "title": "updated", "status": "done", "depends_on": []}],
        },
    )
    state = project("run_1", storage.read_events("run_1"))
    assert len(state.plan) == 1
    assert state.plan[0].step_id == "u1"
    assert state.plan[0].description == "updated"
    assert state.plan[0].status.value == "completed"
    storage.close()


def test_hash_chain_covers_plan_events(tmp_path: Path) -> None:
    storage = _run(tmp_path)
    storage.append_event(
        "run_1",
        EventType.PLAN_UPSERT,
        {
            "plan_id": "p1",
            "units": [{"id": "u1", "title": "t", "status": "pending", "depends_on": []}],
        },
    )
    report = storage.verify_events("run_1")
    assert report.ok
    events = list(storage.read_events("run_1"))
    plan_event = next(e for e in events if e.type == EventType.PLAN_UPSERT)
    tampered = plan_event.model_copy(
        update={
            "payload": {
                "plan_id": "p1",
                "units": [{"id": "u1", "title": "tampered", "status": "done", "depends_on": []}],
            }
        }
    )
    assert tampered.hash != tampered.digest()
    storage.close()


def test_project_with_no_plan_yields_empty(tmp_path: Path) -> None:
    storage = _run(tmp_path)
    state = project("run_1", storage.read_events("run_1"))
    assert state.plan == []
    storage.close()


def test_validator_invalidates_stale_and_downstream_but_not_unrelated(tmp_path: Path) -> None:
    storage2 = _run(tmp_path, "run_2")
    storage2.append_event(
        "run_2",
        EventType.PLAN_UPSERT,
        {
            "plan_id": "p1",
            "units": [
                {"id": "u1", "title": "a", "status": "pending", "depends_on": ["missing"]},
                {"id": "u2", "title": "b", "status": "pending", "depends_on": ["u1"]},
                {"id": "u3", "title": "c", "status": "pending", "depends_on": ["u2"]},
                {"id": "u4", "title": "d", "status": "pending", "depends_on": []},
            ],
        },
    )
    state2 = project("run_2", storage2.read_events("run_2"))
    validator = StateValidator()
    outcome = validator.validate(state2)
    assert any(
        e.component.value == "plan"
        and e.component_id == "u1"
        and e.status == StateStatus.CONFLICTED
        for e in outcome.report.statuses
    )
    assert any(
        e.component.value == "plan" and e.component_id == "u2" and e.status == StateStatus.STALE
        for e in outcome.report.statuses
    )
    assert any(
        e.component.value == "plan" and e.component_id == "u3" and e.status == StateStatus.STALE
        for e in outcome.report.statuses
    )
    assert not any(
        e.component.value == "plan"
        and e.component_id == "u4"
        and e.status in (StateStatus.STALE, StateStatus.CONFLICTED)
        for e in outcome.report.statuses
    )
    storage2.close()


def test_mcp_sets_external_agent_and_requires_review(tmp_path: Path) -> None:
    storage = SQLiteStorage(":memory:")
    storage.create_run(Run(run_id="run_1", goal="g"))
    storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"}, source=Origin.DETERMINISTIC)
    storage.append_event(
        "run_1",
        EventType.PLAN_UPSERT,
        {
            "plan_id": "p1",
            "units": [{"id": "u1", "title": "t", "status": "pending", "depends_on": []}],
        },
        source=Origin.EXTERNAL_AGENT,
    )
    state = project("run_1", storage.read_events("run_1"))
    assert state.plan[0].provenance.origin == Origin.EXTERNAL_AGENT
    validator = StateValidator()
    outcome = validator.validate(state)
    assert any(
        e.component.value == "plan" and e.status == StateStatus.REQUIRES_REVIEW
        for e in outcome.report.statuses
    )
    storage.close()


def test_interchange_round_trip_preserves_plan(tmp_path: Path) -> None:
    storage = _run(tmp_path)
    storage.append_event(
        "run_1",
        EventType.PLAN_UPSERT,
        {
            "plan_id": "p1",
            "units": [
                {"id": "u1", "title": "t", "status": "done", "depends_on": []},
                {"id": "u2", "title": "t2", "status": "pending", "depends_on": ["u1"]},
            ],
        },
    )
    state = project("run_1", storage.read_events("run_1"))
    payload = export_semantic_state(state)
    restored = import_semantic_state(payload)
    assert len(restored.plan) == 2
    assert restored.plan[0].step_id == "u1"
    assert restored.plan[1].step_id == "u2"
    assert restored.plan[0].status.value == "completed"
    storage.close()


def test_cli_round_trip(tmp_path: Path) -> None:
    import io

    from continuum.cli import main
    from continuum.cli.exitcodes import ExitCode

    db = str(tmp_path / "cli.db")
    storage = SQLiteStorage(db)
    storage.create_run(Run(run_id="run_1", goal="g"))
    storage.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})
    storage.close()
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            [
                {"id": "u1", "title": "first", "status": "pending", "depends_on": []},
                {"id": "u2", "title": "second", "status": "working", "depends_on": ["u1"]},
            ]
        ),
        encoding="utf-8",
    )
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--file", str(plan_file)],
        out=out,
        err=err,
    )
    assert code == ExitCode.OK, err.getvalue()
    out2, err2 = io.StringIO(), io.StringIO()
    code2 = main(["--db", db, "--json", "inspect", "run_1"], out=out2, err=err2)
    assert code2 == ExitCode.OK
    data = json.loads(out2.getvalue())
    assert "plan" in data
    assert len(data["plan"]) == 2


def test_property_random_ordering_deterministic(tmp_path: Path) -> None:
    storage = _run(tmp_path, "run_a")
    storage2 = _run(tmp_path, "run_b")
    units_a = [
        {"id": "u2", "title": "b", "status": "pending", "depends_on": []},
        {"id": "u1", "title": "a", "status": "pending", "depends_on": []},
    ]
    units_b = [
        {"id": "u1", "title": "a", "status": "pending", "depends_on": []},
        {"id": "u2", "title": "b", "status": "pending", "depends_on": []},
    ]
    storage.append_event("run_a", EventType.PLAN_UPSERT, {"plan_id": "p1", "units": units_a})
    storage2.append_event("run_b", EventType.PLAN_UPSERT, {"plan_id": "p1", "units": units_b})
    state = project("run_a", storage.read_events("run_a"))
    state2 = project("run_b", storage2.read_events("run_b"))
    assert [p.step_id for p in state.plan] == ["u1", "u2"]
    assert [p.step_id for p in state2.plan] == ["u1", "u2"]
    storage.close()
    storage2.close()


def test_record_plan_on_compacted_run(tmp_path: Path) -> None:
    """record-plan must succeed on a compacted run (issue #1438).

    Compaction archives the pre-anchor prefix of the log, including RUN_STARTED.
    cmd_record_plan reads full event history so both the preflight projection
    and the post-append state calculation find RUN_STARTED and succeed.
    """
    import io

    from continuum.cli import main
    from continuum.cli.exitcodes import ExitCode

    db = str(tmp_path / "compacted_plan.db")
    storage = SQLiteStorage(db)
    storage.create_run(Run(run_id="run_compacted", goal="long running task"))
    storage.append_event(
        "run_compacted",
        EventType.RUN_STARTED,
        {"goal": "long running task"},
        source=Origin.HUMAN,
    )
    storage.append_event(
        "run_compacted",
        EventType.WORK_ADDED,
        {"task_id": "w1", "description": "phase 1"},
        source=Origin.HUMAN,
    )
    storage.compact_run("run_compacted")
    storage.close()

    plan_units = [{"id": "u1", "title": "step 1", "status": "pending", "depends_on": []}]
    out, err = io.StringIO(), io.StringIO()
    code = main(
        [
            "--db",
            db,
            "record-plan",
            "run_compacted",
            "--plan-id",
            "plan_1",
            "--units",
            json.dumps(plan_units),
        ],
        out=out,
        err=err,
    )
    assert code == ExitCode.OK, err.getvalue()
    assert "Plan 'plan_1' upserted 1 unit(s)" in out.getvalue()

    out_inspect, err_inspect = io.StringIO(), io.StringIO()
    code_inspect = main(
        ["--db", db, "--json", "inspect", "run_compacted"],
        out=out_inspect,
        err=err_inspect,
    )
    assert code_inspect == ExitCode.OK, err_inspect.getvalue()
    data = json.loads(out_inspect.getvalue())
    assert len(data.get("plan", [])) == 1
    assert data["plan"][0]["step_id"] == "u1"
    assert data["plan"][0]["description"] == "step 1"

    out_json, err_json = io.StringIO(), io.StringIO()
    code_json = main(
        [
            "--db",
            db,
            "--json",
            "record-plan",
            "run_compacted",
            "--plan-id",
            "plan_1",
            "--units",
            json.dumps(
                [{"id": "u2", "title": "step 2", "status": "pending", "depends_on": ["u1"]}]
            ),
        ],
        out=out_json,
        err=err_json,
    )
    assert code_json == ExitCode.OK, err_json.getvalue()
    result = json.loads(out_json.getvalue())
    assert result["run_id"] == "run_compacted"
    assert result["plan_id"] == "plan_1"
    assert len(result["plan"]) == 2
    assert [p["id"] for p in result["plan"]] == ["u1", "u2"]


def _seed_cli_db(tmp_path: Path, run_id: str = "run_1") -> str:
    db = str(tmp_path / "cli_refusals.db")
    storage = SQLiteStorage(db)
    storage.create_run(Run(run_id=run_id, goal="g"))
    storage.append_event(run_id, EventType.RUN_STARTED, {"goal": "g"})
    storage.close()
    return db


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    import io

    from continuum.cli import main

    out, err = io.StringIO(), io.StringIO()
    code = main(argv, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def test_record_plan_argument_shape_refusals(tmp_path: Path) -> None:
    from continuum.cli.exitcodes import ExitCode

    db = _seed_cli_db(tmp_path)

    # Empty / whitespace --plan-id
    for bad_id in ("", "   "):
        code, _, err = _run_cli(
            ["--db", db, "record-plan", "run_1", "--plan-id", bad_id, "--units", "[]"]
        )
        assert code == ExitCode.ERROR
        assert "error: --plan-id is required and must be non-empty" in err

    # Missing both --file and --units
    code, _, err = _run_cli(["--db", db, "record-plan", "run_1", "--plan-id", "p1"])
    assert code == ExitCode.ERROR
    assert "error: provide --file <path> or --units '<json>'" in err

    # Invalid JSON in --units
    code, _, err = _run_cli(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--units", "{not-json"]
    )
    assert code == ExitCode.ERROR
    assert "error: --units is not valid JSON:" in err

    # --units is valid JSON but not an array
    code, _, err = _run_cli(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--units", '{"a": 1}']
    )
    assert code == ExitCode.ERROR
    assert "error: units must be a JSON array" in err

    # --file missing
    code, _, err = _run_cli(
        [
            "--db",
            db,
            "record-plan",
            "run_1",
            "--plan-id",
            "p1",
            "--file",
            str(tmp_path / "missing.json"),
        ]
    )
    assert code == ExitCode.ERROR
    assert "error: cannot read plan file:" in err

    # --file with non-list / non-units-dict shape (e.g. {"foo": "bar"})
    bad_shape_file = tmp_path / "bad_shape.json"
    bad_shape_file.write_text(json.dumps({"foo": "bar"}), encoding="utf-8")
    code, _, err = _run_cli(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--file", str(bad_shape_file)]
    )
    assert code == ExitCode.ERROR
    assert "error: units must be a JSON array" in err

    # --file with dict carrying "units" and "plan_id" succeeds
    dict_file = tmp_path / "dict_plan.json"
    dict_file.write_text(
        json.dumps(
            {
                "plan_id": "p_from_file",
                "units": [{"id": "u1", "title": "step 1", "status": "pending", "depends_on": []}],
            }
        ),
        encoding="utf-8",
    )
    code, out, err = _run_cli(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--file", str(dict_file)]
    )
    assert code == ExitCode.OK, err
    assert "Plan 'p1' upserted 1 unit(s)" in out


def test_record_plan_unit_validation_refusals(tmp_path: Path) -> None:
    from continuum.cli.exitcodes import ExitCode

    db = _seed_cli_db(tmp_path)

    cases: list[tuple[list[object], str]] = [
        (["not-an-object"], "error: each unit must be an object"),
        ([{"id": "", "title": "t"}], "error: unit id must be non-empty"),
        ([{"id": 123, "title": "t"}], "error: unit id must be non-empty"),
        (
            [{"id": "u1", "title": "a"}, {"id": "u1", "title": "b"}],
            "error: duplicate unit id 'u1'",
        ),
        ([{"id": "u1", "title": 123}], "error: unit 'u1' title must be a string"),
        (
            [{"id": "u1", "title": "t", "status": "bogus"}],
            "error: unit 'u1' status must be pending, working, done, or blocked",
        ),
        (
            [{"id": "u1", "title": "t", "depends_on": "u0"}],
            "error: unit 'u1' depends_on must be a list",
        ),
        (
            [{"id": "u1", "title": "t", "depends_on": [""]}],
            "error: unit 'u1' depends_on entries must be non-empty strings",
        ),
        (
            [{"id": "u1", "title": "t", "depends_on": [42]}],
            "error: unit 'u1' depends_on entries must be non-empty strings",
        ),
    ]

    for units, expected_err in cases:
        code, _, err = _run_cli(
            ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--units", json.dumps(units)]
        )
        assert code == ExitCode.ERROR
        assert expected_err in err


def test_record_plan_run_and_projection_guards(tmp_path: Path, monkeypatch) -> None:
    from continuum.cli.exitcodes import ExitCode

    db = _seed_cli_db(tmp_path)
    valid_units = json.dumps(
        [{"id": "u1", "title": "step 1", "status": "pending", "depends_on": []}]
    )

    # Unknown run_id -> ExitCode.NOT_FOUND
    code, _, err = _run_cli(
        ["--db", db, "record-plan", "no_such_run", "--plan-id", "p1", "--units", valid_units]
    )
    assert code == ExitCode.NOT_FOUND
    assert "error:" in err

    # Unprojectable-plan guard: project() raises -> refused without appending PLAN_UPSERT
    def _boom(*_args, **_kwargs):
        raise ValueError("simulated projection failure")

    monkeypatch.setattr("continuum.state.semantic.project", _boom)
    code, _, err = _run_cli(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--units", valid_units]
    )
    assert code == ExitCode.ERROR
    assert "error: plan would leave run unprojectable and was not recorded:" in err

    storage = SQLiteStorage(db)
    events = list(storage.read_events("run_1"))
    storage.close()
    assert not any(e.type == EventType.PLAN_UPSERT for e in events)
    monkeypatch.undo()

    # Archive fallback: read_all_events raises both pre-append and post-append
    def _no_archive(self, _run_id: str):
        raise RuntimeError("archive unavailable")

    monkeypatch.setattr(SQLiteStorage, "read_all_events", _no_archive)
    code, out, err = _run_cli(
        ["--db", db, "record-plan", "run_1", "--plan-id", "p1", "--units", valid_units]
    )
    assert code == ExitCode.OK, err
    assert "Plan 'p1' upserted 1 unit(s)" in out
