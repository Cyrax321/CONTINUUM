"""Replay-safety guard (issue #237).

The decision table is shared by the gate, the gateway and the thin
adapters via `evaluate`; `protected_call` adds memoised execution; and
`langgraph_protected_node` closes the interrupt-replay window (#6208,
ACRFence) for graph nodes. The chaos matrix at the bottom encodes the
crash points from the durable-execution survey as executable tests.
"""

from __future__ import annotations

import io
from decimal import Decimal
from pathlib import Path
from typing import Any, TypedDict

import pytest

pytest.importorskip("langgraph.checkpoint.base")

from langgraph.graph import StateGraph

from continuum.actions import ActionLedger
from continuum.cli import ExitCode, main
from continuum.events import EventType
from continuum.models import ActionStatus, Run
from continuum.replayguard import (
    GuardKind,
    ReplayBlocked,
    evaluate,
    langgraph_protected_node,
    protected_call,
)
from continuum.storage import SQLiteStorage


@pytest.fixture
def db(tmp_path: Path) -> str:
    path = str(tmp_path / "rg.db")
    with SQLiteStorage(path) as store:
        store.create_run(Run(run_id="run_1", goal="g"))
        store.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})
    yield path


def seed(db: str, action_type: str, rendered: str, status: ActionStatus) -> None:
    from continuum.actions.idempotency import idempotency_key

    key = idempotency_key(action_type, None, scope="run_1", key=rendered)
    action_status = {
        ActionStatus.STARTED: {"status": "started"},
        ActionStatus.COMPLETED: {"status": "completed", "external_id": "x-1"},
        ActionStatus.UNKNOWN: {"status": "unknown", "side_effect_uncertain": True},
        ActionStatus.FAILED: {"status": "failed"},
    }
    payload = {
        "key": key,
        "action": {
            "action_id": f"a_{rendered}_{status.value}",
            "action_type": action_type,
            "run_id": "run_1",
            **action_status[status],
        },
    }
    with SQLiteStorage(db) as store:
        store.append_event("run_1", EventType.ACTION_RECORDED, payload)


def verdict(db: str, action_type: str, rendered: str):
    from continuum.actions.ledger import fold_action_events

    with SQLiteStorage(db) as store:
        folded = fold_action_events(store.read_events("run_1"))
    return evaluate(
        action_type=action_type,
        rendered_key=rendered,
        run_id="run_1",
        actions_by_key=folded,
    )


# --- decision table ------------------------------------------------------------ #


def test_decision_table_matches_the_gate_contract(db: str) -> None:
    assert verdict(db, "send_invoice", "i:1").kind is GuardKind.DENY_UNCLAIMED
    seed(db, "send_invoice", "i:1", ActionStatus.STARTED)
    assert verdict(db, "send_invoice", "i:1").kind is GuardKind.ALLOW
    seed(db, "send_invoice", "i:2", ActionStatus.COMPLETED)
    assert verdict(db, "send_invoice", "i:2").kind is GuardKind.SKIP_DUPLICATE
    seed(db, "send_invoice", "i:3", ActionStatus.UNKNOWN)
    assert verdict(db, "send_invoice", "i:3").kind is GuardKind.BLOCK_UNCERTAIN
    seed(db, "send_invoice", "i:4", ActionStatus.FAILED)
    assert verdict(db, "send_invoice", "i:4").kind is GuardKind.DENY_RECLAIM


def test_block_uncertain_decision_carries_its_key(db: str) -> None:
    # The decision table contract: every decision names the ledger key it is
    # about, so protected_call can act on it. BLOCK_UNCERTAIN used to be built
    # without the key, which turned the documented ReplayBlocked into a bare
    # AssertionError at the `decision.key is not None` checkpoint (issue #735).
    seed(db, "send_invoice", "i:3", ActionStatus.UNKNOWN)
    assert verdict(db, "send_invoice", "i:3").key is not None


def test_protected_call_raises_replayblocked_for_an_uncertain_action(db: str) -> None:
    # The public contract: uncertain states raise ReplayBlocked rather than
    # guessing. With the key missing the wrapper died on an AssertionError
    # first, so callers could not catch the documented exception (issue #735).
    seed(db, "send_invoice", "i:5", ActionStatus.UNKNOWN)
    with pytest.raises(ReplayBlocked) as excinfo:
        protected_call(
            SQLiteStorage(db),
            "run_1",
            action_type="send_invoice",
            key="i:5",
            fn=lambda: "SHOULD_NOT_RUN",
        )
    assert excinfo.value.decision.kind is GuardKind.BLOCK_UNCERTAIN
    assert excinfo.value.decision.key is not None


