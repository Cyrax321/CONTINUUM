"""The ``continuum`` command-line interface.

Built on ``argparse`` from the standard library. That is a deliberate choice for
a *recovery* tool: the moment you most need to inspect a broken run is the worst
possible moment to discover your diagnostic tool cannot import its dependencies.
No third-party CLI framework is required.

Two principles shape the surface:

**Read-only by default.** ``inspect``, ``history``, ``validate``, ``diff`` and
``show-contract`` never write. They are safe against a live database while an
agent is mid-run. Only ``init``, ``start``, ``checkpoint``, ``confirm`` and
``resume --repair`` mutate, and they say so. Plain ``resume`` changes no state
either, but a blocked run appends its webhook delivery outcome to the event log
(issue #305): an audit record the projection ignores, deduped per verdict, and
never written for a run an agent is still working.

**Exit codes carry the verdict.** ``continuum resume $RUN && ./start-agent.sh``
must not launch an agent onto stale state, so only a verified-safe run exits 0.
See ``continuum.cli.exitcodes``.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sqlite3
import stat
import sys
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from continuum import __version__
from continuum.actions import ActionLedger
from continuum.checkpoint import (
    CheckpointError,
    CheckpointManager,
    CheckpointTrigger,
    clear_resume_pointer,
)
from continuum.cli.colour import Palette
from continuum.cli.exitcodes import ExitCode, exit_code_for
from continuum.clienthooks import (
    CLIENT_PROFILES,
    install_client_hook,
    observe_command,
    observe_event_payload,
    remove_claude_code_hook,
    remove_client_hook,
)
from continuum.environment import StaticProvider, capture
from continuum.events import EventType
from continuum.gate import (
    DEFAULT_GATE_CONFIG_PATH,
    GateConfigError,
    collect_consumed_authorities,
    load_gate_config,
    load_second_model_config,
)
from continuum.gate import (
    decide as gate_decide,
)
from continuum.mcp.install import HOST_PROFILES as MCP_HOST_PROFILES
from continuum.models import (
    ActionStatus,
    EnvironmentSnapshot,
    EnvResource,
    Origin,
    RecoveryMode,
    Run,
    RunStatus,
    SemanticState,
    StateStatus,
    TrajectoryReport,
)
from continuum.observability import render_dashboard
from continuum.provenance.graph import build_provenance_graph, downstream_of
from continuum.provenance_map import summarize
from continuum.recovery import RecoveryDecision, RecoveryEngine, render_contract
from continuum.runs import close_run
from continuum.security.attestation import (
    generate_keypair,
    sign_chain,
    verify_attestation,
)
from continuum.security.lineage import (
    DEFAULT_TOKEN_TTL_SECONDS,
    TokenVerdict,
    issue_token,
    key_id,
    verify_token,
)
from continuum.serve import cmd_serve
from continuum.state.diff import diff_states, render_diff
from continuum.state.semantic import ProjectionError, first_unprojectable_event, project
from continuum.state.versioning import state_fingerprint
from continuum.storage import (
    CheckpointNotFound,
    ConcurrentWriteError,
    CorruptedRecord,
    RunNotFound,
    SchemaVersionError,
    Storage,
    StorageError,
    open_storage,
)

__all__ = ["main", "build_parser"]

#: Filename of the store used when ``--db`` is not given. It is deliberately a
#: bare name, not a path: the default is resolved against the current directory
#: by :func:`_default_db` before it reaches a parser.
_DEFAULT_DB_NAME = "continuum.db"


def _default_db() -> str:
    """The store ``--db`` defaults to, resolved against the current directory.

    A bare ``continuum.db`` is read relative to the process cwd, so the same
    command opened a *different* store from a different directory -- silently,
    because the help text, ``init``'s report, and the error paths all repeated
    the bare filename and named no directory (issue #1575). Resolving it here
    moves no data: ``cwd/continuum.db`` is the same file ``continuum.db`` has
    always opened. It only makes the file an operator is shown the one that
    will actually be opened. Mirrors what ``mcp install`` already did for its
    own path (``Path(args.db or Path.cwd() / "continuum.db").resolve()``).
    """
    return str(Path.cwd().joinpath(_DEFAULT_DB_NAME).resolve())


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _colourise(text: str, palette: Palette) -> str:
    """Add colour to already-rendered text.

    Deliberately a post-processing pass rather than colour woven through every
    command: the text is produced once, identically, and this only decides how
    it looks. It cannot alter wording, ordering or exit codes, because it never
    sees them; and when colour is off it returns the string untouched.
    """
    if not palette.enabled:
        return text

    out: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()

        if stripped.startswith("[ok]"):
            out.append(line.replace("[ok]", palette.ok("[ok]"), 1))
        elif stripped.startswith("[!!]"):
            out.append(line.replace("[!!]", palette.bad("[!!]"), 1))
        elif stripped.startswith("[human]"):
            out.append(line.replace("[human]", palette.warn("[human]"), 1))
        elif stripped.startswith("[auto]"):
            out.append(line.replace("[auto]", palette.grey("[auto]"), 1))
        elif stripped.startswith("CONTINUUM RECOVERY"):
            out.append(palette.heading(line))
        elif stripped.startswith("Recovery decision:"):
            label, _, verdict = line.partition(":")
            out.append(f"{palette.bold(label)}:{palette.status(verdict, verdict.strip())}")
        elif stripped.startswith("Safe to resume:"):
            label, _, verdict = line.partition(":")
            coloured = palette.ok(verdict) if verdict.strip() == "yes" else palette.bad(verdict)
            out.append(f"{palette.bold(label)}:{coloured}")
        elif stripped.startswith("INTEGRITY FAILURE"):
            out.append(palette.bad(line))
        elif stripped.startswith("Event chain verified"):
            out.append(palette.ok(line))
        elif stripped.endswith("reconcile before resuming.") and stripped:
            out.append(palette.warn(line))
        elif line.startswith(("RUN ", "VERSION ", "STATUS ")):
            out.append(palette.bold(line))
        elif stripped.startswith(("+ ", "~ ", "- ", "! ")):
            sigil = stripped[0]
            colours = {"+": palette.ok, "-": palette.bad, "~": palette.warn, "!": palette.bad}
            out.append(line.replace(sigil, colours[sigil](sigil), 1))
        else:
            out.append(line)
    return "\n".join(out)


def _emit(
    payload: dict[str, Any],
    text: str,
    *,
    as_json: bool,
    stream: Any,
    palette: Palette | None = None,
) -> None:
    """Write either machine-readable JSON or human text, never both.

    JSON is never colourised: it is the machine path, and an escape sequence in
    it would be a parse error rather than a decoration.

    Flushed immediately: stdout is block-buffered when piped, so without this a
    later stderr hint would surface *before* the report it refers to.
    """
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True, default=str), file=stream)
    else:
        print(_colourise(text, palette) if palette else text, file=stream)
    flush = getattr(stream, "flush", None)
    if flush is not None:
        flush()


def _environment(args: argparse.Namespace, run_id: str) -> EnvironmentSnapshot | None:
    """Build a snapshot from ``--env name=version`` pairs.

    Returns ``None`` when nothing was supplied, which the validator treats as
    "unverified" rather than "unchanged": omitting the flag must not look like
    a clean environment.
    """
    pairs: list[str] = list(getattr(args, "env", None) or [])
    if not pairs:
        return None
    # Built as explicit EnvResource values rather than **kwargs: a resource
    # legitimately named "resources" would otherwise collide with the
    # provider's own parameter.
    resources: dict[str, EnvResource] = {}
    for pair in pairs:
        name, separator, version = pair.partition("=")
        if not name or not separator:
            raise ValueError(f"--env expects name=version, got {pair!r}")
        if not version:
            # An empty version would be compared as a real value, quietly
            # reporting "v3 -> " as a dependency change. Almost always a typo
            # or an unexpanded shell variable, so refuse rather than guess.
            raise ValueError(
                f"--env {name}= has an empty version; "
                f"omit the flag entirely if the value is unknown"
            )
        resources[name] = EnvResource(name=name, version=version)
    return capture(run_id, StaticProvider(resources))


def _liveness_advisory(
    storage: Storage, run_id: str, *, now: datetime | None = None
) -> dict[str, Any]:
    """Compute liveness advisory for the read path, injected clock."""
    try:
        from continuum.recovery.health import advisory_for_storage

        return advisory_for_storage(storage, run_id, now=now)
    except Exception:
        return {"breached": False, "silence_seconds": None, "threshold_seconds": None}


def _liveness_text(advisory: dict[str, Any]) -> str:
    """Render advisory as human text, never affects exit code."""
    try:
        from continuum.recovery.health import advisory_text

        return advisory_text(advisory)
    except Exception:
        breached = advisory.get("breached")
        silence = advisory.get("silence_seconds")
        threshold = advisory.get("threshold_seconds")
        phase = advisory.get("phase") or "otherwise"
        if silence is None:
            return "Liveness: no events yet, no silence to evaluate."
        if breached:
            return (
                f"Liveness: BREACHED, silence {silence:.1f}s exceeds threshold "
                f"{threshold}s (phase {phase}). Advisory only."
            )
        return (
            f"Liveness: ok, silence {silence:.1f}s within threshold {threshold}s (phase {phase})."
        )


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def cmd_init(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Create the database and report where it lives."""
    _emit(
        {"database": args.db, "schema": "ready"},
        f"Initialised CONTINUUM storage at {args.db}",
        as_json=args.json,
        stream=out,
    )
    return ExitCode.OK


def cmd_start(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Create a run with a goal, so the CLI can originate work.

    Until now a run could only be created through the Python API or an MCP
    client, which left the CLI's own "start one with ..." hint pointing at
    nothing (issue #204). The run row and its RUN_STARTED event are one fact,
    so they are written in a single transaction (a crash between two separate
    writes would strand a run that can be neither projected nor resumed); the
    goal is asserted by a human at the keyboard, so it is sourced Origin.HUMAN
    rather than self-certified.
    """
    parent_id = getattr(args, "parent", None)
    if parent_id:
        try:
            parent = storage.get_run(parent_id)
        except RunNotFound:
            print(f"error: parent run {parent_id!r} does not exist", file=err)
            return ExitCode.NOT_FOUND
        if parent.status.value == "completed":
            print(f"error: parent run {parent_id!r} is completed; cannot attach children", file=err)
            return ExitCode.ERROR

    metadata_extra: dict[str, Any] = {}
    a2a = getattr(args, "a2a_task", None)
    if a2a:
        metadata_extra["a2a_task_id"] = a2a

    if parent_id or metadata_extra:
        child_run = Run(
            run_id=args.run_id, goal=args.goal, parent_run_id=parent_id, metadata=metadata_extra
        )
    else:
        child_run = Run(run_id=args.run_id, goal=args.goal)
    try:
        run = storage.create_run_started(child_run, source=Origin.HUMAN)
    except ConcurrentWriteError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    _emit(
        {"run_id": run.run_id, "goal": run.goal},
        f"Started run {run.run_id}: {args.goal}",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_runs(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """List the most recent runs with their status and event count.

    The text table truncates long goals to keep one run per line; the JSON
    payload carries each goal in full, so scripts never read a clipped goal.
    """
    # Refuse a sub-1 --limit rather than pass it through: SQLite reads LIMIT 0
    # as an empty listing (a populated store misreports as empty) and LIMIT -1
    # as unlimited (the flag is silently ignored). The paging siblings (tree /
    # provenance / impact) all refuse limit < 1 via _page_bounds; mirror that
    # contract here (issue #1354).
    if args.limit is not None and args.limit < 1:
        print(f"--limit must be 1 or more (got {args.limit})", file=err)
        return ExitCode.ERROR
    runs = storage.list_runs(limit=args.limit)
    if not runs:
        _emit(
            {"database": args.db, "runs": []},
            "No runs recorded.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    payload = [
        {
            "run_id": r.run_id,
            "goal": r.goal,
            "status": r.status.value,
            "created_at": r.created_at,
            "events": storage.last_sequence(r.run_id),
        }
        for r in runs
    ]
    lines = [f"{'RUN':<24} {'STATUS':<12} {'EVENTS':>7}  GOAL"]
    lines += [
        f"{r.run_id:<24} {r.status.value:<12} {storage.last_sequence(r.run_id):>7}  {(r.goal[:41] + '...' if len(r.goal) > 44 else r.goal)}"
        for r in runs
    ]
    _emit(
        {"database": args.db, "runs": payload},
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def _degraded_lines(state: SemanticState) -> list[str]:
    """Render a degraded fold's break for status/inspect output.

    Mirrors verify's PROJECTION FAILURE block (#384) so every surface names the
    same event the same way, and points at verify because it is the one command
    that already carries the full diagnosis.
    """
    return [
        f"PROJECTION FAILURE: the log stops folding at sequence "
        f"{state.unprojectable_at_sequence} ({state.unprojectable_event_type})",
        f"  {state.unprojectable_reason}",
        f"  Figures cover events through sequence {state.source_sequence} only;",
        "  they are what was known before the break, not the current state.",
        "  `continuum verify` reports the offending event.",
    ]


def cmd_record_plan(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Record a structured plan upsert (issue #312). Mutates storage."""
    from continuum.events import Event, EventType
    from continuum.models import Origin
    from continuum.state.semantic import project

    plan_id = getattr(args, "plan_id", None) or getattr(args, "plan", None)
    if not plan_id or not isinstance(plan_id, str) or not plan_id.strip():
        print("error: --plan-id is required and must be non-empty", file=err)
        return ExitCode.ERROR
    raw_units: Any = None
    if getattr(args, "file", None):
        try:
            text = Path(args.file).read_text(encoding="utf-8")
            data = json.loads(text)
            if isinstance(data, dict) and "units" in data:
                raw_units = data["units"]
                if not plan_id and isinstance(data.get("plan_id"), str):
                    plan_id = data["plan_id"]
            elif isinstance(data, list):
                raw_units = data
            else:
                raw_units = data
        except Exception as exc:
            print(f"error: cannot read plan file: {exc}", file=err)
            return ExitCode.ERROR
    elif getattr(args, "units", None):
        try:
            raw_units = json.loads(args.units)
        except Exception as exc:
            print(f"error: --units is not valid JSON: {exc}", file=err)
            return ExitCode.ERROR
    else:
        print("error: provide --file <path> or --units '<json>'", file=err)
        return ExitCode.ERROR
    if not isinstance(raw_units, list):
        print("error: units must be a JSON array", file=err)
        return ExitCode.ERROR
    seen: set[str] = set()
    sorted_units: list[dict[str, Any]] = []
    for raw in raw_units:
        if not isinstance(raw, dict):
            print("error: each unit must be an object", file=err)
            return ExitCode.ERROR
        unit_id = raw.get("id")
        if not isinstance(unit_id, str) or not unit_id.strip():
            print("error: unit id must be non-empty", file=err)
            return ExitCode.ERROR
        if unit_id in seen:
            print(f"error: duplicate unit id {unit_id!r}", file=err)
            return ExitCode.ERROR
        seen.add(unit_id)
        title = raw.get("title")
        if not isinstance(title, str):
            print(f"error: unit {unit_id!r} title must be a string", file=err)
            return ExitCode.ERROR
        status = raw.get("status", "pending")
        if status not in ("pending", "working", "done", "blocked"):
            print(
                f"error: unit {unit_id!r} status must be pending, working, done, or blocked",
                file=err,
            )
            return ExitCode.ERROR
        depends = raw.get("depends_on", [])
        if not isinstance(depends, list):
            print(f"error: unit {unit_id!r} depends_on must be a list", file=err)
            return ExitCode.ERROR
        for d in depends:
            if not isinstance(d, str) or not d.strip():
                print(
                    f"error: unit {unit_id!r} depends_on entries must be non-empty strings",
                    file=err,
                )
                return ExitCode.ERROR
        sorted_units.append(
            {
                "id": unit_id,
                "title": title,
                "status": status,
                "depends_on": [str(d) for d in depends],
            }
        )
    sorted_units.sort(key=lambda u: u["id"])
    try:
        storage.get_run(args.run_id)
    except Exception as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.NOT_FOUND
    payload = {"plan_id": plan_id, "units": sorted_units}
    # Full history (read_all_events) so compaction cannot leave the run
    # unprojectable (issue #1438): after compaction the live log holds only
    # the anchor and tail, with RUN_STARTED in the archive. Reading live events
    # alone would raise ProjectionError for any valid compacted run.
    try:
        history = list(storage.read_all_events(args.run_id))
    except Exception:
        history = list(storage.read_events(args.run_id))
    head = history[-1].sequence if history else 0
    candidate = Event(
        run_id=args.run_id,
        sequence=head + 1,
        type=EventType.PLAN_UPSERT,
        payload=dict(payload),
        source=Origin.HUMAN,
    )
    try:
        project(args.run_id, [*history, candidate])
    except Exception as exc:
        print(f"error: plan would leave run unprojectable and was not recorded: {exc}", file=err)
        return ExitCode.ERROR
    event = storage.append_event(args.run_id, EventType.PLAN_UPSERT, payload, source=Origin.HUMAN)
    try:
        current_events = storage.read_all_events(args.run_id)
    except Exception:
        current_events = storage.read_events(args.run_id)
    state = project(args.run_id, current_events)
    _emit(
        {
            "run_id": args.run_id,
            "plan_id": plan_id,
            "units": len(sorted_units),
            "sequence": event.sequence,
            "plan": [
                {
                    "id": p.step_id,
                    "title": p.description,
                    "status": p.status.value,
                    "depends_on": p.depends_on,
                }
                for p in state.plan
            ],
        },
        f"Plan {plan_id!r} upserted {len(sorted_units)} unit(s) at seq {event.sequence} (plan now {len(state.plan)} units)",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_inspect(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show semantic state, optionally at a past version."""
    if args.version is not None:
        state = storage.get_version(args.run_id, args.version)
    else:
        restored = CheckpointManager(storage).restore(args.run_id, on_unprojectable="degrade")
        state = restored.state

    payload = state.model_dump(mode="json")
    lines = [
        f"run:         {state.run_id}",
        f"goal:        {state.goal.description} (v{state.goal.version})",
        f"version:     v{state.version}  (events 1..{state.source_sequence})",
        f"progress:    {state.progress.completed} completed, "
        f"{state.progress.pending} pending, {state.progress.failed} failed",
        f"decisions:   {len(state.decisions)} ({len(state.valid_decisions())} valid)",
        f"findings:    {len(state.findings)}",
        f"evidence:    {len(state.evidence)}",
        f"pending:     {len(state.open_work())} task(s)",
    ]
    if state.plan:
        lines.append(f"plan:       {len(state.plan)} unit(s)")
        for pp in state.plan:
            deps = f" deps:{','.join(pp.depends_on)}" if pp.depends_on else ""
            lines.append(f"  - {pp.step_id}: {pp.description} [{pp.status.value}]{deps}")
    else:
        lines.append("plan:       (none)")
    if state.attempt_lessons:
        lines.append(f"lessons:   {len(state.attempt_lessons)}")
        for lesson in state.attempt_lessons:
            lines.append(f"  - {lesson.attempt_id}: {lesson.falsified[:80]}")
            if lesson.next_avoid:
                lines.append(f"    avoid: {lesson.next_avoid}")
    if state.external_dependencies:
        lines.append("dependencies:")
        lines += [
            f"  - {d.resource}: {d.version or 'unversioned'} [{d.status}]"
            for d in state.external_dependencies
        ]
    degraded = state.status is StateStatus.INVALID
    if degraded:
        lines += [""]
        lines += _degraded_lines(state)
        payload["projection_failed_at"] = {
            "sequence": state.unprojectable_at_sequence,
            "type": state.unprojectable_event_type,
            "reason": state.unprojectable_reason,
        }
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    if degraded:
        # Not OK: a run whose tail did not fold is not a usable answer, and
        # `inspect $RUN && ...` must short-circuit like resume does.
        return ExitCode.CORRUPTED
    return ExitCode.OK


def cmd_status(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show run status, optionally as a canonical provenance view (issue #148)."""
    restored = CheckpointManager(storage).restore(args.run_id, on_unprojectable="degrade")
    state = restored.state
    # A degraded fold (issue #383) still answers here, naming the break, but it
    # must not exit 0: the figures describe a prefix of the log, and piping a
    # prefix off as "the status" is how a poisoned run gets waved through.
    degraded = state.status is StateStatus.INVALID

    if args.provenance:
        rows: list[dict[str, str]] = []
        for kind, items in (
            ("evidence", state.evidence),
            ("finding", state.findings),
            ("decision", state.decisions),
        ):
            for item in items:
                view = summarize(item.provenance.origin, item.status, None)
                item_id = (
                    getattr(item, "evidence_id", None)
                    or getattr(item, "finding_id", None)
                    or getattr(item, "decision_id", None)
                )
                rows.append(
                    {
                        "kind": kind,
                        "id": item_id or "",
                        "who": view.who.value,
                        "trust": view.how_trusted.value,
                        "state": view.what_state.value,
                    }
                )
        if args.json:
            payload: dict[str, Any] = {"provenance": rows}
            if degraded:
                payload["projection_failed_at"] = {
                    "sequence": state.unprojectable_at_sequence,
                    "type": state.unprojectable_event_type,
                    "reason": state.unprojectable_reason,
                }
            _emit(
                payload,
                json.dumps(payload, indent=2),
                as_json=True,
                stream=out,
                palette=getattr(args, "_palette", None),
            )
        else:
            lines = [f"run: {state.run_id}  (provenance view)"]
            if degraded:
                lines += _degraded_lines(state)
                lines.append("")
            for r in rows:
                lines.append(
                    f"  {r['kind']:<8} {r['id']:<14} who={r['who']:<14} "
                    f"trust={r['trust']:<14} state={r['state']}"
                )
            _emit(
                {},
                "\n".join(lines),
                as_json=False,
                stream=out,
                palette=getattr(args, "_palette", None),
            )
        return ExitCode.CORRUPTED if degraded else ExitCode.OK

    lines = [
        f"run:      {state.run_id}",
        f"goal:     {state.goal.description} (v{state.goal.version})",
        f"version:  v{state.version}",
        f"progress: {state.progress.completed} completed, "
        f"{state.progress.pending} pending, {state.progress.failed} failed",
        f"decisions: {len(state.valid_decisions())}/{len(state.decisions)} valid",
    ]
    status_payload: dict[str, Any] = {
        "run_id": state.run_id,
        "goal": (
            {
                "description": state.goal.description,
                "version": state.goal.version,
            }
            if state.goal
            else None
        ),
        "version": state.version,
        "progress": {
            "completed": state.progress.completed,
            "pending": state.progress.pending,
            "failed": state.progress.failed,
            "total": state.progress.total,
        },
        "decisions": {
            "valid": len(state.valid_decisions()),
            "total": len(state.decisions),
        },
    }
    if degraded:
        lines.append("")
        lines += _degraded_lines(state)
        status_payload["projection_failed_at"] = {
            "sequence": state.unprojectable_at_sequence,
            "type": state.unprojectable_event_type,
            "reason": state.unprojectable_reason,
        }
    _emit(
        status_payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.CORRUPTED if degraded else ExitCode.OK


def cmd_history(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """List a run's checkpoint lineage, one row per checkpoint.

    Read-only. A run that was never created raises ``RunNotFound`` rather than
    reporting an empty history, which would read as "no checkpoints yet".
    """
    # Multiple checkpoints legitimately share a state version (put_version
    # returns the same version when the state fingerprint is unchanged), so we
    # list every checkpoint rather than keying by version, which would collapse
    # the lineage into a single row.
    storage.get_run(args.run_id)  # raises RunNotFound if it truly does not exist
    checkpoints = storage.list_checkpoints(args.run_id)
    if not checkpoints:
        _emit(
            {"checkpoints": []},
            "No checkpoints recorded.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    payload = []
    lines = [f"{'CHECKPOINT':<12} {'VERSION':<9} {'TRIGGER':<24} PROGRESS"]
    for checkpoint in checkpoints:
        state = storage.get_version(args.run_id, checkpoint.version)
        payload.append(
            {
                "checkpoint_id": checkpoint.checkpoint_id,
                "version": checkpoint.version,
                "trigger": checkpoint.trigger,
                "completed": state.progress.completed,
                "source_sequence": state.source_sequence,
            }
        )
        marker = checkpoint.checkpoint_id[:10]
        lines.append(
            f"{marker:<12} v{checkpoint.version:<8} {checkpoint.trigger:<24} "
            f"{state.progress.completed} completed"
        )
    _emit(
        {"checkpoints": payload},
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_events(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Print a run's event log, optionally windowed by ``--after`` / ``--upto``.

    Read-only. Shows the whole log, archived prefix included, so a compacted run
    reads the same as one that was never compacted.
    """
    storage.get_run(args.run_id)  # raises RunNotFound for a run that was never created
    # Full log: archived prefix plus live tail, matching the dashboard hint (issue #532).
    events = [
        event
        for event in storage.read_all_events(args.run_id)
        if event.sequence > args.after and (args.upto is None or event.sequence <= args.upto)
    ]
    payload = [
        {
            "sequence": e.sequence,
            "type": e.type.value,
            "timestamp": e.timestamp,
            "payload": dict(e.payload),
        }
        for e in events
    ]
    lines = [f"{e.sequence:>5}  {e.type.value:<26} {dict(e.payload)}" for e in events]
    _emit(
        {"events": payload},
        "\n".join(lines) or "No events.",
        as_json=args.json,
        stream=out,
    )
    return ExitCode.OK


def _page_bounds(
    total: int, limit: int | None, offset: int, err: Any
) -> tuple[int, int, int] | None:
    """Validate --limit/--offset and return (start, end, hidden) for display paging.

    Paging truncates display only; the underlying graph stays whole, so a
    truncated listing can never change what staleness or validation conclude
    (issues #321, #597). Returns None after reporting usage errors to err.
    """
    if limit is not None and limit < 1:
        # Refuse rather than clamp: --limit 0 would print an empty-looking
        # graph for a run that has nodes, which this listing must never do.
        print(f"--limit must be 1 or more (got {limit})", file=err)
        return None
    if offset < 0:
        print(f"--offset must be 0 or more (got {offset})", file=err)
        return None
    start = min(offset, total)
    end = total if limit is None else min(total, start + limit)
    return start, end, total - (end - start)


def cmd_provenance(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show provenance DAG with per-node Origin (issue #554). Read-only, compaction-aware."""
    storage.get_run(args.run_id)
    # Use read_all_events so compacted runs still show the full DAG (issue #554)
    try:
        events = storage.read_all_events(args.run_id)
    except Exception:
        events = storage.read_events(args.run_id)
    graph = build_provenance_graph(events)
    if getattr(args, "dot", False):
        from continuum.provenance.graph import to_dot

        dot = to_dot(graph)
        if getattr(args, "json", False):
            _emit({"run_id": args.run_id, "dot": dot}, "", as_json=True, stream=out)
        else:
            print(dot, file=out)
        return ExitCode.OK
    ordered = sorted(graph.nodes.values(), key=lambda n: n.sequence)
    page = _page_bounds(
        len(ordered),
        getattr(args, "limit", None),
        getattr(args, "offset", None) or 0,
        err,
    )
    if page is None:
        return ExitCode.ERROR
    start, end, hidden = page
    shown = ordered[start:end]
    if getattr(args, "json", False):
        payload = graph.to_dict()
        payload["run_id"] = args.run_id
        payload["nodes"] = payload["nodes"][start:end]
        payload["nodes_total"] = len(ordered)
        payload["nodes_hidden"] = hidden
        _emit(payload, "", as_json=True, stream=out)
        return ExitCode.OK
    lines = [
        f"run: {args.run_id}  (provenance DAG)",
        f"nodes: {len(graph.nodes)}  edges: {sum(len(v) for v in graph.edges.values())}",
    ]
    for node in shown:
        parents = graph.reverse_edges.get(node.event_id, [])
        children = graph.edges.get(node.event_id, [])
        parents_str = ",".join(p[:8] for p in parents) if parents else "-"
        children_str = ",".join(c[:8] for c in children) if children else "-"
        lines.append(
            f"  {node.sequence:>3}  {node.type.value:<18} {node.event_id[:8]}  origin={node.origin.value}  parents={parents_str}  children={children_str}  {node.label}"
        )
    for span in graph.subagent_spans:
        lines.append(
            f"  subagent {span.get('subagent_run_id', '')[:8]}  status={span.get('status', 'active')}"
        )
    if graph.compactions:
        compacted_total = 0
        for compaction in graph.compactions:
            try:
                compacted_total += int(compaction.get("compacted_events") or 0)
            except (TypeError, ValueError):
                continue
        lines.append(
            f"  context compacted: {len(graph.compactions)} compaction(s), "
            f"{compacted_total} pre-compaction event(s) summarised (evidence kept as partial)"
        )
    if hidden:
        lines.append(
            f"  ... {hidden} of {len(ordered)} nodes hidden by paging; "
            "run without --limit/--offset to see the whole graph"
        )
    _emit({}, "\n".join(lines), as_json=False, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_impact(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show downstream impact of an evidence item (issue #554). Read-only, compaction-aware."""
    storage.get_run(args.run_id)
    evidence_id = getattr(args, "evidence", None)
    if not evidence_id:
        print("error: --evidence is required", file=err)
        return ExitCode.ERROR
    try:
        events = storage.read_all_events(args.run_id)
    except Exception:
        events = storage.read_events(args.run_id)
    graph = build_provenance_graph(events)
    downstream = downstream_of(graph, evidence_id)
    page = _page_bounds(
        len(downstream),
        getattr(args, "limit", None),
        getattr(args, "offset", None) or 0,
        err,
    )
    if page is None:
        return ExitCode.ERROR
    start, end, hidden = page
    shown = downstream[start:end]
    if getattr(args, "json", False):
        payload = {
            "run_id": args.run_id,
            "evidence": evidence_id,
            "downstream": [
                {
                    "event_id": n.event_id,
                    "sequence": n.sequence,
                    "type": n.type.value,
                    "origin": n.origin.value,
                    "label": n.label,
                }
                for n in shown
            ],
            "downstream_total": len(downstream),
            "downstream_hidden": hidden,
        }
        _emit(payload, "", as_json=True, stream=out)
        return ExitCode.OK
    if not downstream:
        _emit({}, f"no downstream artefacts for {evidence_id!r}", as_json=False, stream=out)
        return ExitCode.OK
    lines = [
        f"run: {args.run_id}  impact of {evidence_id!r}",
        f"downstream: {len(downstream)} node(s)",
    ]
    for node in shown:
        lines.append(
            f"  {node.sequence:>3}  {node.type.value:<18} {node.event_id[:8]}  origin={node.origin.value}  {node.label}"
        )
    if hidden:
        lines.append(
            f"  ... {hidden} of {len(downstream)} nodes hidden by paging; "
            "run without --limit/--offset to see the whole impact"
        )
    _emit({}, "\n".join(lines), as_json=False, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_diff(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show the semantic diff between two state versions or checkpoints (issue #2169).

    Read-only: state versions are read as stored, and ``--checkpoint`` compares
    two checkpoints (or one checkpoint against the live run state) along with a
    read-only rewind impact assessment.
    """
    checkpoints = getattr(args, "checkpoints", None)
    if checkpoints:
        from continuum.checkpoint.diff import compare_checkpoints, render_checkpoint_diff
        from continuum.checkpoint.rewind import RewindError

        if len(checkpoints) > 2:
            raise ValueError("--checkpoint accepts at most two checkpoints (from [to])")
        run_id = args.run_id
        if not run_id:
            try:
                cp = storage.get_checkpoint(checkpoints[0])
                run_id = cp.run_id
            except CheckpointNotFound as exc:
                active = storage.get_active_run()
                if active is None:
                    raise ValueError(
                        "run_id is required when checkpoint is not a full checkpoint_id and no active run exists"
                    ) from exc
                run_id = active.run_id
        from_cp = checkpoints[0]
        to_cp = checkpoints[1] if len(checkpoints) == 2 else None
        try:
            cp_diff = compare_checkpoints(storage, run_id, from_cp, to_cp)
        except RewindError as exc:
            print(f"error: {exc}", file=err)
            return ExitCode.NOT_FOUND
        _emit(
            cp_diff.to_dict(),
            render_checkpoint_diff(cp_diff),
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    if not args.run_id:
        raise ValueError("run_id is required when comparing state versions")
    if args.from_version is None or args.to_version is None:
        raise ValueError("specify from_version and to_version, or pass --checkpoint <id1> [<id2>]")
    before = storage.get_version(args.run_id, args.from_version)
    after = storage.get_version(args.run_id, args.to_version)
    diff = diff_states(before, after)
    _emit(
        diff.model_dump(mode="json"),
        render_diff(diff),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def _human_steps(decision: Any, run_id: str) -> list[str]:
    """Executable next steps for this decision, derived from live config.

    Read-only: the reconciler registry and gate config are inspected, never
    executed. Absent files simply mean fewer shortcuts to suggest. A
    malformed registry is not: it is an operator mistake that should reach
    `main`'s `ValueError` handler rather than degrade to an empty registry
    with no signal something is wrong (issue #1062).
    """
    from continuum.gate import DEFAULT_GATE_CONFIG_PATH
    from continuum.reconcilers import (
        DEFAULT_RECONCILERS_PATH,
        ReconcilerConfigError,
        load_reconcilers,
    )
    from continuum.recovery.guidance import human_steps_for

    try:
        probes = load_reconcilers(Path(DEFAULT_RECONCILERS_PATH))
        probed: list[str] = list(probes)
    except ReconcilerConfigError:
        raise
    except Exception:
        probed = []
    gate_configured = Path(DEFAULT_GATE_CONFIG_PATH).exists()
    return human_steps_for(
        decision,
        run_id=run_id,
        probed_types=probed,
        gate_configured=gate_configured,
    )


def _constraint_pins_block(decision: Any) -> dict[str, Any]:
    """Build the constraint_pins JSON block for resume and validate.

    Read-only display over reconstruction accounting (issue #419). Uses the
    already projected state and the rendered recovery context, never
    re-deriving pins. Fail closed on accounting errors by returning an
    empty block rather than crashing the read-only command.
    """
    try:
        from continuum.checkpoint.context import build_recovery_context
        from continuum.state.semantic import constraint_pins_payload

        state = decision.state
        ctx = build_recovery_context(state)
        rendered = ctx.render()
        return constraint_pins_payload(state, rendered)
    except Exception:
        return {"pins": {}, "flagged": [], "grace_seconds": None}


def _constraint_pins_text(block: dict[str, Any]) -> str | None:
    """Render flagged pins prominently for CLI text output.

    Uses the [!!] marker so the TTY colouriser can highlight it, while
    piped output stays byte-identical modulo colour codes.
    """
    flagged = block.get("flagged", [])
    pins = block.get("pins", {})
    if not flagged:
        return None
    lines = ["CONSTRAINT PINS: flagged pins require attention"]
    for pin_id in sorted(flagged):
        info = pins.get(pin_id, {}) if isinstance(pins, dict) else {}
        status = info.get("status", "unknown")
        prefix = info.get("sha256_prefix", "????????")
        flag = info.get("flag")
        suffix = f" -- {flag}" if flag else ""
        lines.append(f"  [!!] {pin_id}:{prefix} {status}{suffix}")
    return "\n".join(lines)


def _precondition_refusal_text(rationale: dict[str, Any], run_id: str) -> str:
    """Render a precondition refusal for CLI text output (issue #409).

    Delegates to the shared gate renderer so the refusal a human sees and the
    rationale stored in the lineage event stay in lockstep. The [!!] marker
    lets the TTY colouriser highlight the block while piped output stays
    byte-identical modulo colour codes.
    """
    try:
        from continuum.recovery.gate import render_refusal_text

        return render_refusal_text(rationale, run_id=run_id)
    except Exception:
        return f"[!!] {rationale.get('edit_type', 'edit')} refused for run {run_id}: {rationale}"


def _precondition_preserved_line(
    summary: dict[str, Any], carry_set: set[str], anchor: int, edit_type: str
) -> str:
    """One-liner preserved and carried-forward summary from a lineage event."""
    try:
        from continuum.recovery.gate import render_preserved_summary

        return render_preserved_summary(summary, carry_set, anchor=anchor, edit_type=edit_type)  # type: ignore[arg-type]
    except Exception:
        carried = ", ".join(sorted(carry_set)) if carry_set else "none"
        return f"{edit_type} preserved preconditions: carried forward: {carried} at anchor {anchor}"


def cmd_validate(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Assess a run without touching it. Exit code carries the verdict."""
    decision = RecoveryEngine(storage, strict_unknown=not args.tolerate_unknown).assess(
        args.run_id,
        current_environment=_environment(args, args.run_id),
        expected_model=args.model,
    )
    if getattr(args, "dashboard", False):
        out.write(render_dashboard(decision) + "\n")
        out.flush()
        return exit_code_for(decision.mode)
    steps = _human_steps(decision, args.run_id)
    constraint_pins = _constraint_pins_block(decision)
    pins_text = _constraint_pins_text(constraint_pins)
    if steps:
        text = (
            decision.render()
            + "\n\nNext steps:\n"
            + "\n".join(f"  {i}. {t}" for i, t in enumerate(steps, 1))
        )
    else:
        text = decision.render()
    if pins_text:
        text += "\n\n" + pins_text
    liveness = _liveness_advisory(storage, args.run_id)
    text += "\n\n" + _liveness_text(liveness)
    payload = {
        "run_id": decision.run_id,
        "mode": decision.mode.value,
        "safe": decision.safe,
        "contract": decision.contract.model_dump(mode="json"),
        "rationale": list(decision.rationale),
        "repairs": [s.action_name for s in decision.plan.steps],
        "human_steps": steps,
        "constraint_pins": constraint_pins,
        "liveness": liveness,
    }
    # Advisory health is intentionally not part of the payload above; use
    # dedicated health command or resume advisory key for the score.
    _emit(
        payload,
        text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return exit_code_for(decision.mode)


def _parse_duration(value: str) -> int:
    """Parse duration like "30m", "1h", "10s" or plain seconds into int seconds."""
    if isinstance(value, int):
        return int(value)
    s = str(value).strip()
    if s.isdigit():
        return int(s)
    # Support suffixes
    suffixes = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    if s and s[-1].lower() in suffixes:
        num = s[:-1].strip()
        if num.replace(".", "", 1).isdigit():
            return int(float(num) * suffixes[s[-1].lower()])
    raise ValueError(f"invalid duration {value!r}, expected e.g. 30m, 1h, 3600 or 10s")


def cmd_watch(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Watch a run for liveness breach, optionally notify via webhook.

    Read-only unless a breach is detected, in which case it appends
    LIVENESS_SILENCE_DETECTED (hash-chained) and, on recovery, LIVENESS_RECOVERED.
    Webhook delivery is fail-open, like every notification path.
    """
    run_id = args.run_id
    # Check run exists
    try:
        storage.get_run(run_id)
    except Exception as exc:
        print(f"error: {exc}", file=err)
        return 2
    # Determine threshold
    max_silence = getattr(args, "max_silence", None)
    override_threshold = None
    if max_silence is not None:
        try:
            override_threshold = _parse_duration(max_silence)
        except Exception as exc:
            print(f"error: --max-silence: {exc}", file=err)
            return 1
    # Compute advisory with injected clock (now)
    try:
        from continuum.recovery.health import CadenceContract, advisory_for_storage

        # Use override if provided, else load contract
        if override_threshold is not None:
            # Empty scopes so the explicit operator value wins: otherwise the
            # default otherwise scope (3600s) would silently override the flag (#670).
            contract = CadenceContract(max_silence_seconds=override_threshold, phase_scopes={})
            # We need to compute advisory manually with override
            from datetime import UTC, datetime

            from continuum.recovery.health import _has_open_claim, _last_event_ts, evaluate

            last_ts = _last_event_ts(storage, run_id)
            has_claim = _has_open_claim(storage, run_id)
            now = datetime.now(UTC)
            result = evaluate(now, last_ts, contract=contract, has_open_claim=has_claim)
            advisory = {
                "breached": result.breached,
                "silence_seconds": result.silence_seconds,
                "threshold_seconds": result.threshold_seconds,
                "phase": result.phase,
                "has_open_claim": has_claim,
                "last_event_ts": result.last_event_ts.isoformat() if result.last_event_ts else None,
                "now": result.now.isoformat(),
            }
        else:
            advisory = advisory_for_storage(storage, run_id)
    except Exception as exc:
        print(f"error: liveness check failed: {exc}", file=err)
        return 1

    breached = bool(advisory.get("breached"))
    # Append liveness events as needed (mutating only on breach/recovery).
    # The episode scan walks the full history including the archived prefix
    # (read_all_events) so compaction cannot break the state machine: without
    # it, a compacted run whose DETECTED lives in the archive looks like it
    # never breached, minting a duplicate DETECTED for the same episode and
    # never minting LIVENESS_RECOVERED (issue #1072).
    try:
        try:
            events = storage.read_all_events(run_id)
        except Exception:
            events = storage.read_events(run_id)
        last_liveness = None
        for ev in reversed(events):
            if ev.type.value in ("LIVENESS_SILENCE_DETECTED", "LIVENESS_RECOVERED"):
                last_liveness = ev.type.value
                break
        if breached and last_liveness != "LIVENESS_SILENCE_DETECTED":
            # Append DETECTED
            from continuum.events import EventType

            storage.append_event(
                run_id,
                EventType.LIVENESS_SILENCE_DETECTED,
                {
                    "silence_seconds": advisory.get("silence_seconds"),
                    "threshold_seconds": advisory.get("threshold_seconds"),
                    "phase": advisory.get("phase"),
                },
            )
        elif not breached and last_liveness == "LIVENESS_SILENCE_DETECTED":
            from continuum.events import EventType

            storage.append_event(
                run_id,
                EventType.LIVENESS_RECOVERED,
                {"silence_seconds": advisory.get("silence_seconds")},
            )
    except Exception:
        # Fail-open on storage errors for liveness events, never block the check
        pass

    on_breach = getattr(args, "on_breach", "exit")
    webhook_url = getattr(args, "webhook_url", None)
    payload = {
        "run_id": run_id,
        "breached": breached,
        "liveness": advisory,
    }
    text = (
        _liveness_text(advisory)
        if breached
        else f"Liveness ok for {run_id}: {advisory.get('silence_seconds')}"
    )
    if breached and on_breach == "webhook" and webhook_url:
        from continuum.recovery.notify import post_webhook

        # Fail-open delivery, like dashboard token path
        if not post_webhook(webhook_url, payload):
            print("warning: webhook delivery failed", file=err)
    # Emit result
    _emit(
        payload,
        text,
        as_json=getattr(args, "json", False),
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    # Exit code: a breach proposes WAIT (never ROLLBACK, per #302), which is
    # its own code (20) so a script can tell "hold and retry" apart from
    # REQUEST_HUMAN; a clean read exits OK (issue #1170).
    if breached:
        return ExitCode.WAIT
    return ExitCode.OK


def cmd_health(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Advisory prefix-trust health check (issue #401). Read-only."""
    # Health is advisory only: it never moves mode, never gates, never changes
    # exit code. It reports the trust score for the projected prefix.
    run_id = getattr(args, "run_id", None)
    if not run_id:
        active = storage.get_active_run()
        if active is None:
            _emit(
                {
                    "advisory": {
                        "trust_score": 1.0,
                        "breakdown": {"role": 1.0, "goal": 1.0, "evidence": 1.0},
                    }
                },
                "No active run for health check.",
                as_json=args.json,
                stream=out,
                palette=getattr(args, "_palette", None),
            )
            return ExitCode.OK
        run_id = active.run_id
    try:
        from continuum.analysis.prefix_trust import trust_over_prefix

        state = storage.latest_version(run_id)
        if state is None:
            # Fall back to projecting the raw events when no version exists
            from continuum.state.semantic import project

            state = project(run_id, storage.read_events(run_id))
        advisory = trust_over_prefix(state)
    except Exception as exc:
        _emit(
            {"error": str(exc), "advisory": {"trust_score": 0.0, "breakdown": {}}},
            f"health check failed: {exc}",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK
    trajectory_payload = None
    trajectory_text = ""
    try:
        from continuum.analysis.trajectory_report import (
            health_maybe_generate_trajectory_report,
            render_trajectory_report,
        )

        trajectory_report = health_maybe_generate_trajectory_report(storage, run_id)
        if trajectory_report is not None:
            trajectory_payload = trajectory_report.model_dump(mode="json")
            trajectory_text = "\n" + "\n".join(render_trajectory_report(trajectory_report))
    except Exception:
        trajectory_payload = None
        trajectory_text = ""
    # Reviewer fatigue (issue #1411): advisory only, same rule as the score
    # above. A warning here never gates a resume, because blocking a fast
    # approval would deadlock the emergency operation that needed it; the
    # warning is what an operator reads, and the evidence stays in the log.
    fatigue_payload = None
    fatigue_text = ""
    try:
        from continuum.recovery.fatigue import advisory_text, fatigue_advisory

        fatigue_payload = fatigue_advisory(storage, run_id)
        rendered_fatigue = advisory_text(fatigue_payload)
        if rendered_fatigue:
            fatigue_text = "\n" + rendered_fatigue
    except Exception as exc:
        fatigue_payload = {"status": "unavailable", "error": str(exc)}
        fatigue_text = f"\nReviewer fatigue: unavailable ({exc})."
    payload = {"run_id": run_id, "advisory": advisory}
    if trajectory_payload is not None:
        payload["trajectory_report"] = trajectory_payload
    if fatigue_payload is not None:
        payload["reviewer_fatigue"] = fatigue_payload
    _emit(
        payload,
        f"trust_score: {advisory['trust_score']} "
        f"(role={advisory['breakdown']['role']} "
        f"goal={advisory['breakdown']['goal']} "
        f"evidence={advisory['breakdown']['evidence']})" + trajectory_text + fatigue_text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def _notify_blocked_run(
    storage: Storage,
    run_id: str,
    mode: str,
    payload: dict[str, Any],
    decision: Any,
    args: argparse.Namespace,
    err: Any,
) -> None:
    """Deliver blocked-run notifications per the webhook registry (issue #305).

    Never raises and never changes the caller's verdict: a malformed registry
    warns and skips, delivery outcomes print one line each, and every
    failure is already dead-lettered in the event log by ``notify_blocked``.
    """
    from continuum.recovery.webhooks import (
        DEFAULT_WEBHOOKS_PATH,
        WebhookConfigError,
        load_webhook_registry,
        notify_blocked,
    )

    config = Path(getattr(args, "webhooks_config", None) or DEFAULT_WEBHOOKS_PATH)
    try:
        registry = load_webhook_registry(config)
    except WebhookConfigError as exc:
        print(f"warning: {exc}; notification skipped", file=err)
        return
    if not registry.endpoints:
        return
    records = notify_blocked(
        storage, run_id, mode=mode, payload=payload, contract=decision.contract, registry=registry
    )
    for record in records:
        if record.status == "sent":
            print(f"notification sent: {record.url}", file=err)
        elif record.status == "failed":
            print(f"warning: {record.url}: {record.detail}", file=err)
        # A skipped record stays silent: dedup doing its job is not news.


def cmd_notify_test(args: argparse.Namespace, storage: None, out: Any, err: Any) -> int:
    """POST a test notification to every configured webhook endpoint (issue #305).

    A wiring probe, not a state transition: it bypasses dedup by design,
    writes nothing to the event log, and requires no run, so an operator can
    verify the registry, the network path, and the receiver's signature check
    without manufacturing a real blockage. Exits non-zero when any endpoint
    refuses, because a bell that cannot ring is the failure being probed for.
    """
    from continuum.recovery.notify import post_webhook
    from continuum.recovery.webhooks import (
        DEFAULT_WEBHOOKS_PATH,
        NOTIFY_TEST_EVENT,
        WebhookConfigError,
        load_webhook_registry,
    )

    config = Path(args.webhooks_config) if args.webhooks_config else Path(DEFAULT_WEBHOOKS_PATH)
    try:
        registry = load_webhook_registry(config)
    except WebhookConfigError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    if not registry.endpoints:
        print(
            f"error: no endpoints registered in {config}; "
            "see docs/guides/webhooks.md for the registry format",
            file=err,
        )
        return ExitCode.ERROR

    payload: dict[str, Any] = {"event": NOTIFY_TEST_EVENT}
    if args.run_id:
        payload["run_id"] = args.run_id
    if registry.dashboard_base_url and args.run_id:
        payload["dashboard_url"] = f"{registry.dashboard_base_url}/runs/{args.run_id}"

    failed = False
    for endpoint in registry.endpoints:
        if post_webhook(endpoint.url, payload, secret=endpoint.secret, timeout=endpoint.timeout):
            print(f"delivered: {endpoint.url}", file=out)
        else:
            failed = True
            print(f"failed: {endpoint.url}", file=err)
    if failed:
        print("one or more endpoints refused the test notification", file=err)
        return ExitCode.ERROR
    return ExitCode.OK


def cmd_policy_review(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Advisory per-action-type report over recovery history (issue #743).

    Aggregates repair attempts, human-gate outcomes, compaction survival and
    reconciliation outcomes by action type, for periodic maintainer review.
    Read-only, deterministic, live and archived history. The report is
    evidence for a human decision, never a policy engine: nothing here feeds
    ``plan_repairs`` or changes a recovery verdict, and a high human-required
    rate means the probes or the workflow deserve investigation - not a
    lower safety bar.
    """
    from continuum.recovery.policy_review import build_policy_review, render_policy_review

    run_id = getattr(args, "run_id", None)
    report = build_policy_review(storage, run_id)
    text = "\n".join(render_policy_review(report))
    _emit(report, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def _anchor_on_recovery(
    storage: Storage, run_id: str, decision: RecoveryDecision, err: Any
) -> None:
    """Record a recovery anchor after a non-RESUME verdict, best-effort.

    The anchor is the checkpoint a later ``continuum restore
    --to-recovery-anchor`` rolls back to: it marks the exact state the
    decision judged unsafe to continue from. A failure here must never change
    the verdict or its exit code, which is why it is swallowed and reported
    rather than raised - the decision above is already final, and the caller
    still has the repair plan and the exit code to act on.
    """
    rationale = "; ".join(decision.rationale) if decision.rationale else decision.mode.value
    try:
        anchor = CheckpointManager(storage).checkpoint_on_recovery(run_id, reason=rationale)
    except Exception as exc:  # noqa: BLE001 - the verdict is final; anchoring is durability
        print(f"warning: could not record a recovery anchor: {exc}", file=err)
        return
    print(
        f"Recovery anchor recorded: v{anchor.version} ({anchor.checkpoint_id}). "
        "Restore to it with: continuum restore "
        f"{run_id} --reason <why> --to-recovery-anchor",
        file=err,
    )


def _workload_provider_name(args: argparse.Namespace) -> str | None:
    """The workload identity provider an attest command should use.

    ``--spiffe`` is an operator request for the SPIFFE Workload API, so it must
    not fall back to ``CONTINUUM_WORKLOAD_PROVIDER``: a leftover 'fake' in the
    environment (from tests, a container, or CI) would silently swap the
    live-SVID check for the fake provider, which accepts its own hardcoded
    claim that anyone holding a signing key can self-assert.
    """
    provider_name = getattr(args, "workload_provider", None)
    if getattr(args, "spiffe", False):
        if provider_name and provider_name.lower() != "spiffe":
            raise ValueError(
                "--spiffe requires the SPIFFE provider, "
                f"but --workload-provider is {provider_name!r}"
            )
        return "spiffe"
    return provider_name


def cmd_resume(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Report how a run may resume.

    Read-only unless ``--repair`` is given, with one documented exception
    (issue #305): when the verdict is ``REQUEST_HUMAN`` and
    ``.continuum/webhooks.json`` subscribes an endpoint to that mode, the
    delivery outcome is appended to the event log as ``NOTIFICATION_SENT`` or
    ``NOTIFICATION_FAILED``. That append is an audit record, not state: the
    projection ignores it, so it cannot change this verdict or the exit code,
    and it fires only for a run that is already parked, never for one an agent
    is actively working. Dedup on ``(run_id, mode, contract hash)`` means it
    happens once per distinct verdict, even across processes.
    """
    run_id = args.run_id
    if not run_id:
        active = storage.get_active_run()
        if active is None:
            print(
                'No active run to resume. Start one with: continuum start <run_id> --goal "..."',
                file=err,
            )
            return 2
        run_id = active.run_id
    # Terminal runs have nothing to resume (#1197). Exit non-zero so
    # `continuum resume && ./start-agent.sh` cannot continue onto a closed run.
    run = storage.get_run(run_id)
    if run.status in (
        RunStatus.COMPLETED,
        RunStatus.ABORTED,
        RunStatus.FAILED,
        RunStatus.CRASHED,
    ):
        msg = f"Run {run_id} is terminal ({run.status.value}); nothing to resume."
        payload = {
            "run_id": run_id,
            "status": run.status.value,
            "error": "terminal_run",
            "message": msg,
            "safe": False,
        }
        # Machine JSON on stdout (same as every other resume _emit); text stays human-readable.
        _emit(payload, msg, as_json=args.json, stream=out)
        # UNSAFE (31): run exists but resuming is not safe (distinct from NOT_FOUND / 2).
        return ExitCode.UNSAFE

    if (
        getattr(args, "require_workload_identity", None)
        or getattr(args, "workload_provider", None)
        or getattr(args, "spiffe", False)
    ) and not getattr(args, "attest", None):
        raise ValueError(
            "--require-workload-identity, --workload-provider and --spiffe require --attest: "
            "an identity can only be evaluated against a signed attestation document"
        )

    if getattr(args, "attest", None):
        attest_file = Path(args.attest)
        if not attest_file.exists():
            msg = f"Attestation file not found: {args.attest}"
            payload = {"run_id": run_id, "mode": "request_human", "safe": False, "reason": msg}
            _emit(payload, msg, as_json=args.json, stream=out)
            return ExitCode.UNSAFE
        try:
            attest_doc = json.loads(attest_file.read_text(encoding="utf-8"))
        except Exception as exc:
            msg = f"Failed to parse attestation JSON: {exc}"
            payload = {"run_id": run_id, "mode": "request_human", "safe": False, "reason": msg}
            _emit(payload, msg, as_json=args.json, stream=out)
            return ExitCode.UNSAFE

        events = storage.read_events(run_id)
        # The attestation signs the head hash as stored, so a row tampered in
        # place (payload edited, hash column left alone) would still 'match'
        # the sealed value. Recompute the chain first and fail closed rather
        # than trusting the stored hash column (review of #745).
        integrity = storage.verify_events(run_id)
        if not integrity.ok:
            msg = (
                f"Event chain for run {run_id!r} no longer verifies "
                f"({len(integrity.violations)} violation(s)); the attestation cannot be "
                f"trusted. Run `continuum verify {run_id}` for the specific events."
            )
            payload = {"run_id": run_id, "mode": "request_human", "safe": False, "reason": msg}
            _emit(payload, msg, as_json=args.json, stream=out)
            return ExitCode.UNSAFE
        live_hash = events[-1].hash if events else None

        req_wid = getattr(args, "require_workload_identity", None)
        provider_name = _workload_provider_name(args)
        id_provider = None
        if provider_name:
            from continuum.security.workload_identity import resolve_workload_provider

            try:
                id_provider = resolve_workload_provider(provider_name)
            except Exception as exc:
                msg = f"Workload identity provider unavailable: {exc}"
                payload = {"run_id": run_id, "mode": "request_human", "safe": False, "reason": msg}
                _emit(payload, msg, as_json=args.json, stream=out)
                return ExitCode.UNSAFE

        attest_ok = verify_attestation(
            attest_doc,
            expected_chain_hash=live_hash,
            expected_workload_identity=req_wid,
            identity_provider=id_provider,
            require_workload_identity=bool(req_wid),
        )
        if not attest_ok:
            msg = (
                f"Attestation verification failed for run {run_id!r}: "
                f"workload identity mismatch, altered chain, or invalid signature."
            )
            payload = {
                "run_id": run_id,
                "mode": "request_human",
                "safe": False,
                "reason": msg,
            }
            _emit(payload, msg, as_json=args.json, stream=out)
            return ExitCode.UNSAFE

    engine = RecoveryEngine(storage, strict_unknown=not args.tolerate_unknown)
    decision = engine.assess(
        run_id,
        current_environment=_environment(args, run_id),
        expected_model=args.model,
    )

    # Family aggregation (#243): a parent may not RESUME while any child is
    # unsafe or blocked - the most cautious signal wins, house-style.
    from continuum.recovery.family import roll_up_children

    child_statuses, family_blocked = roll_up_children(storage, run_id)
    family_rationale = [
        f"child run {c.run_id} is {c.mode} (uncertain={c.uncertain_actions})"
        for c in child_statuses
        if not c.safe or c.mode != "resume"
    ]
    steps = _human_steps(decision, run_id)
    text = decision.render()
    if family_blocked and decision.mode.value == "resume":
        # House rule: the most cautious signal wins (#243). A clean parent
        # with an unsafe child is presented as request_human on every surface:
        # this text, the JSON payload and the exit code. The engine's per-run
        # verdict stays visible in the rationale, but it must not read as
        # permission to continue (issue #741).
        text = text.replace(
            "Recovery decision: RESUME", "Recovery decision: REQUEST_HUMAN"
        ).replace(
            "Next permitted action: continue",
            "Next permitted action: none (settle the children below first)",
        )
        text += "\n\nFAMILY BLOCKED: children of this run are not resumable.\n" + "\n".join(
            f"  !! {r}" for r in family_rationale
        )
    if steps:
        text += "\n\nNext steps:\n" + "\n".join(f"  {i}. {t}" for i, t in enumerate(steps, 1))

    # Informed retry (#265): prior-attempt account, derived from recovery-path
    # events already in the chain. Absent history means no section at all.
    if decision.informed_retry:
        from continuum.recovery.summary import render_informed_retry

        text += "\n\nWhat previous attempts changed (informed retry):\n" + "\n".join(
            f"  {line}" for line in render_informed_retry(decision.informed_retry)
        )

    # Version pinning drift (issue #241): informational only.
    drift_lines: list[str] = []
    if args.pinning:
        from continuum.pinning import latest_pinning, normalize_pinning
        from continuum.pinning import pinning_drift as compute_drift

        try:
            current = normalize_pinning(json.loads(args.pinning))
            # Full history, not the live tail: compaction archives the
            # pre-anchor prefix, and every ACTION_RECORDED carrying a pinning
            # lives in it, so the live tail folds to {} and every key would
            # read as newly pinned (issue #1126). The anchor marker that
            # remains carries only anchored_through/version.
            recorded = latest_pinning(storage.read_all_events(run_id))
            drift_lines = compute_drift(recorded, current)
            if drift_lines:
                text += "\n\nPinning drift (informational):\n" + "\n".join(
                    f"  - {line}" for line in drift_lines
                )
        except ValueError as exc:
            print(f"error: --pinning: {exc}", file=err)
            return ExitCode.ERROR

    # The same house rule, as a mode: what the exit code and the JSON report.
    # Following the engine's per-run mode here let `resume "$PARENT" &&
    # ./start-agent.sh` exit 0 onto a family holding an unreconciled side
    # effect, breaking the only-a-verified-safe-run-exits-0 contract
    # (issue #741).
    effective_mode = (
        RecoveryMode.REQUEST_HUMAN
        if (family_blocked and decision.mode is RecoveryMode.RESUME)
        else decision.mode
    )
    presented_mode = effective_mode.value
    presented_safe = decision.safe and effective_mode is decision.mode
    # Advisory prefix-trust (issue #401): deterministic, read-only, never gates.
    try:
        from continuum.analysis.prefix_trust import trust_over_prefix

        advisory = trust_over_prefix(decision.state)
    except Exception:
        advisory = {"trust_score": 1.0, "breakdown": {"role": 1.0, "goal": 1.0, "evidence": 1.0}}
    constraint_pins = _constraint_pins_block(decision)
    pins_text = _constraint_pins_text(constraint_pins)
    if pins_text:
        text += "\n\n" + pins_text
    liveness = _liveness_advisory(storage, run_id)
    text += "\n\n" + _liveness_text(liveness)
    payload = {
        "run_id": decision.run_id,
        "goal": storage.get_run(run_id).goal,
        "mode": presented_mode,
        "safe": presented_safe,
        "next_allowed_action": decision.next_allowed_action,
        "human_steps": steps,
        "family_rationale": family_rationale,
        "children": [c.__dict__ for c in child_statuses],
        "pinning_drift": drift_lines,
        "informed_retry": decision.informed_retry,
        "attempt_lessons": [
            lesson.model_dump(mode="json") for lesson in decision.state.attempt_lessons
        ],
        "contract": decision.contract.model_dump(mode="json"),
        "repairs": [s.action_name for s in decision.plan.steps],
        "progress": {
            "completed": decision.state.progress.completed,
            "pending": decision.state.progress.pending,
            "failed": decision.state.progress.failed,
        },
        "advisory": advisory,
        "constraint_pins": constraint_pins,
        "liveness": liveness,
    }
    _emit(
        payload,
        text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )

    # The bell next to the HITL door (issue #305): a blocked run pushes its
    # verdict to the operator's webhook endpoints so nobody has to poll to
    # learn a run is parked. Opt-in via .continuum/webhooks.json; dedup on
    # (run_id, mode, contract hash) keeps a cron re-running resume from
    # spamming, and delivery failure is dead-lettered, never raised - the
    # verdict above is already final.
    if presented_mode == RecoveryMode.REQUEST_HUMAN.value:
        from continuum.recovery.webhooks import EVENT_REQUIRES_REVIEW

        _notify_blocked_run(storage, run_id, presented_mode, payload, decision, args, err)
        # A run parked on self-certified state is a distinct signal from a
        # plain human gate, and the requires_review filter exists to carry it
        # (issue #1180). RecoveryMode has no such member by design: the mode
        # is derived from the validation report, which is the only place that
        # knows a component was downgraded for a self-certified origin.
        if any(
            entry.status is StateStatus.REQUIRES_REVIEW
            for entry in decision.validation.report.statuses
        ):
            _notify_blocked_run(
                storage,
                run_id,
                EVENT_REQUIRES_REVIEW,
                {**payload, "mode": EVENT_REQUIRES_REVIEW},
                decision,
                args,
                err,
            )

    if effective_mode is not RecoveryMode.RESUME and not args.repair:
        print(
            "\nRun with --repair to record the repair plan, or resolve the items above first.",
            file=err,
        )

    # Recovery anchors (#1097): when the caller acts on a non-RESUME verdict,
    # pin the pre-failure state as a rollback point. This is the wiring
    # ARCHITECTURE_EVOLUTION.md 15.5 calls out as a small, well-isolated
    # change: the write lives here in the acting caller, never in
    # `RecoveryEngine.assess`, which stays read-only (judging is separate from
    # acting). The anchor precedes the RECOVERY_STARTED event below so it
    # captures the state the verdict judged, not the state after this repair's
    # bookkeeping landed in the log. Without --repair `resume` stays read-only
    # (test_resume_without_repair_is_still_read_only), since a plain resume is
    # an inquiry a caller may repeat while polling.
    if args.repair and decision.mode is not RecoveryMode.RESUME:
        _anchor_on_recovery(storage, run_id, decision, err)

    if args.repair and decision.plan:
        storage.append_event(
            run_id,
            EventType.RECOVERY_STARTED,
            {
                "mode": decision.mode.value,
                "plan": [step.model_dump() for step in decision.plan.steps],
            },
        )
        # Structured attempt memory (issue #313): one lesson per repair, deterministic.
        try:
            from continuum.recovery.summary import record_attempt_lesson

            record_attempt_lesson(storage, run_id, decision)
        except Exception:
            pass
        print(
            f"\nRepair plan recorded ({len(decision.plan.steps)} step(s)). "
            f"Rerun resume to confirm progress.",
            file=err,
        )

    return exit_code_for(effective_mode)


def cmd_confirm(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Confirm an externally-driven run's self-reported state so it may resume.

    Appends a REVIEW_CONFIRMED event (sourced from Origin.HUMAN) which clears the
    REQUIRES_REVIEW that self_certified goal/progress would otherwise force, then
    re-assesses the run. This is the escape hatch for MCP/agent-reported runs
    that would otherwise be stuck at request_human with no way to proceed. See
    issue #35. With --scope, only the named components are cleared (issue #394).
    """
    scope = getattr(args, "scope", None)
    components = [c.lower() for c in scope] if scope else ["goal", "progress"]
    # Validate scope explicitly so a typo fails closed rather than being ignored.
    allowed = {"goal", "progress", "pin", "constraints"}
    for _c in components:
        if _c not in allowed:
            print(f"error: --scope must be one of {sorted(allowed)}; got {scope!r}", file=err)
            return ExitCode.ERROR
    confirm_payload: dict[str, Any] = {"components": components}
    # Stamp the registry digests the confirmation covers, so a later predicate
    # edit cannot be masked by this confirmation. Unreadable or missing
    # registry: stamp nothing and confirm as before.
    try:
        from continuum.security.constraints import load_constraints_or_none

        _reg = load_constraints_or_none(asserted_by=Origin.DETERMINISTIC)
        if _reg is not None:
            confirm_payload["registry_digest"] = _reg.digest
            confirm_payload["predicate_digests"] = {s.id: s.digest for s in _reg.hard()}
    except Exception:
        pass
    storage.append_event(
        args.run_id,
        EventType.REVIEW_CONFIRMED,
        confirm_payload,
        source=Origin.HUMAN,
    )

    engine = RecoveryEngine(storage, strict_unknown=not args.tolerate_unknown)
    decision = engine.assess(
        args.run_id,
        current_environment=_environment(args, args.run_id),
        expected_model=args.model,
    )

    payload = {
        "run_id": decision.run_id,
        "mode": decision.mode.value,
        "safe": decision.safe,
        "next_allowed_action": decision.next_allowed_action,
    }
    _emit(
        payload,
        decision.render(),
        as_json=getattr(args, "json", False),
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    print("\nRun `continuum resume` to continue.", file=err)
    return exit_code_for(decision.mode)


def cmd_review(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Deferred review queue and priority batching for confirmations (issue #1410).

    Lists ranked pending reviews, bulk-approves low-risk parked items,
    or clears individual review items.
    """
    from continuum.recovery.escalation import load_escalation_policy
    from continuum.recovery.review_queue import ReviewQueue

    storage.get_run(args.run_id)  # raises RunNotFound -> ExitCode.NOT_FOUND

    policy_path = Path(args.policy) if getattr(args, "policy", None) else None
    policy = load_escalation_policy(policy_path)
    queue = ReviewQueue(storage, policy=policy)

    approve_id = getattr(args, "approve", None)
    revoke_id = getattr(args, "revoke", None)
    approve_low_risk = getattr(args, "approve_low_risk", False)
    reviewer = getattr(args, "reviewer", None) or "operator"
    reason = getattr(args, "reason", None)

    action_count = sum(bool(x) for x in (approve_id, revoke_id, approve_low_risk))
    if action_count > 1:
        print("error: --approve, --revoke, and --approve-low-risk are mutually exclusive", file=err)
        return ExitCode.ERROR

    if revoke_id:
        item = queue.get_item(args.run_id, revoke_id)
        if item is None:
            print(f"error: review item {revoke_id!r} not found for run {args.run_id!r}", file=err)
            return ExitCode.NOT_FOUND
        if item.status == "revoked":
            print(
                f"error: review item {revoke_id!r} is already revoked for run {args.run_id!r}",
                file=err,
            )
            return ExitCode.ERROR
        revoked = queue.revoke(args.run_id, revoke_id, revoker=reviewer, reason=reason)
        payload = {
            "run_id": args.run_id,
            "review_id": revoke_id,
            "status": "revoked",
            "revoked_by": reviewer,
            "reason": reason or "revoked via review queue",
            "item": revoked.to_dict(),
        }
        text = f"Revoked review item '{revoke_id}' for run '{args.run_id}' (reviewer: {reviewer})."
        _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
        return ExitCode.OK

    if approve_id:
        item = queue.get_item(args.run_id, approve_id)
        if item is None:
            print(f"error: review item {approve_id!r} not found for run {args.run_id!r}", file=err)
            return ExitCode.NOT_FOUND
        if not item.is_pending:
            print(
                f"error: review item {approve_id!r} is already {item.status}, "
                f"nothing to approve for run {args.run_id!r}",
                file=err,
            )
            return ExitCode.ERROR
        approved = queue.approve(args.run_id, approve_id, reviewer=reviewer)
        payload = {
            "run_id": args.run_id,
            "review_id": approve_id,
            "status": "approved",
            "approved_by": reviewer,
            "item": approved.to_dict(),
        }
        text = (
            f"Approved review item '{approve_id}' for run '{args.run_id}' (reviewer: {reviewer})."
        )
        _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
        return ExitCode.OK

    if approve_low_risk:
        threshold = getattr(args, "threshold", None)
        effective_threshold = (
            threshold if threshold is not None else float(policy.get("blast_radius_threshold", 0.8))
        )
        approved_items = queue.approve_low_risk(args.run_id, max_risk=threshold, reviewer=reviewer)
        payload = {
            "run_id": args.run_id,
            "approved_count": len(approved_items),
            "threshold": effective_threshold,
            "items": [it.to_dict() for it in approved_items],
        }
        if approved_items:
            ids_str = ", ".join(it.review_id for it in approved_items)
            text = (
                f"Approved {len(approved_items)} low-risk review items for run '{args.run_id}' "
                f"(threshold <= {effective_threshold:.2f}): {ids_str}"
            )
        else:
            text = (
                f"No pending low-risk review items to approve for run '{args.run_id}' "
                f"(threshold <= {effective_threshold:.2f})."
            )
        _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
        return ExitCode.OK

    # Default: display ranked table of pending reviews with risk scores
    pending = queue.list_pending(args.run_id)
    payload = {
        "run_id": args.run_id,
        "pending_count": len(pending),
        "immediate_count": sum(1 for it in pending if it.immediate),
        "parked_count": sum(1 for it in pending if not it.immediate),
        "items": [it.to_dict() for it in pending],
    }

    if not pending:
        text = f"No pending reviews for run '{args.run_id}'."
    else:
        lines = [
            f"Pending reviews for run '{args.run_id}' ({len(pending)} item{'s' if len(pending) != 1 else ''}):",
            "",
            f"{'ID':<36} {'ACTION':<15} {'RISK':<6} {'TYPE':<10} {'DEPTH':<6} {'STATUS':<8} {'CREATED'}",
            f"{'-' * 36} {'-' * 15} {'-' * 6} {'-' * 10} {'-' * 6} {'-' * 8} {'-' * 20}",
        ]
        for it in pending:
            item_type = "immediate" if it.immediate else "parked"
            created_str = (
                it.created_at.strftime("%Y-%m-%d %H:%M:%S")
                if isinstance(it.created_at, datetime)
                else str(it.created_at)[:19]
            )
            disp_id = it.review_id
            lines.append(
                f"{disp_id:<36} {it.action_type:<15} {it.risk_score:<6.2f} {item_type:<10} "
                f"{it.dependency_depth:<6} {it.status:<8} {created_str}"
            )
        text = "\n".join(lines)

    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_budget(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Report retry-budget usage per action type (issue #240), per
    authorization (issue #413), and per dependency (issue #1460). Read-only."""
    from continuum.budgets import (
        DEFAULT_BUDGETS_PATH,
        DEPENDENCY_BUDGETS_KEY,
        attempts_for_type,
        evaluate_budget,
        get_remaining,
        load_budgets,
        max_attempts_for_dependency,
    )
    from continuum.recovery.ledger import (
        HUMAN_REQUIRED,
        FileLedgerBackend,
        LedgerEntryKind,
        RecoveryLedger,
        resolve_scope,
    )

    storage.get_run(args.run_id)
    try:
        raw = load_budgets(Path(args.config) if args.config else Path(DEFAULT_BUDGETS_PATH))
    except Exception as exc:
        print(f"error: budget registry invalid: {exc}", file=err)
        return ExitCode.ERROR

    # Archive-aware (issue #734): compaction moves attempts into the archive,
    # so a live-tail-only count understates attempts and overstates remaining
    # after every compaction.
    events = storage.read_all_events(args.run_id)
    types_seen = sorted(
        {
            e.payload.get("action", {}).get("action_type")
            for e in events
            if e.type is EventType.ACTION_RECORDED and isinstance(e.payload.get("action"), dict)
        }
        | set((raw.get("action_types") or {}).keys())
    )
    rows: list[dict[str, Any]] = []
    for action_type in types_seen:
        used = attempts_for_type(events, action_type)
        allowed, _, maximum = evaluate_budget(raw, action_type, 0)
        remaining = max(0, maximum - used)
        rows.append(
            {
                "action_type": action_type,
                "attempts": used,
                "max_attempts": maximum,
                "remaining": remaining,
                "exhausted": remaining == 0,
            }
        )
    # Authorization-bound budgets (issue #413): per (action_type, authorization_id)
    # counters that survive fresh-key rotation. Visible here so a settlement's
    # drawdown is observable without reading the raw JSON.
    auth_rows: list[dict[str, Any]] = []
    auth_section = raw.get("authorization_bound")
    if isinstance(auth_section, dict):
        for atype, by_auth in sorted(auth_section.items()):
            if not isinstance(by_auth, dict):
                continue
            for auth_id, entry in sorted(by_auth.items()):
                if not isinstance(entry, dict):
                    continue
                counter = int(entry.get("counter", 0))
                max_attempts = int(entry.get("max_attempts", 0))
                rem = get_remaining(raw, atype, auth_id)
                remaining = rem if rem is not None else max(0, max_attempts - counter)
                auth_rows.append(
                    {
                        "action_type": atype,
                        "authorization_id": auth_id,
                        "counter": counter,
                        "max_attempts": max_attempts,
                        "remaining": remaining,
                        "exhausted": remaining == 0,
                    }
                )

    # Per-dependency recovery budgets (issue #1428, #1460): read from recovery ledger
    # and dependency_budgets section in budgets.json.
    ledger_instance: RecoveryLedger | None = None
    ledger_entries: list[Any] = []
    ledger_dir = getattr(args, "ledger_dir", None)
    if not ledger_dir:
        ledger_dir = os.environ.get("CONTINUUM_LEDGER_DIR")
    if ledger_dir:
        try:
            ledger_instance = RecoveryLedger(FileLedgerBackend(str(ledger_dir)))
            ledger_entries = ledger_instance.entries(args.run_id)
        except Exception as exc:
            ledger_entries = []
            print(f"warning: recovery ledger unreadable: {exc}", file=err)
    else:
        candidates: list[Path] = []
        if getattr(args, "config", None):
            cfg_parent = Path(args.config).resolve().parent
            candidates.extend([cfg_parent / "ledger", cfg_parent])
        candidates.extend([Path(".continuum/ledger"), Path(".continuum")])
        if hasattr(storage, "storage_dir"):
            candidates.extend([storage.storage_dir / "ledger", storage.storage_dir])
        seen: set[Path] = set()
        for cand in candidates:
            try:
                resolved = cand.resolve()
            except Exception:
                resolved = cand
            if resolved in seen:
                continue
            seen.add(resolved)
            if not cand.is_dir():
                continue
            backend = FileLedgerBackend(str(cand))
            try:
                entries = backend.load(args.run_id)
                if entries:
                    ledger_instance = RecoveryLedger(backend)
                    ledger_entries = ledger_instance.entries(args.run_id)
                    break
            except Exception as exc:
                ledger_entries = []
                print(f"warning: recovery ledger unreadable: {exc}", file=err)
                break

    dep_candidates: set[str] = set()
    dep_section = raw.get(DEPENDENCY_BUDGETS_KEY)
    if isinstance(dep_section, dict):
        for k in dep_section:
            norm = resolve_scope(k)
            if norm is not None:
                dep_candidates.add(norm)

    for e in events:
        if e.type is EventType.DEPENDENCY_DECLARED and isinstance(e.payload, dict):
            res = e.payload.get("resource") or e.payload.get("dependency")
            norm = resolve_scope(res)
            if norm is not None:
                dep_candidates.add(norm)
        elif e.type is EventType.ACTION_RECORDED and isinstance(e.payload, dict):
            act = e.payload.get("action")
            if isinstance(act, dict):
                norm = resolve_scope(act.get("dep_scope"))
                if norm is not None:
                    dep_candidates.add(norm)

    for le in ledger_entries:
        norm = resolve_scope(le.scope) or resolve_scope(getattr(le, "dependency", None))
        if norm is not None:
            dep_candidates.add(norm)
        if (
            le.kind == LedgerEntryKind.GATE.value
            and le.gate
            and le.gate.startswith("human_required:")
        ):
            norm_gate = resolve_scope(le.gate.split(":", 1)[1])
            if norm_gate is not None:
                dep_candidates.add(norm_gate)

    dep_rows: list[dict[str, Any]] = []
    for dep in sorted(dep_candidates):
        used = sum(
            1
            for le in ledger_entries
            if le.kind == LedgerEntryKind.ATTEMPT.value
            and (
                resolve_scope(le.scope) == dep
                or resolve_scope(getattr(le, "dependency", None)) == dep
            )
        )
        ceiling = max_attempts_for_dependency(raw, dep)
        escalated = any(
            le.kind == LedgerEntryKind.GATE.value
            and (
                (le.gate == HUMAN_REQUIRED and (le.scope is None or resolve_scope(le.scope) == dep))
                or le.gate == f"human_required:{dep}"
            )
            for le in ledger_entries
        )
        dep_remaining: int | None
        if ceiling is not None:
            dep_remaining = 0 if escalated else max(0, ceiling - used)
            exhausted = dep_remaining == 0
        else:
            dep_remaining = None
            exhausted = escalated
        dep_rows.append(
            {
                "dependency": dep,
                "attempts": used,
                "max_attempts": ceiling,
                "remaining": dep_remaining,
                "exhausted": exhausted,
            }
        )

    payload: dict[str, Any] = {"run_id": args.run_id, "budgets": rows}
    if auth_rows:
        payload["authorization_budgets"] = auth_rows
    if dep_rows:
        payload["dependency_budgets"] = dep_rows
    lines = [f"{'ACTION TYPE':<28} {'ATTEMPTS':>8} {'MAX':>4} {'REMAINING':>10}"]
    for r in rows:
        lines.append(
            f"{r['action_type']:<28} {r['attempts']:>8} {r['max_attempts']:>4} {r['remaining']:>10}"
        )
    if auth_rows:
        lines.append("")
        lines.append(f"{'AUTHORIZATION':<48} {'COUNT':>5} {'MAX':>4} {'REMAINING':>10}")
        for r in auth_rows:
            label = f"{r['action_type']}/{r['authorization_id'][:12]}..."
            lines.append(
                f"{label:<48} {r['counter']:>5} {r['max_attempts']:>4} {r['remaining']:>10}"
            )
    if dep_rows:
        lines.append("")
        lines.append(
            f"{'DEPENDENCY':<36} {'ATTEMPTS':>8} {'MAX':>5} {'REMAINING':>10} {'EXHAUSTED':>9}"
        )
        for r in dep_rows:
            max_str = str(r["max_attempts"]) if r["max_attempts"] is not None else "-"
            rem_str = str(r["remaining"]) if r["remaining"] is not None else "-"
            exhausted_str = "yes" if r["exhausted"] else "no"
            lines.append(
                f"{r['dependency']:<36} {r['attempts']:>8} {max_str:>5} "
                f"{rem_str:>10} {exhausted_str:>9}"
            )
    _emit(
        payload,
        "\n".join(lines) or "No budgets configured.",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_tree(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show a parent run and its children with recovery states (issue #243).

    ``--limit`` truncates the child list for display only (issue #321). The
    family safety roll-up behind ``resume`` reads every child regardless, so a
    truncated tree can never make a blocked family look resumable; the count of
    what was hidden is printed and carried in the JSON so a reader can tell the
    difference between "no more children" and "not shown".
    """
    from continuum.recovery.family import children_of

    limit = getattr(args, "limit", None)
    if limit is not None and limit < 1:
        # Refuse rather than clamp: --limit 0 would print a childless-looking
        # tree for a family that has children, which is the one reading this
        # command must never produce.
        print(f"--limit must be 1 or more (got {limit})", file=err)
        return ExitCode.ERROR

    parent_id = args.run_id
    storage.get_run(parent_id)
    engine = RecoveryEngine(storage)
    lines: list[str] = []
    try:
        parent_decision = engine.assess(parent_id)
        lines.append(
            f"{parent_id}  [{parent_decision.mode.value}, safe={parent_decision.safe}]"
            f"  {storage.get_run(parent_id).goal[:50]}"
        )
    except Exception as exc:
        lines.append(f"{parent_id}  [assess error: {exc}]")

    children = children_of(storage, parent_id)
    shown = children if limit is None else children[:limit]
    hidden = len(children) - len(shown)
    if not children:
        lines.append("  (no children)")
    for child in shown:
        fork_mark = "[fork] " if str(child.metadata.get("fork", "")) == "true" else ""
        try:
            d = engine.assess(child.run_id)
            mark = "ok " if d.safe else "!! "
            lines.append(
                f"  {mark}{fork_mark}{child.run_id}  [{d.mode.value}, "
                f"uncertain={len(d.uncertain_actions)}]  {(child.goal[:41] + '...' if len(child.goal) > 44 else child.goal)}"
            )
        except Exception as exc:
            lines.append(f"  !! {fork_mark}{child.run_id}  [assess error: {exc}]")
    if hidden:
        lines.append(
            f"  ... {hidden} of {len(children)} children hidden by --limit {limit}; "
            "run without it to see the whole family"
        )
    a2a = [
        (c.run_id, c.metadata.get("a2a_task_id")) for c in shown if c.metadata.get("a2a_task_id")
    ]
    for rid, task in a2a:
        lines.append(f"  a2a: {rid} -> {task}")
    _emit(
        {
            "parent": args.run_id,
            "children": [{"run_id": c.run_id, "status": c.status.value} for c in shown],
            "children_total": len(children),
            "children_hidden": hidden,
        },
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_compact(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Archive the pre-anchor prefix of a run's event log (issue #239). Mutates."""
    storage.get_run(args.run_id)
    if not getattr(storage, "supports_compaction", False):
        # Capability flag, not a caught NotImplementedError: a clear refusal
        # beats a traceback from an engine that never had an archive table.
        print(
            f"this storage engine ({type(storage).__name__}) does not support "
            "compaction; it maintains no events_archive table",
            file=err,
        )
        return ExitCode.ERROR
    if not args.force:
        print(
            "compact archives the pre-anchor event prefix and appends an "
            "EVENT_LOG_ANCHORED marker to the live chain. Re-run with --force "
            "to apply.",
            file=err,
        )
        return ExitCode.ERROR
    report = storage.compact_run(args.run_id, environment=_environment(args, args.run_id))
    payload = {"run_id": args.run_id, **report}
    _emit(
        payload,
        f"Archived {report['archived']} event(s); the live log now starts at the anchor.",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_complete(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Close a run as done, from the keyboard (the maintainer's escape hatch).

    Appends REVIEW_CONFIRMED plus RUN_COMPLETED (both Origin.HUMAN, so they
    clear self-certification gates). The RUN_COMPLETED append also flips the
    run row to COMPLETED in the same transaction
    (``SQLiteStorage._complete_run``), and the resume pointer is unlinked only
    after that transaction commits. The clear is a filesystem unlink, not a
    statement in the transaction, and it is idempotent, so a close that fails
    to commit cannot have taken the still-active run's banner down with it.
    Either way a closed run stops being ``get_active_run``'s answer and
    stops hijacking fresh sessions' resume banner no matter who appended it -
    the CLI, the dashboard button, the TUI, or the ``continuum_complete_run``
    MCP tool an agent uses to close its own run.
    """
    run = storage.get_run(args.run_id)  # raises RunNotFound -> NOT_FOUND
    if run.status is RunStatus.COMPLETED:
        clear_resume_pointer(args.run_id)
        _emit(
            {
                "run_id": args.run_id,
                "status": run.status.value,
                "summary": args.summary or "",
                "already_completed": True,
            },
            f"Run {args.run_id} is already completed.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    # The REVIEW_CONFIRMED + RUN_COMPLETED pair, the row flip, and the
    # instant-resume cleanup are shared with the TUI and the dashboard HITL
    # button (issue #1153): one helper, so the three surfaces cannot drift
    # apart and a run closed from any of them stops hijacking the next
    # session's resume.
    completed = close_run(storage, args.run_id, closed_by="cli", summary=args.summary or "")
    payload = {
        "run_id": args.run_id,
        "status": completed.status.value,
        "summary": args.summary or "",
    }
    _emit(
        payload,
        f"Run {args.run_id} completed.",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_fork(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Approve a divergent continuation of a run (issue #259, rendered in #409).

    The third outcome of replay-or-fork: when the gate surfaces fork
    candidates on an unclaimed call, this records the human decision to
    branch rather than block. Writes RUN_FORKED to the parent log
    (Origin.HUMAN) and creates the linked child run. Refusals render the
    named sequence numbers and reconcile hints and exit non-zero per the
    house contract; success renders the preserved and carried-forward
    one-liner from the lineage event.
    """
    from continuum.recovery.fork import approve_fork
    from continuum.recovery.gate import EditPreconditionError

    storage.get_run(args.run_id)  # raises RunNotFound -> NOT_FOUND by the dispatcher
    carry_forward = list(getattr(args, "carry_forward", None) or [])
    try:
        child = approve_fork(
            storage,
            args.run_id,
            reason=args.reason or "",
            child_run_id=args.child,
            carry_forward=carry_forward,
        )
    except EditPreconditionError as exc:
        rationale: dict[str, Any] = dict(exc.rationale)
        refusal_text = _precondition_refusal_text(rationale, args.run_id)
        refusal_payload: dict[str, Any] = {
            "run_id": args.run_id,
            "edit_type": exc.edit_type,
            "refused": True,
            "rationale": rationale,
            "error": str(exc),
        }
        _emit(
            refusal_payload,
            refusal_text,
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.ERROR
    except ValueError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    lineage_payload: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    carry_set: set[str] = set(carry_forward)
    anchor = 0
    try:
        events = storage.read_events(args.run_id)
        lineage = [e for e in events if e.type is EventType.RUN_FORKED]
        if lineage:
            last = lineage[-1]
            lineage_payload = dict(last.payload)
            summary = dict(lineage_payload.get("preconditions", {}) or {})
            carry_set = set(lineage_payload.get("carry_forward", []) or carry_forward)
            anchor = int(
                lineage_payload.get(
                    "divergence_sequence", lineage_payload.get("anchor_sequence", 0)
                )
                or 0
            )
    except Exception:
        pass
    preserved_line = _precondition_preserved_line(summary, carry_set, anchor, "fork")
    text = (
        f"Forked {args.run_id} into {child.run_id}.\n"
        f"Resume it independently: continuum resume {child.run_id}\n"
        f"Lineage: continuum tree {args.run_id}\n"
        f"[ok] {preserved_line}"
    )
    payload = {
        "parent": args.run_id,
        "child": child.run_id,
        "reason": child.metadata["fork_reason"],
        "preconditions": summary,
        "carry_forward": sorted(carry_set),
        "preserved_summary": preserved_line,
        "lineage_event": lineage_payload,
    }
    _emit(
        payload,
        text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_restore(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Restore a run to an anchor checkpoint (issue #408, rendered in #409).

    Reactivates history at the anchor and discards (anchor, head]. Refusals
    render the same named sequence numbers and reconcile hints as fork, with
    identical exit-code handling; success renders the preserved one-liner
    from the RUN_RESTORED lineage event.
    """
    from continuum.recovery.gate import EditPreconditionError
    from continuum.recovery.restore import approve_restore

    storage.get_run(args.run_id)
    carry_forward = list(getattr(args, "carry_forward", None) or [])
    target = getattr(args, "target", None)
    anchor = getattr(args, "anchor", None)
    anchor_seq: int | None
    if bool(getattr(args, "to_recovery_anchor", False)):
        # The rollback point a non-RESUME verdict pinned (#1097). Mutually
        # exclusive with --to/--anchor: a restore discards (anchor, head], so
        # the target must be unambiguous.
        if target is not None or anchor is not None:
            print(
                "error: --to-recovery-anchor cannot be combined with --to or --anchor",
                file=err,
            )
            return ExitCode.ERROR
        found = CheckpointManager(storage).last_recovery_anchor(args.run_id)
        if found is None:
            print(
                f"error: run {args.run_id!r} has no recovery anchor. Record one with: "
                f"continuum resume {args.run_id} --repair",
                file=err,
            )
            return ExitCode.ERROR
        anchor_seq = found.state.source_sequence
    else:
        anchor_seq = int(anchor) if anchor is not None else None
    try:
        result = approve_restore(
            storage,
            args.run_id,
            reason=args.reason or "",
            target=target,
            anchor_sequence=anchor_seq,
            carry_forward=carry_forward,
        )
    except EditPreconditionError as exc:
        rationale: dict[str, Any] = dict(exc.rationale)
        refusal_text = _precondition_refusal_text(rationale, args.run_id)
        refusal_payload: dict[str, Any] = {
            "run_id": args.run_id,
            "edit_type": exc.edit_type,
            "refused": True,
            "rationale": rationale,
            "error": str(exc),
        }
        _emit(
            refusal_payload,
            refusal_text,
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.ERROR
    except ValueError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    lineage_payload: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    carry_set: set[str] = set(carry_forward)
    anchor_val = anchor_seq if anchor_seq is not None else 0
    try:
        events = storage.read_events(args.run_id)
        lineage = [e for e in events if e.type is EventType.RUN_RESTORED]
        if lineage:
            last = lineage[-1]
            lineage_payload = dict(last.payload)
            summary = dict(lineage_payload.get("preconditions", {}) or {})
            carry_set = set(lineage_payload.get("carry_forward", []) or carry_forward)
            anchor_val = int(lineage_payload.get("anchor_sequence", anchor_val) or anchor_val)
    except Exception:
        pass
    preserved_line = _precondition_preserved_line(summary, carry_set, anchor_val, "restore")
    text = (
        f"Restored {args.run_id} to anchor {anchor_val}.\n"
        f"[ok] {preserved_line}\n"
        f"Lineage: RUN_RESTORED at anchor {anchor_val}"
    )
    payload = {
        "run_id": result.run_id,
        "anchor_sequence": anchor_val,
        "reason": getattr(args, "reason", ""),
        "preconditions": summary,
        "carry_forward": sorted(carry_set),
        "preserved_summary": preserved_line,
        "lineage_event": lineage_payload,
    }
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_merge(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Merge into a run at an anchor (issue #408, rendered in #409).

    Same gate, same refusal shape and lineage stamping as fork and restore.
    """
    from continuum.recovery.gate import EditPreconditionError
    from continuum.recovery.merge import approve_merge

    storage.get_run(args.run_id)
    carry_forward = list(getattr(args, "carry_forward", None) or [])
    anchor = getattr(args, "anchor", None)
    anchor_seq = int(anchor) if anchor is not None else None
    source = getattr(args, "source", None)
    try:
        result = approve_merge(
            storage,
            args.run_id,
            reason=args.reason or "",
            source_run_id=source,
            anchor_sequence=anchor_seq,
            carry_forward=carry_forward,
        )
    except EditPreconditionError as exc:
        rationale: dict[str, Any] = dict(exc.rationale)
        refusal_text = _precondition_refusal_text(rationale, args.run_id)
        refusal_payload: dict[str, Any] = {
            "run_id": args.run_id,
            "edit_type": exc.edit_type,
            "refused": True,
            "rationale": rationale,
            "error": str(exc),
        }
        _emit(
            refusal_payload,
            refusal_text,
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.ERROR
    except ValueError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    lineage_payload: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    carry_set: set[str] = set(carry_forward)
    anchor_val = anchor_seq if anchor_seq is not None else 0
    try:
        events = storage.read_events(args.run_id)
        lineage = [e for e in events if e.type is EventType.RUN_MERGED]
        if lineage:
            last = lineage[-1]
            lineage_payload = dict(last.payload)
            summary = dict(lineage_payload.get("preconditions", {}) or {})
            carry_set = set(lineage_payload.get("carry_forward", []) or carry_forward)
            anchor_val = int(lineage_payload.get("anchor_sequence", anchor_val) or anchor_val)
    except Exception:
        pass
    preserved_line = _precondition_preserved_line(summary, carry_set, anchor_val, "merge")
    text = (
        f"Merged into {args.run_id} at anchor {anchor_val}.\n"
        f"[ok] {preserved_line}\n"
        f"Lineage: RUN_MERGED at anchor {anchor_val}"
    )
    payload = {
        "run_id": result.run_id,
        "anchor_sequence": anchor_val,
        "reason": getattr(args, "reason", ""),
        "preconditions": summary,
        "carry_forward": sorted(carry_set),
        "preserved_summary": preserved_line,
        "lineage_event": lineage_payload,
    }
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_checkpoint(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Force a checkpoint. Mutates the run."""
    # Check existence before projecting: otherwise a typo'd run name surfaces
    # as a ProjectionError about a missing RUN_STARTED event (exit 1) instead
    # of the truth (exit 2), which is the same misdiagnosis issue #18 fixed
    # for `events`. Every other mutating command checks first; this one does too.
    storage.get_run(args.run_id)  # raises RunNotFound -> NOT_FOUND by the dispatcher
    manager = CheckpointManager(storage)
    checkpoint = manager.checkpoint(
        args.run_id,
        trigger=args.trigger,
        reason=args.reason or "",
        environment=_environment(args, args.run_id),
    )
    payload = {
        "checkpoint_id": checkpoint.checkpoint_id,
        "version": checkpoint.version,
        "trigger": checkpoint.trigger,
        "integrity_hash": checkpoint.integrity_hash,
        "completed": checkpoint.state.progress.completed,
    }
    _emit(
        payload,
        f"Checkpoint {checkpoint.checkpoint_id} written at v{checkpoint.version} "
        f"({checkpoint.state.progress.completed} completed)",
        as_json=args.json,
        stream=out,
    )
    return ExitCode.OK


def cmd_rewind(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Rewind workspace and projection to a checkpoint (issue #292, gated in #408, carry-forward in #493)."""
    from continuum.checkpoint.rewind import RewindError, rewind_to_checkpoint
    from continuum.recovery.gate import EditPreconditionError

    storage.get_run(args.run_id)
    carry_forward = list(getattr(args, "carry_forward", None) or [])
    try:
        result = rewind_to_checkpoint(
            storage,
            args.run_id,
            args.to,
            force=args.force,
            dry_run=args.dry_run,
            carry_forward=carry_forward,
        )
    except EditPreconditionError as exc:
        rationale: dict[str, Any] = dict(exc.rationale)
        refusal_text = _precondition_refusal_text(rationale, args.run_id)
        refusal_payload: dict[str, Any] = {
            "run_id": args.run_id,
            "edit_type": exc.edit_type,
            "refused": True,
            "rationale": rationale,
            "error": str(exc),
        }
        _emit(
            refusal_payload,
            refusal_text,
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.ERROR
    except RewindError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    except Exception as exc:
        print(f"error: rewind failed: {exc}", file=err)
        return ExitCode.ERROR
    if args.dry_run:
        dry_payload: dict[str, Any] = {
            "run_id": result.run_id,
            "target_checkpoint": result.target_checkpoint.checkpoint_id,
            "target_version": result.target_checkpoint.version,
            "dry_run": True,
            "reverted_files": list(result.reverted_files),
            "deleted_files": list(result.deleted_files),
            "conflicts": list(result.conflicts),
            "unrecoverable": list(result.unrecoverable),
            "state_version": result.state_version,
        }
        lines = [
            f"Dry run rewind of {result.run_id} to {result.target_checkpoint.checkpoint_id} (v{result.target_checkpoint.version})"
        ]
        if result.reverted_files:
            lines.append(
                f"would revert {len(result.reverted_files)} file(s): {', '.join(result.reverted_files[:5])}"
            )
        if result.deleted_files:
            lines.append(
                f"would delete {len(result.deleted_files)} file(s): {', '.join(result.deleted_files[:5])}"
            )
        if result.conflicts:
            lines.append(f"conflicts ({len(result.conflicts)}): {'; '.join(result.conflicts[:3])}")
        if result.unrecoverable:
            lines.append(
                f"unrecoverable ({len(result.unrecoverable)}): {'; '.join(result.unrecoverable[:3])}"
            )
        _emit(
            dry_payload,
            "\n".join(lines) or "Dry run: nothing to revert.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK
    if result.conflicts or result.unrecoverable:
        conflict_payload: dict[str, Any] = {
            "run_id": result.run_id,
            "target_checkpoint": result.target_checkpoint.checkpoint_id,
            "target_version": result.target_checkpoint.version,
            "reverted_files": list(result.reverted_files),
            "deleted_files": list(result.deleted_files),
            "conflicts": list(result.conflicts),
            "unrecoverable": list(result.unrecoverable),
        }
        lines = [
            f"Rewind of {result.run_id} to {result.target_checkpoint.checkpoint_id} (v{result.target_checkpoint.version}) has conflicts"
        ]
        if result.conflicts:
            lines.append(f"conflicts ({len(result.conflicts)}): {'; '.join(result.conflicts[:3])}")
        if result.unrecoverable:
            lines.append(
                f"unrecoverable ({len(result.unrecoverable)}): {'; '.join(result.unrecoverable[:3])}"
            )
        lines.append("Use --force to proceed or resolve conflicts and retry.")
        _emit(
            conflict_payload,
            "\n".join(lines),
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.ERROR
    lineage_payload: dict[str, Any] = {}
    summary: dict[str, Any] = {}
    carry_set: set[str] = set(carry_forward)
    anchor_val = result.target_checkpoint.state.source_sequence
    try:
        events = storage.read_events(args.run_id)
        lineage = [e for e in events if e.type is EventType.RUN_RESTORED]
        if lineage:
            last = lineage[-1]
            lineage_payload = dict(last.payload)
            summary = dict(lineage_payload.get("preconditions", {}) or {})
            carry_set = set(lineage_payload.get("carry_forward", []) or carry_forward)
            anchor_val = int(lineage_payload.get("anchor_sequence", anchor_val) or anchor_val)
    except Exception:
        pass
    preserved_line = _precondition_preserved_line(
        summary, carry_set, anchor=anchor_val, edit_type="restore"
    )
    payload: dict[str, Any] = {
        "run_id": result.run_id,
        "target_checkpoint": result.target_checkpoint.checkpoint_id,
        "target_version": result.target_checkpoint.version,
        "state_version": result.state_version,
        "reverted_files": list(result.reverted_files),
        "deleted_files": list(result.deleted_files),
        "resume_mode": result.resume_mode,
        "resume_safe": result.resume_safe,
        "carry_forward": sorted(carry_set),
        "preconditions": summary,
        "preserved_summary": preserved_line,
        "lineage_event": lineage_payload,
    }
    lines = [
        f"Rewound {result.run_id} to checkpoint {result.target_checkpoint.checkpoint_id} (v{result.target_checkpoint.version})",
        f"  reverted {len(result.reverted_files)} file(s), deleted {len(result.deleted_files)} file(s)",
        f"  state now at v{result.state_version}, resume mode {result.resume_mode} (safe={result.resume_safe})",
        f"[ok] {preserved_line}",
    ]
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_observe(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Record one observed tool completion as durable evidence (issue #207).

    Reads a Claude Code PostToolUse hook payload (JSON on stdin, or from
    ``--payload-file``) and appends a ``TOOL_COMPLETED`` event to the target
    run: the explicit ``--run-id``, else the most recently active non-terminal
    run. This is what closes part of the durability gap: the recording happens
    in a host-side hook after every file-mutating tool call, outside the
    model's control, so work that landed on disk is never invisible to
    recovery even when no checkpoint was ever taken.

    With no active run the observation is dropped with exit 0 rather than an
    error: hooks fire for every Claude Code session in this directory,
    including ones with nothing to do with CONTINUUM, and a wall of failures
    would pressure the user into uninstalling the instrumentation. The note on
    stderr keeps the drop visible.
    """
    if args.payload_file:
        raw_text = Path(args.payload_file).read_text(encoding="utf-8")
    else:
        raw_text = sys.stdin.read()
    try:
        raw = json.loads(raw_text) if raw_text.strip() else None
    except json.JSONDecodeError as exc:
        print(f"error: observe payload is not valid JSON: {exc}", file=err)
        return ExitCode.ERROR

    run_id = args.run_id
    if not run_id:
        active = storage.get_active_run()
        run_id = active.run_id if active else None
    if not run_id:
        print("No active CONTINUUM run; observation not recorded.", file=err)
        return ExitCode.OK

    storage.get_run(run_id)  # raises RunNotFound -> NOT_FOUND by the dispatcher

    payload = observe_event_payload(raw if isinstance(raw, dict) else {})
    cli_cid = getattr(args, "correlation_id", None)
    # `is not None`, not truthiness: an explicitly empty --correlation-id ""
    # must be rejected (the contract is non-empty) rather than silently saving
    # the observation without the requested ID (review of #1680).
    if cli_cid is not None:
        from continuum.models import validate_correlation_id

        payload["correlation_id"] = validate_correlation_id(cli_cid)
    event = storage.append_event(
        run_id,
        EventType.TOOL_COMPLETED,
        payload,
        source=Origin.EXTERNAL_AGENT,
    )
    _emit(
        {
            "run_id": run_id,
            "sequence": event.sequence,
            "event_id": event.event_id,
            **payload,
        },
        f"Observed {payload.get('tool') if payload.get('tool') != 'unknown' else '(no tool name)'} -> {run_id} (seq {event.sequence})",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_evidence_chain(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Show the correlated action-to-tool evidence chain for a run. Read-only."""
    storage.get_run(args.run_id)
    from continuum.provenance.correlation import correlate_action_events

    chains = correlate_action_events(
        storage,
        args.run_id,
        action_key=getattr(args, "action_key", None),
        correlation_id=getattr(args, "correlation_id", None),
    )
    if getattr(args, "unmatched_only", False):
        chains = [c for c in chains if c.status != "matched"]

    payload = {
        "run_id": args.run_id,
        "count": len(chains),
        "chains": [c.to_dict() for c in chains],
    }

    lines = [f"Evidence chain for run {args.run_id} ({len(chains)} chains):"]
    if not chains:
        lines.append("  (no correlated actions or observations recorded)")
    for chain in chains:
        cid_str = f" [cid: {chain.correlation_id}]" if chain.correlation_id else " [no cid]"
        status_sigil = {
            "matched": "[ok]",
            "unmatched_action": "[!]",
            "unmatched_observation": "[~]",
            "ambiguous": "[!!]",
            "missing_correlation": "[?]",
        }.get(chain.status, "[info]")
        lines.append(
            f"  {status_sigil} {chain.status.upper()}: action={chain.action_key or '(none)'} "
            f"({chain.action_type or 'unknown'}){cid_str}"
        )
        if chain.action_events:
            act_strs = [f"seq {e.get('sequence')} ({e.get('type')})" for e in chain.action_events]
            lines.append(f"      actions: {', '.join(act_strs)}")
        if chain.tool_events:
            tool_strs = [f"seq {e.get('sequence')} ({e.get('tool')})" for e in chain.tool_events]
            lines.append(f"      tools:   {', '.join(tool_strs)}")
        for obs in chain.observations:
            lines.append(
                f"      - obs: tool={obs.get('tool')} path={obs.get('path')} status={obs.get('status')}"
            )

    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_import_risks(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Ingest a newline-delimited risk-signal stream, fail-open (issue #1425).

    Reads a SNAGLINE stream -- one JSON risk record per line -- and appends each
    record that parses as a ``RISK_OBSERVED`` event. A monitoring feed is an
    external witness, not a gatekeeper: torn lines, binary garbage and records
    the schema refuses are counted and dropped without aborting the import, and
    without ever touching the run's transaction, so a sick feed cannot degrade
    the run it is reporting on.

    The stream comes from ``--file`` or stdin, and the batch cap keeps a feed
    faster than the fold from growing memory without bound. Corruption never
    costs the exit code: a pipeline pulling a risk stream in the background
    stays green while the drops are surfaced in the summary. Only operator
    mistakes -- a missing file, a run that does not exist -- are exit codes.
    """
    from continuum.recovery.risk import DEFAULT_RISK_BATCH_LIMIT, ingest_risk_stream

    # A stream for a run that does not exist has nowhere to go: the events would
    # land on an event log with no RUN_STARTED, and every projecting surface for
    # that run would then refuse it. The sidecar endpoint refuses the same call
    # for the same reason.
    storage.get_run(args.run_id)

    if args.file is not None:
        path = Path(args.file)
        if not path.is_file():
            raise FileNotFoundError(str(path))
        stream: Iterator[Any] = _record_lines(path)
    else:
        stream = _stdin_lines(sys.stdin)

    # ``--limit 0`` lifts the cap rather than refusing every record: an operator
    # replaying an archived stream knows the batch is bounded by the file itself.
    raw_limit = args.limit
    if raw_limit is not None and raw_limit < 0:
        print(f"--limit must be non-negative (got {raw_limit})", file=err)
        return 1
    if raw_limit is None:
        limit: int | None = DEFAULT_RISK_BATCH_LIMIT
    elif raw_limit == 0:
        limit = None
    else:
        limit = raw_limit

    summary = ingest_risk_stream(storage, args.run_id, stream, limit=limit)

    accepted = int(summary["accepted"])
    dropped = int(summary["dropped"])
    skipped = int(summary["skipped"])
    _emit(
        summary,
        (
            f"Imported {accepted} risk signal(s) into {args.run_id}"
            f" ({dropped} dropped, {skipped} blank)"
            + ("; batch capped, more records remain" if summary["truncated"] else "")
        ),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    if dropped:
        by_reason = summary["dropped_by_reason"]
        breakdown = ", ".join(f"{k}={v}" for k, v in sorted(by_reason.items())) or "unclassified"
        print(
            f"warning: dropped {dropped} of {accepted + dropped} risk record(s): {breakdown}",
            file=err,
        )
        for sample in summary["dropped_samples"]:
            print(f"  {sample['reason']}: {sample['message']}", file=err)
    return ExitCode.OK


def _record_lines(path: Path) -> Iterator[bytes]:
    """Yield a file's lines as bytes, so a bad byte kills its own line only.

    Decoding the whole file at once lets one undecodable byte anywhere in a
    million-line stream take the entire import down with it; decoding per line
    keeps the failure local to the record that caused it, which is the whole
    point of importing a feed fail-open (issue #1425).
    """
    with path.open("rb") as handle:
        yield from handle


def _stdin_lines(stdin: Any) -> Iterator[Any]:
    """Yield stdin's lines lazily, as bytes when the binary view exists.

    The binary view is what makes an undecodable byte a per-record problem: a
    text-mode stdin decodes during iteration, so one bad byte takes the whole
    loop down with it, while bytes let :func:`_decode_record` blame the line it
    came from. Real stdin has ``.buffer``; a stream without it (a test double,
    a redirected file) is iterated as text instead, and its lines take the same
    path one level up.
    """
    buffer = getattr(stdin, "buffer", None)
    if buffer is not None:
        yield from buffer
        return
    yield from stdin


def cmd_briefing(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Session-start context injection (no CLAUDE.md required).

    Wired as a SessionStart hook by `hooks install`. Prints, as
    hook-consumable JSON plus human-readable text, everything a returning
    agent needs: the active run's goal, progress, recovery verdict,
    executable next steps, and disk-checked file observations. Read-only;
    with no active run it says exactly how to create one.

    Instant detection (issue #394): when invoked as a SessionStart hook with
    no explicit run_id, the hook first checks .continuum/resume.json out of
    band. If the file does not exist there is no interrupted run and the hook
    is silent, avoiding any DB work and keeping cold-start latency well under
    a second. When the file exists its banner is injected and the full
    briefing follows.
    """
    # Fast path for SessionStart hook: check resume.json before touching DB.
    # This keeps the hook silent and fast when no interrupted run exists.
    resume_path = Path(".continuum/resume.json")
    if (
        not args.run_id
        and getattr(args, "hook_event_name", "SessionStart") == "SessionStart"
        and not resume_path.exists()
    ):
        # Silent when no interrupted run, as required for token floor.
        return ExitCode.OK

    # The file was written on the last checkpoint. Read it once and validate
    # the run it names before anything is surfaced: a stale file must not
    # advertise a run the database no longer holds, because the banner's
    # resume command could only fail (issue #1063).
    resume_run: str | None = None
    resume_run_completed = False
    unrecoverable_run: str | None = None
    if resume_path.exists():
        try:
            resume_data = json.loads(resume_path.read_text(encoding="utf-8"))
        except Exception:
            # Corrupt file is not a blocker; fall through to normal briefing
            # which will do the DB check and report correctly.
            resume_data = None
        if isinstance(resume_data, dict):
            candidate = resume_data.get("run_id")
            if isinstance(candidate, str) and candidate:
                try:
                    resume_run_completed = storage.get_run(candidate).status is RunStatus.COMPLETED
                    resume_run = candidate
                except Exception:
                    unrecoverable_run = candidate

    run_id = args.run_id
    if not run_id:
        # Prefer the resume.json run_id when present, as it was written at
        # checkpoint time and is available without a DB scan. Fall back to
        # the active-run query for cases where the file is stale or missing.
        if resume_run:
            run_id = resume_run
        if not run_id:
            active = storage.get_active_run()
            run_id = active.run_id if active else None

    if not run_id:
        text = (
            "CONTINUUM: no active run. Create one before working durably: "
            "`continuum start <run_id> --goal '...'`, or call "
            "continuum_record_progress(run_id, completed, total, goal=...) via MCP."
        )
        context = "[CONTINUUM] " + text
        _emit(
            {"active_run": None, "context": context},
            text,
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    decision = RecoveryEngine(storage).assess(run_id)
    steps = _human_steps(decision, run_id)
    contract = decision.contract
    state = decision.state

    # Diagnostic path (issue #742): the raw agent summary stays reachable,
    # verbatim, for an operator debugging the curation. Explicit opt-in, so
    # the default briefing is the curated one. Reads full history so a summary
    # archived by compaction is still recoverable here, not just when the run
    # is small enough to keep it in the live tail (issue #1128).
    if getattr(args, "raw_summary", False):
        summaries = [
            e for e in storage.read_all_events(run_id) if e.type is EventType.REASONING_SUMMARY
        ]
        if not summaries:
            print(f"No reasoning summary recorded for {run_id}.", file=out)
            return ExitCode.OK
        payload = dict(summaries[-1].payload)
        print(json.dumps(payload, indent=2, ensure_ascii=False), file=out)
        return ExitCode.OK

    lines: list[str] = []
    # Instant resume banner (issue #394): surface the interrupted run the
    # file named so the SessionStart hook points the agent at resume without
    # it having to discover the command itself. Only for a run the database
    # still holds, that is not completed, and that this briefing actually
    # covers; a file naming a run that is gone gets a note instead of a
    # resume command that cannot work (issue #1063).
    if resume_run and not resume_run_completed and run_id == resume_run:
        lines.append(f"Interrupted run {resume_run} – resume pending")
        lines.append(f"  run: continuum resume {resume_run} --json")
        lines.append("")
    elif unrecoverable_run:
        lines.append(f"Interrupted run {unrecoverable_run} is no longer in the database")
        lines.append("")
    lines += [
        f"CONTINUUM active run: {run_id}",
    ]
    # Curated resume context (issue #742): provenance-labeled sections,
    # verified first, agent material last, stale items quarantined with
    # reasons. Pure and deterministic; the verdict is an input, never changed.
    from continuum.recovery.briefing_curation import curate_briefing, render_curated_briefing

    curated = curate_briefing(storage, run_id, decision)
    lines += render_curated_briefing(curated)

    obs = contract.post_checkpoint_observations[:5]
    if obs:
        lines.append("files since checkpoint:")
        lines += [
            f"  [{o.get('status', '?')}] {o.get('path', '')}" for o in obs if not o.get("truncated")
        ]
    if steps:
        lines.append("next steps:")
        lines += [f"  {i}. {t}" for i, t in enumerate(steps, 1)]

    text = "\n".join(lines)
    context = text
    _emit(
        {
            "active_run": run_id,
            "mode": decision.mode.value,
            "safe": decision.safe,
            "context": context,
            "human_steps": steps,
            "curated_sections": curated["sections"],
            "quarantine": curated["quarantine"],
            "omitted": curated["omitted"],
            "attempt_lessons": [lesson.model_dump(mode="json") for lesson in state.attempt_lessons],
            "trajectory_reports": [
                report.model_dump(mode="json") for report in state.trajectory_reports
            ],
            "hookSpecificOutput": {
                "hookEventName": args.hook_event_name,
                "additionalContext": context,
            },
        },
        text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_report(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Analytical reports distilled from a run's own history (issue #1427).

    Read-only, and deliberately the wrong tool for recovery: it summarises what
    a run did, it does not say whether resuming it is safe (that is `status`).
    ``--trajectory`` folds the archive and the active log together, so the
    figures cover the whole run even after compaction moved most of it out of
    the live log, and prints a digest check so the summary can be held against
    the events it claims to describe instead of taken on trust.
    """
    if not getattr(args, "trajectory", False):
        print(
            "error: report needs a kind; the only kind available is --trajectory",
            file=err,
        )
        return ExitCode.ERROR

    storage.get_run(args.run_id)  # raises RunNotFound if it truly does not exist

    from continuum.analysis.trajectory_report import analyze_trajectory, render_trajectory_report

    report = analyze_trajectory(storage, args.run_id)
    if report is None:
        _emit(
            {"trajectory_report": None},
            f"No events recorded for run {args.run_id}; nothing to report on.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    # The quiet-time path persists its own TRAJECTORY_REPORT events. Each is
    # auditable on its own terms: its id must be the prefix of the digest its
    # stored fields recompute. One that is not was edited after it was built,
    # or written by a version that hashed different fields. The two are not the
    # same thing: a tampered report cannot be traced to anything, while a
    # pre-#1461 report still hashes to its own id under the older basis. That
    # basis is reproducible here because the run id is the one input the stored
    # payload does not carry and the auditor knows it, so an existing database
    # reads as authentic instead of corrupt (#1462). The fresh fold is checked
    # the same way.
    stored_reports = _stored_trajectory_reports(storage, args.run_id)
    verified: list[TrajectoryReport] = []
    legacy: list[TrajectoryReport] = []
    unverified: list[TrajectoryReport] = []
    for stored in stored_reports:
        if stored.digest_matches():
            verified.append(stored)
        elif stored.legacy_digest_matches(args.run_id):
            legacy.append(stored)
        else:
            unverified.append(stored)

    lines = render_trajectory_report(report)
    if not stored_reports:
        lines.append(f"  digest {report.digest()} (no stored report to audit)")
    elif not unverified:
        if legacy:
            lines.append(
                f"  digest {report.digest()} ({len(verified)} stored report(s) verify, "
                f"{len(legacy)} written before #1461 carry the older id: authentic, "
                "but not auditable against this digest)"
            )
        else:
            lines.append(
                f"  digest {report.digest()} ({len(stored_reports)} stored report(s) all verify)"
            )
    else:
        detail = (
            f"{len(unverified)} of {len(stored_reports)} stored "
            "report(s) fail their own digest check"
        )
        if legacy:
            detail += f", {len(legacy)} older report(s) verify against the pre-#1461 id"
        lines.append(f"  digest {report.digest()} ({detail})")

    _emit(
        {
            "trajectory_report": report.model_dump(mode="json"),
            "digest": report.digest(),
            "stored_report_ids": [r.report_id for r in stored_reports],
            "unverified_stored_report_ids": [r.report_id for r in unverified],
            "legacy_stored_report_ids": [r.report_id for r in legacy],
        },
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK if not unverified else ExitCode.CORRUPTED


def _stored_trajectory_reports(storage: Storage, run_id: str) -> list[TrajectoryReport]:
    """Every trajectory report the run has persisted, archive and live log.

    Skips payloads the model cannot read: a report that does not parse cannot
    be audited, and the projection reports unreadable records separately.
    """
    try:
        events = list(storage.read_events(run_id)) + list(storage.read_archived_events(run_id))
    except Exception:
        events = list(storage.read_events(run_id))
    reports: list[TrajectoryReport] = []
    for event in events:
        if event.type is not EventType.TRAJECTORY_REPORT:
            continue
        try:
            reports.append(TrajectoryReport.model_validate(event.payload))
        except Exception:
            continue
    return reports


#: Snapshots written beside the log at the compaction boundary (issue #449).
#: The paths are the ones docs/guides/embed-claude-code.md already tells
#: operators to read, so automating the hook does not move the files out from
#: under a recipe someone has already scripted against.
_PRECOMPACT_RESUME_JSON = ".continuum/precompact-resume.json"
_PRECOMPACT_VERIFY_JSON = ".continuum/precompact-verify.json"


def _precompact_resume_payload(storage: Storage, run_id: str) -> dict[str, Any]:
    """The recovery verdict as of now, in the shape the guide says to read.

    A deliberate subset of ``resume --json``: the PreCompact section of
    docs/guides/embed-claude-code.md tells operators to inspect
    ``contract.verified`` and ``contract.invalidated``, so the contract is
    carried whole, next to the mode and the progress counters. Family roll-up
    and advisory trust scoring are left out - they answer questions a
    compaction boundary does not ask, and every field written here is one a
    resumed session may act on.
    """
    decision = RecoveryEngine(storage).assess(run_id)
    return {
        "run_id": decision.run_id,
        "goal": storage.get_run(run_id).goal,
        "mode": decision.mode.value,
        "safe": decision.safe,
        "next_allowed_action": decision.next_allowed_action,
        "human_steps": _human_steps(decision, run_id),
        "contract": decision.contract.model_dump(mode="json"),
        "progress": {
            "completed": decision.state.progress.completed,
            "pending": decision.state.progress.pending,
            "failed": decision.state.progress.failed,
        },
    }


def _write_precompact_snapshots(storage: Storage, run_id: str) -> tuple[dict[str, str], list[str]]:
    """Write both compaction snapshots. Returns ``(written, failures)``.

    Failures come back as strings instead of being raised. By the time this
    runs the checkpoint is already sealed in the hash-chained log, which is the
    durable half; the snapshots are a convenience for the next session and for
    the operator. A read-only working tree, or a projection this build cannot
    fold, must not turn a successful checkpoint into a failed hook and take the
    host's compaction down with it.
    """
    written: dict[str, str] = {}
    failures: list[str] = []
    builders: tuple[tuple[str, str, Any], ...] = (
        ("resume", _PRECOMPACT_RESUME_JSON, lambda: _precompact_resume_payload(storage, run_id)),
        (
            "verify",
            _PRECOMPACT_VERIFY_JSON,
            lambda: storage.verify_events(run_id).model_dump(mode="json"),
        ),
    )
    for label, path, build in builders:
        try:
            payload = build()
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n",
                encoding="utf-8",
            )
        except Exception as exc:  # deliberately broad: see the docstring
            failures.append(f"{path}: {exc}")
        else:
            # as_posix, not str: on Windows ``str(Path(...))`` rewrites the
            # separator, so the same hook reported
            # ".continuum\\precompact-resume.json" there and the documented
            # forward-slash path everywhere else. These paths are a published
            # contract (the guide names them, and recipes read them straight out
            # of this payload), so they are reported in the one form that reads
            # the same on every platform. Windows opens a forward-slash path
            # either way.
            written[label] = target.as_posix()
    return written, failures


def cmd_precompact(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Checkpoint at the context-compaction boundary (issue #449).

    Wired as a PreCompact hook by ``hooks install``. Claude Code fires
    PreCompact immediately before it compacts the transcript, which is the one
    moment where reasoning that was never recorded is about to be destroyed -
    the case CONTINUUM exists for. Until now it was also the only lifecycle
    hook the installer left for the user to wire by hand, and forgetting it
    costs exactly what CONTINUUM promises to keep.

    The documented recipe could not be installed verbatim: it names one run
    (``continuum checkpoint my-task --reason "pre-compact"``) while
    ``hooks install`` runs once and runs come and go. So the hook resolves the
    run itself, as ``observe`` and ``briefing`` do. The trigger recorded is
    :data:`CheckpointTrigger.CONTEXT_PRESSURE` - the harness-side, involuntary
    form of the signal :class:`ContextPressurePolicy` can only see when the
    agent volunteers its own token counts.

    Beside the checkpoint it leaves the two snapshots the guide promises:
    ``.continuum/precompact-resume.json`` (the recovery verdict as of this
    checkpoint) and ``.continuum/precompact-verify.json`` (the chain audit).
    The checkpoint itself also refreshes ``.continuum/resume.json``, so the
    next session's SessionStart briefing detects the interruption with no DB
    read at all.

    Never fails the host. With no active run there is nothing to seal, and a
    snapshot that cannot be written is reported rather than raised: hooks fire
    for every session in this directory, including ones with nothing to do
    with CONTINUUM, and a compaction broken by its own safety net would earn
    an uninstall.
    """
    run_id = args.run_id
    if not run_id:
        active = storage.get_active_run()
        run_id = active.run_id if active else None
    if not run_id:
        _emit(
            {"active_run": None, "checkpoint_id": None, "snapshots": {}, "failures": []},
            "CONTINUUM: no active run; nothing to checkpoint before compaction.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    storage.get_run(run_id)  # raises RunNotFound -> NOT_FOUND by the dispatcher
    manager = CheckpointManager(storage)
    checkpoint = manager.checkpoint(
        run_id,
        trigger=CheckpointTrigger.CONTEXT_PRESSURE,
        reason=args.reason or "pre-compact",
        environment=_environment(args, run_id),
    )
    reinject_failure: str | None = None
    try:
        manager.reinject_constraints(run_id)
    except Exception as exc:  # hook must never fail the host
        reinject_failure = f"constraint re-injection: {exc}"
    written, failures = _write_precompact_snapshots(storage, run_id)
    if reinject_failure:
        failures.append(reinject_failure)
    for e in reversed(storage.read_events(run_id)):
        if e.type is EventType.CONSTRAINT_PINS_VERIFIED and isinstance(e.payload, dict):
            reg_err = e.payload.get("registry_error")
            if reg_err:
                failures.append(f"constraint registry: {reg_err}")
            break

    lines = [
        f"Checkpoint {checkpoint.checkpoint_id} sealed at v{checkpoint.version} "
        f"before compaction ({checkpoint.state.progress.completed} completed)"
    ]
    lines += [f"  {label}: {path}" for label, path in sorted(written.items())]
    # Reported, not raised: the checkpoint above is the durable half and it
    # landed. Staying silent about an unwritten snapshot would leave the
    # operator reading a stale file from an earlier compaction as if it
    # described this one.
    lines += [f"  [!!] snapshot not written: {failure}" for failure in failures]
    _emit(
        {
            "active_run": run_id,
            "checkpoint_id": checkpoint.checkpoint_id,
            "version": checkpoint.version,
            "trigger": checkpoint.trigger,
            "integrity_hash": checkpoint.integrity_hash,
            "completed": checkpoint.state.progress.completed,
            "snapshots": written,
            "failures": failures,
        },
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_gateway(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Run the enforcing HTTP gateway (issue #213 seam 4). Long-running."""
    from continuum.gateway import (
        DEFAULT_GATEWAY_CONFIG_PATH,
        GatewayConfigError,
        GatewayServer,
        load_gateway_config,
        load_gateway_tenant,
    )

    config_path = Path(args.config) if args.config else Path(DEFAULT_GATEWAY_CONFIG_PATH)
    try:
        routes = load_gateway_config(config_path)
    except GatewayConfigError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    if not routes:
        print(
            f"error: no upstreams registered in {config_path}; "
            "the gateway refuses to start as an open relay",
            file=err,
        )
        return ExitCode.ERROR

    bound_tenant = getattr(args, "tenant", None) or load_gateway_tenant(config_path)
    active = storage.get_active_run()
    run_id = args.run_id or (active.run_id if active else None)
    server = GatewayServer(
        lambda: open_storage(args.db), run_id, routes, port=args.port, bound_tenant=bound_tenant
    )
    print(
        f"CONTINUUM gateway listening on 127.0.0.1:{server.port} "
        f"({len(routes)} upstream route(s), run={run_id or 'dynamic'})",
        file=err,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return ExitCode.OK


def _detached_startup_timeout() -> float:
    """Seconds to wait for a detached daemon child to bind and write its PID.

    The detached-process readiness window used to be hardcoded to half a
    second, which Python startup alone routinely exceeds on Windows, so a
    healthy child was reported as started before it had bound, and a child
    that died right after was reported the same way. Five seconds is the
    realistic floor, overridable for tests (#1855).
    """
    raw = os.environ.get("CONTINUUM_DAEMON_STARTUP_TIMEOUT_S", "5.0")
    try:
        return max(0.05, float(raw))
    except ValueError:
        return 5.0


def cmd_daemon(args: argparse.Namespace, storage: Storage | None, out: Any, err: Any) -> int:
    """Run CONTINUUM as a background daemon (gateway + watch).

    Starts the enforcing HTTP gateway as a long-running process. Use
    ``--detach`` to fork into the background and write a PID file.
    """
    import contextlib
    import signal
    import sqlite3
    import subprocess
    import sys
    import threading
    import time

    from continuum.gateway import (
        DEFAULT_GATEWAY_CONFIG_PATH,
        GatewayConfigError,
        GatewayServer,
        load_gateway_config,
        load_gateway_tenant,
    )
    from continuum.storage.base import StorageError
    from continuum.storage.sqlite import _resolve_path

    config_path = Path(args.config) if args.config else Path(DEFAULT_GATEWAY_CONFIG_PATH)
    try:
        routes = load_gateway_config(config_path)
    except GatewayConfigError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    if not routes:
        print(
            f"error: no upstreams registered in {config_path}; "
            "the gateway refuses to start as an open relay",
            file=err,
        )
        return ExitCode.ERROR

    bound_tenant = getattr(args, "tenant", None) or load_gateway_tenant(config_path)
    run_id = getattr(args, "run_id", None)
    if run_id is None:
        if storage is not None:
            active = storage.get_active_run()
            run_id = active.run_id if active else None
        else:
            db_path = getattr(args, "db", None)
            # SQLite lives on disk, so a missing file means there is nothing to
            # probe, and opening it here would create it. Server-backed URLs
            # have no file to stat, so they are probed through open_storage
            # directly instead of being silently skipped (#1855).
            db_path_str = str(db_path) if db_path is not None else None
            scheme = db_path_str.split("://", 1)[0].lower() if db_path_str else ""
            probe_path = (
                Path(_resolve_path(db_path_str))
                if scheme == "sqlite" and db_path_str is not None
                else None
                if scheme in ("postgres", "postgresql")
                else Path(db_path_str)
                if db_path_str
                else None
            )
            if db_path and db_path != ":memory:" and (probe_path is None or probe_path.exists()):
                try:
                    probe_storage = open_storage(db_path)
                    try:
                        active = probe_storage.get_active_run()
                        run_id = active.run_id if active else None
                    finally:
                        probe_storage.close()
                except (sqlite3.Error, StorageError, ValueError, RuntimeError, OSError) as exc:
                    print(
                        f"warning: failed to probe active run from {db_path}: {exc}",
                        file=err,
                    )
                    run_id = None

    pid_file = Path(args.pid_file) if args.pid_file else Path(".continuum/daemon.pid")

    if args.detach and not hasattr(os, "fork"):
        if args.port == 0:
            print("error: --detach requires an explicit --port on this platform", file=err)
            return ExitCode.ERROR

        # Check port availability before detaching so occupied ports fail immediately.
        if args.port > 0:
            import socket

            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_sock:
                    probe_sock.bind(("127.0.0.1", args.port))
            except OSError as exc:
                print(f"error: cannot bind to 127.0.0.1:{args.port}: {exc}", file=err)
                return ExitCode.ERROR

        try:
            pid_file.parent.mkdir(parents=True, exist_ok=True)
            with pid_file.open("a", encoding="utf-8"):
                pass
        except OSError as exc:
            print(f"error: cannot write pid file {pid_file}: {exc}", file=err)
            return ExitCode.ERROR

        initial_pid_content: str | None = None
        if pid_file.exists():
            with contextlib.suppress(OSError, UnicodeDecodeError):
                initial_pid_content = pid_file.read_text(encoding="utf-8").strip()

        cmd = [sys.executable, "-m", "continuum.cli.main"]
        if getattr(args, "db", None):
            cmd.extend(["--db", str(args.db)])
        cmd.append("daemon")
        cmd.extend(["--port", str(args.port)])
        if getattr(args, "config", None):
            cmd.extend(["--config", str(args.config)])
        if getattr(args, "tenant", None):
            cmd.extend(["--tenant", str(args.tenant)])
        if run_id:
            cmd.extend(["--run-id", str(run_id)])
        cmd.extend(["--pid-file", str(pid_file)])
        cmd.append("--write-pid")

        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )

        log_path = pid_file.with_suffix(".log")
        try:
            with open(log_path, "ab") as log_file:
                proc = subprocess.Popen(  # nosec B603
                    cmd,
                    creationflags=creationflags,
                    close_fds=True,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=log_file,
                )
        except OSError:
            try:
                proc = subprocess.Popen(  # nosec B603
                    cmd,
                    creationflags=creationflags,
                    close_fds=True,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError as exc:
                print(f"error: failed to spawn daemon process: {exc}", file=err)
                return ExitCode.ERROR

        # Wait for the child to bind the gateway and write its own PID file,
        # or exit early on error.
        wait_fn = getattr(proc, "wait", None)
        poll_fn = getattr(proc, "poll", None)
        child_pid: int | None = None

        deadline = time.monotonic() + _detached_startup_timeout()
        while time.monotonic() < deadline:
            if callable(poll_fn):
                rc = poll_fn()
                if isinstance(rc, int):
                    with contextlib.suppress(OSError, UnicodeDecodeError):
                        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() in (
                            str(proc.pid),
                            "",
                        ):
                            pid_file.unlink(missing_ok=True)
                    print(f"error: daemon exited during startup (code {rc})", file=err)
                    return ExitCode.ERROR

            if callable(wait_fn):
                try:
                    rc = wait_fn(timeout=0.02)
                    if isinstance(rc, int):
                        with contextlib.suppress(OSError, UnicodeDecodeError):
                            if pid_file.exists() and pid_file.read_text(
                                encoding="utf-8"
                            ).strip() in (str(proc.pid), ""):
                                pid_file.unlink(missing_ok=True)
                        print(f"error: daemon exited during startup (code {rc})", file=err)
                        return ExitCode.ERROR
                except subprocess.TimeoutExpired:
                    pass

            if pid_file.exists():
                with contextlib.suppress(OSError, UnicodeDecodeError):
                    content = pid_file.read_text(encoding="utf-8").strip()
                    if content.isdigit() and content != initial_pid_content:
                        child_pid = int(content)
                        break

            time.sleep(0.02)

        # Fallback for environments where child runs mock or does not write pid file.
        if child_pid is None:
            with contextlib.suppress(OSError, UnicodeDecodeError):
                if not pid_file.exists() or pid_file.read_text(encoding="utf-8").strip() in (
                    initial_pid_content or "",
                    "",
                ):
                    pid_file.write_text(str(proc.pid), encoding="utf-8")

        reported_pid = child_pid if child_pid is not None else proc.pid
        print(f"CONTINUUM daemon started (pid {reported_pid})", file=out)
        print(f"  pid file: {pid_file}", file=out)
        print(f"  gateway: 127.0.0.1:{args.port}", file=out)
        return ExitCode.OK

    def _unlink_pid_file() -> None:
        with contextlib.suppress(OSError, UnicodeDecodeError):
            if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() == str(
                os.getpid()
            ):
                pid_file.unlink(missing_ok=True)

    try:
        server = GatewayServer(
            lambda: open_storage(args.db),
            run_id,
            routes,
            port=args.port,
            bound_tenant=bound_tenant,
        )
    except Exception:
        _unlink_pid_file()
        raise

    if getattr(args, "write_pid", False):
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            pid_file.write_text(str(os.getpid()), encoding="utf-8")

    if args.detach:
        fork_fn = getattr(os, "fork", None)
        assert fork_fn is not None
        pid = fork_fn()
        if pid > 0:
            print(f"CONTINUUM daemon started (pid {pid})", file=out)
            print(f"  pid file: {pid_file}", file=out)
            print(f"  gateway: 127.0.0.1:{server.port}", file=out)
            return ExitCode.OK
        if hasattr(os, "setsid"):
            os.setsid()
        pid_file.parent.mkdir(parents=True, exist_ok=True)
        pid_file.write_text(str(os.getpid()), encoding="utf-8")

    print(
        f"CONTINUUM daemon listening on 127.0.0.1:{server.port} "
        f"({len(routes)} upstream route(s), run={run_id or 'dynamic'})",
        file=err,
    )
    if args.detach:
        print(f"  pid file: {pid_file}", file=err)

    def _shutdown(signum: int, frame: Any) -> None:
        server.shutdown()
        _unlink_pid_file()
        sys.exit(0)

    if threading.current_thread() is threading.main_thread():
        try:
            signal.signal(signal.SIGTERM, _shutdown)
            signal.signal(signal.SIGINT, _shutdown)
        except (ValueError, OSError):
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        _unlink_pid_file()
    return ExitCode.OK


def _mcp_settings_path(args: argparse.Namespace) -> Path:
    """The file a ``mcp install``/``mcp remove`` acts on, per host and scope."""
    profile = MCP_HOST_PROFILES[args.host]
    if args.settings:
        return Path(args.settings)
    if args.scope == "project":
        return Path(profile["project_settings"])
    if args.scope == "user":
        return Path(profile["user_settings"]).expanduser()
    return Path(profile["local_settings"]).expanduser()


def cmd_mcp_install(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Register the MCP server with a host, baking resolved values (issue #834)."""
    from continuum.mcp.install import (
        INSTALL_COMMAND,
        SERVER_NAME,
        display_command,
        install_server,
        resolve_command,
        scope_available,
        verify_sdk,
    )

    command, form = resolve_command()
    sdk_ok, detail = verify_sdk(form)
    if not sdk_ok:
        print(
            f"error: the mcp SDK is not importable by {sys.executable} ({detail}). "
            "Refusing to register a server that cannot start.",
            file=err,
        )
        print(f"Install it with: {INSTALL_COMMAND}", file=err)
        return ExitCode.ERROR

    db = Path(args.db or Path.cwd() / "continuum.db").resolve()
    settings_path = _mcp_settings_path(args)
    # A host with no per-project section cannot honour `local`, and saying
    # nothing let the default scope of the default command claim a per-project
    # write while performing a user-wide one (#1761). The registration still
    # lands where it always did; what changes is that the command now says
    # which scope it effectively wrote.
    effective_scope: str | None = None
    if args.scope == "local" and not scope_available(args.host, "local"):
        profile = MCP_HOST_PROFILES[args.host]
        if args.settings:
            dest_resolved = settings_path.resolve()
            project_setting = profile["project_settings"]
            project_dest = (
                Path(project_setting).expanduser().resolve()
                if project_setting.startswith("~")
                else (Path.cwd() / project_setting).resolve()
            )
            user_dest = Path(profile["user_settings"]).expanduser().resolve()
            if dest_resolved == user_dest:
                effective_scope = "user"
                print(
                    f"warning: {args.host} has no per-project location in its settings file, "
                    "so a 'local' registration applies to every project on this machine. "
                    "Use --scope user to state that intent.",
                    file=err,
                )
            elif dest_resolved == project_dest:
                effective_scope = "project"
            else:
                effective_scope = "unknown"
                print(
                    f"warning: destination '{args.settings}' has an unknown scope for {args.host}, "
                    "so CONTINUUM cannot determine whether this registration applies per-project or machine-wide.",
                    file=err,
                )
        else:
            effective_scope = "user"
            remedy = (
                "Use --scope user to state that intent, or --scope project for the "
                f"shared {profile['project_settings']} in the project root."
            )
            print(
                f"warning: {args.host} has no per-project location in its settings file, "
                "so a 'local' registration applies to every project on this machine. " + remedy,
                file=err,
            )
    try:
        status = install_server(
            settings_path,
            scope=args.scope,
            project_root=Path.cwd(),
            command=command,
            db=db,
            host=args.host,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    lines = [
        f"MCP server registered with {args.host} ({effective_scope or args.scope} scope)",
        f"  [{status}] {SERVER_NAME} in {settings_path}",
        f"    command: {display_command([*command, '--db', str(db)])}",
        f"    form: {form} (resolved at install time, independent of the host's PATH)",
    ]
    payload: dict[str, Any] = {
        "host": args.host,
        "scope": args.scope,
        "settings": str(settings_path),
        "server": SERVER_NAME,
        "status": status,
        "command": command,
        "db": str(db),
        "form": form,
    }
    if effective_scope is not None:
        payload["effective_scope"] = effective_scope
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_mcp_remove(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Remove the MCP registration ``mcp install`` wrote (issue #834)."""
    from continuum.mcp.install import SERVER_NAME, remove_server

    settings_path = _mcp_settings_path(args)
    try:
        removed = remove_server(settings_path, scope=args.scope, project_root=Path.cwd())
    except ValueError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    text = (
        f"Removed {SERVER_NAME} from {settings_path}"
        if removed
        else f"No CONTINUUM-registered {SERVER_NAME} in {settings_path}"
    )
    _emit(
        {
            "host": args.host,
            "scope": args.scope,
            "settings": str(settings_path),
            "server": SERVER_NAME,
            "removed": removed,
        },
        text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def _mcp_timeout(value: str) -> float:
    try:
        timeout = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{value!r} is not a usable timeout") from exc
    if not (timeout == timeout and timeout > 0 and timeout < float("inf")):
        raise argparse.ArgumentTypeError(f"{value!r} is not a usable timeout")
    return timeout


def cmd_mcp_doctor(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Diagnose why a host cannot connect to the MCP server."""
    from continuum.mcp.doctor import render_doctor, run_doctor

    report = run_doctor(timeout=args.timeout)
    text = render_doctor(report)
    _emit(report, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK if report["healthy"] else ExitCode.ERROR


def cmd_hooks_install(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Wire a coding CLI's tool events into observe (and optionally gate).

    Per-client wiring is data-driven (#209): the profile supplies the
    settings-path default and the event/matcher names; the installed commands
    are the same client-agnostic ``continuum observe`` / ``continuum gate``.
    """
    from continuum.clienthooks import CLIENT_PROFILES

    profile = CLIENT_PROFILES[args.client]
    settings_path = Path(args.settings or profile["settings"])
    command = observe_command(db=args.db)
    gate_command = command[: -len("observe")] + "gate"

    briefing_command = command[: -len("observe")] + "briefing"
    precompact_command = command[: -len("observe")] + "precompact"
    # --with-gate is a request for enforcement, and enforcement is the one
    # thing this flag cannot fake. The installed hook resolves the same
    # DEFAULT_GATE_CONFIG_PATH the gate command does, and the gate treats a
    # *missing* registry as "no gate configured": Decision(True), exit 0 for an
    # unclaimed side-effecting call. Wiring the hook in that state installs a
    # guard that looks armed and disarms itself, which is worse than no guard
    # at all. The README's onboarding promise, that unclaimed side effects
    # registered in .continuum/gate.json are refused before they fire, reads as
    # active to everyone who passes the flag while every call is allowed. Fail
    # before touching settings, the way the gateway refuses to start as an open
    # relay rather than forwarding everything. Re-running is idempotent
    # (install_client_hook reports "present"), so the cost is one command.
    if getattr(args, "with_gate", False):
        registry = Path(DEFAULT_GATE_CONFIG_PATH)
        try:
            tools = load_gate_config(registry)
        except GateConfigError as exc:
            print(f"error: --with-gate needs a readable gate registry: {exc}", file=err)
            return ExitCode.ERROR
        if tools is None:
            print(
                f"error: --with-gate was passed but {registry} does not exist, so the "
                "installed gate would allow every tool call: the gate reads a missing "
                'registry as "no gate configured" and returns exit 0. Create one, '
                "register your side-effecting tools, then re-run this command:\n"
                "  mkdir -p .continuum && echo "
                '\'{"tools": {"Write": {"key_template": "{file_path}"}}}\' '
                f"> {registry}\n"
                "Each entry names the tool as the harness sees it and the key template "
                "that identifies the operation; see docs/guides/embed-claude-code.md "
                "and docs/guides/memory_governance.md.",
                file=err,
            )
            return ExitCode.ERROR
        if not tools:
            print(
                f"warning: {registry} registers no tools, so the installed gate will "
                'allow every call until you add entries under "tools".',
                file=err,
            )
    statuses = [
        (
            install_client_hook(
                settings_path,
                command,
                event_name=profile["post_event"],
                matcher=profile["write_matcher"],
            ),
            profile["write_matcher"],
            "observe",
            profile["post_event"],
            command,
        ),
        (
            install_client_hook(
                settings_path,
                briefing_command,
                event_name=profile["start_event"],
                matcher="",
            ),
            "",
            "briefing",
            profile["start_event"],
            briefing_command,
        ),
    ]
    # Compaction checkpoint (issue #449). On by default, unlike --with-gate: a
    # gate can deny a tool call and so changes how the agent behaves, while
    # this only seals state the run already has. The empty matcher is the one
    # the guide's hand-written recipe uses, so an operator who already pasted
    # that entry sees it repointed rather than duplicated. Skipped entirely for
    # a client whose profile declares no compaction event, since wiring one to
    # an event the harness never fires would only look like durability.
    compact_event = profile.get("compact_event")
    no_precompact = bool(getattr(args, "no_precompact", False))
    if compact_event and not no_precompact:
        statuses.append(
            (
                install_client_hook(
                    settings_path,
                    precompact_command,
                    event_name=compact_event,
                    matcher="",
                ),
                "",
                "precompact",
                compact_event,
                precompact_command,
            )
        )
    # An explicit opt-out has to undo an earlier install, not merely decline
    # this one: run against a directory where the hook is already wired,
    # --no-precompact would otherwise leave it sealing a checkpoint at every
    # compaction for an operator who just said not to. Only the command this
    # installer writes is dropped, so the hand-written recipe that pins one run
    # survives the very flag that makes room for it.
    unwired: list[tuple[str, str]] = []
    if (
        compact_event
        and no_precompact
        and remove_client_hook(settings_path, kind="precompact", event_name=compact_event)
    ):
        unwired.append(("precompact", compact_event))
    if getattr(args, "with_gate", False):
        statuses.append(
            (
                install_client_hook(
                    settings_path,
                    gate_command,
                    event_name=profile["pre_event"],
                    matcher=profile["any_matcher"],
                ),
                profile["any_matcher"],
                "gate",
                profile["pre_event"],
                gate_command,
            )
        )

    lines = [f"Hook configuration written to {settings_path}"]
    for st, matcher, kind, event, cmd in statuses:
        lines.append(f"  [{st}] {kind} on {event} (matcher {matcher})")
        lines.append(f"    command: {cmd}")
    for kind, event in unwired:
        lines.append(f"  [removed] {kind} on {event} (--no-precompact)")
    payload: dict[str, Any] = {
        "client": args.client,
        "settings": str(settings_path),
        "hooks": [
            {"event": event, "matcher": m, "kind": k, "status": st, "command": cmd}
            for st, m, k, event, cmd in statuses
        ],
        "unwired": [{"event": event, "kind": kind} for kind, event in unwired],
    }
    if args.client == "codex":
        hint = _codex_feature_flag_hint()
        if hint:
            lines.append(hint)
            payload["feature_flag_hint"] = hint
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def _codex_feature_flag_hint() -> str:
    """Codex gates its hook engine behind a config flag; without it hooks are
    silent no-ops. We do not hand-edit TOML, so surface the exact line."""
    config = Path.home() / ".codex" / "config.toml"
    try:
        text = config.read_text(encoding="utf-8")
    except OSError:
        return (
            "note: Codex hooks are off by default. Add '[features]\\ncodex_hooks = true' "
            f"to {config} (create it if needed), then restart Codex."
        )
    import re

    has_flag = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        code_part = line.split("#", 1)[0]
        if re.search(r"^\s*codex_hooks\s*=", code_part):
            has_flag = True
            break
    if not has_flag:
        return (
            f"note: 'codex_hooks' was not found in {config}; add "
            "'[features]\\ncodex_hooks = true', then restart Codex."
        )
    return ""


def cmd_hooks_remove(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Remove every hook ``hooks install`` wired for a coding CLI (issue #580).

    The settings path defaults to the client's profile, exactly as it does for
    install: both subcommands share one ``--settings`` option that defaults to
    ``None``, and only the installer used to fall back, so the documented
    uninstall (``continuum hooks remove claude-code``, named in
    docs/guides/embed-claude-code.md) died on ``Path(None)`` before it read
    anything. An operator could only reach it by repeating by hand the path
    install had already worked out for them.

    The report names hooks rather than the observation hook because
    :func:`remove_claude_code_hook` takes out every kind in ``_INSTALLED_KINDS``:
    an operator who also installed the gate was told only the observation hook
    went, which understates what just changed in the file that decides whether
    their side effects are still guarded.
    """
    settings_path = Path(args.settings or CLIENT_PROFILES[args.client]["settings"])
    removed = remove_claude_code_hook(settings_path)
    text = (
        f"Removed CONTINUUM hooks from {settings_path}"
        if removed
        else f"No CONTINUUM hooks found in {settings_path}"
    )
    _emit(
        {"client": args.client, "settings": str(settings_path), "removed": removed},
        text,
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def _agents_targets(args: argparse.Namespace) -> list[str]:
    """The target ids one ``agents`` subcommand should act on.

    ``--all`` is the shorthand for every registered target. It is resolved
    here rather than in the parser so the registry stays the single list: a
    target added to ``TARGETS`` is reachable by ``--all`` with no second edit.
    """

    if getattr(args, "all_targets", False):
        from continuum.agents import TARGET_IDS

        return list(TARGET_IDS)
    return [args.target]


def _agents_selector(args: argparse.Namespace) -> str:
    """The target selector an invocation actually used.

    ``--all`` acts on every registered target while ``args.target`` still
    carries its default, so rendering a command from ``args.target`` alone
    describes an invocation that repeats a fraction of what was done. The
    JSON payload's ``command`` is copied back by scripts and CI steps, where
    that fraction is a silent under-rebuild, and on ``remove`` seven of eight
    generated files left behind (#1762).
    """
    if getattr(args, "all_targets", False):
        return "--all"
    return f"--target {args.target}"


def cmd_agents_install(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Render the instruction targets an IDE reads, from one source.

    Refusing a target that exists and is not ours is deliberate and is not
    an error path to be smoothed over: a hand-authored AGENTS.md is a
    statement of intent, and overwriting it to save a reformat is the one
    outcome this command must never produce.
    """

    from continuum.agents import REGENERATE_COMMAND, resolve_source
    from continuum.agents import install as install_target

    source = Path(args.source) if args.source else None
    try:
        source_path, _ = resolve_source(source)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    results, refused = [], []
    for target_id in _agents_targets(args):
        try:
            results.append(install_target(target_id, root=Path.cwd(), source=source))
        except ValueError as exc:
            refused.append(str(exc))

    source_flag = f" --source {args.source}" if getattr(args, "source", None) else ""
    payload = {
        "command": f"{REGENERATE_COMMAND} {_agents_selector(args)}{source_flag}",
        "source": str(source_path),
        "installed": [
            {"target": r.target.id, "path": str(r.path), "status": r.status} for r in results
        ],
        "refused": refused,
    }
    lines = [f"Instruction targets rendered from {source_path}:"]
    for r in results:
        lines.append(f"  [{r.status}] {r.target.path}")
    for message in refused:
        lines.append(f"  [refused] {message}")
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.ERROR if refused and not results else ExitCode.OK


def cmd_agents_remove(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Delete only the instruction targets this generator wrote.

    A target the generator did not write is reported as left alone rather
    than removed: the fingerprint is what makes ``remove`` a narrow command
    instead of an ``rm`` with a nicer name.
    """

    from continuum.agents import TARGETS
    from continuum.agents import remove as remove_target

    removed, kept = [], []
    for target_id in _agents_targets(args):
        if remove_target(target_id, root=Path.cwd()):
            removed.append(TARGETS[target_id].path)
        else:
            kept.append(TARGETS[target_id].path)

    payload = {
        "command": f"continuum agents remove {_agents_selector(args)}",
        "removed": removed,
        "left_alone": kept,
    }
    lines = []
    for path in removed:
        lines.append(f"removed {path}")
    for path in kept:
        lines.append(f"left alone (not written by this generator): {path}")
    _emit(
        payload,
        "\n".join(lines) or "nothing to remove",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_agents_check(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Fail when a committed target no longer matches the source it came from.

    CORRUPTED is the right code: the file exists, carries our fingerprint,
    and no longer agrees with what that fingerprint claims, which is the
    same shape as any other failed integrity check in this codebase. An
    unmanaged target is a conflict rather than corruption and is reported
    without failing, since nothing this command owns is wrong.
    """

    from continuum.agents import check as check_target

    source = Path(args.source) if args.source else None
    try:
        results = [check_target(t, root=Path.cwd(), source=source) for t in _agents_targets(args)]
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    source_flag = f" --source {args.source}" if getattr(args, "source", None) else ""
    payload = {
        "command": f"continuum agents check {_agents_selector(args)}{source_flag}",
        "clean": all(r.state in ("current", "absent", "unmanaged") for r in results),
        "targets": [
            {"target": r.target.id, "path": str(r.path), "state": r.state, "detail": r.detail}
            for r in results
        ],
    }
    lines = [
        f"{r.target.path}: {r.state}" + (f" ({r.detail})" if r.state != "current" else "")
        for r in results
    ]
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK if payload["clean"] else ExitCode.CORRUPTED


def cmd_agents_list(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """List the instruction targets and what each IDE reads."""

    from continuum.agents import TARGETS

    payload = {
        "command": "continuum agents list",
        "targets": [{"id": t.id, "path": t.path, "summary": t.summary} for t in TARGETS.values()],
    }
    lines = ["Instruction targets:"]
    lines += [f"  {t.id:<15} {t.path:<34} {t.summary}" for t in TARGETS.values()]
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_doctor(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Report whether CONTINUUM works in the IDE this shell is sitting in.

    Exit codes reuse the existing vocabulary rather than adding near-duplicates
    to it, because the meanings map onto it exactly:

    * OK when every wired IDE is current and authorized. An IDE with nothing
      configured is not a failure and never blocks a pipeline. Neither is a
      registration whose command is a shell path expression such as
      ``${CLAUDE_PROJECT_DIR:-.}/.venv/bin/continuum-mcp``: the host expands
      that at spawn time and the doctor cannot, so the row is reported
      ``unresolved`` rather than read as a broken path. Re-running
      ``install`` here would be actively wrong, since it would replace the
      portable, committed expression with one machine's absolute path.
    * REQUIRES_REPAIR when a registration bakes a path that no longer
      resolves. Re-running ``continuum mcp install`` fixes it unaided, which
      is precisely what that code documents.
    * REQUIRES_HUMAN when any client is read-only-degraded. Re-baking the path
      does not grant the permission, and granting it automatically is the
      failure the authorization layer exists to prevent. Degradation outranks
      staleness for this reason: a pipeline that only retried on
      REQUIRES_REPAIR would loop forever.
    * UNSAFE for anything unclassified, so an unrecognised state can never be
      mistaken for permission to proceed.
    """

    from continuum.agents import diagnose

    try:
        report = diagnose.scan(
            root=Path(args.root) if args.root else None,
            home=Path(args.home) if args.home else None,
            deep=args.deep,
            timeout=args.timeout,
        )
    except OSError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    _emit(
        report.to_dict(),
        diagnose.render_report(report),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    if report.healthy:
        return ExitCode.OK
    if report.degraded:
        return ExitCode.REQUIRES_HUMAN
    if report.stale:
        return ExitCode.REQUIRES_REPAIR
    return ExitCode.UNSAFE


def cmd_gate(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Decide whether one tool call may proceed (issue #217).

    Designed as a pre-tool-use hook: exit 0 allows the call, exit 2 denies it
    with an actionable reason on stderr that the harness feeds back to the
    model. The decision is pure (:func:`continuum.gate.decide`); this command
    only resolves the run, loads the ledger projection and renders the
    verdict.

    Exit codes deliberately reuse the CLI contract where they agree: OK
    allows. Denial is reported as 2, which the CLI defines as NOT_FOUND but a
    hook transport defines as "block this tool call"; in both readings the
    caller must not proceed.
    """
    from continuum.actions.ledger import fold_action_events

    if args.payload_file:
        raw_text = Path(args.payload_file).read_text(encoding="utf-8")
    else:
        raw_text = sys.stdin.read()
    try:
        raw = json.loads(raw_text) if raw_text.strip() else None
    except json.JSONDecodeError as exc:
        # The payload cannot be matched against any pattern; there is nothing
        # to enforce, and blocking every call over a protocol hiccup would
        # make the harness unusable.
        print(f"gate: payload is not valid JSON ({exc}); allowing", file=err)
        return ExitCode.OK

    run_id = args.run_id
    if not run_id:
        active = storage.get_active_run()
        run_id = active.run_id if active else None

    config_path = Path(args.config) if args.config else Path(DEFAULT_GATE_CONFIG_PATH)
    try:
        config = load_gate_config(config_path)
        second_model = load_second_model_config(config_path)
    except GateConfigError as exc:
        print(f"gate: {exc}; denying until it is fixed", file=err)
        return 2

    if not isinstance(raw, dict):
        _emit(
            {"allow": True, "reason": "no payload"},
            "gate: no payload; allowing",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    tool_name = str(raw.get("tool_name") or "")
    tool_input_raw = raw.get("tool_input")
    tool_input: dict[str, Any] = dict(tool_input_raw) if isinstance(tool_input_raw, dict) else {}

    if config is not None and tool_name in config and run_id is None:
        print(
            f"gate: {tool_name} is gated but there is no active CONTINUUM run. "
            f"Start or resume one (continuum start / continuum_record_progress) first.",
            file=err,
        )
        return 2

    history = storage.read_all_events(run_id) if run_id is not None else []
    actions_by_key = fold_action_events(history)
    consumed = collect_consumed_authorities(history)
    raw_reasoning = raw.get("reasoning") or raw.get("primary_reasoning")
    primary_reasoning = str(raw_reasoning) if raw_reasoning is not None else None
    decision = gate_decide(
        config,
        tool_name,
        tool_input,
        run_id=run_id or "",
        actions_by_key=actions_by_key,
        consumed_authorities=consumed,
        second_model=second_model,
        primary_reasoning=primary_reasoning,
    )
    consensus_payload = decision.consensus.to_dict() if decision.consensus is not None else None
    if decision.allow:
        text_msg = f"[ok] allow: {decision.reason}"
        if decision.consensus is not None:
            text_msg += (
                f" [consensus: {decision.consensus.status}"
                + (
                    f" fallback={decision.consensus.fallback_applied}"
                    if decision.consensus.fallback_applied
                    else ""
                )
                + f" conf={decision.consensus.confidence:.2f}]"
            )
        _emit(
            {
                "allow": True,
                "reason": decision.reason,
                "tool": tool_name,
                **({"consensus": consensus_payload} if consensus_payload is not None else {}),
            },
            text_msg,
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK
    # A hook transport feeds stderr back to the model on a blocking exit, so
    # the actionable reason must live there; stdout keeps the machine view.
    print(f"[!!] deny: {decision.reason}", file=err)
    _emit(
        {
            "allow": False,
            "reason": decision.reason,
            "tool": tool_name,
            **({"consensus": consensus_payload} if consensus_payload is not None else {}),
        },
        "",
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )

    return 2


def _load_dotted(spec: str) -> Any:
    """Load a reconciler plugin from a dotted path 'module:Class'."""
    if ":" not in spec:
        raise ValueError(f"invalid reconciler specification '{spec}', expected 'module:ClassName'")
    mod_name, class_name = spec.split(":", 1)
    if not mod_name or not class_name:
        raise ValueError(f"invalid reconciler specification '{spec}', expected 'module:ClassName'")
    import importlib

    try:
        mod = importlib.import_module(mod_name)
    except Exception as exc:
        raise ValueError(f"failed to import module '{mod_name}': {exc}") from exc
    try:
        target = getattr(mod, class_name)
    except AttributeError as exc:
        raise ValueError(f"module '{mod_name}' has no attribute '{class_name}'") from exc
    try:
        return target() if isinstance(target, type) else target
    except Exception as exc:
        raise ValueError(f"failed to instantiate '{spec}': {exc}") from exc


def cmd_reconcile_auto(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Settle uncertain actions with registered probes (issue #218) and plugins (#765).

    Mutating by design (it appends ACTION_RECONCILED events through the
    ledger), which is why it is its own command rather than something
    `validate`/`resume` do implicitly: those stay read-only so the exit-code
    safety contract holds. With no registered probe for an action's type and no
    applicable plugin, that action is left exactly as the ledger holds it.

    Plugins are the framework-neutral counterpart of the probe registry: any
    ``ActionReconciler`` the operator names with ``--reconciler`` is dispatched
    over the actions the probes left pending. Both paths settle through the same
    ledger method, and neither can lower the other's caution: a plugin never
    un-settles what a probe decided, only advises on what it left open.
    """
    from continuum.actions.ledger import ActionLedger
    from continuum.plugins import ReconciliationOutcome, settle_with_reconcilers
    from continuum.reconcilers import (
        DEFAULT_RECONCILERS_PATH,
        ReconcilerConfigError,
        load_reconcilers,
        settle_authority,
        settle_run,
    )

    storage.get_run(args.run_id)
    try:
        probes = load_reconcilers(
            Path(args.config) if args.config else Path(DEFAULT_RECONCILERS_PATH)
        )
    except ReconcilerConfigError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR

    # Plugins resolve from dotted paths the operator named explicitly, never by
    # discovery: a reconcile must not execute code nobody asked it to run.
    specs: list[str] = list(getattr(args, "reconciler", None) or [])
    plugins: list[Any] = []
    for spec in specs:
        try:
            plugins.append(_load_dotted(spec))
        except ValueError as exc:
            print(f"error: {exc}", file=err)
            return ExitCode.ERROR

    # Authority probe path (issue #289c)
    authority_id = getattr(args, "authority", None)
    if authority_id:
        authority_report = settle_authority(
            storage, args.run_id, authority_id, probes, dry_run=args.dry_run
        )
        authority_payload = {
            "run_id": args.run_id,
            "dry_run": args.dry_run,
            **authority_report.as_dict(),
        }
        # Keep existing shape for actions report when authority path taken
        if authority_report.valid is True:
            line = f"authority {authority_id!r} still valid, reconciled and unblocked"
        elif authority_report.valid is False:
            line = f"authority {authority_id!r} not valid, remains blocked"
        else:
            line = f"authority {authority_id!r} probe could not determine validity"
        lines = [line, f"detail: {authority_report.detail}"]
        if args.dry_run:
            lines.append("dry run: nothing was written")
        _emit(
            authority_payload,
            "\n".join(lines),
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK if authority_report.valid is True else ExitCode.REQUIRES_HUMAN

    plugin_report = (
        settle_with_reconcilers(storage, args.run_id, plugins, dry_run=args.dry_run)
        if plugins
        else None
    )

    pending = ActionLedger(storage, args.run_id).pending()
    report = settle_run(storage, args.run_id, probes, dry_run=args.dry_run, strict=args.strict)
    # Discrepancy pass (issue #268): evidence that contradicts the ledger is a
    # review finding, never a silent re-settlement. Only artifact_check probes
    # have an independent reality to check against.
    from continuum.evidence import detect_discrepancies

    discrepancies = detect_discrepancies(storage, args.run_id, probes, flag=not args.dry_run)
    payload = {
        "run_id": args.run_id,
        "dry_run": args.dry_run,
        "strict": args.strict,
        **report.as_dict(),
        "discrepancies": [d.as_dict() for d in discrepancies],
    }
    if plugin_report is not None:
        payload["plugins"] = plugin_report.as_dict()
    lines = [
        f"pending actions: {len(pending)}, "
        f"settled: {report.settled} "
        f"(occurred {len(report.settled_true)}, not-occurred {len(report.settled_false)}), "
        f"unresolved: {len(report.unresolved)}, "
        f"no probe registered: {len(report.skipped_no_probe)}"
    ]
    if plugin_report is not None:
        lines.append(f"plugin reconcilers: {len(plugins)} registered")
        lines.append(
            f"settled: {plugin_report.settled} "
            f"(occurred {len(plugin_report.settled_true)}, not-occurred {len(plugin_report.settled_false)})"
        )
        for item in plugin_report.assessments:
            if item.outcome in (
                ReconciliationOutcome.CONFIRMED_OCCURRED,
                ReconciliationOutcome.CONFIRMED_NOT_OCCURRED,
            ):
                lines.append(f"  [ok] {item.action_type}: {item.reason}")
            else:
                lines.append(f"  [!!] {item.action_type}: {item.reason}")
    for action_type, detail in report.unresolved:
        lines.append(f"  [!!] {action_type}: {detail}")
    for finding in discrepancies:
        lines.append(f"  [!!] {finding.action_type}: {finding.detail}")
    if args.dry_run:
        lines.append("dry run: nothing was written")
    _emit(
        payload,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    remaining = len(pending) - report.settled
    if plugin_report is not None:
        if args.dry_run:
            return ExitCode.OK
        if plugin_report.escalated:
            return ExitCode.REQUIRES_HUMAN
        remaining -= plugin_report.settled
    if discrepancies:
        return ExitCode.REQUIRES_HUMAN
    return ExitCode.OK if remaining <= 0 else ExitCode.REQUIRES_HUMAN


def cmd_verify(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Re-audit the event chain for tampering."""
    # A run that does not exist has an empty, trivially valid chain. Reporting
    # that as "verified" would let `continuum verify $TYPO && deploy` succeed on
    # a name nobody has ever written to.
    if args.repair_index and not args.index:
        print("error: --repair-index requires --index", file=err)
        return ExitCode.ERROR

    storage.get_run(args.run_id)
    deep = getattr(args, "deep", False)
    report = storage.verify_events(args.run_id, deep=deep)
    payload = report.model_dump(mode="json")
    if deep:
        payload["deep"] = True
    if report.ok:
        text = f"Event chain verified: {report.checked} events, no violations."
        if deep:
            text += " Deep blob integrity verified."
    else:
        lines = [f"INTEGRITY FAILURE: {len(report.violations)} violation(s)"]
        lines += [f"  seq {v.sequence}: {v.kind}: {v.detail}" for v in report.violations[:20]]
        if len(report.violations) > 20:
            lines.append(
                f"... and {len(report.violations) - 20} more violation(s) omitted, see --json for full list"
            )
        trusted = report.trusted_through.get(args.run_id, 0)
        lines.append(f"  trusted through sequence {trusted}")
        text = "\n".join(lines)

    # Action index consistency (issue #216). The index is a projection of the
    # ACTION_* events, so any disagreement is drift in the projection, never
    # corruption of the truth, and repair is always safe.
    index_lines: list[str] = []
    if getattr(args, "index", False):
        drift: int | None = None
        has_index = hasattr(storage, "action_index_drift")
        rebuild = getattr(storage, "rebuild_action_index", None)
        if has_index:
            # Repair only a projection whose source of truth verified: a
            # tampered log must never be folded into the index (review 221).
            if args.repair_index and not report.ok:
                index_lines.append(
                    "[!!] action index repair refused: the event chain failed "
                    "verification; repair would launder tampered events"
                )
                payload["action_index_repair"] = "refused_chain_failed"
            else:
                drift = storage.action_index_drift()
                if drift and args.repair_index and rebuild is not None:
                    fixed = int(rebuild())
                    index_lines.append(
                        f"[ok] action index repaired from the log ({fixed} row(s) corrected)"
                    )
                    drift = storage.action_index_drift()
                elif drift:
                    index_lines.append(
                        f"[!!] action index drifted from the log ({drift} row(s)); "
                        f"run with --repair-index to rebuild it"
                    )
                else:
                    index_lines.append("[ok] action index matches the log")
        else:
            index_lines.append("[auto] this engine maintains no action index")
        text = text + "\n" + "\n".join(index_lines)
        payload["action_index_drift"] = drift

    # Integrity and coherence are different guarantees, and reporting only the
    # first let `verify` certify a run no projecting command could read (issue
    # #382). An unprojectable log is perfectly intact: the offending event was
    # written through the normal path and hashed like any other, so the chain
    # audit is right to pass it. Nothing in that audit evaluates whether the fold
    # satisfies its own invariants, which is the question an operator reaching for
    # a health command is actually asking.
    #
    # Archived events are folded alongside the live ones, because after
    # compaction (#239) the live log starts at the anchor and no longer contains
    # RUN_STARTED. Reading only the tail would report every compacted run as
    # unprojectable. `ActionLedger._replay` merges the two streams for the same
    # reason; the archive holds the prefix verbatim from sequence 1, so the union
    # is the whole history.
    #
    # Only attempted once the chain verified. Folding a tampered log to report
    # where it stops projecting would describe events that cannot be trusted to
    # say anything, the same reasoning that refuses action-index repair above.
    broken = None
    if report.ok:
        whole_log = [
            *storage.read_archived_events(args.run_id),
            *storage.read_events(args.run_id),
        ]
        broken = first_unprojectable_event(args.run_id, whole_log)
    if broken is not None:
        sequence, event_type, reason = broken
        payload["projectable"] = False
        payload["projection_failed_at"] = {
            "sequence": sequence,
            "type": event_type,
            "reason": reason,
        }
        text += "\n" + "\n".join(
            [
                f"PROJECTION FAILURE: the log stops folding at sequence {sequence} ({event_type})",
                f"  {reason}",
                "  The chain is intact; the state it folds to is not. Commands that",
                "  project (resume, status, inspect, replay, validate) fail until this",
                "  is repaired.",
            ]
        )
    elif report.ok:
        payload["projectable"] = True

    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    # Non-zero for either failure, so `continuum verify "$RUN" && ./resume.sh`
    # short-circuits. exitcodes.py states the rule: only a verified, usable run
    # exits 0, and a run that cannot be projected is not usable.
    return ExitCode.OK if report.ok and broken is None else ExitCode.CORRUPTED


def cmd_actions(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """List recorded side effects and flag any with unknown outcomes."""
    # As with verify: "no actions" for a nonexistent run would read as
    # "nothing outstanding", which is the opposite of the truth.
    storage.get_run(args.run_id)
    ledger = ActionLedger(storage, args.run_id)
    actions = ledger.all()
    payload = [a.model_dump(mode="json") for a in actions]

    if not actions:
        _emit(
            {"actions": []},
            "No actions recorded.",
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK

    lines = [f"{'STATUS':<16} {'TYPE':<28} EXTERNAL ID"]
    lines += [f"{a.status.value:<16} {a.action_type:<28} {a.external_id or '-'}" for a in actions]
    uncertain = [
        a
        for a in actions
        if a.status in (ActionStatus.UNKNOWN, ActionStatus.STARTED, ActionStatus.REQUIRES_REVIEW)
    ]
    if uncertain:
        lines.append("")
        lines.append(
            f"{len(uncertain)} action(s) with unresolved outcomes: reconcile before resuming."
        )
    _emit(
        {"actions": payload},
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.REQUIRES_HUMAN if uncertain else ExitCode.OK


def cmd_forget(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Enumerate memory writes for a tenant and tombstone them (issue #1417, parent #304).

    Every memory write is a ledger row keyed by tenant namespace, so enumeration
    answers a right-to-erasure order: it lists exactly what to delete from the
    target vector database and, unless ``--dry-run``, appends a
    ``MEMORY_TOMBSTONED`` event recording what was enumerated, why, and who
    authorised it. The chain keeps hashes, not plaintext, so logical deletion
    does not break ``verify()``. Physical removal of historical hashes is out of
    scope by design.

    Enumeration is an indexed read against the ``action_index`` projection
    rather than a fold over every run's log. When ``--run-id`` is given it is
    scoped to that run; otherwise it is store-wide, because memory identity is
    global to the store rather than to the run. The tombstone is written to the
    target run (explicit ``--run-id`` or the active run). Dry-run never writes.
    """
    tenant = getattr(args, "tenant", None)
    if not tenant or not str(tenant).strip():
        print("error: --tenant is required and must be non-empty", file=err)
        return ExitCode.ERROR
    tenant = str(tenant).strip()
    reason = getattr(args, "reason", "") or ""
    dry_run = bool(getattr(args, "dry_run", False))
    operator = (getattr(args, "operator", None) or "").strip()
    if not operator:
        try:
            operator = getpass.getuser()
        except (OSError, KeyError):
            print("error: cannot determine local user; pass --operator", file=err)
            return ExitCode.ERROR
    run_filter = getattr(args, "run_id", None)

    # Determine target run for tombstone (when not dry-run)
    target_run_id: str | None = run_filter
    if not dry_run and target_run_id is None:
        active = storage.get_active_run()
        target_run_id = active.run_id if active else None

    # Enumerate via the action_index projection: the ledger key is a digest of
    # the rendered identity, so the tenant is matched on the index's
    # rendered_key rather than by folding every run's full log.
    if run_filter:
        try:
            storage.get_run(run_filter)
        except Exception as exc:
            print(f"error: {exc}", file=err)
            return ExitCode.NOT_FOUND
    hits = storage.enumerate_tenant_memory(tenant, run_id=run_filter)
    record_keys = {hit["record_key"] for hit in hits}

    sorted_keys = sorted(record_keys)
    external_keys = sorted({h["rendered_key"] for h in hits})
    payload_out: dict[str, object] = {
        "tenant": tenant,
        "record_keys": sorted_keys,
        "external_keys": external_keys,
        "hits": hits,
        "dry_run": dry_run,
        "reason": reason,
        "operator": operator,
        "operator_authorization": operator,
    }
    lines = [f"Tenant {tenant!r}: {len(sorted_keys)} record(s) found"]
    if sorted_keys:
        for rk in sorted_keys:
            lines.append(f"  - {rk}")
        if external_keys:
            lines.append("External keys to purge:")
            for ek in external_keys:
                lines.append(f"    {ek}")
    else:
        lines.append("  (no matching memory records)")
    if dry_run:
        lines.append("Dry run: no tombstone written.")
    else:
        if not target_run_id:
            lines.append("No target run for tombstone; enumeration only.")
            payload_out["tombstone_run"] = None
        elif not sorted_keys:
            lines.append("Nothing to tombstone.")
            payload_out["tombstone_run"] = target_run_id
        else:
            try:
                storage.get_run(target_run_id)
            except Exception as exc:
                print(f"error: target run {target_run_id!r} not found: {exc}", file=err)
                return ExitCode.NOT_FOUND
            # Hashes are kept, plaintext record_keys are in the tombstone payload
            # but the historical chain retains hashes, so verify() stays intact.
            tombstone_payload = {
                "tenant": tenant,
                "record_keys": sorted_keys,
                "external_keys": external_keys,
                "record_key_pattern": f"{tenant}:*",
                "reason": reason,
                "operator": operator,
                "operator_authorization": operator,
                "hits": len(hits),
                "hashes_kept": True,
            }
            storage.append_event(
                target_run_id, EventType.MEMORY_TOMBSTONED, tombstone_payload, source=Origin.HUMAN
            )
            lines.append(f"Tombstone written to run {target_run_id!r} ({len(sorted_keys)} keys).")
            payload_out["tombstone_run"] = target_run_id
            payload_out["tombstone_sequence"] = storage.last_sequence(target_run_id)

    _emit(
        payload_out,
        "\n".join(lines),
        as_json=args.json,
        stream=out,
        palette=getattr(args, "_palette", None),
    )
    return ExitCode.OK


def cmd_contract(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Print the recovery contract for a run without acting on it.

    Read-only, but the exit status still carries the recovery mode, so a script
    can gate on the verdict without parsing the contract it just printed.
    """
    decision = RecoveryEngine(storage).assess(
        args.run_id, current_environment=_environment(args, args.run_id)
    )
    _emit(
        decision.contract.model_dump(mode="json"),
        render_contract(decision.contract),
        as_json=args.json,
        stream=out,
    )
    return exit_code_for(decision.mode)


def cmd_replay(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Re-derive state from events or simulate a recovery repair plan (--plan/--from-resume)."""
    run_id = getattr(args, "run_id", None) or getattr(args, "run_id_flag", None)
    plan_arg = getattr(args, "plan", None)
    from_resume = bool(getattr(args, "from_resume", False))

    if plan_arg and from_resume:
        print("error: pass either --plan or --from-resume, not both", file=err)
        return ExitCode.ERROR

    if not run_id:
        if from_resume or plan_arg:
            active = storage.get_active_run()
            if active is not None:
                run_id = active.run_id
        if not run_id:
            print("error: replay requires a run_id (positional or --run-id)", file=err)
            return ExitCode.ERROR

    # Check existence first: otherwise a typo'd name reports "never recorded
    # RUN_STARTED", which diagnoses the wrong problem entirely.
    storage.get_run(run_id)

    if plan_arg or from_resume:
        from continuum.recovery.simulate import load_repair_plan, simulate_recovery

        if plan_arg:
            try:
                loaded_plan, overrides = load_repair_plan(Path(plan_arg))
            except (FileNotFoundError, ValueError) as exc:
                print(f"error: {exc}", file=err)
                return ExitCode.ERROR
        else:
            loaded_plan, overrides = None, {}

        outcome = simulate_recovery(
            storage,
            run_id,
            plan=loaded_plan,
            plan_overrides=overrides,
            current_environment=_environment(args, run_id),
            expected_model=getattr(args, "model", None),
            strict_unknown=not getattr(args, "tolerate_unknown", False),
        )
        _emit(
            outcome.to_dict(),
            outcome.render(),
            as_json=args.json,
            stream=out,
            palette=getattr(args, "_palette", None),
        )
        return ExitCode.OK if outcome.would_resume else exit_code_for(outcome.post_mode)

    args.run_id = run_id
    # The window covers the run's full history, archived prefix included, so a
    # compacted run windows the same as one that was never compacted (issue
    # #1172). Compaction archives RUN_STARTED, and reading only the live tail
    # made every --upto on a compacted run fail with advice that could not
    # help: the event was in events_archive, not behind the window. This is the
    # same read cmd_events uses, so the two commands agree on what "the event
    # log" is. The bound is pushed into the engine, so a narrow window on a
    # heavily compacted run does not materialize the whole archive to discard
    # most of it.
    events = storage.read_all_events(args.run_id, upto=args.upto)

    stored = storage.latest_version(args.run_id)
    # A run is anchored when its *live* tail still carries the marker. An anchor
    # that has itself been archived belongs to a compaction a later one
    # superseded (#648): a window can contain it and still end short of the
    # current boundary, and restoring the current checkpoint would then serve
    # the boundary's state for a window that asked for an earlier one.
    anchored = any(e.type is EventType.EVENT_LOG_ANCHORED for e in storage.read_events(args.run_id))
    if anchored and stored is not None:
        base = CheckpointManager(storage).restore(args.run_id, replay=False).state
        if args.upto is None or args.upto > base.source_sequence:
            # Compacted run (#239): fold the restored checkpoint state forward
            # over the post-anchor tail; the archived prefix lives in
            # events_archive and is deep-audited by verify. A windowed request
            # reaches this branch too (#1172): the tail below is already cut by
            # the window, so --upto narrows what is folded without shutting the
            # anchored path out.
            from continuum.state.semantic import project_incremental, weakest_origin_over

            # The anchor event sits exactly at the base boundary; folding it
            # would trip the monotonic-sequence check. Everything the archive
            # holds is at or before that boundary, so this also drops the
            # archived prefix.
            tail = [e for e in events if e.sequence > base.source_sequence]
            # The base state cannot reconstruct the trust watermark its own
            # fold held (#1933): seed from the sources of the events it
            # folded (still readable here, archived or not) so this replay
            # stamps derived trust exactly like a fresh read of the same log.
            weakest = weakest_origin_over([e for e in events if e.sequence <= base.source_sequence])
            state, _report = project_incremental(args.run_id, tail, base=base, weakest_seed=weakest)
            # Verify for real: re-fold only the stored version's own prefix and
            # compare fingerprints, exactly as the plain path's
            # _verify_against_stored does. A hardcoded pass here silently
            # retired the corruption contract for every compacted run.
            at_stored, _ = project_incremental(
                args.run_id,
                [e for e in tail if e.sequence <= stored.source_sequence],
                base=base,
                weakest_seed=weakest,
                on_unprojectable="degrade",
            )
            matches = state_fingerprint(at_stored) == state_fingerprint(stored)
            where = f"checkpoint v{stored.version} at sequence {stored.source_sequence}"
            verification = (
                f"anchored run: {'matches stored version' if matches else 'DOES NOT match stored version'} at {where}; "
                f"{len(tail)} tail event(s) folded, prefix audited in events_archive"
            )
            payload = {
                "run_id": args.run_id,
                "events_replayed": len(events),
                "completed": state.progress.completed,
                "source_sequence": state.source_sequence,
                "verified": matches,
                "verification": verification,
            }
            _emit(
                payload,
                f"Replayed {len(events)} events -> {state.progress.completed} completed, "
                f"{len(state.decisions)} decision(s), {len(state.findings)} finding(s)\n"
                f"Verification: {verification}",
                as_json=args.json,
                stream=out,
                palette=getattr(args, "_palette", None),
            )
            if not matches:
                print(
                    f"replayed state does not match the stored version for run {args.run_id}",
                    file=err,
                )
                return ExitCode.CORRUPTED
            return ExitCode.OK
        # The window ends at or before the anchor boundary, so everything it
        # covers sits in the archived prefix. The checkpoint holds the state
        # *at* the boundary, past what was asked for, and folding it forward
        # over an empty tail would report the boundary's state for an earlier
        # window. The plain path below folds that prefix from scratch instead,
        # which is exactly what an uncompacted run does for the same window.

    if args.upto is not None and not any(e.type == EventType.RUN_STARTED for e in events):
        raise ValueError(
            f"--upto {args.upto} excludes the RUN_STARTED event for run "
            f"{args.run_id!r}; increase --upto or omit it to replay from the "
            f"beginning"
        )

    # Degrade, not raise (issue #383): replay is a diagnostic, and a poisoned
    # log is exactly what it is asked about. A partial fold is reported as
    # such and fails the command below instead of passing as a full replay.
    state = project(args.run_id, events, on_unprojectable="degrade")

    verified, verification = _verify_against_stored(args.run_id, storage)

    payload = {
        "run_id": args.run_id,
        "events_replayed": len(events),
        "completed": state.progress.completed,
        "source_sequence": state.source_sequence,
        "verified": verified,
        "verification": verification,
    }
    text = (
        f"Replayed {len(events)} events -> {state.progress.completed} completed, "
        f"{len(state.decisions)} decision(s), {len(state.findings)} finding(s)\n"
        f"Verification: {verification}"
    )
    if state.status is StateStatus.INVALID:
        payload["projection_failed_at"] = {
            "sequence": state.unprojectable_at_sequence,
            "type": state.unprojectable_event_type,
            "reason": state.unprojectable_reason,
        }
        text += "\n" + "\n".join(_degraded_lines(state))
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    if verified is False:
        print(
            f"replayed state does not match the stored version for run {args.run_id}",
            file=err,
        )
        return ExitCode.CORRUPTED
    if state.status is StateStatus.INVALID:
        # The prefix folded but the log disagrees with itself past the break,
        # so this replay certifies nothing and must not exit 0.
        return ExitCode.CORRUPTED
    return ExitCode.OK


def _verify_against_stored(run_id: str, storage: Storage) -> tuple[bool | None, str]:
    """Re-derive the stored version's own prefix and check it still projects to it.

    Returns (verified, human description). ``None`` means the comparison was not
    attempted, which is reported rather than quietly counted as a pass; a
    silent no-op that looks like a check is the bug this replaces.

    The prefix matters. A stored version is the projection of events up to its
    ``source_sequence``, and the log has usually grown since it was written, so
    comparing it against a replay of the *whole* log would report corruption for
    any run that simply did more work after its last checkpoint. Re-folding the
    same prefix is the invariant SemanticState actually promises: "folding the
    same prefix again must yield an equal state".

    This is why verification does not depend on ``--upto``: the prefix is chosen
    from the stored version, not from what the caller asked to display.
    """
    stored = storage.latest_version(run_id)
    if stored is None:
        return None, "skipped (no stored version to compare against)"
    # The stored prefix may live in events_archive: a compacted run's boundary
    # checkpoint derives from archived events, and reading only the live tail
    # would replay nothing and report a sound version as corrupt (issue #1172).
    prefix = storage.read_all_events(run_id, upto=stored.source_sequence)
    replayed = project(run_id, prefix, on_unprojectable="degrade")
    where = f"version {stored.version} at sequence {stored.source_sequence}"
    if replayed.status is StateStatus.INVALID:
        # Name the break rather than a bare mismatch: the stored version may be
        # perfectly sound, and the interesting fact is that the log can no
        # longer reproduce it (issue #383).
        return (
            False,
            f"log stops folding at sequence {replayed.unprojectable_at_sequence} "
            f"before reaching stored {where}: {replayed.unprojectable_reason}",
        )
    if state_fingerprint(replayed) == state_fingerprint(stored):
        return True, f"matches stored {where}"
    return False, f"DOES NOT match stored {where}"


def cmd_export_evidence(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Export a run's evidence as content-addressed JSON lines (issue #395).

    Pure read, zero new dependencies. Each line is a primitive with
    content_hash and prev_hash so a receiver can detect truncation or
    tampering by recomputing the chain exactly as verify() does.
    """
    from continuum.interchange.evidence import export_evidence

    primitives = export_evidence(storage, args.run_id)
    for prim in primitives:
        print(json.dumps(prim.model_dump(mode="json"), sort_keys=True, default=str), file=out)
    if hasattr(out, "flush"):
        out.flush()
    return ExitCode.OK


def cmd_benchmark(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Run the recovery and idempotency benchmarks and report both.

    Uses its own throwaway stores, so the configured database is untouched. The
    idempotency pass runs a quarter of ``--total``, since it attempts every
    action twice across four strategies. ``--json`` appends the machine
    readable payload after the tables rather than replacing them.
    """
    import json

    from continuum.benchmark import (
        render,
        render_idempotency,
        run_benchmark,
        run_idempotency_benchmark,
    )

    total = getattr(args, "total", 200) or 200
    recovery = run_benchmark(total=total)
    idem = run_idempotency_benchmark(total=max(1, total // 4))
    print(render(recovery), file=out)
    print(file=out)
    print(render_idempotency(idem), file=out)
    if getattr(args, "json", False):
        payload = {
            "recovery": [r.as_dict() for r in recovery],
            "idempotency": [r.as_dict() for r in idem],
        }
        print(json.dumps(payload, indent=2), file=out)
    return ExitCode.OK


def _write_private_key(path: Path, pem: str) -> int:
    """Write an unencrypted private key PEM at 0600 and return the mode applied.

    The PEM is PKCS8 with no encryption, so the file mode is the only barrier
    between the key material and every other local user. ``Path.write_text``
    would create it at 0666 masked by the ambient umask (0644 out of the box),
    which is world-readable. Opening through ``os.open`` with an explicit mode
    creates the file owner-only from the start, with no window at 0644.

    A pre-existing file is narrowed too: ``open(2)`` ignores the mode argument
    when the file already exists, so a 0644 key being overwritten would keep its
    old mode without the explicit ``chmod``.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise
    with handle:
        handle.write(pem)
    # The mode argument above is ignored when the path already existed, so an
    # overwritten key still needs narrowing.
    os.chmod(path, 0o600)
    return stat.S_IMODE(os.stat(path).st_mode)


def cmd_attest_keygen(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Generate an Ed25519 signer key pair for event-chain attestation.

    Does not touch storage: key custody is the operator's responsibility, so the
    tool only writes the two PEM files and says where they went. The private key
    is written owner-only (0600): it is unencrypted PKCS8, so a world-readable
    file would hand raw signing material to every local user (#1056).
    """
    private_pem, public_pem = generate_keypair()
    priv_path = Path(args.out) if args.out else Path("signer.pem")
    pub_path = Path(args.pub) if args.pub else priv_path.with_suffix(priv_path.suffix + ".pub")
    applied = _write_private_key(priv_path, private_pem)
    pub_path.write_text(public_pem, encoding="utf-8")
    payload = {"private_key": str(priv_path), "public_key": str(pub_path)}
    text = (
        f"Wrote private key {priv_path} (mode {applied:o}, owner-only) and "
        f"public key {pub_path}. Keep the private key secret."
    )
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_attest(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Sign the current head of a run's event chain into an attestation document.

    The signed point is the run's latest event: its sequence number and the
    event-log root hash. The document is portable and self-contained, so it can
    be handed to any third party who then runs ``attest-verify`` against their
    own copy of the store.
    """
    storage.get_run(
        args.run_id
    )  # Raising RunNotFound here is better than a silent empty attestation.
    events = storage.read_events(args.run_id)
    if not events:
        raise ValueError(f"run {args.run_id!r} has no events to attest")
    head = events[-1]
    if head.hash is None:
        raise ValueError(f"run {args.run_id!r} head event has no hash; the chain is incomplete")

    key_path = args.key or os.environ.get("CONTINUUM_SIGNER_KEY")
    if not key_path:
        raise ValueError("no signing key: pass --key PATH or set CONTINUUM_SIGNER_KEY")
    private_pem = Path(key_path).read_text(encoding="utf-8")
    signer = args.signer or os.environ.get("CONTINUUM_SIGNER")

    wid = None
    if getattr(args, "workload_identity", None):
        from continuum.security.workload_identity import WorkloadIdentity

        wid = WorkloadIdentity(spiffe_id=args.workload_identity)
    elif getattr(args, "spiffe", False) or getattr(args, "workload_provider", None):
        from continuum.security.workload_identity import (
            WorkloadIdentityError,
            resolve_workload_provider,
        )

        provider_name = _workload_provider_name(args)
        try:
            provider = resolve_workload_provider(provider_name)
            wid = provider.get_identity()
        except WorkloadIdentityError as exc:
            # A missing socket or a missing [spiffe] extra is the common case,
            # not an internal failure: report the actionable diagnostic the
            # provider already carries instead of an unhandled traceback.
            print(f"error: cannot acquire workload identity: {exc}", file=err)
            return ExitCode.ERROR

    attest = sign_chain(
        private_pem,
        args.run_id,
        head.sequence,
        head.hash,
        signer=signer,
        workload_identity=wid,
    )
    doc = attest.to_dict()

    if args.out:
        Path(args.out).write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")
        payload = {"attestation_file": args.out, **doc}
        text = f"Attestation written to {args.out} (seq {head.sequence}, hash {head.hash[:12]}...)"
    else:
        payload = doc
        text = json.dumps(doc, indent=2, sort_keys=True)
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_attest_verify(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Verify a signed attestation against the run's live event chain.

    Outcomes:
      SIGNED             : signature valid and live chain still matches the signed point.
      IDENTITY_MISMATCH  : signature valid but workload identity constraint was violated.
      ALTERED            : signature valid but the chain changed after signing.
      UNTRUSTED          : the signature does not verify against the embedded public key.
    """
    storage.get_run(args.run_id)
    doc = json.loads(Path(args.attest).read_text(encoding="utf-8"))

    events = storage.read_events(args.run_id)
    live_hash = events[-1].hash if events else None
    live_seq = events[-1].sequence if events else 0

    integrity = storage.verify_events(args.run_id)
    chain_intact = integrity.ok

    expected_wid = getattr(args, "expected_workload_identity", None)
    require_wid = getattr(args, "require_workload_identity", False)
    provider_name = _workload_provider_name(args)

    identity_provider = None
    if getattr(args, "spiffe", False) or provider_name:
        from continuum.security.workload_identity import resolve_workload_provider

        try:
            identity_provider = resolve_workload_provider(provider_name)
        except Exception as exc:
            payload = {
                "run_id": args.run_id,
                "verdict": "UNTRUSTED",
                "reason": f"workload identity provider error: {exc}",
            }
            _emit(
                payload,
                f"Attestation UNTRUSTED: workload identity provider unavailable ({exc}).",
                as_json=args.json,
                stream=out,
                palette=getattr(args, "_palette", None),
            )
            return ExitCode.CORRUPTED

    # The signature seals the document as a whole, bound identity included, so
    # it is validated on its own first: a document whose signature does not
    # verify is UNTRUSTED whatever identity it claims, and only a *validly
    # signed* document that then fails an identity constraint is
    # IDENTITY_MISMATCH. Folding the constraints into this call instead would
    # report a mismatched (but correctly signed) identity as a forged document.
    signature_valid = verify_attestation(doc)
    # The identity constraints are the library's to evaluate, not a second
    # hand-rolled copy here, so the verdict cannot drift from what
    # verify_attestation enforces (including a missing binding failing closed
    # when a provider or a requirement was requested).
    identity_valid = verify_attestation(
        doc,
        expected_workload_identity=expected_wid,
        identity_provider=identity_provider,
        require_workload_identity=bool(require_wid),
    )
    chain_match = doc.get("chain_hash") == live_hash
    seq_match = doc.get("trusted_through_seq") == live_seq

    wid_bound = doc.get("workload_identity")

    if not signature_valid:
        # An invalid signature is UNTRUSTED whatever the identity claim says:
        # reporting IDENTITY_MISMATCH for a forged document would imply the
        # signature held and only the identity differed.
        verdict = "UNTRUSTED"
    elif not identity_valid:
        verdict = "IDENTITY_MISMATCH"
    elif not chain_intact or not chain_match or not seq_match:
        verdict = "ALTERED"
    else:
        verdict = "SIGNED"

    payload = {
        "run_id": args.run_id,
        "verdict": verdict,
        "signature_valid": signature_valid,
        "identity_valid": identity_valid,
        "chain_match": chain_match,
        "chain_intact": chain_intact,
        "signer": doc.get("signer"),
        "signed_seq": doc.get("trusted_through_seq"),
        "live_seq": live_seq,
    }
    if wid_bound:
        payload["workload_identity"] = wid_bound

    if verdict == "SIGNED":
        wid_str = f" [identity: {wid_bound.get('spiffe_id')}]" if wid_bound else ""
        text = (
            f"Attestation SIGNED by {doc.get('signer')} for seq {doc.get('trusted_through_seq')}{wid_str}; "
            f"chain matches."
        )
    elif verdict == "IDENTITY_MISMATCH":
        bound_id = wid_bound.get("spiffe_id") if isinstance(wid_bound, dict) else None
        if expected_wid:
            text = (
                f"Attestation IDENTITY_MISMATCH: sealed identity {bound_id!r} does not match "
                f"expected identity {expected_wid!r}."
            )
        elif not wid_bound:
            text = (
                "Attestation IDENTITY_MISMATCH: the attestation carries no workload "
                "identity, but an identity constraint was requested."
            )
        else:
            text = (
                f"Attestation IDENTITY_MISMATCH: workload identity provider "
                f"rejected the sealed identity {bound_id!r}."
            )
    elif verdict == "ALTERED":
        if not chain_intact:
            text = (
                f"Attestation ALTERED: the event chain no longer verifies "
                f"({len(integrity.violations)} violation(s)); run "
                f"`continuum verify {args.run_id}` for the specific events."
            )
        else:
            text = (
                f"Attestation ALTERED: chain changed since signing "
                f"(signed seq {doc.get('trusted_through_seq')} vs live {live_seq})."
            )
    else:
        text = "Attestation UNTRUSTED: signature does not verify against the embedded key."
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK if verdict == "SIGNED" else ExitCode.CORRUPTED


_PEM_BLOCK = re.compile(r"-----BEGIN(?: [A-Z]+)* KEY-----[\s\S]*?-----END(?: [A-Z]+)* KEY-----")


def _pem_blocks(text: str) -> list[str]:
    """Every complete PEM block in ``text``, so a keyring file parses like a single key."""
    return [match.group(0) for match in _PEM_BLOCK.finditer(text)]


def _load_signing_key(args: argparse.Namespace) -> str:
    """Read the issuer key from ``--key`` or ``CONTINUUM_SIGNER_KEY``."""
    key_path = args.key or os.environ.get("CONTINUUM_SIGNER_KEY")
    if not key_path:
        raise ValueError("no signing key: pass --key PATH or set CONTINUUM_SIGNER_KEY")
    try:
        return Path(key_path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read signing key {key_path!r}: {exc}") from exc


def _run_head(storage: Storage, run_id: str) -> tuple[int, str]:
    """The live chain point (sequence, head hash) a token binds."""
    storage.get_run(run_id)
    events = storage.read_events(run_id)
    if not events:
        raise ValueError(f"run {run_id!r} has no events to attest")
    head = events[-1]
    if head.hash is None:
        raise ValueError(f"run {run_id!r} head event has no hash; the chain is incomplete")
    return head.sequence, head.hash


def cmd_lineage_issue(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Issue a portable lineage token delegating this run's provenance downstream.

    Binds the run's sealed recovery contract and an event-chain attestation of
    its live head under one issuer signature. The token is evidence of origin
    and delegation only: it authorizes nothing on the source run, and the
    downstream holder verifies it with ``lineage-verify``.
    """
    private_pem = _load_signing_key(args)
    seq, chain_hash = _run_head(storage, args.run_id)
    signer = args.signer or os.environ.get("CONTINUUM_SIGNER")

    # The contract is re-derived read-only, exactly as `show-contract` derives
    # it, so the token binds terms the engine actually reached rather than terms
    # the caller asserted. `assess` never writes.
    contract = (
        RecoveryEngine(storage)
        .assess(args.run_id, current_environment=_environment(args, args.run_id))
        .contract
    )

    if args.attest:
        # Bind an attestation a third party already signed, which may be a
        # different key from the issuer's: attesting a chain and delegating work
        # are separate acts.
        try:
            attestation = json.loads(Path(args.attest).read_text(encoding="utf-8"))
        except OSError as exc:
            print(f"error: cannot read attestation {args.attest!r}: {exc}", file=err)
            return ExitCode.NOT_FOUND
    else:
        attestation = sign_chain(private_pem, args.run_id, seq, chain_hash, signer=signer).to_dict()

    token = issue_token(
        contract,
        attestation,
        private_pem,
        purpose=args.purpose,
        audience=args.audience,
        issuer=signer,
        expires_at=args.expires_at or None,
        ttl_seconds=None if args.expires_at else args.ttl,
    )
    doc = token.to_dict()

    if args.out:
        Path(args.out).write_text(token.to_canonical_json() + "\n", encoding="utf-8")
        payload = {"token_file": args.out, **doc}
        text = (
            f"Lineage token written to {args.out} (run {token.run_id}, "
            f"checkpoint v{token.checkpoint_version}, seq {token.trusted_through_seq}, "
            f"expires {token.expires_at})."
        )
    else:
        payload = doc
        text = token.to_canonical_json()
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK


def cmd_lineage_verify(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
    """Verify a lineage token a downstream handoff produced.

    Checks the issuer signature, expiry, audience and the referenced run /
    checkpoint without writing state. A ``run_id`` is optional: with one, the
    sealed contract is re-derived and its seal compared to the token's; without
    one, the token is verified on its own contents, which is what a verifier
    with no access to the source store needs.
    """
    try:
        raw = Path(args.token).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"error: cannot read token {args.token!r}: {exc}", file=err)
        return ExitCode.NOT_FOUND

    contract = None
    if args.run_id:
        storage.get_run(args.run_id)
        # Read-only: the verifier confirms the sealed terms the token claims,
        # and never mutates the source run it is only reading.
        contract = (
            RecoveryEngine(storage)
            .assess(args.run_id, current_environment=_environment(args, args.run_id))
            .contract
        )

    trusted = None
    if args.trusted_keys:
        # A keyring file may hold several public keys; each complete PEM block
        # becomes one trusted issuer identity.
        trusted = set(_pem_blocks(args.trusted_keys.read_text(encoding="utf-8")))
    elif args.issuer_key:
        trusted = set(_pem_blocks(Path(args.issuer_key).read_text(encoding="utf-8")))

    verification = verify_token(
        raw,
        expected_audience=args.audience,
        trusted_issuers=trusted,
        contract=contract,
        expected_run_id=args.run_id,
    )
    parsed = verification.token
    token_run = parsed.run_id if parsed else None

    payload = {
        "run_id": token_run,
        "verdict": verification.verdict.value,
        "reasons": verification.reasons,
        "advisories": verification.advisories,
        "issuer_key_id": key_id(parsed.public_key) if parsed else None,
        "issuer": parsed.issuer if parsed else None,
        "audience": parsed.audience if parsed else None,
        "purpose": parsed.purpose if parsed else None,
        "expires_at": parsed.expires_at if parsed else None,
    }
    if verification.verdict is TokenVerdict.VALID:
        if parsed is None:  # Only MALFORMED reports without a parsed token.
            raise ValueError("a VALID verdict must carry the parsed token")
        text = (
            f"Lineage token VALID for run {token_run} (checkpoint v"
            f"{parsed.checkpoint_version}, seq {parsed.trusted_through_seq}); "
            f"issuer {parsed.issuer or key_id(parsed.public_key)}, purpose {parsed.purpose!r}."
        )
        if verification.advisories:
            text += " Advisory: " + "; ".join(verification.advisories)
    else:
        text = f"Lineage token {verification.verdict.value}: " + "; ".join(
            verification.reasons or ["the token was rejected"]
        )
        if verification.advisories:
            text += " Advisory: " + "; ".join(verification.advisories)
    _emit(payload, text, as_json=args.json, stream=out, palette=getattr(args, "_palette", None))
    return ExitCode.OK if verification.verdict is TokenVerdict.VALID else ExitCode.CORRUPTED


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    """Build the full ``continuum`` parser, subcommands included.

    Every subcommand sets ``func`` as a default, so :func:`main` dispatches on
    the parsed namespace alone and never on the command name.
    """
    parser = argparse.ArgumentParser(
        prog="continuum",
        description="Semantic recovery layer for long-running AI agents.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"continuum {__version__}",
        help="print the version and exit.",
    )
    parser.add_argument(
        "--db",
        default=_default_db(),
        help=f"storage URL or path (default: {_default_db()}).",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON.")
    colour = parser.add_mutually_exclusive_group()
    colour.add_argument(
        "--color",
        "--colour",
        dest="color",
        action="store_true",
        default=None,
        help="force colour even when not writing to a terminal.",
    )
    colour.add_argument(
        "--no-color",
        "--no-colour",
        dest="color",
        action="store_false",
        help="disable colour.",
    )

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    # `--json` is a global flag, but newcomers check `continuum <cmd> --help` and
    # never saw it there, so they missed JSON output entirely (#328). Hang it off
    # a parent parser every subcommand inherits, so it shows in every subcommand's
    # help. ``default=argparse.SUPPRESS`` keeps a subcommand-position ``--json``
    # from shadowing the global flag back to False when omitted (the #677 pattern).
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="emit machine-readable JSON (same as the global flag).",
    )

    def add(name: str, func: Any, help_text: str) -> argparse.ArgumentParser:
        """Register a subcommand bound to ``func``, returning it for more arguments."""
        p = sub.add_parser(name, help=help_text, description=help_text, parents=[json_parent])
        p.set_defaults(func=func)
        return p

    def with_run(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        """Add the positional ``run_id`` every run-scoped subcommand takes."""
        p.add_argument("run_id", help="the run to operate on.")
        return p

    def with_env(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        """Add the repeatable ``--env NAME=VERSION`` flag for staleness checks."""
        p.add_argument(
            "--env",
            action="append",
            metavar="NAME=VERSION",
            help="declare a current environment resource (repeatable).",
        )
        return p

    add("init", cmd_init, "Create storage.")
    add("runs", cmd_runs, "List runs.").add_argument(
        "--limit", type=int, default=20, help="show at most N runs (default: 20)."
    )

    start = with_run(add("start", cmd_start, "Create a run with a goal. Mutates storage."))
    start.add_argument("--goal", required=True, help="what the run is trying to achieve.")
    start.add_argument("--parent", default=None, help="attach as a child of this run.")
    start.add_argument(
        "--a2a-task",
        dest="a2a_task",
        default=None,
        help="external A2A task id to record in metadata.",
    )

    inspect = with_run(add("inspect", cmd_inspect, "Show semantic state."))
    inspect.add_argument("--version", type=int, dest="version", help="inspect a past version.")

    status = with_run(add("status", cmd_status, "Show run status."))
    status.add_argument(
        "--provenance",
        action="store_true",
        help="render the canonical provenance view (issue #148).",
    )

    with_run(add("history", cmd_history, "List state versions and checkpoints."))

    prov_parser = with_run(add("provenance", cmd_provenance, "Show provenance DAG. Read-only."))
    prov_parser.add_argument(
        "--dot", action="store_true", help="emit Graphviz DOT with per-node Origin color"
    )
    prov_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="show at most N nodes, display only; the graph behind staleness stays whole",
    )
    prov_parser.add_argument(
        "--offset", type=int, default=0, help="skip the first M nodes in sequence order"
    )
    impact = with_run(
        add("impact", cmd_impact, "Show downstream impact of an evidence item. Read-only.")
    )
    impact.add_argument(
        "--evidence", required=True, help="evidence event id or payload evidence_id"
    )
    impact.add_argument(
        "--limit",
        type=int,
        default=None,
        help="show at most N downstream nodes, display only",
    )
    impact.add_argument("--offset", type=int, default=0, help="skip the first M downstream nodes")

    events = with_run(add("events", cmd_events, "List recorded events."))
    events.add_argument("--after", type=int, default=0, help="list events with sequence > N.")
    events.add_argument("--upto", type=int, default=None, help="list events with sequence <= N.")

    diff = add("diff", cmd_diff, "Compare two state versions or checkpoints.")
    diff.add_argument(
        "run_id",
        nargs="?",
        default=None,
        help="the run to operate on (optional with --checkpoint <full-id>).",
    )
    diff.add_argument(
        "from_version", nargs="?", type=int, default=None, help="state version to compare from."
    )
    diff.add_argument(
        "to_version", nargs="?", type=int, default=None, help="state version to compare to."
    )
    diff.add_argument(
        "--checkpoint",
        dest="checkpoints",
        nargs="+",
        metavar="CP",
        default=None,
        help=(
            "compare checkpoint(s): pass <id1> <id2> to compare two checkpoints, "
            "or <id1> alone to compare against the live run state."
        ),
    )

    validate = with_env(with_run(add("validate", cmd_validate, "Validate state. Read-only.")))
    validate.add_argument("--model", help="model that will run the resumed agent.")
    validate.add_argument(
        "--tolerate-unknown",
        action="store_true",
        help="treat unknown environment resources as satisfying the contract.",
    )
    validate.add_argument(
        "--dashboard", action="store_true", help="render the Phase 14 recovery dashboard."
    )

    with_run(add("health", cmd_health, "Advisory prefix-trust health check. Read-only."))
    policy_review = add(
        "policy-review",
        cmd_policy_review,
        "Advisory per-action-type report over recovery history. Read-only.",
    )
    policy_review.add_argument(
        "run_id",
        nargs="?",
        default=None,
        help="limit the report to one run; omit to review every run.",
    )
    # health is advisory only; it never gates, never moves mode, never changes exit code
    # (issue #401). It reports trust_score with per-dimension breakdown.

    # The analyser folds the archive alongside the live log, so it stays correct
    # after compaction (issue #1427).
    report = with_run(add("report", cmd_report, "Analyse a run's history. Read-only."))
    report.add_argument(
        "--trajectory",
        action="store_true",
        help="distil claims, uncertain side effects, scar rate and stall sites "
        "from the archive and the active log.",
    )
    # ``--json`` reaches this subparser through ``json_parent`` like every
    # other one; the #677 SUPPRESS default it needed already lives there, so
    # re-adding it here raised a conflicting-option error.

    resume = with_env(add("resume", cmd_resume, "Decide how a run may resume."))
    resume.add_argument(
        "run_id",
        nargs="?",
        default=None,
        help="the run to resume; omit to resume the most recently active run.",
    )
    resume.add_argument("--model", help="model that will run the resumed agent.")
    resume.add_argument(
        "--tolerate-unknown",
        action="store_true",
        help="treat unknown environment resources as satisfying the contract.",
    )
    resume.add_argument("--repair", action="store_true", help="record the repair plan.")
    resume.add_argument(
        "--pinning",
        default=None,
        help="JSON object of environment pins to diff against the run (issue #241).",
    )
    resume.add_argument(
        "--webhooks-config",
        dest="webhooks_config",
        default=None,
        help="webhook registry to notify on request_human (default: .continuum/webhooks.json).",
    )
    resume.add_argument(
        "--attest",
        default=None,
        help="path to signed attestation JSON that must verify before resuming (issue #745).",
    )
    resume.add_argument(
        "--require-workload-identity",
        default=None,
        help="expected SPIFFE ID or requirement that attestation carries verified identity (issue #745).",
    )
    resume.add_argument(
        "--workload-provider",
        default=None,
        help="workload provider to verify identity against ('spiffe' or 'fake', issue #745).",
    )
    resume.add_argument(
        "--spiffe",
        action="store_true",
        help="verify identity against active SPIFFE Workload API (issue #745).",
    )

    notify_test = add(
        "notify-test", cmd_notify_test, "POST a test notification to every configured webhook."
    )
    notify_test.add_argument(
        "run_id",
        nargs="?",
        default=None,
        help="optional run id to include in the test payload's deep link.",
    )
    notify_test.add_argument(
        "--webhooks-config",
        dest="webhooks_config",
        default=None,
        help="webhook registry to probe (default: .continuum/webhooks.json).",
    )

    confirm = with_env(
        with_run(add("confirm", cmd_confirm, "Confirm self-reported state so the run may resume."))
    )
    confirm.add_argument("--model", help="model that will run the resumed agent.")
    confirm.add_argument(
        "--tolerate-unknown",
        action="store_true",
        help="treat unknown environment resources as satisfying the contract.",
    )
    confirm.add_argument(
        "--scope",
        nargs="+",
        choices=["goal", "progress", "pin", "constraints"],
        default=None,
        help="confirm only these components (default: goal and progress).",
    )

    review = with_run(
        add(
            "review",
            cmd_review,
            "Deferred review queue and priority batching for confirmations.",
        )
    )
    review.add_argument(
        "--approve",
        metavar="REVIEW_ID",
        default=None,
        help="approve an individual review item by id.",
    )
    review.add_argument(
        "--revoke",
        metavar="REVIEW_ID",
        default=None,
        help="revoke a review item by id.",
    )
    review.add_argument(
        "--reason",
        default=None,
        help="reason for revoking a review item.",
    )
    review.add_argument(
        "--approve-low-risk",
        action="store_true",
        dest="approve_low_risk",
        help="bulk-approve all pending items at or below the risk threshold.",
    )
    review.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="maximum risk score for --approve-low-risk (default: blast radius threshold).",
    )
    review.add_argument(
        "--reviewer",
        default="operator",
        help="reviewer identity to record on approval (default: operator).",
    )
    review.add_argument(
        "--policy",
        default=None,
        help="path to escalation policy file (default: .continuum/escalation.json).",
    )

    complete = with_run(add("complete", cmd_complete, "Close a run as done. Mutates storage."))
    complete.add_argument("--summary", default=None, help="one-line closing note.")

    budget_cmd = with_run(add("budget", cmd_budget, "Retry-budget usage per action type."))
    budget_cmd.add_argument(
        "--config",
        default=None,
        help="budget registry path (default: .continuum/budgets.json).",
    )
    budget_cmd.add_argument(
        "--ledger-dir",
        default=None,
        help="directory holding recovery ledgers.",
    )

    tree_parser = with_run(add("tree", cmd_tree, "Show a parent run and its children."))
    tree_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="show at most this many children, newest first (default: all).",
    )

    fork_cmd = with_run(
        add("fork", cmd_fork, "Approve a divergent continuation as a child run. Mutates storage.")
    )
    fork_cmd.add_argument("--reason", required=True, help="why this divergence is legitimate.")
    fork_cmd.add_argument("--child", default=None, help="run id for the fork (default: auto).")
    fork_cmd.add_argument(
        "--carry-forward",
        dest="carry_forward",
        action="append",
        default=None,
        help="identifier to carry forward (repeatable: approval_id, key, action_id or sequence).",
    )

    restore_cmd = with_run(
        add("restore", cmd_restore, "Restore a run to an anchor checkpoint. Mutates storage.")
    )
    restore_cmd.add_argument("--reason", required=True, help="why this restore is legitimate.")
    restore_cmd.add_argument(
        "--to",
        dest="target",
        default=None,
        help="checkpoint id, version or source_sequence to restore to.",
    )
    restore_cmd.add_argument(
        "--anchor", type=int, default=None, help="anchor sequence to restore to."
    )
    restore_cmd.add_argument(
        "--to-recovery-anchor",
        dest="to_recovery_anchor",
        action="store_true",
        help="restore to the most recent RECOVERY anchor (recorded by `resume --repair`).",
    )
    restore_cmd.add_argument(
        "--carry-forward",
        dest="carry_forward",
        action="append",
        default=None,
        help="identifier to carry forward (repeatable: approval_id, key, action_id or sequence).",
    )

    merge_cmd = with_run(add("merge", cmd_merge, "Merge into a run at an anchor. Mutates storage."))
    merge_cmd.add_argument("--reason", required=True, help="why this merge is legitimate.")
    merge_cmd.add_argument(
        "--source", dest="source", default=None, help="source run id for the merge (optional)."
    )
    merge_cmd.add_argument("--anchor", type=int, default=None, help="anchor sequence to merge at.")
    merge_cmd.add_argument(
        "--carry-forward",
        dest="carry_forward",
        action="append",
        default=None,
        help="identifier to carry forward (repeatable: approval_id, key, action_id or sequence).",
    )

    compact = with_env(
        with_run(add("compact", cmd_compact, "Archive the pre-anchor log prefix. Mutates storage."))
    )
    compact.add_argument("--force", action="store_true", help="apply without confirmation.")

    checkpoint = with_env(with_run(add("checkpoint", cmd_checkpoint, "Force a checkpoint.")))
    checkpoint.add_argument(
        "--trigger", default="manual", help="trigger to record (default: manual)."
    )
    checkpoint.add_argument(
        "--reason", default="", help="free-text reason to record on the checkpoint."
    )

    rewind = with_run(add("rewind", cmd_rewind, "Rewind workspace and projection to a checkpoint."))
    rewind.add_argument(
        "--to",
        dest="to",
        required=True,
        help="checkpoint id, version or source_sequence to rewind to.",
    )
    rewind.add_argument(
        "--force", action="store_true", help="proceed despite conflicts or unrecoverable files."
    )
    rewind.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would be reverted without touching files.",
    )
    rewind.add_argument(
        "--carry-forward",
        dest="carry_forward",
        action="append",
        default=None,
        help="identifier to carry forward (repeatable: approval_id, key, action_id or sequence).",
    )

    record_plan = with_run(
        add("record-plan", cmd_record_plan, "Record a structured plan upsert. Mutates storage.")
    )
    record_plan.add_argument("--plan-id", dest="plan_id", required=True, help="plan identifier.")
    record_plan.add_argument(
        "--file", dest="file", help="JSON file containing units array or {plan_id, units}."
    )
    record_plan.add_argument("--units", help="JSON array of units.")

    observe = add("observe", cmd_observe, "Record one observed tool completion. Mutates storage.")
    observe.add_argument(
        "--run-id",
        default=None,
        help="target run (default: the most recently active non-terminal run).",
    )
    observe.add_argument(
        "--payload-file",
        default=None,
        help="read the hook payload from this file instead of stdin.",
    )
    observe.add_argument(
        "--correlation-id",
        default=None,
        help="optional correlation identifier linking observation to action attempts.",
    )

    evidence_chain = with_run(
        add(
            "evidence-chain",
            cmd_evidence_chain,
            "Show correlated action-to-tool evidence chain. Read-only.",
        )
    )
    evidence_chain.add_argument(
        "--action-key", default=None, help="filter to a specific action key"
    )
    evidence_chain.add_argument(
        "--correlation-id",
        default=None,
        help="filter to a specific correlation identifier",
    )
    evidence_chain.add_argument(
        "--unmatched-only",
        action="store_true",
        help="show only unmatched or ambiguous chains",
    )

    mcp = add("mcp", cmd_mcp_install, "Register the MCP server with a host.")
    mcp_sub = mcp.add_subparsers(dest="mcp_command", metavar="ACTION", required=True)

    def mcp_options(p: argparse.ArgumentParser, func: Any) -> None:
        p.add_argument(
            "--host",
            choices=tuple(MCP_HOST_PROFILES),
            default="claude-code",
            help=f"which host to configure ({', '.join(MCP_HOST_PROFILES)}).",
        )
        p.add_argument(
            "--scope",
            choices=("local", "project", "user"),
            default="local",
            help=(
                "where to register: 'local' is the per-user file for this project "
                "(default, wins over the committed .mcp.json); 'project' is the "
                "shared .mcp.json in the project root; 'user' is the global "
                "user config that applies to all projects."
            ),
        )
        p.add_argument(
            "--settings",
            default=None,
            help="path to the host's settings file (default: per host and scope).",
        )
        p.set_defaults(func=func)

    mcp_install = mcp_sub.add_parser(
        "install", help="Register the MCP server. Mutates host config."
    )
    mcp_install.add_argument(
        "--db",
        default=None,
        help="database path to bake, stored absolute (default: ./continuum.db).",
    )
    mcp_options(mcp_install, cmd_mcp_install)

    mcp_remove = mcp_sub.add_parser(
        "remove", help="Remove the registration mcp install wrote. Mutates host config."
    )
    mcp_options(mcp_remove, cmd_mcp_remove)

    mcp_doctor = mcp_sub.add_parser("doctor", help="Diagnose MCP connection failures.")
    mcp_doctor.add_argument(
        "--timeout",
        type=_mcp_timeout,
        default=15.0,
        help="handshake read timeout in seconds (default: 15).",
    )
    mcp_doctor.set_defaults(func=cmd_mcp_doctor)

    agents = add("agents", cmd_agents_list, "Render IDE instruction targets from one source.")
    agents_sub = agents.add_subparsers(dest="agents_command", metavar="ACTION", required=True)

    def agents_options(p: argparse.ArgumentParser, func: Any) -> None:
        """Give an ``agents`` action its target selector and source override.

        ``--all`` is resolved against the registry at call time rather than
        expanded into one flag per target, so a new IDE is reachable by
        ``--all`` the moment it is registered.
        """

        from continuum.agents import TARGET_IDS

        p.add_argument(
            "--target",
            default=TARGET_IDS[0],
            choices=tuple(TARGET_IDS),
            help="which instruction file to write (default: agents).",
        )
        p.add_argument(
            "--all",
            dest="all_targets",
            action="store_true",
            help="act on every registered target.",
        )
        p.add_argument(
            "--source",
            default=None,
            help="instruction source to render (default: the shipped instructions.md).",
        )
        p.set_defaults(func=func)

    agents_install = agents_sub.add_parser(
        "install", help="Render instruction targets. Refuses to overwrite a hand-written file."
    )
    agents_options(agents_install, cmd_agents_install)

    agents_remove = agents_sub.add_parser(
        "remove", help="Remove only the targets this generator wrote. Mutates the tree."
    )
    agents_options(agents_remove, cmd_agents_remove)

    agents_check = agents_sub.add_parser(
        "check", help="Fail when a committed target no longer matches its source."
    )
    agents_options(agents_check, cmd_agents_check)

    agents_list = agents_sub.add_parser(
        "list", help="List the instruction targets and their files."
    )
    agents_list.set_defaults(func=cmd_agents_list)

    doctor_cmd = add(
        "doctor",
        cmd_doctor,
        "Report whether CONTINUUM works in the IDE you are in right now.",
    )
    doctor_cmd.add_argument(
        "--deep",
        action="store_true",
        help=(
            "also run the MCP server's own handshake checks (mcp doctor). Each "
            "one spawns a subprocess, so this is slower than the default scan."
        ),
    )
    doctor_cmd.add_argument(
        "--timeout",
        type=_mcp_timeout,
        default=15.0,
        help="handshake read timeout in seconds for --deep (default: 15).",
    )
    doctor_cmd.add_argument(
        "--root",
        default=None,
        help="project root to scan (default: the current directory).",
    )
    doctor_cmd.add_argument(
        "--home",
        default=None,
        help="home directory to expand ~ against (default: the real home).",
    )

    daemon_cmd = add(
        "daemon",
        cmd_daemon,
        "Run CONTINUUM as a background daemon (gateway).",
    )
    daemon_cmd.add_argument(
        "--port",
        type=int,
        default=8765,
        help="gateway port (default: 8765).",
    )
    daemon_cmd.add_argument(
        "--config",
        default=None,
        help="gateway config path (default: .continuum/gateway.json).",
    )
    daemon_cmd.add_argument(
        "--tenant",
        default=None,
        help="tenant bound to the gateway.",
    )
    daemon_cmd.add_argument(
        "--run-id",
        default=None,
        help="run ID to bind (default: active run).",
    )
    daemon_cmd.add_argument(
        "--detach",
        action="store_true",
        help="fork into the background and write a PID file.",
    )
    daemon_cmd.add_argument(
        "--pid-file",
        default=None,
        help="PID file path (default: .continuum/daemon.pid).",
    )
    daemon_cmd.add_argument(
        "--write-pid",
        action="store_true",
        help=argparse.SUPPRESS,
    )

    import_risks = with_run(
        add(
            "import-risks",
            cmd_import_risks,
            "Ingest a newline-delimited risk-signal stream. Mutates storage.",
        )
    )
    import_risks.add_argument(
        "--file",
        default=None,
        help="JSONL stream to read (default: stdin).",
    )
    import_risks.add_argument(
        "--limit",
        type=int,
        default=None,
        help="cap on records read from the batch (default: 10000; 0 for no cap).",
    )

    gateway_cmd = add(
        "gateway",
        cmd_gateway,
        "Run the enforcing HTTP proxy for registered upstreams. Mutates storage.",
    )
    gateway_cmd.add_argument(
        "--port", type=int, default=8765, help="port to listen on (default: 8765)."
    )
    gateway_cmd.add_argument(
        "--run-id", default=None, help="run the gateway enforces (default: all registered runs)."
    )
    gateway_cmd.add_argument(
        "--config",
        default=None,
        help="route registry path (default: .continuum/gateway.json).",
    )
    gateway_cmd.add_argument(
        "--tenant",
        default=None,
        help="bound tenant identity to enforce on memory-store routes.",
    )

    briefing = add(
        "briefing",
        cmd_briefing,
        "Session-start context: active run, progress, next steps. Read-only.",
    )
    briefing.add_argument(
        "--run-id",
        default=None,
        help="run to brief on (default: the most recently active non-terminal run).",
    )
    briefing.add_argument(
        "--hook-event-name",
        dest="hook_event_name",
        default="SessionStart",
        help=argparse.SUPPRESS,
    )
    briefing.add_argument(
        "--raw-summary",
        dest="raw_summary",
        action="store_true",
        default=False,
        help="print the raw agent reasoning summary verbatim (diagnostic; default is the curated briefing).",
    )

    precompact = with_env(
        add(
            "precompact",
            cmd_precompact,
            "Checkpoint before context compaction (PreCompact hook). Mutates the run.",
        )
    )
    precompact.add_argument(
        "--run-id",
        default=None,
        help="run to seal (default: the most recently active non-terminal run).",
    )
    precompact.add_argument(
        "--reason",
        default="",
        help="checkpoint reason recorded in the log (default: pre-compact).",
    )

    gate = add(
        "gate",
        cmd_gate,
        "Decide whether a tool call may proceed (pre-tool-use hook). Read-only.",
    )
    gate.add_argument(
        "--run-id",
        default=None,
        help="target run (default: the most recently active non-terminal run).",
    )
    gate.add_argument(
        "--payload-file",
        default=None,
        help="read the hook payload from this file instead of stdin.",
    )
    gate.add_argument(
        "--config",
        default=None,
        help=f"gate registry path (default: {DEFAULT_GATE_CONFIG_PATH}).",
    )

    hooks = add("hooks", cmd_hooks_install, "Manage host-side observation hooks.")
    hooks_sub = hooks.add_subparsers(dest="hooks_command", metavar="ACTION CLIENT", required=True)

    def hooks_client(p: argparse.ArgumentParser, func: Any) -> None:
        """Give a ``hooks`` action its client selector and settings override."""
        p.add_argument(
            "client",
            choices=tuple(CLIENT_PROFILES),
            help="which client to configure (claude-code, gemini, codex).",
        )
        p.add_argument(
            "--settings",
            default=None,
            help="path to the client's settings file (default: per client profile).",
        )
        p.set_defaults(func=func)

    install = hooks_sub.add_parser(
        "install", help="Install the observation hook. Mutates settings."
    )
    install.add_argument(
        "--db",
        default=None,
        help="bake a specific database path into the hook command.",
    )
    install.add_argument(
        "--with-gate",
        action="store_true",
        help="also install a PreToolUse gate that denies unclaimed side-effect calls.",
    )
    install.add_argument(
        "--no-precompact",
        action="store_true",
        help=(
            "skip the compaction checkpoint hook, and take out one an earlier install "
            "wrote (installed by default where the client has a compaction event)."
        ),
    )
    hooks_client(install, cmd_hooks_install)

    remove = hooks_sub.add_parser(
        "remove", help="Remove every hook install wired. Mutates settings."
    )
    hooks_client(remove, cmd_hooks_remove)

    verify = with_run(add("verify", cmd_verify, "Re-audit the event chain."))
    verify.add_argument(
        "--index",
        action="store_true",
        help="also compare the derived action index against the log (issue #216).",
    )
    verify.add_argument(
        "--repair-index",
        action="store_true",
        help="rebuild drifted index rows from the log (requires --index).",
    )
    verify.add_argument(
        "--deep",
        action="store_true",
        help="verify all referenced external blobs exist on disk with matching checksums (issue #1419).",
    )

    forget = add(
        "forget",
        cmd_forget,
        "Enumerate and tombstone memory records for a tenant. Mutates unless --dry-run.",
    )
    forget.add_argument(
        "--tenant", required=True, help="tenant namespace to enumerate and tombstone."
    )
    forget.add_argument(
        "--run-id", default=None, help="target run for tombstone (default: active run)."
    )
    forget.add_argument("--reason", default="", help="reason for erasure.")
    forget.add_argument(
        "--operator",
        default=None,
        help="identity authorising the erasure (default: the local user). "
        "Recorded on the tombstone so the audit trail names who ordered it.",
    )
    forget.add_argument("--dry-run", action="store_true", help="list only, do not write tombstone.")

    reconcile_auto = with_run(
        add(
            "reconcile",
            cmd_reconcile_auto,
            "Settle uncertain actions with registered probes. Mutates storage.",
        )
    )
    reconcile_auto.add_argument(
        "--dry-run", action="store_true", help="report what probes would settle, write nothing."
    )
    reconcile_auto.add_argument(
        "--strict",
        action="store_true",
        help="escalate actions a probe could not settle to requires-review "
        "instead of leaving them pending (issue #268).",
    )
    reconcile_auto.add_argument(
        "--config",
        default=None,
        help="probe registry path (default: .continuum/reconcilers.json).",
    )
    reconcile_auto.add_argument(
        "--authority",
        default=None,
        help="probe a consumed authority id via reconcilers.json instead of actions",
    )
    reconcile_auto.add_argument(
        "--reconciler",
        action="append",
        default=None,
        metavar="module.path:ClassName",
        help=(
            "register an ActionReconciler plugin by dotted path (repeatable). "
            "Dispatched over actions the probes left pending (issue #765)."
        ),
    )
    with_run(add("actions", cmd_actions, "List external side effects."))
    with_env(with_run(add("show-contract", cmd_contract, "Print the recovery contract.")))

    replay = with_env(
        add(
            "replay",
            cmd_replay,
            "Re-derive state from events, or simulate a recovery repair plan.",
        )
    )
    replay.add_argument("run_id", nargs="?", default=None, help="target run identifier.")
    replay.add_argument(
        "--run-id",
        dest="run_id_flag",
        default=None,
        help="target run identifier (alternative to positional run_id).",
    )
    replay.add_argument("--upto", type=int, default=None, help="replay events with sequence <= N.")
    replay.add_argument(
        "--plan",
        default=None,
        help="simulate executing a repair plan JSON file in a read-only sandbox.",
    )
    replay.add_argument(
        "--from-resume",
        action="store_true",
        help="simulate the repair plan produced by `resume` for this run.",
    )
    replay.add_argument(
        "--tolerate-unknown",
        action="store_true",
        help="downgrade unknown side effects from human gate to WAIT during simulation.",
    )

    with_run(
        add(
            "export-evidence",
            cmd_export_evidence,
            "Export evidence as content-addressed JSON lines. Read-only.",
        )
    )

    add("benchmark", cmd_benchmark, "Run CONTINUUM-Bench (minimal harness).").add_argument(
        "--total", type=int, default=200, help="documents processed per run (default: 200)."
    )

    attest_keygen = add("attest-keygen", cmd_attest_keygen, "Generate an Ed25519 signer key pair.")
    attest_keygen.add_argument("--out", help="private key PEM path (default: signer.pem).")
    attest_keygen.add_argument("--pub", help="public key PEM path (default: signer.pem.pub).")

    attest = with_run(add("attest", cmd_attest, "Sign an event-chain attestation."))
    attest.add_argument("--key", help="private key PEM path (or CONTINUUM_SIGNER_KEY).")
    attest.add_argument("--signer", help="signer name (or CONTINUUM_SIGNER env).")
    attest.add_argument("--out", help="write attestation JSON here (default: stdout).")
    attest.add_argument(
        "--workload-identity", help="SPIFFE ID to bind into the attestation (issue #745)."
    )
    attest.add_argument(
        "--spiffe",
        action="store_true",
        help="acquire identity from SPIFFE Workload API (issue #745).",
    )
    attest.add_argument(
        "--workload-provider", help="workload provider name ('spiffe' or 'fake', issue #745)."
    )

    attest_verify = with_run(
        add(
            "attest-verify",
            cmd_attest_verify,
            "Verify a signed attestation against the live chain.",
        )
    )
    attest_verify.add_argument("--attest", required=True, help="path to attestation JSON.")
    attest_verify.add_argument(
        "--expected-workload-identity",
        help="expected SPIFFE ID that the attestation must be bound to (issue #745).",
    )
    attest_verify.add_argument(
        "--require-workload-identity",
        action="store_true",
        help="reject attestations lacking an embedded workload identity (issue #745).",
    )
    attest_verify.add_argument(
        "--workload-provider",
        help="workload provider to verify identity against ('spiffe' or 'fake', issue #745).",
    )
    attest_verify.add_argument(
        "--spiffe",
        action="store_true",
        help="verify identity against active SPIFFE Workload API (issue #745).",
    )

    lineage_issue = with_run(
        add(
            "lineage-issue", cmd_lineage_issue, "Issue a portable lineage token for delegated work."
        )
    )
    lineage_issue.add_argument(
        "--key", help="issuer private key PEM path (or CONTINUUM_SIGNER_KEY)."
    )
    lineage_issue.add_argument("--signer", help="issuer name (or CONTINUUM_SIGNER env).")
    lineage_issue.add_argument(
        "--attest", help="bind a pre-signed attestation JSON instead of signing the live head."
    )
    lineage_issue.add_argument(
        "--purpose", required=True, help="why this work is delegated (recorded in the token)."
    )
    lineage_issue.add_argument("--audience", help="recipient this token is bound to (optional).")
    lineage_issue.add_argument(
        "--ttl",
        type=float,
        default=DEFAULT_TOKEN_TTL_SECONDS,
        help="token lifetime in seconds (default: 3600).",
    )
    lineage_issue.add_argument("--expires-at", help="ISO-8601 expiry, overriding --ttl.")
    lineage_issue.add_argument("--out", help="write the token JSON here (default: stdout).")
    lineage_issue.add_argument(
        "--env",
        action="append",
        metavar="NAME=VERSION",
        help="declare a current environment resource (repeatable).",
    )

    lineage_verify = add("lineage-verify", cmd_lineage_verify, "Verify a portable lineage token.")
    lineage_verify.add_argument(
        "run_id", nargs="?", help="run the token is checked against (optional)."
    )
    lineage_verify.add_argument("--token", required=True, help="path to lineage token JSON.")
    lineage_verify.add_argument("--audience", help="recipient this token must be bound to.")
    lineage_verify.add_argument(
        "--env",
        action="append",
        metavar="NAME=VERSION",
        help="declare a current environment resource (repeatable).",
    )
    lineage_verify.add_argument(
        "--issuer-key", type=Path, help="trusted issuer public key PEM path."
    )
    lineage_verify.add_argument(
        "--trusted-keys",
        type=Path,
        help="file of trusted issuer public keys (one or more PEM blocks).",
    )

    serve = add("serve", cmd_serve, "Run the CONTINUUM sidecar (JSON wire protocol over stdio).")
    serve.add_argument(
        "--transport",
        default="stdio",
        choices=("stdio", "http"),
        help="wire transport (default: stdio; http serves POST /<method> JSON).",
    )
    serve.add_argument("--port", type=int, default=8765, help="port for --transport http.")
    serve.add_argument(
        "--bind",
        default=os.environ.get("CONTINUUM_SERVE_BIND", "127.0.0.1"),
        help="host address to bind for --transport http (default: 127.0.0.1, env: CONTINUUM_SERVE_BIND).",
    )

    def _cmd_conformance(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
        from continuum.serve.conformance import cmd_conformance

        return cmd_conformance(args, out=out, err=err)

    conformance = add(
        "conformance",
        _cmd_conformance,
        "Run the wire protocol conformance suite against a CONTINUUM server endpoint.",
    )
    conformance.add_argument(
        "--url",
        default="http://127.0.0.1:8765",
        help="target server URL to test (default: http://127.0.0.1:8765).",
    )
    conformance.add_argument(
        "--token",
        default=os.environ.get("CONTINUUM_SERVE_TOKEN"),
        help="client authorization bearer token.",
    )
    conformance.add_argument(
        "--confirm-token",
        default=os.environ.get("CONTINUUM_SERVE_CONFIRM_TOKEN"),
        help="dedicated confirm credential token.",
    )

    def cmd_dashboard(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
        """Serve the read-only dashboard, blocking until interrupted.

        Binds loopback unless ``--host`` says otherwise: the pages render goals
        and side-effect details, which must not be off-host by default.
        """
        from continuum.dashboard import serve_dashboard as _serve

        print(f"Serving dashboard at http://localhost:{args.port}", file=out)
        _serve(storage, port=args.port, host=args.host)
        return 0

    dashboard = add("dashboard", cmd_dashboard, "Serve the dashboard (presentation over run data).")
    dashboard.add_argument(
        "--port", type=int, default=8000, help="port to listen on (default: 8000)."
    )
    dashboard.add_argument(
        "--host",
        default="127.0.0.1",
        help="bind address (default: 127.0.0.1; 0.0.0.0 exposes recovery data).",
    )

    def cmd_tui(args: argparse.Namespace, storage: Storage, out: Any, err: Any) -> int:
        """Open the full-screen terminal dashboard (issue #782), q quits.

        Read-only until an action is confirmed: browsing and refreshing never
        write, and every mutating verb shows its exact write in the footer and
        waits for a further y before performing it. Refuses rather than
        half-rendering when curses is unavailable or stdout is not a TTY.
        """
        from continuum.tui import run_tui

        return run_tui(storage, refresh_seconds=args.refresh, err=err)

    tui = add(
        "tui",
        cmd_tui,
        "Full-screen terminal dashboard: monitor and control runs (q quits).",
    )
    tui.add_argument(
        "--refresh",
        type=float,
        default=0.0,
        help="auto-refresh interval in seconds (default: 0, refresh on demand with r).",
    )

    watch = with_run(
        add("watch", cmd_watch, "Watch a run for liveness breach, optionally notify via webhook.")
    )
    watch.add_argument(
        "--max-silence",
        dest="max_silence",
        default=None,
        help="max silence before breach, e.g. 30m, 1h, 3600",
    )
    watch.add_argument(
        "--on-breach",
        choices=("webhook", "exit"),
        default="exit",
        help="action on breach (default: exit)",
    )
    watch.add_argument(
        "--webhook-url",
        dest="webhook_url",
        default=None,
        help="webhook URL for --on-breach webhook",
    )

    return parser


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #


def _bare_invocation(
    parser: argparse.ArgumentParser, args: argparse.Namespace, out: Any, err: Any
) -> int:
    """`continuum` with no subcommand: open the TUI, or print help.

    The interactive path is what an operator typing bare `continuum` at a
    shell expects (issue #782): the full-screen dashboard with its landing
    splash. Piped output, `--json` and platforms without curses keep the
    help text unchanged: a script that runs `continuum` blind must never
    find a curses screen where it expected usage text.
    """
    interactive = not args.json and _stream_is_a_tty(out) and _curses_available()
    if not interactive:
        parser.print_help(file=out)
        return ExitCode.OK
    from continuum.tui import run_tui

    try:
        storage = open_storage(args.db)
    except SchemaVersionError as exc:
        # A newer database must never be downgraded or silently replaced. Keep
        # the branded launcher usable, but make the incompatibility visible in
        # the splash and direct the operator to a compatible --db path.
        return int(run_tui(None, database_error=str(exc), err=err))
    except (StorageError, ValueError, NotImplementedError, RuntimeError) as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    except sqlite3.Error as exc:
        print(f"error: cannot open storage at '{args.db}': {exc}", file=err)
        return ExitCode.ERROR
    try:
        return run_tui(storage, err=err)
    finally:
        storage.close()


def _stream_is_a_tty(out: Any) -> bool:
    isatty = getattr(out, "isatty", None)
    return callable(isatty) and bool(isatty())


def _curses_available() -> bool:
    from importlib.util import find_spec

    return find_spec("curses") is not None


def main(
    argv: Sequence[str] | None = None,
    *,
    out: Any = None,
    err: Any = None,
) -> int:
    """Run the CLI. Returns a process exit status rather than raising."""
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr

    parser = build_parser()
    args = parser.parse_args(argv)
    # JSON is a machine format; an escape sequence in it is a parse error, not
    # a decoration. `_emit` already routes JSON around the colouriser, so this
    # is a second, independent guard: either alone is sufficient, and losing
    # one to a refactor should not be enough to corrupt machine output.
    args._palette = (
        Palette(False) if args.json else Palette.for_stream(out, force=getattr(args, "color", None))
    )
    if getattr(args, "func", None) is None:
        return _bare_invocation(parser, args, out, err)

    # hooks never touches a run, so it must not create an empty database as a
    # side effect of editing a settings file.
    if args.command in (
        "benchmark",
        "attest-keygen",
        "serve",
        "hooks",
        "notify-test",
        "mcp",
        "daemon",
        # Both read config files and write instruction targets; neither opens
        # a run, so neither may create an empty database as a side effect of
        # checking whether a host is wired up.
        "agents",
        "doctor",
    ):
        return int(args.func(args, None, out, err))

    # A lineage token can be checked with no access to the source store at all:
    # without a run_id there is nothing to read, and opening storage would only
    # risk creating an empty database as a side effect of a read-only check.
    if args.command == "lineage-verify" and not getattr(args, "run_id", None):
        return int(args.func(args, None, out, err))

    # Instant resume detection (issue #394): SessionStart hook reads
    # .continuum/resume.json out of band. If the file does not exist there is
    # no interrupted run and the hook is silent, avoiding any DB open and
    # keeping cold-start latency well under a second. This fast path is
    # hook-only; a manual `continuum briefing --run-id X` still opens storage.
    if args.command == "briefing" and not getattr(args, "run_id", None):
        hook_name = getattr(args, "hook_event_name", "SessionStart")
        if hook_name == "SessionStart" and not Path(".continuum/resume.json").exists():
            return ExitCode.OK

    try:
        storage = open_storage(args.db)
    except (StorageError, ValueError, NotImplementedError, RuntimeError) as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    except sqlite3.Error as exc:
        # An unreadable or unwritable database is an ordinary operator mistake
        # (bad path, no permission). A traceback would bury the useful part.
        #
        # Quoted with literal delimiters rather than !r (issue #94): repr()
        # escapes each backslash, so a Windows path came back doubled and what
        # was printed was not the path that was passed. The quotes are kept
        # because they still reveal leading or trailing whitespace.
        print(f"error: cannot open storage at '{args.db}': {exc}", file=err)
        return ExitCode.ERROR

    try:
        return int(args.func(args, storage, out, err))
    except FileNotFoundError as exc:
        # An operator-supplied input file that does not exist is an ordinary
        # operator mistake (--attest, --key, --payload-file typed from memory),
        # not an internal failure. Naming the path is what the traceback would
        # have made the reader dig for. See issue #1143.
        print(f"error: file not found: {exc.filename or exc}", file=err)
        return ExitCode.ERROR
    except (RunNotFound, CheckpointNotFound) as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.NOT_FOUND
    except CorruptedRecord as exc:
        print(f"integrity error: {exc}", file=err)
        return ExitCode.CORRUPTED
    except CheckpointError as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.NOT_FOUND
    except (ProjectionError, StorageError, ValueError) as exc:
        print(f"error: {exc}", file=err)
        return ExitCode.ERROR
    finally:
        storage.close()


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess tests
    raise SystemExit(main())
