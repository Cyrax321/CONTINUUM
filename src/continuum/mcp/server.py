"""MCP server exposing CONTINUUM to Claude Code and other MCP clients.

A thin layer over ``GenericAgentAdapter``. Every tool delegates to the adapter,
which already wraps ``CheckpointManager``, ``RecoveryEngine`` and
``ActionLedger``. Nothing here re-implements recovery logic; if a behaviour
looks wrong, the fix belongs in the layer below.

Tool results mirror the CLI's ``--json`` output so an agent, a script and a
human reading terminal output all see the same shape.

The action-interception split
-----------------------------

``continuum_intercept_action`` cannot execute the side effect itself: a Python
callable does not cross the MCP boundary. So the protocol is two calls:

1. ``continuum_intercept_action`` claims the action and answers *may I?*
2. the caller performs the effect, then reports back with
   ``continuum_complete_action`` (or ``continuum_fail_action``)

That split matters. Between the two calls the ledger holds a ``STARTED``
record, so a crash in the gap is indistinguishable from a completed effect,
which is exactly the state the ledger is designed to surface rather than
paper over. A caller that never reports back leaves the action uncertain, and
recovery will refuse to resume until it is reconciled. That is the intended
behaviour, not a leak.

The optional dependency
-----------------------

The ``mcp`` SDK is an optional extra, but ``pip install continuum-agent`` installs
the ``continuum-mcp`` console script regardless. So the entry point exists in
environments where its dependency does not, and importing the SDK at module
scope makes that combination fail with a bare ``ModuleNotFoundError``.

That failure is silent where it matters: the process dies before the
``initialize`` handshake, so the client reports only that the server never
became ready, and the traceback goes to a stderr log the operator is not
looking at. The SDK is therefore imported inside ``build_server``, and the
failure is translated by ``main`` into the one-line ``error:`` form the other
cold-start failures already use. Keep it that way -- hoisting these imports
back to module scope re-breaks the diagnosis, because no handler in ``main``
can run if the module never finished importing.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import json
import os
import sqlite3
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from continuum.actions.ledger import ActionLedger
from continuum.adapters.generic import GenericAgentAdapter
from continuum.environment import StaticProvider, capture
from continuum.events import Event, EventType
from continuum.mcp.authz import (
    CONFIRM_ENV_VAR,
    AuthorizationPolicy,
    AuthPolicy,
    ConfirmPolicy,
    caller_name,
    load_auth,
    load_confirm,
    load_policy,
    token_from,
)
from continuum.mcp.observation import (
    declared_client_name,
    record_observed_client,
)
from continuum.models import (
    ActionStatus,
    EnvironmentSnapshot,
    EnvResource,
    Origin,
    Run,
    RunStatus,
    SemanticState,
    UnknownSideEffect,
)
from continuum.recovery.contract import render_contract
from continuum.state.semantic import project
from continuum.storage import RunNotFound, SQLiteStorage, Storage

if TYPE_CHECKING:
    # Type-only: the runtime import lives in build_server. See the module
    # docstring's "The optional dependency" section.
    from mcp.server import MCPServer

__all__ = ["build_server", "ContinuumMCP", "MalformedRunLog", "DEFAULT_DB", "main"]

DEFAULT_DB = "continuum.db"
_DB_ENV_VAR = "CONTINUUM_DB"

#: Everything written through this server is asserted by a remote agent about
#: its own work. Nothing here is independently verified, so it is recorded as
#: self-certified and cannot by itself establish that a run is safe to resume.
AGENT_SOURCE = Origin.EXTERNAL_AGENT


class MalformedRunLog(RuntimeError):
    """A run's event log does not begin with ``RUN_STARTED``.

    Raised rather than repaired: backfilling a start event behind existing
    history would misorder the run and yield a projection that is wrong in a
    way nothing downstream can detect.
    """


def resolve_database(explicit: str | None = None) -> str:
    """Where to store runs: explicit argument, then env var, then cwd default."""
    return explicit or os.environ.get(_DB_ENV_VAR) or DEFAULT_DB


def _quarantine_path(sidecar: str) -> str:
    """An unused path to park a sidecar at, never clobbering an earlier one.

    A second crash must not overwrite the evidence from the first, so the
    suffix is bumped until the name is free.
    """
    candidate = f"{sidecar}.orphaned"
    counter = 1
    while os.path.exists(candidate):
        candidate = f"{sidecar}.orphaned.{counter}"
        counter += 1
    return candidate


def _open_server_storage(database: str) -> SQLiteStorage:
    """Open the server's store, recovering from a hard-killed predecessor.

    A server process killed with SIGKILL cannot run SQLite's WAL cleanup, so it
    can leave ``<db>-wal`` and ``<db>-shm`` sidecars in a state that makes the
    next WAL-mode open fail with a disk I/O error before it can serve a single
    request. Recovery proceeds from least to most destructive, because the two
    sidecars are not equally expendable:

    ``<db>-shm`` is a shared-memory index and genuinely is reconstructable from
    the database and the log, so removing it costs nothing. If a stale ``-shm``
    was the blocker, the retry replays the ``-wal`` and every committed
    transaction survives.

    ``<db>-wal`` is not reconstructable. It holds transactions that were
    committed but not yet checkpointed into the main database, which for a
    write-heavy run can be the entire history; deleting it turns durable work
    into silent loss, and an emptied database still verifies as an intact chain.
    So it is moved aside rather than unlinked: the server comes up, and the
    committed data remains on disk for recovery instead of being destroyed. If
    the retry still fails, the file is put back, since quarantining it bought
    nothing.

    Deliberately scoped to the server's startup rather than ``SQLiteStorage``
    itself: an in-process caller that hits a disk I/O error wants it raised, not
    papered over by moving files next to its database.
    """
    try:
        return SQLiteStorage(database)
    except sqlite3.OperationalError as exc:
        error: sqlite3.OperationalError = exc

    shm = f"{database}-shm"
    wal = f"{database}-wal"

    # Stage 1: discard the reconstructable sidecar only.
    try:
        os.remove(shm)
    except FileNotFoundError:
        pass
    else:
        try:
            return SQLiteStorage(database)
        except sqlite3.OperationalError as exc:
            error = exc

    # Stage 2: preserve the write-ahead log, but get out of its way.
    if os.path.exists(wal):
        quarantine = _quarantine_path(wal)
        try:
            os.replace(wal, quarantine)
        except OSError:
            raise error from None
        try:
            storage = SQLiteStorage(database)
        except sqlite3.OperationalError:
            # No better off than before: restore the log rather than leave it
            # parked under a name nothing looks for.
            with contextlib.suppress(OSError):
                os.replace(quarantine, wal)
            raise
        print(
            f"continuum: orphaned write-ahead log moved to {quarantine}. "
            "It may contain committed transactions that are NOT in "
            f"{database}; recover them before deleting it.",
            file=sys.stderr,
        )
        return storage

    # Nothing was clearable, so the error was something else entirely. Retrying
    # an identical open would fail identically.
    raise error


@contextlib.contextmanager
def _refusal_reaches_the_caller() -> Iterator[None]:
    """Re-raise a deliberate refusal as ``ToolError`` so its reason survives.

    Refusing a call is part of this server's contract, not a crash: an
    unauthorized caller, a progress counter that violates its own arithmetic, a
    run that does not exist, a log that never recorded RUN_STARTED. Each answer
    is only useful if the caller is told which one it was.

    The SDK draws that line by exception type. From mcp 2.1.0 a handler
    exception it does not recognise becomes ``UnexpectedToolError`` whose message
    is just ``"Error executing tool <name>"``, with the cause left on
    ``__cause__``, while a ``ToolError`` keeps its text. Every refusal here is
    raised as a domain exception (``PermissionError`` for authz, ``ValueError``
    for validation, ``RunNotFound``, ``MalformedRunLog``), so under 2.1.0 the
    caller was told nothing at all: not that it was a permissions problem, not
    which counter was wrong, and not the CONTINUUM_MCP_MUTATING_CLIENTS setting
    that fixes the first case. Converting here restores the guidance and states
    the intent, that these outcomes are expected rather than faults.

    Genuinely unexpected exceptions are deliberately not converted. Those should
    keep surfacing as unexpected, because a bug in this server is not a message
    to act on.

    ``LedgerError`` belongs on the list even though it is a ``RuntimeError``
    rather than one of the obvious refusal types. Every way the ledger raises it
    is a deliberate answer: an identifier matching no action in either space, or
    a settle call on an action whose status makes it a correction rather than a
    settlement. Under mcp 2.0 its message happened to survive regardless, so the
    omission was invisible locally; from 2.1.0 the caller was told only "Error
    executing tool continuum_reconcile_action", which is the least useful possible
    reply to being handed the wrong identifier (issue #367).
    """
    from mcp.server.mcpserver.exceptions import ToolError

    from continuum.actions.ledger import LedgerError
    from continuum.checkpoint.rewind import RewindError

    try:
        yield
    except (
        PermissionError,
        ValueError,
        RunNotFound,
        MalformedRunLog,
        LedgerError,
        RewindError,
    ) as exc:
        raise ToolError(str(exc)) from exc


def _project_candidate(
    ctx: ContinuumMCP,
    run_id: str,
    event_type: EventType,
    payload: Mapping[str, Any],
) -> tuple[SemanticState, int]:
    """Fold the log with ``payload`` appended, without committing it (issue #364).

    The write path must reject exactly what the read path rejects, and the only
    way to know what the read path will do is to run it. Validating a field in
    isolation is not equivalent: a payload is legal or not *relative to the
    state it lands on*, so a guard that inspects only the arguments is blind to
    every invariant that spans events.

    ``continuum_record_progress`` demonstrated the cost of getting this wrong.
    It appended first and projected after, so a payload the fold refused was
    already durable when the refusal arrived. Because the fold validates each
    intermediate state, no later event could correct it, and every projecting
    surface for that run stayed dead permanently: ``record_progress``,
    ``checkpoint``, ``validate`` and ``resume`` over MCP, plus ``status``,
    ``inspect``, ``replay``, ``show-contract`` and ``briefing`` over the CLI.
    Meanwhile the action tools kept working, so the run could still authorise
    real side effects while recovery was unable to say whether continuing was
    safe. That inversion is what makes an unprojectable log worse than a
    rejected call.

    The candidate event is constructed in memory rather than written and rolled
    back. There is no transaction spanning the append here, and a rollback that
    fails would leave behind precisely the state this prevents.

    Returns the projected state and the head sequence it was validated against.
    The caller passes that sequence to ``append_event`` as ``expected_sequence``:
    validation and append are two statements, so a second writer can advance the
    run in between and two individually-legal payloads can compose into a log
    neither of them would have been allowed to produce (for example ``total=50``
    landing between the read and the write of a ``completed=75`` that omits
    ``total``). One run has one owner by design, but the failure being guarded
    here is unrecoverable, so it is worth not relying on that.

    The fold reads the full history, not just the live tail: compaction moves
    the pre-anchor prefix (``RUN_STARTED`` included) into ``events_archive``,
    and ``project`` refuses a log with no goal. A live-only read therefore made
    every ``continuum_record_progress`` and ``continuum_record_plan`` reject its
    payload as "unprojectable" the moment the run had been compacted -- exactly
    the long-running runs the write tools exist for. ``head`` stays the true
    head because the merged history is sequence-ordered (issue #1133; the merged
    fix in PR #1219 was dropped in a merge-of-main and never landed).
    """
    history = list(ctx.storage.read_all_events(run_id))
    head = history[-1].sequence if history else 0
    candidate = Event(
        run_id=run_id,
        sequence=head + 1,
        type=event_type,
        payload=dict(payload),
        source=AGENT_SOURCE,
    )
    try:
        return project(run_id, [*history, candidate]), head
    except ValueError as exc:
        # pydantic's ValidationError is a ValueError, so this covers both the
        # model invariants and the projector's own checks. Re-raised with the
        # payload named, because the bare pydantic message reports the folded
        # figures without saying which call produced them.
        raise ValueError(
            f"{event_type.value} {dict(payload)} would leave run {run_id!r} unprojectable "
            f"and was not recorded: {exc}"
        ) from exc


def _append_projectable(
    ctx: ContinuumMCP,
    run_id: str,
    event_type: EventType,
    payload: Mapping[str, Any],
    *,
    attempts: int = 3,
) -> tuple[SemanticState, Event]:
    """Commit ``payload`` only if the fold accepts it against the state it lands on.

    Retries on ``ConcurrentWriteError`` rather than failing, because losing the
    optimistic-concurrency race says nothing about whether the caller's update is
    valid. Re-validation against the new head is the point: the update may still
    be legal, and if the intervening write made it illegal that is exactly what
    the next fold reports. Bounded, so a permanently busy run answers rather than
    spinning.
    """
    from continuum.storage import ConcurrentWriteError

    for remaining in range(attempts - 1, -1, -1):
        state, expected = _project_candidate(ctx, run_id, event_type, payload)
        try:
            event = ctx.storage.append_event(
                run_id,
                event_type,
                payload,
                expected_sequence=expected,
                source=AGENT_SOURCE,
            )
        except ConcurrentWriteError:
            if remaining:
                continue
            raise ValueError(
                f"run {run_id!r} is being written concurrently and this update lost the "
                f"race {attempts} times; nothing was recorded. One run is meant to have "
                f"one owner at a time, so check whether another agent holds this run."
            ) from None
        return state, event
    raise AssertionError("unreachable: the loop either returns or raises")


def _declare_model(
    ctx: ContinuumMCP,
    run_id: str,
    model_id: str | None,
    provider: str | None = None,
) -> None:
    """Record which model is driving this run, so drift becomes detectable (#370).

    ``MODEL_CHANGED`` was defined, treated as checkpoint-worthy by the trigger
    policy, and projected into ``SemanticState.model``, but nothing anywhere in
    the codebase ever emitted it. So the validator's model component could only
    ever answer "no model recorded for this run, cannot compare against ...", the
    ``expected_model`` parameter on ``continuum_resume`` and ``continuum_validate``
    could never do anything, and ``RepairKind.REVALIDATE_MODEL_STATE`` was
    unreachable. A parameter that cannot be satisfied is worse than an absent one,
    because its presence implies the check is covered.

    That matters more than an ordinary dead branch: a different model resuming
    another model's work is exactly the drift the surrounding architecture exists
    to catch, and model-specific assumptions recorded by one model are not
    automatically sound for another.

    Attached to checkpointing rather than to progress because it is the same kind
    of statement as ``env``: here is what the world looked like when this state was
    saved. Recorded as ``EXTERNAL_AGENT``, since an agent naming its own model is
    self-reporting, but the *comparison* against a later ``expected_model`` stays
    independent of that claim, exactly as it does for declared dependencies.

    Only appended when the value actually changes, so an agent checkpointing on a
    schedule does not add an identical event each time. ``provider`` carries
    forward when omitted, so naming the model alone cannot silently erase a
    provider recorded earlier.
    """
    if not model_id:
        return
    # Full history: the recorded model may live in the archived prefix once the
    # run has been compacted, and a live-only read would raise on a log with no
    # RUN_STARTED in the tail (see ``continuum_checkpoint``).
    current = project(run_id, ctx.storage.read_all_events(run_id)).model
    recorded_model = current.model if current else None
    recorded_provider = current.provider if current else None
    settled_provider = provider if provider is not None else recorded_provider
    if recorded_model == model_id and recorded_provider == settled_provider:
        return
    ctx.storage.append_event(
        run_id,
        EventType.MODEL_CHANGED,
        {"model": model_id, "provider": settled_provider},
        source=AGENT_SOURCE,
    )


def _environment(run_id: str, env: Mapping[str, str] | None) -> EnvironmentSnapshot | None:
    """Build a snapshot from a ``{name: version}`` mapping.

    Returns ``None`` when nothing was supplied. The validator treats that as
    *unverified*, not *unchanged*: omitting the environment must never look
    like having checked it and found nothing wrong.
    """
    if not env:
        return None
    resources = {
        name: EnvResource(name=name, version=str(version)) for name, version in env.items()
    }
    return capture(run_id, StaticProvider(resources))


def _declare_dependencies(ctx: ContinuumMCP, run_id: str, env: Mapping[str, str] | None) -> None:
    """Record the checkpointed environment as *declared dependencies* of the run.

    Capturing a snapshot is not enough to make drift matter. The validator
    decides staleness per ``external_dependencies`` entry and returns early when
    a state has none, so a checkpoint carrying only a snapshot produces a
    visible environment diff that invalidates nothing; the run reports
    ``safe_to_resume`` while the dataset underneath it has moved. Declaring each
    resource the agent pinned is what gives the diff something to invalidate,
    and what lets staleness propagate to the evidence resting on it.

    Declared as events rather than written straight onto the checkpoint's state:
    the log is the durable record, so the declaration survives later projections
    and restores, is covered by the hash chain, and carries the same
    ``EXTERNAL_AGENT`` provenance as everything else this server writes. That
    provenance does not weaken the check: unlike goal and progress, a
    dependency's status comes from comparing two snapshots rather than from
    trusting the claim, so the *comparison* stays independent of the agent that
    named the resource.

    Only new or re-pinned resources are appended. An agent checkpointing on a
    schedule with an unchanged environment would otherwise add an event per
    resource per checkpoint, and the projection would fold every one of them
    back down to the same entry.
    """
    if not env:
        return

    # Full history: an already-declared dependency may live in the archived
    # prefix once the run has been compacted, and a live-only read would raise
    # on a log with no RUN_STARTED in the tail (see ``continuum_checkpoint``).
    state = project(run_id, ctx.storage.read_all_events(run_id))
    declared = {
        dependency.resource: dependency.version for dependency in state.external_dependencies
    }
    for name, version in env.items():
        if declared.get(name) == str(version):
            continue
        ctx.storage.append_event(
            run_id,
            EventType.DEPENDENCY_DECLARED,
            {"resource": name, "version": str(version)},
            source=AGENT_SOURCE,
        )


class ContinuumMCP:
    """Holds the storage handle and adapter shared by every tool."""

    def __init__(self, database: str | None = None, *, storage: Storage | None = None) -> None:
        self.database = resolve_database(database)
        self.storage: Storage = storage or _open_server_storage(self.database)
        self.adapter = GenericAgentAdapter(self.storage)

    def close(self) -> None:
        self.storage.close()

    # -- helpers shared by the tools -------------------------------------- #

    def ensure_run(self, run_id: str, goal: str | None = None) -> Run:
        """Fetch a run, creating it on first use if a goal was supplied.

        The run row and the ``RUN_STARTED`` event are separate facts: a row can
        exist without the event when the run was created directly through the
        storage API. Projection needs the event; without it, folding the log
        fails with "the log never recorded RUN_STARTED", so it is backfilled
        when the log is empty.

        ``RUN_STARTED`` must be the *first* event, and this checks for exactly
        that rather than for any event at all. Checking "is the log non-empty"
        would be correct only by accident: it happens to hold today because
        every MCP tool calls this first, so nothing else can get in ahead. The
        moment another writer appends first, that assumption breaks silently.

        A non-empty log whose first event is not ``RUN_STARTED`` raises instead
        of backfilling. Appending it at that point would place the run's start
        *after* events that supposedly preceded it, and any state projected
        from that log would be quietly wrong, a worse outcome than an error
        naming the problem.
        """
        try:
            run = self.storage.get_run(run_id)
        except RunNotFound:
            if goal is None:
                raise
            run = self.storage.create_run(Run(run_id=run_id, goal=goal))

        archived = self.storage.read_archived_events(run_id)
        if archived:
            first: Event | None = archived[0]
        else:
            live = self.storage.read_events(run_id, upto=1)
            if live:
                first = live[0]
            else:
                all_live = self.storage.read_events(run_id)
                first = all_live[0] if all_live else None

        if not first:
            self.storage.append_event(
                run_id,
                EventType.RUN_STARTED,
                {"goal": goal or run.goal},
                source=AGENT_SOURCE,
            )
        elif first.type is not EventType.RUN_STARTED:
            raise MalformedRunLog(
                f"run {run_id!r} does not begin with RUN_STARTED "
                f"(first event is {first.type.value}). CONTINUUM cannot backfill it "
                f"after the fact without misordering the run's history; recreate the "
                f"run, or record RUN_STARTED before any other event."
            )
        return run

    def ledger(self, run_id: str) -> ActionLedger:
        return ActionLedger(self.storage, run_id, source=AGENT_SOURCE)


class _ClientNameObserver:
    """Record the ``clientInfo.name`` every connection declares.

    The server already reads that name to authorize a mutating call and then
    throws it away, which is why a wrong guess in a registration stays
    invisible. This wraps the inbound message chain so the value is captured
    on the one message where it first exists, the ``initialize`` request.

    The SDK documents that ``initialize`` is observed but not rewritable by
    middleware, which is precisely the property needed here: this records what
    a host said and structurally cannot change what the server does with it.
    Authorization continues to be decided by ``policy.require`` from the
    session's own handshake, and nothing in this class is consulted there.

    It is deliberately not where authorization happens. A recorded name is a
    claim by whoever connected, so honoring one would let any client claim to
    be an allowlisted host and become one.
    """

    __slots__ = ("_database",)

    def __init__(self, database: str) -> None:
        self._database = database

    async def __call__(self, ctx: Any, call_next: Any) -> Any:
        """Observe one inbound message, then hand it on unchanged."""
        if ctx.method == "initialize":
            record_observed_client(self._database, declared_client_name(ctx.params) or "")
        return await call_next(ctx)


def build_server(
    database: str | None = None,
    *,
    storage: Storage | None = None,
    policy: AuthorizationPolicy | None = None,
    auth: AuthPolicy | None = None,
    confirm_auth: ConfirmPolicy | None = None,
) -> tuple[MCPServer, ContinuumMCP]:
    """Construct the MCP server and its backing context.

    Returns both so tests can drive tools directly and inspect the store.

    ``policy`` decides which callers may use mutating tools. Omitted, it is
    resolved from the environment and then the project policy file, falling
    back to denying every mutation: an unconfigured server is read-only.

    ``auth`` verifies a shared secret before any mutating tool runs. Omitted,
    it is resolved from ``CONTINUUM_MCP_TOKEN`` and is disabled when that is
    unset, leaving the default local, no-account behavior unchanged.

    ``confirm_auth`` gates ``continuum_confirm`` specifically. Unlike the other
    two, it fails closed when unconfigured (issue #201): an agent allowed to
    record progress must not also be able to confirm that progress, which
    would reinstate the self-certification exploit. Omitted, confirmation over
    MCP refuses every caller; a human confirms with ``continuum confirm``, or
    the operator sets ``CONTINUUM_MCP_CONFIRM_TOKEN`` to opt in.

    Raises ``ModuleNotFoundError`` when the optional ``mcp`` extra is not
    installed; ``main`` reports that as an actionable error rather than a
    traceback.
    """
    # Imported here rather than at module scope so a missing optional extra is
    # reported by main() instead of killing the process during import, before
    # any handler can run. Importing continuum.mcp.server therefore succeeds
    # without the extra, which is what lets both entry points -- the
    # continuum-mcp script and `python -m continuum.mcp` -- reach main() at all.
    from mcp.server import MCPServer
    from mcp.server.mcpserver.context import Context
    from mcp.types import ToolAnnotations

    # Configuration is resolved before storage is opened, because both loaders
    # reject malformed input with ValueError (a bad policy file, a token entry
    # without a colon). Opening first would strand that handle with no owner to
    # close it, and would also leave an empty database behind for a server that
    # never started. Nothing here depends on the store, so the order is free.
    policy = load_policy() if policy is None else policy
    auth = load_auth() if auth is None else auth
    confirm_auth = load_confirm() if confirm_auth is None else confirm_auth
    _reject_reused_confirmation_secret(auth, confirm_auth)
    # Loaded once per server and shared by confirm_gate and ReviewQueue:
    # scoring the same action twice against two reads of the file could classify
    # it differently if the policy changed between reads (issue #1410 review).
    from continuum.recovery.escalation import load_escalation_policy

    escalation_policy = load_escalation_policy()
    ctx = ContinuumMCP(database, storage=storage)
    server = MCPServer(
        name="continuum-mcp",
        title="CONTINUUM",
        instructions=(
            "Durable recovery for long-running work. Record progress as you go, "
            "checkpoint at meaningful milestones, and before resuming after any "
            "interruption call continuum_resume to find out whether it is safe to "
            "continue. Route every external side effect through "
            "continuum_intercept_action so it is never performed twice.\n"
            "\n"
            "At the start of a session, call continuum_resume with no run_id. If it "
            "returns a run, show its run_id, progress and goal, ask the user whether "
            "to resume it or start something new, and wait for the answer. If it "
            "returns no_active_run, just do what the user asked. The task is the "
            "run's goal, which continuum_resume gives you, so never read or write a "
            "side file to track it.\n"
            "\n"
            "mode=request_human on a run you created over MCP is expected and is not "
            "a blocker. It means the goal and progress are self-reported and nothing "
            "independent corroborates them. Recording progress, checkpointing and the "
            "action tools all keep working. Do not call continuum_confirm to clear "
            "it: that is refused over MCP by design, because an agent must not vouch "
            "for its own claims. Only a human running 'continuum confirm <run_id>' "
            "clears it. Until then, treat a recorded progress count as a claim to "
            "sanity-check rather than a verified fact, and say so once instead of "
            "stopping work. This matters most before skipping completed units: "
            "confirm the work really happened rather than trusting the counter.\n"
            "\n"
            "When the goal is met, call continuum_complete_run. That closes the run "
            "so it stops surfacing as the active one, but it is not a confirmation: "
            "it lands no REVIEW_CONFIRMED, so any request_human state stays open for "
            "a human to clear."
        ),
    )

    # Observation only. It records the name each connection declares so the
    # doctor can compare what a host sends against what the registration
    # authorizes; it never contributes to an authorization decision.
    server.middleware.append(_ClientNameObserver(ctx.database))

    read_only = ToolAnnotations(read_only_hint=True)
    mutating = ToolAnnotations(read_only_hint=False)

    def guard(fn: Callable[..., str]) -> Callable[..., str]:
        """Refuse a mutating tool unless the caller is on the allowlist.

        Applied per tool rather than globally so the read-only/mutating split
        is visible at each call site, and so a new tool has to make an explicit
        choice: undecorated means read-only, and a test asserts every mutating
        tool carries this.

        The check runs before the handler body, so a refused call writes
        nothing; the denial precedes the side effect rather than following it.
        """

        @functools.wraps(fn)
        def wrapper(*args: Any, ctx: Context | None = None, **kwargs: Any) -> str:
            caller = caller_name(ctx)
            # Authenticate before authorize: a caller proves the shared secret
            # first, then its declared name is checked against the allowlist.
            # Both must pass; either failure refuses the call before any write.
            with _refusal_reaches_the_caller():
                auth.verify(caller, token_from(ctx))
                policy.require(caller, fn.__name__)
                return fn(*args, **kwargs)

        # The SDK locates the context parameter via get_type_hints(), and
        # functools.wraps copies the *wrapped* function's annotations, which
        # have no `ctx`. Re-advertise it in both the annotations and the
        # signature, or the guard is never handed a context and every caller
        # looks unidentified.
        original = inspect.signature(fn)
        wrapper.__annotations__ = {**fn.__annotations__, "ctx": Context}
        wrapper.__signature__ = original.replace(  # type: ignore[attr-defined]
            parameters=[
                *original.parameters.values(),
                inspect.Parameter(
                    "ctx", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context
                ),
            ]
        )
        return wrapper

    def confirm_gate(fn: Callable[..., str]) -> Callable[..., str]:
        """Authorize and authenticate ``continuum_confirm`` on its own terms.

        This replaces ``guard`` rather than stacking onto it (issue #201). The
        handshake carries a single ``_meta.authToken``, so a stacked check
        would demand two different secrets through one slot. Confirmation gets
        its own credential instead: the caller must be on the mutation
        allowlist *and* present the dedicated confirm secret. Without that
        secret configured the tool refuses everyone, because an agent allowed
        to record progress must not silently be able to confirm it too.
        """

        @functools.wraps(fn)
        def wrapper(*args: Any, ctx: Context | None = None, **kwargs: Any) -> str:
            caller = caller_name(ctx)
            action_type = kwargs.get("action_type")
            scope = kwargs.get("scope")
            expected_model = kwargs.get("expected_model")
            if action_type and scope is None and expected_model is None:
                from continuum.recovery.escalation import evaluate_action_risk

                risk = evaluate_action_risk(action_type, kwargs.get("arguments"), escalation_policy)
                if not risk.immediate:
                    # A low-risk action buffers into ReviewQueue instead of
                    # demanding the operator's confirmation secret. The caller
                    # is still authenticated and authorized exactly like any
                    # other mutating call: the shared secret and the allowlist
                    # both apply (issue #1410 review). Only the confirmation
                    # secret is waived, because a parked item records a request
                    # a human still has to grant rather than granting one. The
                    # risk class is not taken from the caller's label:
                    # evaluate_action_risk scores the recorded action type
                    # and arguments against the operator's escalation policy,
                    # and an unrecognised type falls back to the policy default,
                    # so a caller cannot talk its way past the threshold by
                    # naming an unweighted action.
                    with _refusal_reaches_the_caller():
                        auth.verify(caller, token_from(ctx))
                        policy.require(caller, fn.__name__)
                        return fn(*args, **kwargs)
            # Authenticate before authorizing (CodeRabbit review, PR #206):
            # a caller that cannot present the confirmation secret must not
            # be able to probe the allowlist, or receive its contents in the
            # refusal, by sending requests without a token.
            with _refusal_reaches_the_caller():
                confirm_auth.verify(token_from(ctx))
                policy.require(caller, fn.__name__)
                return fn(*args, **kwargs)

        # Same fix-up as ``guard``: re-advertise the context parameter or the
        # SDK never hands us one and every caller looks tokenless.
        original = inspect.signature(fn)
        wrapper.__annotations__ = {**fn.__annotations__, "ctx": Context}
        wrapper.__signature__ = original.replace(  # type: ignore[attr-defined]
            parameters=[
                *original.parameters.values(),
                inspect.Parameter(
                    "ctx", inspect.Parameter.KEYWORD_ONLY, default=None, annotation=Context
                ),
            ]
        )
        return wrapper

    def refusals(fn: Callable[..., str]) -> Callable[..., str]:
        """Let a read-only tool's refusal reach the caller with its reason.

        ``guard`` and ``confirm_gate`` already do this for the tools they wrap.
        The read-only tools carry neither, so without this a mistyped run id
        reached the caller as the bare "Error executing tool <name>" instead of
        "no such run". This performs no authorization check.
        """

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> str:
            with _refusal_reaches_the_caller():
                return fn(*args, **kwargs)

        return wrapper

    # -- progress --------------------------------------------------------- #

    @server.tool(
        name="continuum_record_progress",
        description=(
            "Record how far through a task you are. Call this as you complete units "
            "of work so progress survives a crash. Creates the run on first call if "
            "'goal' is given. Cheap: call it often."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_record_progress(
        run_id: str,
        completed: int,
        total: int | None = None,
        goal: str | None = None,
        failed: int = 0,
    ) -> str:
        """Record progress for a run."""
        # Reject impossible counters before anything is written, including the
        # run itself: a rejected call must not leave behind a runs row and a
        # RUN_STARTED event (issue #203).
        #
        # These two checks are kept even though `_project_candidate` below would
        # catch the same states, because they can answer without touching
        # storage and they name the offending argument rather than the folded
        # figures. They are not sufficient on their own: `total` is only known
        # here when the caller passes it, and a call that omits it is still
        # bounded by the `total` already on record (issue #364).
        if completed < 0 or failed < 0:
            raise ValueError("progress counters must be non-negative")
        if total is not None and completed + failed > total:
            raise ValueError(f"completed ({completed}) + failed ({failed}) exceeds total ({total})")
        ctx.ensure_run(run_id, goal)
        payload: dict[str, Any] = {"completed": completed, "failed": failed}
        if total is not None:
            payload["total"] = total
            payload["pending"] = max(total - completed - failed, 0)

        # Fold with this payload appended before committing it, and commit under
        # optimistic concurrency so the validated state is the one it lands on.
        # Appending first and projecting after leaves a rejected event
        # permanently in the log, which no later event can correct (issue #364).
        state, event = _append_projectable(ctx, run_id, EventType.TASK_UPDATED, payload)

        return _json(
            {
                "run_id": run_id,
                "completed": state.progress.completed,
                "pending": state.progress.pending,
                "failed": state.progress.failed,
                "total": state.progress.total,
                # From the committed event rather than the candidate: the two
                # agree because the append is guarded by expected_sequence, and
                # reporting the real sequence keeps the answer honest regardless.
                "source_sequence": event.sequence,
            }
        )

    # -- checkpointing ---------------------------------------------------- #

    @server.tool(
        name="continuum_checkpoint",
        description=(
            "Save a durable checkpoint of the current task state. Worth doing at "
            "milestones, before risky or irreversible steps, and before a long gap. "
            "Recovery replays from the newest checkpoint, so checkpointing bounds "
            "how much work a crash can cost.\n\n"
            "Pass 'model_id' with your own model identifier. It is what later lets "
            "continuum_resume answer whether the model resuming this work is the one "
            "that produced it; without it that check can only report 'unknown'."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_checkpoint(
        run_id: str,
        reason: str = "",
        env: dict[str, str] | None = None,
        model_id: str | None = None,
        provider: str | None = None,
    ) -> str:
        """Create a semantic checkpoint."""
        ctx.ensure_run(run_id)
        _declare_dependencies(ctx, run_id, env)
        _declare_model(ctx, run_id, model_id, provider)
        # Full history (read_all_events) so compaction cannot make the checkpoint
        # itself unprojectable: after compaction the live log holds only the
        # anchor and the tail, with RUN_STARTED in the archive, and ``project``
        # refuses a log with no goal. ensure_run above already accepts a
        # compacted run, so a live-only read here rejected every checkpoint on
        # exactly the long-running runs the tool exists for.
        state = project(run_id, ctx.storage.read_all_events(run_id))
        checkpoint = ctx.adapter.capture_state(
            run_id,
            state,
            environment=_environment(run_id, env),
            reason=reason,
        )
        return _json(
            {
                "checkpoint_id": checkpoint.checkpoint_id,
                "run_id": run_id,
                "version": checkpoint.version,
                "trigger": checkpoint.trigger,
                "integrity_hash": checkpoint.integrity_hash,
                "model": state.model.model if state.model else None,
                "completed": checkpoint.state.progress.completed,
                "source_sequence": checkpoint.state.source_sequence,
            }
        )

    # -- reasoning summaries ---------------------------------------------- #

    @server.tool(
        name="continuum_record_summary",
        description=(
            "Record a compact summary of WHERE your reasoning is, so a fresh "
            "session after any interruption inherits your plan instead of "
            "guessing. Call at natural checkpoints and before ending a turn. "
            "Schema: {plan_stack: [current step first], decisions: [{what, why}], "
            "open_questions: [...], working_set: [files/ids in play]}. Hard cap "
            "4096 characters serialized - summarise, never dump transcripts."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_record_summary(
        run_id: str,
        plan_stack: list[str] | None = None,
        decisions: list[dict[str, str]] | None = None,
        open_questions: list[str] | None = None,
        working_set: list[str] | None = None,
        note: str = "",
        pinning: dict[str, Any] | None = None,
    ) -> str:
        """Store one bounded reasoning summary (issue #235)."""
        from continuum.pinning import normalize_pinning

        pinning_clean = normalize_pinning(pinning)
        summary = {
            "plan_stack": plan_stack or [],
            "decisions": decisions or [],
            "open_questions": open_questions or [],
            "working_set": working_set or [],
            "note": note,
        }
        serialized = json.dumps(summary, ensure_ascii=False)
        if len(serialized) > 4096:
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError(
                f"reasoning summary is {len(serialized)} chars; cap is 4096. "
                "Summarise harder: fewer, shorter entries."
            )
        ctx.ensure_run(run_id)
        payload: dict[str, Any] = {"summary": summary}
        if pinning_clean:
            payload["pinning"] = pinning_clean
        from continuum.provenance_map import provenance_for_run

        derived = provenance_for_run(ctx.storage, run_id)
        from continuum.provenance_map import clamp_derived_origin

        stamped = clamp_derived_origin(derived, Origin.EXTERNAL_AGENT, None)
        payload["derived_origin"] = stamped.value
        event = ctx.storage.append_event(
            run_id,
            EventType.REASONING_SUMMARY,
            payload,
            source=Origin.EXTERNAL_AGENT,
        )
        return _json(
            {
                "run_id": run_id,
                "sequence": event.sequence,
                "recorded": True,
                "bytes": len(serialized),
            }
        )

    @server.tool(
        name="continuum_record_plan",
        description=(
            "Record a structured plan milestone update. Call as you define or complete units "
            "so the run can resume with exact remaining work. One call per unit status change. "
            "Payload is {plan_id, units: [{id, title, status, depends_on}]} where status is "
            "pending, working, done, or blocked. Creates the run if needed. Mutating."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_record_plan(
        run_id: str,
        plan_id: str,
        units: list[dict[str, Any]],
    ) -> str:
        """Record a plan upsert (issue #312)."""
        if not isinstance(plan_id, str) or not plan_id.strip():
            raise ValueError("plan_id must be a non-empty string")
        if not isinstance(units, list) or not units:
            raise ValueError("units must be a non-empty list")
        seen: set[str] = set()
        sorted_units: list[dict[str, Any]] = []
        for raw in units:
            if not isinstance(raw, dict):
                raise ValueError("each unit must be an object")
            unit_id = raw.get("id")
            if not isinstance(unit_id, str) or not unit_id.strip():
                raise ValueError("unit id must be non-empty")
            if unit_id in seen:
                raise ValueError(f"duplicate unit id {unit_id!r}")
            seen.add(unit_id)
            title = raw.get("title")
            if not isinstance(title, str):
                raise ValueError(f"unit {unit_id!r} title must be a string")
            status = raw.get("status", "pending")
            if status not in ("pending", "working", "done", "blocked"):
                raise ValueError(
                    f"unit {unit_id!r} status must be pending, working, done, or blocked"
                )
            depends = raw.get("depends_on", [])
            if not isinstance(depends, list):
                raise ValueError(f"unit {unit_id!r} depends_on must be a list")
            for d in depends:
                if not isinstance(d, str) or not d.strip():
                    raise ValueError(
                        f"unit {unit_id!r} depends_on entries must be non-empty strings"
                    )
            sorted_units.append(
                {
                    "id": unit_id,
                    "title": title,
                    "status": status,
                    "depends_on": [str(d) for d in depends],
                }
            )
        sorted_units.sort(key=lambda u: u["id"])
        ctx.ensure_run(run_id)
        payload = {"plan_id": plan_id, "units": sorted_units}
        state, event = _append_projectable(ctx, run_id, EventType.PLAN_UPSERT, payload)
        return _json(
            {
                "run_id": run_id,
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
            }
        )

    # -- validation ------------------------------------------------------- #

    @server.tool(
        name="continuum_validate",
        description=(
            "Check whether saved state is still trustworthy, without changing "
            "anything. Pass 'env' as {resource: version} to declare what the world "
            "looks like now; a dependency that moved since the checkpoint "
            "invalidates the findings built on it. Read-only: safe to call anytime."
        ),
        annotations=read_only,
    )
    @refusals
    def continuum_validate(
        run_id: str,
        env: dict[str, str] | None = None,
        expected_model: str | None = None,
    ) -> str:
        """Validate a run's state against the current environment."""
        # Fetch the row first so an unknown id is refused as RunNotFound
        # ("no such run") rather than as the restore's CheckpointError.
        ctx.storage.get_run(run_id)
        decision = ctx.adapter.resume(
            run_id,
            current_environment=_environment(run_id, env),
            expected_model=expected_model,
        )
        report = decision.validation.report
        try:
            from continuum.checkpoint.context import build_recovery_context
            from continuum.state.semantic import constraint_pins_payload

            ctx_rendered = build_recovery_context(decision.state).render()
            constraint_pins = constraint_pins_payload(decision.state, ctx_rendered)
        except Exception:
            constraint_pins = {"pins": {}, "flagged": [], "grace_seconds": None}
        try:
            from continuum.recovery.health import advisory_for_storage

            liveness = advisory_for_storage(ctx.storage, run_id)
        except Exception:
            liveness = {"breached": False, "silence_seconds": None}
        return _json(
            {
                "run_id": run_id,
                "safe": decision.safe,
                "mode": decision.mode.value,
                "checkpoint_version": report.checkpoint_version,
                "reason": report.reason,
                "components": [
                    {
                        "component": e.component.value,
                        "component_id": e.component_id,
                        "status": e.status.value,
                        "detail": e.detail,
                    }
                    for e in report.statuses
                ],
                "environment_changes": [d.render() for d in decision.environment_diff.breaking],
                "constraint_pins": constraint_pins,
                "liveness": liveness,
            }
        )

    # -- recovery --------------------------------------------------------- #

    @server.tool(
        name="continuum_resume",
        description=(
            "Ask whether it is safe to continue a run after any interruption, and "
            "what to do first. Call this BEFORE resuming work. Returns a mode: "
            "'resume' means proceed; anything else means stop and perform "
            "'next_allowed_action' first. Read-only. If 'run_id' is omitted, targets "
            "the most recently active (interrupted) run, so a fresh session can "
            "resume without remembering the id."
        ),
        annotations=read_only,
    )
    @refusals
    def continuum_resume(
        run_id: str | None = None,
        env: dict[str, str] | None = None,
        expected_model: str | None = None,
    ) -> str:
        """Compute a recovery decision and contract."""
        if not run_id:
            active = ctx.storage.get_active_run()
            if active is None:
                return _json(
                    {
                        "run_id": None,
                        "mode": "no_active_run",
                        "safe": False,
                        "message": (
                            "No active run to resume. Start one with "
                            "continuum_record_progress(run_id, completed, total, goal=...)."
                        ),
                    }
                )
            run_id = active.run_id
        # Same as continuum_validate: refuse an unknown id as "no such run".
        run = ctx.storage.get_run(run_id)
        decision = ctx.adapter.resume(
            run_id,
            current_environment=_environment(run_id, env),
            expected_model=expected_model,
        )
        # Return the goal so a resumed session knows what to continue without
        # any external task file. The run's goal is the single source of truth
        # for "what was this task?" across interruptions.
        goal = run.goal
        tail_evidence = decision.tail_evidence
        # Executable next steps (issue: actionable guidance). Derived from
        # the plan plus whatever automation this project has registered, so
        # the resuming agent never translates statuses into commands itself.
        from continuum.recovery.guidance import self_report_guidance

        human_steps = _human_steps_for(decision, run_id)
        # `next_allowed_action` and the plan name actions by `action_id`, which
        # the settle tools accept only since #367. Carry the ledger key too, so a
        # caller never has to guess which identifier space it is holding.
        uncertain_keys = {
            action.action_id: key for key, action in ctx.ledger(run_id).folded().items()
        }
        try:
            from continuum.checkpoint.context import build_recovery_context
            from continuum.state.semantic import constraint_pins_payload

            ctx_rendered = build_recovery_context(decision.state).render()
            constraint_pins = constraint_pins_payload(decision.state, ctx_rendered)
        except Exception:
            constraint_pins = {"pins": {}, "flagged": [], "grace_seconds": None}
        try:
            from continuum.recovery.health import advisory_for_storage

            liveness = advisory_for_storage(ctx.storage, run_id)
        except Exception:
            liveness = {"breached": False, "silence_seconds": None}
        return _json(
            {
                "run_id": run_id,
                "goal": goal,
                "mode": decision.mode.value,
                "safe": decision.safe,
                "next_allowed_action": decision.next_allowed_action,
                "human_steps": human_steps,
                "rationale": list(decision.rationale),
                "repairs": [
                    {
                        "action": step.action_name,
                        "kind": step.kind.value,
                        "target": step.target,
                        "reason": step.reason,
                        "requires_human": step.requires_human,
                    }
                    for step in decision.plan.steps
                ],
                "uncertain_actions": [
                    {
                        "action_id": a.action_id,
                        "action_key": uncertain_keys.get(a.action_id),
                        "action_type": a.action_type,
                        "status": a.status.value,
                    }
                    for a in decision.uncertain_actions
                ],
                "progress": {
                    "completed": decision.state.progress.completed,
                    "pending": decision.state.progress.pending,
                    "failed": decision.state.progress.failed,
                    "total": decision.state.progress.total,
                },
                "tail_evidence": tail_evidence,
                "liveness": liveness,
                "informed_retry": decision.informed_retry,
                "attempt_lessons": [
                    lesson.model_dump(mode="json") for lesson in decision.state.attempt_lessons
                ],
                "contract": decision.contract.model_dump(mode="json"),
                "contract_text": render_contract(decision.contract),
                "report": decision.render(),
                **self_report_guidance(decision),
                "constraint_pins": constraint_pins,
            }
        )

    @server.tool(
        name="continuum_confirm",
        description=(
            "Confirm a run's self-reported goal and progress so it can resume. "
            "MCP/agent-reported runs are self_certified and would otherwise be "
            "stuck at request_human forever. REFUSED unless the server operator "
            "set CONTINUUM_MCP_CONFIRM_TOKEN and you present that secret in the "
            "handshake _meta.authToken: an agent must not confirm its own "
            "self-reported state. The normal path is for a human to run "
            "'continuum confirm <run_id>' on the host. "
            'Pass scope=["goal"] or ["progress"] to confirm only that '
            "component, leaving any other uncertainty intact (issue #394). "
            "Omit scope for a full confirm of both. Mutates the run."
        ),
        annotations=mutating,
    )
    @confirm_gate
    def continuum_confirm(
        run_id: str,
        expected_model: str | None = None,
        scope: list[str] | str | None = None,
        action_type: str | None = None,
        arguments: dict[str, Any] | None = None,
        dependency: str | None = None,
        dependency_depth: int = 0,
        batch_id: str | None = None,
    ) -> str:
        """Record a human confirmation or buffer a low-risk action into the review queue."""
        ctx.storage.get_run(run_id)
        if action_type is not None:
            if scope is not None or expected_model is not None:
                raise ValueError(
                    "action_type cannot be combined with scope or expected_model: "
                    "deferred review buffering only enqueues an action request and cannot confirm run state."
                )
            from continuum.recovery.review_queue import ReviewQueue

            queue = ReviewQueue(ctx.storage, policy=escalation_policy)
            item = queue.enqueue(
                run_id,
                action_type,
                arguments=arguments,
                dependency=dependency,
                dependency_depth=dependency_depth,
                batch_id=batch_id,
                source=AGENT_SOURCE,
            )
            if item.parked:
                return _json(
                    {
                        "status": "parked",
                        "batch_id": item.batch_id or item.review_id,
                        "review_id": item.review_id,
                        "actionable": False,
                        "risk_score": item.risk_score,
                        "message": "Action buffered in deferred review queue.",
                    }
                )
            return _json(
                {
                    "status": "requires_immediate_review",
                    "review_id": item.review_id,
                    "actionable": True,
                    "risk_score": item.risk_score,
                    "message": "Action exceeds blast radius threshold and requires immediate human confirmation.",
                }
            )

        # Scope handling (issue #394): normalize to a list of lowercased
        # component names; None or empty means full confirm of both.
        if scope is None:
            components = ["goal", "progress"]
        elif isinstance(scope, str):
            components = [scope.strip().lower()] if scope.strip() else ["goal", "progress"]
        elif isinstance(scope, (list, tuple, set)):
            normalized: list[str] = []
            for _c in scope:
                if isinstance(_c, str) and _c.strip():
                    normalized.append(_c.strip().lower())
                elif _c is not None:
                    normalized.append(str(_c).strip().lower())
            components = normalized if normalized else ["goal", "progress"]
        else:
            components = ["goal", "progress"]
        allowed = {"goal", "progress"}
        for _c in components:
            if _c not in allowed:
                from mcp.server.mcpserver.exceptions import ToolError

                raise ToolError(f"scope must be one of {sorted(allowed)}; got {components!r}")
        ctx.storage.append_event(
            run_id,
            EventType.REVIEW_CONFIRMED,
            {"components": components},
            source=Origin.HUMAN,
        )
        decision = ctx.adapter.resume(
            run_id,
            expected_model=expected_model,
        )
        return _json(
            {
                "run_id": run_id,
                "mode": decision.mode.value,
                "safe": decision.safe,
                "next_allowed_action": decision.next_allowed_action,
                "report": decision.render(),
            }
        )

    # -- completion ------------------------------------------------------- #

    @server.tool(
        name="continuum_complete_run",
        description=(
            "Close a run you have finished. Call this once the goal is met so the "
            "run stops surfacing as the active one and stops being offered for "
            "resume on every fresh session. Appends RUN_COMPLETED and flips the "
            "run to COMPLETED in the same write, clearing the resume pointer.\n\n"
            "This does NOT confirm your own self-reported state: it lands "
            "RUN_COMPLETED as an agent-sourced event and emits no "
            "REVIEW_CONFIRMED, so any self-certification request stays open for a "
            "human to clear (issue #201). A run already COMPLETED is returned "
            "unchanged rather than recording a second completion. Mutates the run."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_complete_run(run_id: str, summary: str = "") -> str:
        """Close a run from the agent that finished it."""
        from continuum.storage import ConcurrentWriteError

        run = ctx.ensure_run(run_id)
        note: dict[str, Any] = {"closed_by": "agent"}
        if summary:
            note["summary"] = summary
        # The status check and the append must be closed against a concurrent
        # closer, or two authorized calls can both read an unfinished run and
        # each record a completion. expected_sequence is the closure: the
        # second append finds the chain already advanced and raises, so we
        # re-read the row instead of appending a second RUN_COMPLETED. Bounded,
        # so a run with an unrelated writer in flight answers rather than spins.
        for remaining in range(2, -1, -1):
            if run.status is RunStatus.COMPLETED:
                return _json(
                    {
                        "run_id": run_id,
                        "status": run.status.value,
                        "summary": summary,
                        "already_completed": True,
                    }
                )
            # Agent-sourced on purpose (AGENT_SOURCE, not Origin.HUMAN) and with
            # no REVIEW_CONFIRMED: an agent may say its work is *done* (a fact
            # about the world it just finished), but must not vouch for its own
            # self-reported goal or progress (issue #201). The append flips the
            # run row and clears the resume pointer itself
            # (SQLiteStorage._complete_run), so this single write is the whole
            # close.
            try:
                ctx.storage.append_event(
                    run_id,
                    EventType.RUN_COMPLETED,
                    note,
                    expected_sequence=ctx.storage.last_sequence(run_id),
                    source=AGENT_SOURCE,
                )
            except ConcurrentWriteError:
                run = ctx.storage.get_run(run_id)
                if not remaining:
                    raise
                continue
            return _json(
                {
                    "run_id": run_id,
                    "status": ctx.storage.get_run(run_id).status.value,
                    "summary": summary,
                }
            )
        raise AssertionError("unreachable: the loop either returns or raises")

    # -- side effects ----------------------------------------------------- #

    @server.tool(
        name="continuum_intercept_action",
        description=(
            "Ask permission before performing an external side effect (creating an "
            "issue, sending a message, charging a card). Returns proceed=true if you "
            "should do it, or proceed=false with the previous result if it was "
            "already done; do NOT repeat it in that case. If a previous attempt was "
            "interrupted, returns proceed=false with status='unknown': the effect may "
            "or may or may not have happened, so stop and ask a human. After performing the "
            "action, always call continuum_complete_action.\n\n"
            "Pass a stable `key` identifying the specific operation (for example the "
            "invoice id or external resource id), not incidental formatting. The key "
            "is what makes two attempts count as the same action, so reuse the exact "
            "same key for the same operation across sessions; a key derived from the "
            "resource identity makes deduplication immune to argument formatting "
            "differences (relative vs absolute paths, argument naming, and so on)."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_intercept_action(
        run_id: str,
        action_type: str,
        arguments: dict[str, Any] | None = None,
        key: str | None = None,
        scoped_to_run: bool = True,
        pinning: dict[str, Any] | None = None,
        grant: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> str:
        """Claim an action in the ledger and report whether to proceed."""
        from continuum.actions.grants import GrantDenied, normalize_grant
        from continuum.actions.ledger import LedgerError
        from continuum.pinning import normalize_pinning

        pinning_clean = normalize_pinning(pinning)
        ctx.ensure_run(run_id)

        # Run-level retry budget (issue #240): every claim slot counts as one
        # attempt, so a model re-planning after failures hits the wall here
        # instead of hammering the upstream.
        from pathlib import Path as _Path

        from continuum.budgets import (
            DEFAULT_BUDGETS_PATH,
            BudgetConfigError,
            attempts_by_key,
            evaluate_budget,
        )

        try:
            from continuum.budgets import load_budgets as _lb

            budgets = _lb(_Path(DEFAULT_BUDGETS_PATH))
        except BudgetConfigError as exc:
            return _json(
                {
                    "run_id": run_id,
                    "action_type": action_type,
                    "proceed": False,
                    "reason": f"retry budget registry invalid: {exc}",
                }
            )

        ledger = ctx.ledger(run_id)

        # The budget may only gate a claim that would open a *new* attempt
        # slot. Re-claiming an action that already reached a terminal-or-frozen
        # state is not an attempt: a COMPLETED record returns the stored result
        # (the whole point of idempotency), and an UNKNOWN or STARTED one raises
        # UnknownSideEffect asking for reconciliation. Gating any of them would
        # make an exhausted budget suppress the dedup and reconciliation paths a
        # recovering agent depends on, turning a safety limit into the cause of
        # a duplicate side effect (issue #309).
        #
        # The resolution is claim's own rather than a re-derivation of it. The
        # gate once looked the action up under the derived key alone, but the
        # drift-tolerant lookup claim falls back to can answer from a different
        # stored key, so the two readers disagreed about what a claim would find
        # and the gate refused states claim would have answered (issue #1080).
        resolution = ledger.resolve_claim(
            action_type,
            arguments,
            scoped_to_run=scoped_to_run,
            key=key,
        )

        if resolution.opens_slot:
            # Archive-aware (issue #734): attempts live in the event log, and
            # compaction moves failed attempts into the archive. Counting only
            # the live tail reset an exhausted budget after every compaction.
            events = ctx.storage.read_all_events(run_id)
            # Counted per key, so the budget caps retries of *this* operation
            # rather than the run's distinct work of this type (issue #368). The
            # key is the one claim would record under, which for a claim that
            # opens a slot is the derived key.
            claim_key = str(resolution.key)
            attempts = attempts_by_key(events, action_type).get(claim_key, 0)
            allowed, used, maximum = evaluate_budget(budgets, action_type, attempts)
            if not allowed:
                from mcp.server.mcpserver.exceptions import ToolError

                # The old wording advised reconciling, which is no help when every
                # prior attempt is already settled FAILED, and pointed at a
                # registry file that usually does not exist yet (issue #368).
                raise ToolError(
                    f"retry budget exhausted for this {action_type!r} operation "
                    f"(key {claim_key[:12]}...): {used} attempt(s) recorded, budget is "
                    f"{maximum}. Retrying it again is the thing the budget exists to "
                    f"stop, so either settle it a different way or raise the limit by "
                    f"setting action_types.{action_type}.max_attempts in "
                    f"{DEFAULT_BUDGETS_PATH} (creating that file if it does not exist)."
                )

        try:
            grant_clean = normalize_grant(grant)
            outcome = ledger.claim(
                action_type,
                arguments=arguments,
                key=key,
                scoped_to_run=scoped_to_run,
                pinning=pinning_clean or None,
                grant=grant_clean,
                correlation_id=correlation_id,
            )
        except GrantDenied as exc:
            return _json(
                {
                    "run_id": run_id,
                    "action_type": action_type,
                    "proceed": False,
                    "reason_code": "grant_denied",
                    "grant_id": exc.grant_id,
                    "reason": str(exc),
                    "guidance": (
                        "This single-use authority was already consumed (recorded "
                        "in the ledger); it does not come back after a restore. "
                        "Ask the operator for a fresh grant."
                    ),
                }
            )
        except LedgerError as exc:
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError(str(exc)) from exc
        except UnknownSideEffect as exc:
            return _json(
                {
                    "run_id": run_id,
                    "action_type": action_type,
                    "proceed": False,
                    "status": ActionStatus.UNKNOWN.value,
                    # Both identifiers, because reconciling needs one and every
                    # other surface reports the other. Omitting them left the
                    # only copy of the key inside the truncated prefix in
                    # `reason`, which no caller could act on (issue #367).
                    "action_key": exc.action_key,
                    "action_id": exc.action_id,
                    "reason": str(exc),
                    "guidance": (
                        "A previous attempt was interrupted and its outcome is "
                        "unknown. Do not retry. Verify with the external system "
                        "whether it happened, then report via "
                        "continuum_reconcile_action with the action_key above."
                    ),
                }
            )

        if outcome.fresh:
            return _json(
                {
                    "run_id": run_id,
                    "action_type": action_type,
                    "proceed": True,
                    "action_key": str(outcome.key),
                    "status": outcome.action.status.value,
                    "guidance": (
                        "Perform the action now, then call continuum_complete_action "
                        "with this action_key."
                    ),
                }
            )

        return _json(
            {
                "run_id": run_id,
                "action_type": action_type,
                "proceed": False,
                "action_key": str(outcome.key),
                "status": outcome.action.status.value,
                "external_id": outcome.external_id,
                "previous_result": dict(outcome.result) if outcome.result else None,
                "guidance": "Already performed. Reuse the previous result; do not repeat it.",
            }
        )

    @server.tool(
        name="continuum_complete_action",
        description=(
            "Report that an intercepted action succeeded. Call this immediately "
            "after performing the side effect, using the action_key returned by "
            "continuum_intercept_action. Skipping it leaves the action uncertain "
            "and blocks recovery. You may also pass consumed_inputs naming the "
            "checkpoint and prior outputs this effect was computed from "
            "(checkpoint_seq, event_positions, component_ids, action_ids); it is "
            "recorded for restore-point admissibility and defaults to none."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_complete_action(
        run_id: str,
        action_key: str,
        external_id: str | None = None,
        result: dict[str, Any] | None = None,
        consumed_inputs: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> str:
        """Mark a claimed action as completed."""
        action = ctx.ledger(run_id).complete(
            action_key,
            external_id=external_id,
            result=result,
            consumed_inputs=consumed_inputs,
            correlation_id=correlation_id,
        )
        return _json(
            {
                "run_id": run_id,
                "action_id": action.action_id,
                "action_type": action.action_type,
                "status": action.status.value,
                "external_id": action.external_id,
            }
        )

    @server.tool(
        name="continuum_fail_action",
        description=(
            "Report that an intercepted action failed. Set certain=true only if you "
            "know nothing happened (e.g. the request was rejected before it was "
            "sent). For timeouts or dropped connections leave certain=false: the "
            "effect may still have landed, and treating it as failed could cause a "
            "duplicate."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_fail_action(
        run_id: str,
        action_key: str,
        error: str,
        certain: bool = False,
    ) -> str:
        """Mark a claimed action as failed or uncertain."""
        action = ctx.ledger(run_id).fail(action_key, error, certain=certain)
        return _json(
            {
                "run_id": run_id,
                "action_id": action.action_id,
                "status": action.status.value,
                "side_effect_uncertain": action.side_effect_uncertain,
            }
        )

    @server.tool(
        name="continuum_reconcile_action",
        description=(
            "Settle an action whose outcome was unknown, after checking the external "
            "system. occurred=true records it as done (never repeated); "
            "occurred=false frees it to be retried. Only call this with real "
            "evidence; guessing here causes either a duplicate or lost work.\n\n"
            "'action_key' accepts either the action_key from continuum_intercept_action "
            "or the action_id that continuum_resume and continuum_list_actions report, "
            "so the identifier named in next_allowed_action can be passed as-is."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_reconcile_action(
        run_id: str,
        action_key: str,
        occurred: bool,
        external_id: str | None = None,
        result: dict[str, Any] | None = None,
        note: str = "",
        consumed_inputs: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> str:
        """Resolve an uncertain action using external evidence."""
        # `result` is accepted here because `complete` refuses an UNKNOWN action
        # (issue #366) and this is the route it points at. Without it, structured
        # evidence gathered by the probe had nowhere to go over MCP even though
        # `ActionLedger.reconcile` has always stored it. `consumed_inputs` rides
        # the same route for the same reason (issue #558).
        action = ctx.ledger(run_id).reconcile(
            action_key,
            occurred=occurred,
            external_id=external_id,
            result=result,
            note=note,
            consumed_inputs=consumed_inputs,
            correlation_id=correlation_id,
        )
        return _json(
            {
                "run_id": run_id,
                "action_id": action.action_id,
                "status": action.status.value,
                "external_id": action.external_id,
                "result": dict(action.result) if action.result else None,
                "side_effect_uncertain": action.side_effect_uncertain,
            }
        )

    @server.tool(
        name="continuum_compensate_action",
        description=(
            "Record that a completed side effect was deliberately undone (for "
            "example a refund or reversion). Call this after executing a compensating "
            "action. Marks the action as COMPENSATED."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_compensate_action(
        run_id: str,
        action_key: str,
        note: str = "",
        by: str | None = None,
    ) -> str:
        """Record that a completed effect was deliberately undone."""
        action = ctx.ledger(run_id).compensate(
            action_key,
            note=note,
            by=by,
        )
        return _json(
            {
                "run_id": run_id,
                "action_id": action.action_id,
                "action_type": action.action_type,
                "status": action.status.value,
                "compensated_by": list(action.compensated_by),
            }
        )

    @server.tool(
        name="continuum_list_actions",
        description=(
            "List external side effects recorded for a run. Each row carries "
            "'outcome_unresolved': true when that action's real-world outcome is "
            "not known and must be reconciled before resuming. Read-only."
        ),
        annotations=read_only,
    )
    @refusals
    def continuum_list_actions(run_id: str) -> str:
        """List ledger entries for a run."""
        # Read-only: do not call `ensure_run`, which backfills RUN_STARTED when
        # the log is empty. A bare run (row exists, no history yet) is valid
        # here and just has no actions. Fetching the row raises RunNotFound for
        # a genuinely unknown run without writing anything.
        ctx.storage.get_run(run_id)
        ledger = ctx.ledger(run_id)
        folded = ledger.folded()
        actions = list(folded.values())
        # The settle tools key on the idempotency key, so a row that omits it
        # cannot be acted on from this listing alone (issue #367).
        key_by_action_id = {action.action_id: key for key, action in folded.items()}
        unresolved = {a.action_id for a in ledger.pending()}
        return _json(
            {
                "run_id": run_id,
                "actions": [
                    {
                        "action_id": a.action_id,
                        "action_key": key_by_action_id.get(a.action_id),
                        "action_type": a.action_type,
                        "status": a.status.value,
                        "external_id": a.external_id,
                        "side_effect_uncertain": a.side_effect_uncertain,
                        # The durable flag above is only set once an action has
                        # been *escalated* to UNKNOWN. An action still STARTED
                        # because the process died mid-flight has not been
                        # escalated yet, so the flag reads false while the
                        # outcome is in fact unresolved, which is what a
                        # recovering caller needs to see per row, not just in
                        # the aggregate count.
                        "outcome_unresolved": a.action_id in unresolved,
                    }
                    for a in actions
                ],
                "unresolved": len(unresolved),
            }
        )

    def _human_steps_for(decision: Any, run_id: str) -> list[str]:
        from continuum.gate import DEFAULT_GATE_CONFIG_PATH
        from continuum.reconcilers import (
            DEFAULT_RECONCILERS_PATH,
            ReconcilerConfigError,
            load_reconcilers,
        )
        from continuum.recovery.guidance import human_steps_for

        try:
            probed = list(load_reconcilers(Path(DEFAULT_RECONCILERS_PATH)))
        except ReconcilerConfigError as exc:
            from mcp.server.mcpserver.exceptions import ToolError

            raise ToolError(str(exc)) from exc
        except Exception:
            probed = []
        return human_steps_for(
            decision,
            run_id=run_id,
            probed_types=probed,
            gate_configured=Path(DEFAULT_GATE_CONFIG_PATH).exists(),
        )

    def _lineage_summary(
        run_id: str,
        event_type: EventType,
        edit_type: Any,
        carry_forward: list[str],
        *,
        default_anchor: int = 0,
    ) -> tuple[dict[str, Any], dict[str, Any], set[str], int, str]:
        from continuum.recovery.gate import render_preserved_summary

        lineage_payload: dict[str, Any] = {}
        summary: dict[str, Any] = {}
        carry_set: set[str] = set(carry_forward)
        anchor = default_anchor
        try:
            events = ctx.storage.read_events(run_id)
            lineage = [e for e in events if e.type is event_type]
            if lineage:
                lineage_payload = dict(lineage[-1].payload)
                summary = dict(lineage_payload.get("preconditions", {}) or {})
                carry_set = set(lineage_payload.get("carry_forward", []) or carry_forward)
                anchor = int(
                    lineage_payload.get(
                        "divergence_sequence",
                        lineage_payload.get("anchor_sequence", default_anchor),
                    )
                    or default_anchor
                )
        except Exception:
            pass
        preserved_line = render_preserved_summary(
            summary,
            carry_set,
            anchor=anchor,
            edit_type=edit_type,
        )
        return lineage_payload, summary, carry_set, anchor, preserved_line

    def _edit_refusal(run_id: str, exc: Any) -> str:
        rationale = dict(exc.rationale)
        return _json(
            {
                "run_id": run_id,
                "edit_type": exc.edit_type,
                "refused": True,
                "rationale": rationale,
                "error": str(exc),
            }
        )

    @server.tool(
        name="continuum_assess_recovery",
        description=(
            "Assess how a run may recover and return the full RecoveryDecision "
            "JSON (mode, safe, contract, rationale, plan, and human_steps). "
            "Equivalent to `continuum validate --json`. Read-only."
        ),
        annotations=read_only,
    )
    @refusals
    def continuum_assess_recovery(
        run_id: str,
        environment: dict[str, str] | None = None,
        model: str | None = None,
        env: dict[str, str] | None = None,
        expected_model: str | None = None,
    ) -> str:
        """Assess recovery readiness for a run."""
        ctx.storage.get_run(run_id)
        effective_env = environment if environment is not None else env
        effective_model = model if model is not None else expected_model
        decision = ctx.adapter.resume(
            run_id,
            current_environment=_environment(run_id, effective_env),
            expected_model=effective_model,
        )
        report = decision.validation.report
        human_steps = _human_steps_for(decision, run_id)
        return _json(
            {
                "run_id": run_id,
                "mode": decision.mode.value,
                "safe": decision.safe,
                "next_allowed_action": decision.next_allowed_action,
                "human_steps": human_steps,
                "rationale": list(decision.rationale),
                "reason": report.reason,
                "checkpoint_version": report.checkpoint_version,
                "plan": [
                    {
                        "action": step.action_name,
                        "kind": step.kind.value,
                        "target": step.target,
                        "reason": step.reason,
                        "requires_human": step.requires_human,
                    }
                    for step in decision.plan.steps
                ],
                "components": [
                    {
                        "component": e.component.value,
                        "component_id": e.component_id,
                        "status": e.status.value,
                        "detail": e.detail,
                    }
                    for e in report.statuses
                ],
                "environment_changes": [d.render() for d in decision.environment_diff.breaking],
                "contract": decision.contract.model_dump(mode="json"),
                "contract_text": render_contract(decision.contract),
            }
        )

    @server.tool(
        name="continuum_recovery_advisory",
        description=(
            "Return combined recovery advisories for a run: liveness, prefix trust "
            "score, reviewer fatigue, and trajectory report. Equivalent to "
            "`continuum health --json`. Read-only."
        ),
        annotations=read_only,
    )
    @refusals
    def continuum_recovery_advisory(run_id: str) -> str:
        """Return combined health, liveness, fatigue, and trajectory advisories."""
        from continuum.analysis.prefix_trust import trust_over_prefix
        from continuum.analysis.trajectory_report import health_maybe_generate_trajectory_report
        from continuum.recovery.fatigue import fatigue_advisory
        from continuum.recovery.health import advisory_for_storage

        ctx.storage.get_run(run_id)
        state = ctx.storage.latest_version(run_id)
        if state is None:
            state = project(run_id, ctx.storage.read_all_events(run_id))

        advisory = trust_over_prefix(state)
        try:
            liveness = advisory_for_storage(ctx.storage, run_id)
        except Exception:
            liveness = {"breached": False, "silence_seconds": None}

        trajectory_payload: dict[str, Any] | None = None
        try:
            traj = health_maybe_generate_trajectory_report(ctx.storage, run_id)
            if traj is not None:
                trajectory_payload = traj.model_dump(mode="json")
        except Exception:
            trajectory_payload = None

        try:
            fatigue_payload: dict[str, Any] = fatigue_advisory(ctx.storage, run_id)
        except Exception as exc:
            fatigue_payload = {"status": "unavailable", "error": str(exc)}

        return _json(
            {
                "run_id": run_id,
                "advisory": advisory,
                "liveness": liveness,
                "reviewer_fatigue": fatigue_payload,
                "trajectory_report": trajectory_payload,
            }
        )

    @server.tool(
        name="continuum_fork",
        description=(
            "Create an approved divergent continuation of a run (equivalent to "
            "`continuum fork --json`). Enforces precondition gates unless "
            "explicitly carried forward and records RUN_FORKED with Origin.HUMAN."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_fork(
        run_id: str,
        reason: str,
        child_run_id: str | None = None,
        carry_forward: list[str] | None = None,
    ) -> str:
        """Fork a run into an approved child run."""
        from continuum.recovery.fork import approve_fork
        from continuum.recovery.gate import EditPreconditionError

        ctx.storage.get_run(run_id)
        carry = list(carry_forward or [])
        try:
            child = approve_fork(
                ctx.storage,
                run_id,
                reason=reason,
                child_run_id=child_run_id,
                carry_forward=carry,
            )
        except EditPreconditionError as exc:
            return _edit_refusal(run_id, exc)

        lineage_payload, summary, carry_set, _, preserved_line = _lineage_summary(
            run_id, EventType.RUN_FORKED, "fork", carry
        )
        return _json(
            {
                "parent": run_id,
                "child": child.run_id,
                "child_run_id": child.run_id,
                "reason": child.metadata["fork_reason"],
                "preconditions": summary,
                "carry_forward": sorted(carry_set),
                "preserved_summary": preserved_line,
                "lineage_event": lineage_payload,
            }
        )

    @server.tool(
        name="continuum_restore",
        description=(
            "Restore a run to an anchor checkpoint or sequence (equivalent to "
            "`continuum restore --json`). Enforces precondition gates unless "
            "explicitly carried forward and records RUN_RESTORED with Origin.HUMAN."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_restore(
        run_id: str,
        reason: str,
        target: str | None = None,
        anchor: int | None = None,
        to_recovery_anchor: bool = False,
        carry_forward: list[str] | None = None,
    ) -> str:
        """Restore a run to a checkpoint target, sequence anchor, or recovery anchor."""
        from continuum.checkpoint import CheckpointManager
        from continuum.recovery.gate import EditPreconditionError
        from continuum.recovery.restore import approve_restore

        ctx.storage.get_run(run_id)
        carry = list(carry_forward or [])
        anchor_seq: int | None = anchor
        if to_recovery_anchor:
            if target is not None or anchor is not None:
                raise ValueError(
                    "to_recovery_anchor cannot be combined with target or anchor"
                )
            found = CheckpointManager(ctx.storage).last_recovery_anchor(run_id)
            if found is None:
                raise ValueError(f"run {run_id!r} has no recovery anchor")
            anchor_seq = found.state.source_sequence

        try:
            result = approve_restore(
                ctx.storage,
                run_id,
                reason=reason,
                target=target,
                anchor_sequence=anchor_seq,
                carry_forward=carry,
            )
        except EditPreconditionError as exc:
            return _edit_refusal(run_id, exc)

        lineage_payload, summary, carry_set, anchor_val, preserved_line = _lineage_summary(
            run_id,
            EventType.RUN_RESTORED,
            "restore",
            carry,
            default_anchor=anchor_seq or 0,
        )
        return _json(
            {
                "run_id": result.run_id,
                "anchor_sequence": anchor_val,
                "reason": reason,
                "preconditions": summary,
                "carry_forward": sorted(carry_set),
                "preserved_summary": preserved_line,
                "lineage_event": lineage_payload,
            }
        )

    @server.tool(
        name="continuum_rewind",
        description=(
            "Rewind semantic state and workspace files to a checkpoint (equivalent "
            "to `continuum rewind --json`). Supports dry_run preview, force, and "
            "carry_forward precondition overrides."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_rewind(
        run_id: str,
        to_checkpoint: str,
        force: bool = False,
        dry_run: bool = False,
        carry_forward: list[str] | None = None,
    ) -> str:
        """Rewind a run and workspace files to a prior checkpoint."""
        from continuum.checkpoint.rewind import rewind_to_checkpoint
        from continuum.recovery.gate import EditPreconditionError

        ctx.storage.get_run(run_id)
        carry = list(carry_forward or [])
        try:
            result = rewind_to_checkpoint(
                ctx.storage,
                run_id,
                to_checkpoint,
                force=force,
                dry_run=dry_run,
                carry_forward=carry,
            )
        except EditPreconditionError as exc:
            return _edit_refusal(run_id, exc)

        if dry_run:
            return _json(
                {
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
            )
        if result.conflicts or result.unrecoverable:
            return _json(
                {
                    "run_id": result.run_id,
                    "target_checkpoint": result.target_checkpoint.checkpoint_id,
                    "target_version": result.target_checkpoint.version,
                    "conflicts": list(result.conflicts),
                    "unrecoverable": list(result.unrecoverable),
                    "reverted_files": list(result.reverted_files),
                    "deleted_files": list(result.deleted_files),
                    "refused": True,
                }
            )
        lineage_payload, summary, carry_set, _, preserved_line = _lineage_summary(
            run_id,
            EventType.RUN_RESTORED,
            "restore",
            carry,
            default_anchor=result.target_checkpoint.state.source_sequence,
        )
        return _json(
            {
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
        )

    @server.tool(
        name="continuum_amend",
        description=(
            "Amend an event in a run's live log with hash-chain recomputation and "
            "human attribution (equivalent to `continuum amend --json`). Operations: "
            "remove, insert, modify."
        ),
        annotations=mutating,
    )
    @guard
    def continuum_amend(
        run_id: str,
        operation: str,
        target_event_id: str | None = None,
        reason: str = "amended via MCP",
        replacement: dict[str, Any] | None = None,
        carry_forward: list[str] | None = None,
    ) -> str:
        """Apply a controlled event amendment when amendment support is available."""
        ctx.storage.get_run(run_id)
        if operation not in ("remove", "insert", "modify"):
            raise ValueError(
                f"invalid amendment operation {operation!r}; expected remove, insert, or modify"
            )
        try:
            from continuum.recovery.amend import (  # type: ignore[import-not-found]
                AmendOperation,
                AmendRefusalError,
                amend_run,
            )
        except ImportError:
            return _json(
                {
                    "run_id": run_id,
                    "operation": operation,
                    "target_event_id": target_event_id,
                    "amended": False,
                    "refused": True,
                    "supported": False,
                    "error": "event amendment engine (continuum.recovery.amend) is not available in this build",
                }
            )

        payload_arg: dict[str, Any] | None = None
        event_type_arg: str | None = None
        if replacement is not None:
            event_type_arg = replacement.get("type")
            raw_payload = replacement.get("payload")
            payload_arg = raw_payload if isinstance(raw_payload, dict) else replacement

        try:
            result = amend_run(
                ctx.storage,
                run_id,
                operation=AmendOperation(operation),
                reason=reason,
                event_id=target_event_id,
                event_type=event_type_arg,
                payload=payload_arg,
                source=Origin.HUMAN,
                carry_forward=carry_forward,
            )
        except AmendRefusalError as exc:
            return _json(
                {
                    "run_id": run_id,
                    "operation": operation,
                    "target_event_id": target_event_id,
                    "amended": False,
                    "refused": True,
                    "error": str(exc),
                }
            )
        return _json(
            {
                "run_id": run_id,
                "operation": operation,
                "target_event_id": target_event_id,
                "amended": True,
                "anchor": result.anchor,
                "amended_event_id": result.amended_event_id,
            }
        )

    if os.environ.get("CONTINUUM_MCP_SLIM") == "1":
        keep = {"continuum_resume", "continuum_validate", "continuum_list_actions"}
        for name in list(server._tool_manager._tools.keys()):
            if name not in keep:
                del server._tool_manager._tools[name]

    return server, ctx


def _json(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, indent=2, sort_keys=True, default=str)


def _reject_reused_confirmation_secret(auth: AuthPolicy, confirm_auth: ConfirmPolicy) -> None:
    """Refuse a configuration where one secret unlocks both progress and confirmation.

    The confirmation gate exists so that a caller trusted to record progress is
    not automatically trusted to certify it (issue #201). If the operator sets
    ``CONTINUUM_MCP_CONFIRM_TOKEN`` to the same value as the session secret, or
    to any per-client token, every holder of a mutating credential becomes a
    holder of the confirmation credential and the gate protects nothing. That
    is a configuration mistake, not a decision, so it fails fast at startup.
    """
    if confirm_auth.disabled or auth.disabled:
        return
    expected = confirm_auth.expected
    assert expected is not None  # disabled is checked above
    overlaps = [name for name, secret in (auth.tokens or {}).items() if secret == expected]
    if auth.expected == expected:
        overlaps.append("<shared session secret>")
    if overlaps:
        raise ValueError(
            f"{CONFIRM_ENV_VAR} must be distinct from every mutating credential; "
            f"it matches: {', '.join(overlaps)}. Reusing one secret would let an "
            f"agent that records progress also confirm it, which is what the "
            f"confirmation gate exists to prevent."
        )


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``continuum-mcp``."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="continuum-mcp",
        description="MCP server exposing CONTINUUM's durable recovery tools.",
    )
    parser.add_argument(
        "--db",
        default=None,
        help=f"storage path (default: ${_DB_ENV_VAR} or ./{DEFAULT_DB})",
    )
    parser.add_argument(
        "--transport",
        default="stdio",
        choices=("stdio", "sse", "streamable-http"),
        help="MCP transport (default: stdio)",
    )
    args = parser.parse_args(argv)

    try:
        server, ctx = build_server(args.db)
    except ModuleNotFoundError as exc:
        # The console script ships with the base package but the SDK it needs
        # does not, so "installed but unimportable" is a normal state to land
        # in rather than a broken build. Narrowed to the SDK itself: a missing
        # transitive dependency of some other package is a different fault and
        # must keep its traceback instead of being blamed on the extra.
        if exc.name != "mcp" and not (exc.name or "").startswith("mcp."):
            raise
        print(
            f"error: the MCP server needs the optional 'mcp' dependency, which is "
            f"not importable ({exc}). Install it with: pip install continuum-agent[mcp]",
            file=sys.stderr,
        )
        return 1
    except ValueError as exc:
        # A malformed policy file or token list is an operator mistake, so it is
        # reported the way the CLI reports the same class of failure (see
        # cli/main.py): a traceback would bury the useful part. It matters more
        # here than there, because a stdio server writes its traceback into the
        # protocol pipe, where the client surfaces it only as "not ready" with
        # no indication of what to fix.
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except sqlite3.Error as exc:
        # resolve_database, not args.db, so the reported path is the one that
        # was actually opened rather than None when --db was omitted.
        #
        # Quoted with literal delimiters rather than !r (issue #94), matching
        # cli/main.py: repr() escapes each backslash, so a Windows path came
        # back doubled and could not be copied into a shell or a config file.
        print(
            f"error: cannot open storage at '{resolve_database(args.db)}': {exc}",
            file=sys.stderr,
        )
        return 1

    try:
        server.run(transport=args.transport)
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess
    raise SystemExit(main())