def test_deny_reclaim_decision_carries_its_key(db: str) -> None:
    # Same contract as BLOCK_UNCERTAIN (issue #735): every decision names the
    # ledger key it is about. DENY_RECLAIM used to be built without the key,
    # so protected_call hit its `decision.key is not None` checkpoint and
    # raised a bare AssertionError instead of the documented ReplayBlocked
    # (issue #1836).
    seed(db, "send_invoice", "i:4", ActionStatus.FAILED)
    assert verdict(db, "send_invoice", "i:4").key is not None


def test_protected_call_raises_replayblocked_for_a_closed_action(db: str) -> None:
    # A closed attempt (failed, compensated) must refuse with ReplayBlocked so
    # the caller can claim again before retrying. The missing key turned the
    # refusal into an AssertionError callers could not distinguish from a bug
    # (issue #1836).
    seed(db, "send_invoice", "i:4", ActionStatus.FAILED)
    with pytest.raises(ReplayBlocked) as excinfo:
        protected_call(
            SQLiteStorage(db),
            "run_1",
            action_type="send_invoice",
            key="i:4",
            fn=lambda: "SHOULD_NOT_RUN",
        )
    assert excinfo.value.decision.kind is GuardKind.DENY_RECLAIM
    assert excinfo.value.decision.key is not None
    assert excinfo.value.kind is GuardKind.DENY_RECLAIM


def make_run(db: str) -> None:
    with SQLiteStorage(db) as store:
        store.create_run(Run(run_id="run_1", goal="g"))
        store.append_event("run_1", EventType.RUN_STARTED, {"goal": "g"})


def test_gate_delegates_to_the_replayguard_core(db: str) -> None:
    from continuum.actions.ledger import fold_action_events
    from continuum.gate import decide as gate_decide

    seed(db, "send_invoice", "i:9", ActionStatus.STARTED)
    with SQLiteStorage(db) as store:
        folded = fold_action_events(store.read_events("run_1"))
    gate = gate_decide(
        config={"tools": {"send_invoice": {"key_template": "{invoice_id}"}}},
        tool_name="send_invoice",
        tool_input={"invoice_id": "i:9"},
        run_id="run_1",
        actions_by_key=folded,
    )
    core = evaluate(
        action_type="send_invoice",
        rendered_key="i:9",
        run_id="run_1",
        actions_by_key=folded,
    )
    assert gate.allow is True and core.kind is GuardKind.ALLOW


# --- protected_call: memoisation + failure semantics ----------------------------- #


def test_protected_call_executes_once_then_returns_cached_result(db: str) -> None:
    calls: list[int] = []

    def effect() -> dict[str, object]:
        calls.append(len(calls))
        return {"sent": True}

    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_email",
        key="email:a@b",
        fn=effect,
    )
    assert kind1 is GuardKind.ALLOW and result1 == {"sent": True}

    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_email",
        key="email:a@b",
        fn=effect,
    )
    assert kind2 is GuardKind.SKIP_DUPLICATE
    assert result2 == {"sent": True}
    assert len(calls) == 1, "side effect must not re-fire"


def test_replay_returns_the_callers_own_dict_even_with_a_return_key(db: str) -> None:
    # A dict result containing the literal key "return" used to be journalled
    # as-is and then unwrapped on replay, so the second call returned one
    # member of the dict while the first returned the whole thing (issue #736).
    payload = {"return": "receipt-1", "amount": 100}

    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:9",
        fn=lambda: payload,
    )
    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:9",
        fn=lambda: payload,
    )
    assert kind1 is GuardKind.ALLOW and kind2 is GuardKind.SKIP_DUPLICATE
    assert result2 == result1 == payload, "replay must answer as the first call did"


def test_non_dict_results_round_trip_through_the_envelope(db: str) -> None:
    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:2",
        fn=lambda: "charged",
    )
    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:2",
        fn=lambda: "charged",
    )
    assert kind1 is GuardKind.ALLOW and result1 == "charged"
    assert kind2 is GuardKind.SKIP_DUPLICATE and result2 == "charged"


