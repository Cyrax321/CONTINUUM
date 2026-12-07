"""Targeted coverage tests for continuum.adapters.generic._declare_dependencies (issue #2303)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from continuum.adapters import generic as generic_mod
from continuum.adapters.generic import GenericAgentAdapter
from continuum.events import EventType
from continuum.models import Run
from continuum.state.semantic import ProjectionError
from continuum.storage import SQLiteStorage


def test_declare_dependencies_empty_environment_is_noop(tmp_path: Path) -> None:
    db = str(tmp_path / "generic_empty.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_gen_1", goal="Empty env"))
        adapter = GenericAgentAdapter(store)
        before = len(list(store.read_all_events("run_gen_1")))

        adapter._declare_dependencies("run_gen_1", SimpleNamespace(resources={}))

        after = len(list(store.read_all_events("run_gen_1")))
        assert after == before


def test_declare_dependencies_falls_back_when_projection_raises(
    tmp_path: Path, monkeypatch
) -> None:
    db = str(tmp_path / "generic_proj_err.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="run_gen_proj_err", goal="Proj err"))
        adapter = GenericAgentAdapter(store)

        def fail_project(*_args, **_kwargs):
            raise ProjectionError("simulated projection error")

        monkeypatch.setattr(generic_mod, "project", fail_project)
        env = SimpleNamespace(
            resources={
                "python": SimpleNamespace(version="3.14.0"),
                "sqlite": SimpleNamespace(version="3.45.0"),
            }
        )

        adapter._declare_dependencies("run_gen_proj_err", env)

        events = list(store.read_all_events("run_gen_proj_err"))
        declared = [e for e in events if e.type is EventType.DEPENDENCY_DECLARED]
        assert {(e.payload["resource"], e.payload["version"]) for e in declared} == {
            ("python", "3.14.0"),
            ("sqlite", "3.45.0"),
        }