def test_a_legacy_return_journal_still_unwraps_on_replay(db: str) -> None:
    # Records written before the envelope (issue #736) wrap non-dict results
    # as {"return": ...}; replay must keep unwrapping those.
    with SQLiteStorage(db) as store:
        ledger = ActionLedger(store, "run_1")
        outcome = ledger.claim("legacy_call", {}, key="legacy:1")
        ledger.complete(outcome.key, result={"return": "legacy-value"})
    kind, value = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="legacy_call",
        key="legacy:1",
        fn=lambda: "SHOULD_NOT_RUN",
    )
    assert kind is GuardKind.SKIP_DUPLICATE
    assert value == "legacy-value"


def test_a_non_canonical_result_completes_instead_of_refiring(db: str) -> None:
    # stable_hash has no rule for a Decimal, a set or a plain object, and
    # complete() runs after the effect it records. A result carrying one used to
    # raise there, stranding the slot STARTED; evaluate maps STARTED to ALLOW and
    # protected_call re-runs fn for an ALLOW verdict, so every replay re-fired
    # the effect and crashed the same way on completion (issue #1444).
    fired: list[int] = []

    def charge() -> dict[str, object]:
        fired.append(len(fired))
        return {"amount": Decimal("19.99"), "currency": "USD"}

    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:noncanonical",
        fn=charge,
    )
    assert kind1 is GuardKind.ALLOW
    assert result1 == {"amount": Decimal("19.99"), "currency": "USD"}
    action = last_action(db)
    assert action.status is ActionStatus.COMPLETED, "the effect ran, so the record must say so"

    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:noncanonical",
        fn=charge,
    )
    assert kind2 is GuardKind.SKIP_DUPLICATE
    assert len(fired) == 1, "the replay must answer from the record, not re-fire the effect"
    assert result2 == {"amount": "Decimal('19.99')", "currency": "USD"}, (
        "the journal degrades to a replayable description of the real result"
    )


def test_a_non_canonical_result_degrades_only_the_journal(db: str) -> None:
    # The caller keeps its real result from the call that ran the effect. Only
    # the journal degrades, to a repr envelope canonical() can always hash, so a
    # replay answers with an honest description of that value instead of firing
    # it again (issue #1444).
    result = {"ids": {1, 2, 3}}

    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:set",
        fn=lambda: result,
    )
    assert kind1 is GuardKind.ALLOW and result1 is result

    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:set",
        fn=lambda: {"SHOULD_NOT_RUN": True},
    )
    assert kind2 is GuardKind.SKIP_DUPLICATE
    assert result2 == {"ids": "{1, 2, 3}"}, (
        "the journal degrades to a replayable description of the real result"
    )


def test_exception_marks_uncertain_failure_and_reraises(db: str) -> None:
    with pytest.raises(RuntimeError):
        protected_call(
            SQLiteStorage(db),
            "run_1",
            action_type="charge_card",
            key="card:c1",
            fn=lambda: (_ for _ in ()).throw(RuntimeError("timeout after send")),
        )
    action = last_action(db)
    assert action.status is ActionStatus.UNKNOWN
    assert action.side_effect_uncertain is True


def last_action(db: str):
    from continuum.actions.ledger import fold_action_events

    with SQLiteStorage(db) as store:
        folded = fold_action_events(store.read_events("run_1"))
    return list(folded.values())[-1]


# --- LangGraph node protection ----------------------------------------------------- #


class S(TypedDict):  # type: ignore[valid-type]
    value: str


def _graph_with_protected_node(db: str, counter: list[int]):
    g = StateGraph(dict)
    g.add_node(
        "effect",
        langgraph_protected_node(SQLiteStorage(db), "run_1")(
            lambda state: (counter.append(1), {"value": f"done-{len(counter)}"})[1]
        ),
    )
    g.set_entry_point("effect")
    return g.compile()


def test_langgraph_node_fires_once_across_resume(db: str) -> None:
    counter: list[int] = []

    app1 = _graph_with_protected_node(db, counter)
    cfg = {"configurable": {"thread_id": "t1"}}
    app1.invoke({"value": "start"}, cfg)
    assert len(counter) == 1

    # Fresh graph instance over the same storage = resumed process. The
    # completed node is skipped and its journalled result feeds the graph.
    app2 = _graph_with_protected_node(db, counter)
    app2.invoke({"value": "start"}, cfg)
    assert len(counter) == 1, "protected node re-fired on resume"


def test_langgraph_node_distinguishes_nonscalar_state(db: str) -> None:
    """Two states differing only in a list/dict field are distinct identities.

    The default identity basis used to filter the state to its scalar fields
    (``str``/``int``/``float``/``bool``), silently dropping every ``list``/``dict``
    value. A LangGraph state like ``{"messages": [...]}`` has no scalar fields at
    all, so the basis was ``{}`` for every invocation: the first node call
    executed and journalled, and every later call -- regardless of content -- was
    skipped as a duplicate and handed the first call's memoised output. The
    identity has to cover the non-scalar state, or genuinely different inputs
    collide onto one execution.
    """
    counter: list[int] = []
    node = langgraph_protected_node(SQLiteStorage(db), "run_1")(
        lambda state: (counter.append(1), {"value": len(counter)})[1]
    )

    node({"messages": ["a"]})  # first identity -> executes
    node({"messages": ["a", "b"]})  # different content -> must also execute

    assert len(counter) == 2, "distinct non-scalar states collided onto one identity"


def _graph_charging_node(db: str, counter: list[int]):
    # Same shape as _graph_with_protected_node, but the node returns a dict
    # carrying a value stable_hash has no rule for.
    def node(state: object) -> dict[str, object]:
        counter.append(1)
        return {"amount": Decimal("19.99")}

    g = StateGraph(dict)
    g.add_node(
        "charge",
        langgraph_protected_node(SQLiteStorage(db), "run_1", action_type="node.charge")(node),
    )
    g.set_entry_point("charge")
    return g.compile()


def test_langgraph_node_with_a_non_canonical_result_fires_once_across_resume(db: str) -> None:
    # The public decorator inherits the hazard from protected_call, and this is
    # the path the module exists for: a node whose state carries a Decimal used
    # to strand the slot STARTED and re-fire the effect on every resume
    # (issue #1444).
    counter: list[int] = []
    cfg = {"configurable": {"thread_id": "t2"}}

    _graph_charging_node(db, counter).invoke({}, cfg)
    assert len(counter) == 1

    # A fresh graph over the same storage is a resumed process.
    _graph_charging_node(db, counter).invoke({}, cfg)
    assert len(counter) == 1, "protected node re-fired on resume"


def test_chaos_matrix_crash_points(db: str) -> None:
    """Zylos crash-point matrix, encoded: each point leaves the ledger in a
    state whose recovery story is deterministic."""
    # 1. crash AFTER claim BEFORE effect: STARTED survives -> uncertain on resume.
    with SQLiteStorage(db) as store:
        ActionLedger(store, "run_1").claim("api.call", {}, key="c:before")
    v = verdict(db, "api.call", "c:before")
    assert v.kind is GuardKind.ALLOW  # live slot; the retried call may proceed

    # 2. crash AFTER effect BEFORE journal write: indistinguishable from (1),
    #    which is WHY reconciliation exists - the honest answer is "check".
    #    (Encoded above; both collapse to a live STARTED slot.)

    # 3. journal write survived but process died later: COMPLETED -> skip.
    with SQLiteStorage(db) as store:
        ledger = ActionLedger(store, "run_1")
        outcome = ledger.claim("api.call", {}, key="c:after")
        ledger.complete(outcome.key, external_id="resp-200")
    v3 = verdict(db, "api.call", "c:after")
    assert v3.kind is GuardKind.SKIP_DUPLICATE


def test_cli_still_green_after_refactor(db: str) -> None:
    code, _, err = run("--db", db, "--json", "verify", "run_1")
    assert code == ExitCode.OK


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


# --- semantic similarity wiring (issue #1029) ------------------------------------ #


def seed_with_args(
    db: str, action_type: str, rendered: str, status: ActionStatus, arguments: dict[str, Any]
) -> None:
    """Seed an ACTION_RECORDED row that carries the arguments similarity scores."""
    from continuum.actions.idempotency import idempotency_key
    from continuum.events import EventType

    key = idempotency_key(action_type, None, scope="run_1", key=rendered)
    action = {
        "action_id": f"a_{rendered}_{status.value}",
        "action_type": action_type,
        "run_id": "run_1",
        "arguments": arguments,
        "status": status.value,
    }
    with SQLiteStorage(db) as store:
        store.append_event("run_1", EventType.ACTION_RECORDED, {"key": key, "action": action})


def similarity_verdict(
    db: str,
    action_type: str,
    rendered: str,
    arguments: dict[str, Any],
    similarity: Any | None,
):
    from continuum.actions.ledger import fold_action_events

    with SQLiteStorage(db) as store:
        folded = fold_action_events(store.read_events("run_1"))
    return evaluate(
        action_type=action_type,
        rendered_key=rendered,
        run_id="run_1",
        actions_by_key=folded,
        similarity=similarity,
        arguments=arguments,
    )


_PARAPHRASED = {
    "customer": "acme",
    "invoice_id": "INV-001",
    "note": "settle the outstanding amount for INV-001",
}


def test_similarity_defaults_to_exact_so_a_paraphrase_stays_unclaimed(db: str) -> None:
    # Regression guard: with no similarity configured, the rephrased call must
    # still miss its prior claim. Silently defaulting to fuzzy would suppress
    # side effects an operator never opted out of.
    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "settle outstanding amount for INV-001",
        {**_PARAPHRASED, "note": "please settle the outstanding amount for INV-001"},
        similarity=None,
    )
    assert decision.kind is GuardKind.DENY_UNCLAIMED


def test_fuzzy_similarity_recognises_a_paraphrased_completed_action(db: str) -> None:
    from continuum.actions.ledger import fold_action_events
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "settle outstanding amount for INV-001",
        {
            "customer": "acme",
            "invoice_id": "INV-001",
            "note": "please settle the outstanding amount for INV-001",
        },
        similarity=SimilarityConfig(kind="fuzzy", replay_threshold=0.60),
    )
    # The verdict is the dedup one, and it answers from the prior claim rather
    # than the rendered key, so the caller can find the stored result.
    assert decision.kind is GuardKind.SKIP_DUPLICATE
    assert "matched by fuzzy similarity" in decision.reason
    with SQLiteStorage(db) as store:
        folded = fold_action_events(store.read_events("run_1"))
    assert folded[decision.key].status is ActionStatus.COMPLETED


def test_fuzzy_similarity_leaves_a_divergent_call_unclaimed(db: str) -> None:
    # The fork band exists so a genuinely different call is not swallowed by
    # the dedup: this must stay DENY_UNCLAIMED and keep the fork-detection
    # surface intact.
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "refund INV-002",
        {"customer": "globex", "invoice_id": "INV-002", "note": "refund a different invoice"},
        similarity=SimilarityConfig(kind="fuzzy", replay_threshold=0.60),
    )
    assert decision.kind is GuardKind.DENY_UNCLAIMED


def test_similarity_does_not_override_an_exact_match(db: str) -> None:
    # The exact path already answers; similarity must not change that answer,
    # including when the exact hit is a live claim rather than a completion.
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.STARTED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "pay INV-001",
        _PARAPHRASED,
        similarity=SimilarityConfig(kind="fuzzy", replay_threshold=0.60),
    )
    assert decision.kind is GuardKind.ALLOW
    assert "matched by fuzzy similarity" not in decision.reason


def test_a_similarity_matched_live_claim_stays_unclaimed(db: str) -> None:
    # A paraphrase of an in-flight (STARTED) action is not this call's claim.
    # Allowing it would fire the side effect a second time concurrently.
    # It must stay DENY_UNCLAIMED because semantic matching only adopts completed actions.
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.STARTED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "settle outstanding amount for INV-001",
        {**_PARAPHRASED, "note": "please settle the outstanding amount for INV-001"},
        similarity=SimilarityConfig(kind="fuzzy", replay_threshold=0.60),
    )
    assert decision.kind is GuardKind.DENY_UNCLAIMED


def test_similarity_fails_closed_when_the_scan_raises(db: str) -> None:
    # An embedder that blows up must not turn a denial into an allow. The exact
    # miss is the safe answer, so the scan degrades to unclaimed.
    from continuum.replay_similarity import SimilarityConfig

    def broken_embedder(_text: str) -> list[float]:
        raise RuntimeError("embedding service down")

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "settle outstanding amount for INV-001",
        {**_PARAPHRASED, "note": "please settle the outstanding amount for INV-001"},
        similarity=SimilarityConfig(kind="embedding", embedder=broken_embedder),
    )
    assert decision.kind is GuardKind.DENY_UNCLAIMED


def test_similarity_never_matches_across_action_types(db: str) -> None:
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "charge_card", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "settle outstanding amount for INV-001",
        {**_PARAPHRASED, "note": "please settle the outstanding amount for INV-001"},
        similarity=SimilarityConfig(kind="fuzzy", replay_threshold=0.60),
    )
    assert decision.kind is GuardKind.DENY_UNCLAIMED


def test_matched_by_similarity_cannot_pose_as_an_exact_duplicate(db: str) -> None:
    # Structural pin for the review question on #1029: matched_by_similarity is
    # what separates "answered from a paraphrase of prior work" from "answered
    # from the call's own exact key", so an adopted match must set the flag,
    # answer from a *different* ledger key, and say so in the reason, while an
    # exact hit must leave all three clean even when a fuzzy backend is
    # configured. If a later edit drops the note, the flag, or the key shift,
    # this is the test that catches it.
    from continuum.actions.idempotency import idempotency_key
    from continuum.replay_similarity import SimilarityConfig

    fuzzy = SimilarityConfig(kind="fuzzy", replay_threshold=0.60)
    prior_key = str(idempotency_key("send_invoice", None, scope="run_1", key="pay INV-001"))
    paraphrase_key = str(
        idempotency_key(
            "send_invoice", None, scope="run_1", key="settle outstanding amount for INV-001"
        )
    )

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    replayed = similarity_verdict(
        db,
        "send_invoice",
        "settle outstanding amount for INV-001",
        {**_PARAPHRASED, "note": "please settle the outstanding amount for INV-001"},
        similarity=fuzzy,
    )
    assert replayed.matched_by_similarity is True
    # The adopted verdict answers from the prior action's ledger key, not the
    # key this call rendered, which is the structural signature of a replay.
    assert replayed.key == prior_key
    assert replayed.key != paraphrase_key
    assert "matched by fuzzy similarity" in replayed.reason

    exact = similarity_verdict(
        db,
        "send_invoice",
        "pay INV-001",
        _PARAPHRASED,
        similarity=fuzzy,
    )
    assert exact.matched_by_similarity is False
    assert exact.key == prior_key
    assert "matched by fuzzy similarity" not in exact.reason


# --- protected-node claim evidence (issue #2031) --------------------------------- #


_INVOICE_ARGS = {"invoice": "INV-001", "customer": "ACME"}


def test_protected_call_records_the_calls_arguments_on_its_claim(db: str) -> None:
    # Parity with the intercept path: a claim opened by
    # continuum_intercept_action carries the call's arguments, while one opened
    # by protected_call used to record {}, so two claims for the same kind of
    # work carried different ledger rows.
    kind, result = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:2031",
        fn=lambda: {"status": "sent"},
        arguments=_INVOICE_ARGS,
    )
    assert kind is GuardKind.ALLOW and result == {"status": "sent"}
    assert last_action(db).arguments == _INVOICE_ARGS


def test_protected_call_without_arguments_keeps_an_empty_row(db: str) -> None:
    # The default for a caller that has nothing to record stays exactly as it
    # was: the opt-in is per call site, not a silent behaviour change.
    protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:2031-default",
        fn=lambda: {"status": "sent"},
    )
    assert last_action(db).arguments == {}


def test_the_explicit_key_still_governs_a_protected_claim_with_arguments(db: str) -> None:
    # The arguments describe the work; the explicit key remains the identity,
    # as for an intercept-path claim. Two calls under one key with different
    # arguments must still dedupe rather than drift apart the way an
    # argument-derived key would.
    protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:2031-idem",
        fn=lambda: {"status": "sent"},
        arguments={"invoice": "INV-001"},
    )
    kind, value = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:2031-idem",
        fn=lambda: {"status": "SHOULD_NOT_RUN"},
        arguments={"invoice": "INV-999"},
    )
    assert kind is GuardKind.SKIP_DUPLICATE
    assert value == {"status": "sent"}


def test_a_similarity_opted_protected_call_answers_from_a_completed_claim(db: str) -> None:
    # The hazard #1029 was wired to stop, seen through the wrapper: the same
    # work claimed under protected_call, then requested again after a restore
    # under a differently rendered key. With the arguments recorded the fuzzy
    # backend recognises the repeat and the wrapper returns the journalled
    # result; against an empty row it scored 0.0, the call was denied as
    # unclaimed, a second claim opened and the side effect fired again.
    from continuum.replay_similarity import SimilarityConfig

    fired: list[int] = []

    def effect() -> dict[str, object]:
        fired.append(len(fired))
        return {"status": "sent"}

    fuzzy = SimilarityConfig(kind="fuzzy")
    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="pay INV-001",
        fn=effect,
        arguments=_INVOICE_ARGS,
        similarity=fuzzy,
    )
    assert kind1 is GuardKind.ALLOW and result1 == {"status": "sent"}

    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="settle outstanding amount for INV-001",
        fn=effect,
        arguments=_INVOICE_ARGS,
        similarity=fuzzy,
    )
    assert kind2 is GuardKind.SKIP_DUPLICATE
    assert result2 == {"status": "sent"}
    assert len(fired) == 1, "the side effect must not fire a second time"


def test_similarity_without_arguments_stays_on_the_exact_path(db: str) -> None:
    # A caller that opts into semantic matching but records nothing to compare
    # against gets no guess: the scan needs the call's own arguments to score,
    # so the wrapper behaves as if similarity were not configured.
    from continuum.replay_similarity import SimilarityConfig

    protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="pay INV-001",
        fn=lambda: {"status": "sent"},
        arguments=_INVOICE_ARGS,
    )
    kind, _ = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="settle outstanding amount for INV-001",
        fn=lambda: {"status": "sent-again"},
        similarity=SimilarityConfig(kind="fuzzy"),
    )
    assert kind is GuardKind.ALLOW, "no arguments to score means no semantic match"


def test_a_protected_call_claim_feeds_fork_detection(db: str) -> None:
    # detect_fork_candidates derives an action's identity tokens from its
    # recorded arguments; against {} the neighbour scan saw only the
    # external_id and never the resources the call actually touched, so work
    # claimed under protected_call was invisible to fork detection (#259).
    from continuum.recovery.fork import detect_fork_candidates

    protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="send_invoice",
        key="inv:2031-fork",
        fn=lambda: {"status": "sent"},
        arguments=_INVOICE_ARGS,
    )
    with SQLiteStorage(db) as store:
        neighbours = detect_fork_candidates(
            action_type="send_invoice",
            tool_input=_INVOICE_ARGS,
            actions_by_key=ActionLedger(store, "run_1").folded(),
        )
    assert neighbours, "a denied call must see the resources the protected claim touched"
    assert {"ACME", "INV-001"} <= set(neighbours[0].shared_tokens)


def test_langgraph_protected_node_records_its_input_state(db: str) -> None:
    # The state fields the decorator already hashes for the identity key are
    # also what the claim records as its arguments, so a protected node's
    # ledger row describes the input it acted on instead of an empty one.
    node = langgraph_protected_node(SQLiteStorage(db), "run_1", key_fields=["invoice", "customer"])(
        lambda state: {"status": "sent"}
    )
    node({"invoice": "INV-001", "customer": "ACME"})
    assert last_action(db).arguments == {"invoice": "INV-001", "customer": "ACME"}


def test_langgraph_protected_node_can_be_opted_into_similarity(db: str) -> None:
    # Before #2031 a protected node could not opt into semantic matching at
    # all: protected_call passed neither similarity nor arguments to
    # evaluate. A re-render of the same intent after a restore, which hashes
    # to a different identity key, now answers from the journalled result
    # instead of re-firing the node.
    from continuum.replay_similarity import SimilarityConfig

    fired: list[int] = []

    def send_invoice(state: object) -> dict[str, object]:
        fired.append(len(fired))
        return {"status": "sent"}

    node = langgraph_protected_node(
        SQLiteStorage(db),
        "run_1",
        key_fields=["invoice", "customer"],
        similarity=SimilarityConfig(kind="fuzzy"),
    )(send_invoice)

    out1 = node({"invoice": "INV-001", "customer": "ACME"})
    out2 = node({"invoice": "inv-001", "customer": "acme"})

    assert out1 == {"status": "sent"}
    assert out2 == {"replayed": True, "status": "sent"}
    assert len(fired) == 1, "the re-rendered node must replay, not re-fire"


def test_langgraph_protected_node_key_fields_isolate_identity(db: str) -> None:
    # Only the specified key_fields participate in node identity, so changes to
    # unrelated state fields still resolve to the same claim and replay.
    fired: list[int] = []

    def handle(state: dict[str, Any]) -> dict[str, object]:
        fired.append(len(fired))
        return {"answer": f"for:{state['input_query']}"}

    node = langgraph_protected_node(
        SQLiteStorage(db),
        "run_1",
        key_fields=["input_query"],
    )(handle)

    out1 = node({"input_query": "status?", "ephemeral": "first", "count": 1})
    out2 = node({"input_query": "status?", "ephemeral": "second", "count": 2})
    out3 = node({"input_query": "other?", "ephemeral": "second", "count": 2})

    assert out1 == {"answer": "for:status?"}
    assert out2 == {"replayed": True, "answer": "for:status?"}
    assert out3 == {"answer": "for:other?"}
    assert len(fired) == 2


@pytest.mark.parametrize("scalar", ["done", 42])
def test_langgraph_protected_node_wraps_non_dict_outputs(db: str, scalar: str | int) -> None:
    # A non-dict return value wraps as {"output": value} on first run and as
    # {"replayed_output": value} when answered from the memoised claim.
    fired: list[int] = []

    def handle(state: dict[str, Any]) -> str | int:
        fired.append(len(fired))
        return scalar

    node = langgraph_protected_node(SQLiteStorage(db), "run_1")(handle)

    first = node({"tag": repr(scalar)})
    replay = node({"tag": repr(scalar)})

    assert first == {"output": scalar}
    assert replay == {"replayed_output": scalar}
    assert len(fired) == 1


def test_evaluate_blocks_similarity_match_to_in_flight_started_action(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even if a semantic backend matches an in-flight STARTED claim rather than
    # filtering it out, evaluate refuses with BLOCK_UNCERTAIN instead of
    # returning ALLOW (which would fire the effect concurrently).
    from continuum.actions.idempotency import idempotency_key
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "send_invoice", "pay INV-001", ActionStatus.STARTED, _PARAPHRASED)
    prior_key = str(idempotency_key("send_invoice", None, scope="run_1", key="pay INV-001"))

    def match_started(**_: Any) -> tuple[str, dict[str, Any]]:
        return "replay", {"__ledger_key__": prior_key, "status": "started"}

    monkeypatch.setattr("continuum.replay_similarity.classify_call", match_started)
    decision = similarity_verdict(
        db,
        "send_invoice",
        "settle INV-001",
        _PARAPHRASED,
        similarity=SimilarityConfig(kind="fuzzy", replay_threshold=0.60),
    )
    assert decision.kind is GuardKind.BLOCK_UNCERTAIN
    assert decision.matched_by_similarity is True
    assert decision.key == prior_key
    assert "resembles an in-flight claim" in decision.reason
    assert "wait for it to settle or claim this call explicitly" in decision.reason


def test_similar_action_rejects_invalid_key_missing_and_mismatched_action_type(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from continuum.actions.idempotency import idempotency_key
    from continuum.replay_similarity import SimilarityConfig

    seed_with_args(db, "charge_card", "pay INV-001", ActionStatus.COMPLETED, _PARAPHRASED)
    other_type_key = str(idempotency_key("charge_card", None, scope="run_1", key="pay INV-001"))
    fuzzy = SimilarityConfig(kind="fuzzy", replay_threshold=0.60)

    def _stub(match: dict[str, Any]):
        return lambda **_: ("replay", match)

    for bad_match in (
        {"__ledger_key__": 123},
        {"__ledger_key__": "missing-ledger-key"},
        {"__ledger_key__": other_type_key},
    ):
        monkeypatch.setattr("continuum.replay_similarity.classify_call", _stub(bad_match))
        decision = similarity_verdict(
            db,
            "send_invoice",
            "settle INV-001",
            _PARAPHRASED,
            similarity=fuzzy,
        )
        assert decision.kind is GuardKind.DENY_UNCLAIMED


def test_complete_degrades_to_repr_envelope_when_journal_sanitization_raises(db: str) -> None:
    # Ambiguous string-coerced dict keys make canonical_sanitize raise ValueError
    # inside ledger.complete; _complete degrades only the journal to a repr
    # envelope while returning the caller's original result on the live call.
    from continuum.replayguard import RESULT_ENVELOPE_KEY

    ambiguous: dict[Any, str] = {1: "int-key", "1": "str-key"}
    fired: list[int] = []

    def effect() -> dict[Any, str]:
        fired.append(len(fired))
        return ambiguous

    kind1, result1 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:ambiguous-keys",
        fn=effect,
    )
    assert kind1 is GuardKind.ALLOW
    assert result1 is ambiguous

    recorded = last_action(db)
    assert recorded.status is ActionStatus.COMPLETED
    assert recorded.result == {RESULT_ENVELOPE_KEY: repr(ambiguous)}

    kind2, result2 = protected_call(
        SQLiteStorage(db),
        "run_1",
        action_type="charge_card",
        key="card:ambiguous-keys",
        fn=effect,
    )
    assert kind2 is GuardKind.SKIP_DUPLICATE
    assert result2 == repr(ambiguous)
    assert len(fired) == 1
