"""Native LangGraph checkpointer over CONTINUUM storage (issue #236).

Round-trips through LangGraph's own saver protocol and serde, then proves
the integration story: a StateGraph built against this checkpointer resumes
across process-like boundaries (separate compile instances), and every put
lands a provenance-tagged STATE_CHECKPOINTED event in the hash chain.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, TypedDict

import pytest

pytest.importorskip("langgraph.checkpoint.base")

from langgraph.graph import StateGraph
from langgraph.graph.message import add_messages

from continuum.adapters.langgraph_store import (
    langgraph_checkpoint_available,
    make_continuum_checkpointer,
)
from continuum.events import EventType
from continuum.models import Origin
from continuum.storage import SQLiteStorage


@pytest.fixture
def db(tmp_path: Path) -> str:
    return str(tmp_path / "lg.db")


def saver(db: str):
    return make_continuum_checkpointer(SQLiteStorage(db))


def mk_checkpoint(cid: str, values: dict[str, Any]) -> dict[str, Any]:
    return {
        "v": 1,
        "id": cid,
        "ts": datetime.now().isoformat(),
        "channel_values": values,
        "channel_versions": dict.fromkeys(values, 1),
        "versions_seen": {},
        "updated_channels": list(values),
    }


def cfg(thread: str, checkpoint_id: str | None = None) -> dict[str, Any]:
    c: dict[str, Any] = {"configurable": {"thread_id": thread}}
    if checkpoint_id:
        c["configurable"]["checkpoint_id"] = checkpoint_id
    return c


def test_round_trip_preserves_values_and_types(db: str) -> None:
    s = saver(db)
    cp = mk_checkpoint(
        str(uuid.uuid4()),
        {
            "messages": ["hello"],
            "when": datetime(2026, 8, 23),
            "count": 7,
        },
    )
    out = s.put(cfg("t1"), cp, {"source": "loop"}, {})
    assert out["configurable"]["checkpoint_id"] == cp["id"]

    tup = s.get_tuple(cfg("t1"))
    assert tup is not None
    assert tup.checkpoint["id"] == cp["id"]
    assert tup.checkpoint["channel_values"]["count"] == 7
    assert tup.checkpoint["channel_values"]["messages"] == ["hello"]
    assert tup.metadata["source"] == "loop"


def test_list_orders_newest_first_and_honours_limit_before_filter(db: str) -> None:
    s = saver(db)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    for i, cid in enumerate(ids):
        s.put(
            cfg("t1"), mk_checkpoint(cid, {"step": i}), {"source": "loop", "tag": f"t{i % 2}"}, {}
        )
    got = [t.checkpoint["id"] for t in s.list(cfg("t1"))]
    assert got == ids[::-1]

    limited = [t.checkpoint["id"] for t in s.list(cfg("t1"), limit=2)]
    assert limited == ids[::-1][:2]

    before = [t.checkpoint["id"] for t in s.list(cfg("t1"), before=cfg("t1", ids[2]))]
    assert before == [ids[1], ids[0]]

    filtered = [t.checkpoint["id"] for t in s.list(cfg("t1"), filter={"tag": "t0"})]
    assert filtered == [ids[2], ids[0]]


def test_parent_chain_and_point_in_time_get(db: str) -> None:
    s = saver(db)
    first = s.put(cfg("t9"), mk_checkpoint(str(uuid.uuid4()), {"n": 1}), {}, {})
    second = s.put(
        {
            "configurable": {
                "thread_id": "t9",
                "checkpoint_id": first["configurable"]["checkpoint_id"],
            }
        },
        mk_checkpoint(str(uuid.uuid4()), {"n": 2}),
        {},
        {},
    )
    tup = s.get_tuple(cfg("t9"))
    assert tup is not None and tup.config == second
    assert tup.parent_config is not None
    assert (
        tup.parent_config["configurable"]["checkpoint_id"]
        == (first["configurable"]["checkpoint_id"])
    )
    old = s.get_tuple(cfg("t9", first["configurable"]["checkpoint_id"]))
    assert old is not None and old.checkpoint["channel_values"]["n"] == 1


def test_put_writes_surface_as_pending(db: str) -> None:
    s = saver(db)
    cp = s.put(cfg("t2"), mk_checkpoint(str(uuid.uuid4()), {}), {}, {})
    s.put_writes(cp, [("node_a", "partial value")], task_id="task_1")
    tup = s.get_tuple(cfg("t2"))
    assert tup is not None and tup.pending_writes is not None
    assert ("task_1", "node_a", "partial value") in tup.pending_writes


def test_delete_thread_is_total(db: str) -> None:
    s = saver(db)
    s.put(cfg("t3"), mk_checkpoint(str(uuid.uuid4()), {}), {}, {})
    s.delete_thread("t3")
    assert s.get_tuple(cfg("t3")) is None
    assert list(s.list(cfg("t3"))) == []


def test_each_put_lands_provenance_tagged_state_checkpointed_events(db: str) -> None:
    s = saver(db)
    for i in range(3):
        s.put(cfg("team-thread"), mk_checkpoint(str(uuid.uuid4()), {"i": i}), {}, {})
    with SQLiteStorage(db) as store:
        events = [
            e for e in store.read_events("lg-team-thread") if e.type is EventType.STATE_CHECKPOINTED
        ]
        started = [
            e for e in store.read_events("lg-team-thread") if e.type is EventType.RUN_STARTED
        ]
    assert len(events) == 3
    assert all(e.source is Origin.EXTERNAL_AGENT for e in events)
    assert started and started[0].source is Origin.EXTERNAL_AGENT


def test_run_started_payload_round_trips_and_chain_verifies(db: str) -> None:
    # Issue #1088: the RUN_STARTED row was written with a hardcoded "{}"
    # payload while its seal was computed over the real one, so every
    # native-checkpointer run was born with a broken hash chain.
    s = saver(db)
    s.put(cfg("t4"), mk_checkpoint(str(uuid.uuid4()), {}), {}, {})
    with SQLiteStorage(db) as store:
        started = [e for e in store.read_events("lg-t4") if e.type is EventType.RUN_STARTED]
        assert started and started[0].payload == {
            "goal": "LangGraph thread t4",
            "total": 0,
        }
        report = store.verify_events("lg-t4")
    assert report.ok, list(report.violations)


def test_put_run_can_be_projected_by_recovery_engine(db: str) -> None:
    # The ProjectionError path from issue #1088: with the chain intact the
    # run must carry a goal and be assessable, not just verifiable.
    from continuum.recovery import RecoveryEngine

    s = saver(db)
    s.put(cfg("t5"), mk_checkpoint(str(uuid.uuid4()), {"n": 1}), {}, {})
    with SQLiteStorage(db) as store:
        engine = RecoveryEngine(store)
        decision = engine.assess("lg-t5")
    assert decision.run_id == "lg-t5"


# --- integration: a real StateGraph resumes across instances ------------------ #


class State(TypedDict):
    messages: Annotated[list[str], add_messages]


def _build(db: str):
    def node(state: State) -> dict[str, Any]:
        return {"messages": ["node ran"]}

    g = StateGraph(State)
    g.add_node("step", node)
    g.set_entry_point("step")
    return g.compile(checkpointer=saver(db))


def test_state_graph_resumes_across_instances(db: str) -> None:
    thread = {"configurable": {"thread_id": "smoke"}}
    app1 = _build(db)
    app1.invoke({"messages": ["first"]}, thread)

    # Simulate a crash + fresh process: brand-new graph instance over the
    # same storage must see prior state.
    app2 = _build(db)
    result = app2.invoke({"messages": ["second"]}, thread)
    msgs = result["messages"]
    assert any(getattr(m, "content", m) == "first" or m == "first" for m in msgs)


# --- async surface and refusal guards (issue #2123) -------------------------- #
#
# The five async entry points each delegate to their sync twin in one line.
# The tests below pin that delegation: same inputs through sync and async
# must produce the same stored checkpoint, config, metadata, writes, list
# ordering and deletion, so a dropped argument in either direction fails.


def test_make_checkpointer_raises_import_error_when_probe_reports_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This suite is skipped wholesale when langgraph is absent
    # (pytest.importorskip above), so the probe answers True here; driving it
    # to False simulates a bare install without uninstalling anything.
    assert langgraph_checkpoint_available() is True
    monkeypatch.setattr(
        "continuum.adapters.langgraph_store.langgraph_checkpoint_available",
        lambda: False,
    )
    with pytest.raises(ImportError) as excinfo:
        make_continuum_checkpointer(SQLiteStorage(":memory:"))
    message = str(excinfo.value)
    assert "langgraph is required for the CONTINUUM checkpointer" in message
    assert "Install it" in message
    assert "core library stays dependency-free" in message


_MISSING_THREAD_CONFIGS: list[Any] = [
    {},
    {"configurable": {}},
    {"configurable": {"thread_id": ""}},
    None,
]


@pytest.mark.parametrize("config", _MISSING_THREAD_CONFIGS)
def test_get_tuple_requires_configurable_thread_id(db: str, config: Any) -> None:
    s = saver(db)
    with pytest.raises(ValueError) as excinfo:
        s.get_tuple(config)
    assert str(excinfo.value) == "CONTINUUM checkpointer requires configurable.thread_id"


@pytest.mark.parametrize("config", [{}, {"configurable": {}}, {"configurable": {"thread_id": ""}}])
def test_put_and_put_writes_require_configurable_thread_id(db: str, config: Any) -> None:
    s = saver(db)
    cp = mk_checkpoint(str(uuid.uuid4()), {})
    with pytest.raises(ValueError, match=r"requires configurable\.thread_id"):
        s.put(config, cp, {}, {})
    with pytest.raises(ValueError, match=r"requires configurable\.thread_id"):
        s.put_writes(config, [("node_a", "value")], task_id="task_1")


def test_list_with_config_missing_thread_id_raises(db: str) -> None:
    # A truthy config goes through _thread, unlike the falsy-config arm below.
    s = saver(db)
    with pytest.raises(ValueError, match=r"requires configurable\.thread_id"):
        list(s.list({"configurable": {}}))


@pytest.mark.parametrize("config", [None, {}])
def test_list_without_config_yields_nothing(db: str, config: Any) -> None:
    # Pinned behaviour: a falsy config (None or {}) yields an empty iterator
    # instead of raising, even when checkpoints exist. Note the asymmetry
    # with get_tuple({}), which raises the thread_id guard above.
    s = saver(db)
    s.put(cfg("t1"), mk_checkpoint(str(uuid.uuid4()), {"step": 0}), {}, {})
    assert list(s.list(config)) == []


@pytest.mark.parametrize("config", _MISSING_THREAD_CONFIGS)
@pytest.mark.asyncio
async def test_aget_tuple_requires_configurable_thread_id(db: str, config: Any) -> None:
    s = saver(db)
    with pytest.raises(ValueError) as excinfo:
        await s.aget_tuple(config)
    assert str(excinfo.value) == "CONTINUUM checkpointer requires configurable.thread_id"


@pytest.mark.asyncio
async def test_aput_and_aput_writes_require_configurable_thread_id(db: str) -> None:
    s = saver(db)
    cp = mk_checkpoint(str(uuid.uuid4()), {})
    with pytest.raises(ValueError, match=r"requires configurable\.thread_id"):
        await s.aput({}, cp, {}, {})
    with pytest.raises(ValueError, match=r"requires configurable\.thread_id"):
        await s.aput_writes({"configurable": {}}, [("node_a", "value")], task_id="task_1")


@pytest.mark.parametrize("config", [None, {}])
@pytest.mark.asyncio
async def test_alist_without_config_yields_nothing(db: str, config: Any) -> None:
    s = saver(db)
    s.put(cfg("t1"), mk_checkpoint(str(uuid.uuid4()), {"step": 0}), {}, {})
    assert [item async for item in s.alist(config)] == []


@pytest.mark.asyncio
async def test_alist_with_config_missing_thread_id_raises(db: str) -> None:
    s = saver(db)
    with pytest.raises(ValueError, match=r"requires configurable\.thread_id"):
        [item async for item in s.alist({"configurable": {}})]


@pytest.mark.asyncio
async def test_aput_matches_put_and_aget_tuple_matches_get_tuple(db: str) -> None:
    s = saver(db)
    cp = mk_checkpoint(str(uuid.uuid4()), {"n": 1, "messages": ["hello"]})
    sync_out = s.put(cfg("sync-thread"), cp, {"source": "loop"}, {})
    async_out = await s.aput(cfg("async-thread"), cp, {"source": "loop"}, {})
    assert sync_out == {"configurable": {"thread_id": "sync-thread", "checkpoint_id": cp["id"]}}
    assert async_out == {"configurable": {"thread_id": "async-thread", "checkpoint_id": cp["id"]}}

    sync_tup = s.get_tuple(cfg("sync-thread"))
    assert sync_tup is not None
    # Same thread: the async read is exactly the sync read.
    assert await s.aget_tuple(cfg("sync-thread")) == sync_tup
    # Cross-thread twin written via aput: checkpoint and metadata match the
    # sync-written one; only the thread_id in the config differs.
    async_tup = await s.aget_tuple(cfg("async-thread"))
    assert async_tup is not None
    assert async_tup.checkpoint == sync_tup.checkpoint
    assert async_tup.checkpoint["channel_values"] == {"n": 1, "messages": ["hello"]}
    assert async_tup.metadata == sync_tup.metadata == {"source": "loop"}
    assert async_tup.parent_config == sync_tup.parent_config is None
    assert async_tup.pending_writes == sync_tup.pending_writes is None

    # Parent chain through aput: a config carrying checkpoint_id becomes the
    # parent of the checkpoint aput stores under it.
    child = mk_checkpoint(str(uuid.uuid4()), {"n": 2})
    child_out = await s.aput(cfg("async-thread", cp["id"]), child, {}, {})
    child_tup = await s.aget_tuple(cfg("async-thread"))
    assert child_tup is not None
    assert child_tup.config == child_out
    assert child_tup.parent_config == {
        "configurable": {"thread_id": "async-thread", "checkpoint_id": cp["id"]}
    }
    assert child_tup.checkpoint["channel_values"] == {"n": 2}

    # Keyword-argument form forwards every argument to put.
    kw_cp = mk_checkpoint(str(uuid.uuid4()), {"n": 3})
    kw_out = await s.aput(
        config=cfg("kw-thread"), checkpoint=kw_cp, metadata={"source": "kw"}, new_versions={}
    )
    assert kw_out == {"configurable": {"thread_id": "kw-thread", "checkpoint_id": kw_cp["id"]}}
    kw_tup = s.get_tuple(cfg("kw-thread"))
    assert kw_tup is not None
    assert kw_tup.checkpoint["channel_values"] == {"n": 3}
    assert kw_tup.metadata == {"source": "kw"}


@pytest.mark.asyncio
async def test_aget_tuple_returns_none_for_missing_thread_or_checkpoint(db: str) -> None:
    s = saver(db)
    s.put(cfg("t1"), mk_checkpoint(str(uuid.uuid4()), {}), {}, {})
    assert await s.aget_tuple(cfg("no-such-thread")) is None
    assert await s.aget_tuple(cfg("t1", str(uuid.uuid4()))) is None
    # The sync twin agrees.
    assert s.get_tuple(cfg("no-such-thread")) is None


@pytest.mark.asyncio
async def test_aput_writes_matches_put_writes(db: str) -> None:
    s = saver(db)
    cp = mk_checkpoint(str(uuid.uuid4()), {})
    sync_cfg = s.put(cfg("sync-writes"), cp, {}, {})
    async_cfg = await s.aput(cfg("async-writes"), cp, {}, {})

    s.put_writes(sync_cfg, [("node_a", "partial value")], task_id="task_1")
    assert await s.aput_writes(async_cfg, [("node_a", "partial value")], task_id="task_1") is None

    sync_tup = s.get_tuple(cfg("sync-writes"))
    async_tup = await s.aget_tuple(cfg("async-writes"))
    assert sync_tup is not None and async_tup is not None
    assert async_tup.pending_writes == sync_tup.pending_writes
    assert async_tup.pending_writes == [("task_1", "node_a", "partial value")]

    # Keyword form, including task_path, forwards to put_writes. Pinned
    # behaviour: task_path is accepted but not persisted, in both twins.
    s.put_writes(sync_cfg, [("node_b", 42)], task_id="task_2", task_path="ignored-ns")
    await s.aput_writes(
        config=async_cfg, writes=[("node_b", 42)], task_id="task_2", task_path="ignored-ns"
    )
    sync_tup = s.get_tuple(cfg("sync-writes"))
    async_tup = await s.aget_tuple(cfg("async-writes"))
    assert sync_tup is not None and async_tup is not None
    assert async_tup.pending_writes == sync_tup.pending_writes
    assert async_tup.pending_writes == [
        ("task_1", "node_a", "partial value"),
        ("task_2", "node_b", 42),
    ]

    # Positional task_path form also forwards without error.
    await s.aput_writes(async_cfg, [("node_c", "tail")], "task_3", "ignored-ns")
    final = await s.aget_tuple(cfg("async-writes"))
    assert final is not None and final.pending_writes is not None
    assert ("task_3", "node_c", "tail") in final.pending_writes


@pytest.mark.asyncio
async def test_alist_matches_list_for_limit_before_and_filter(db: str) -> None:
    s = saver(db)
    ids = [str(uuid.uuid4()) for _ in range(4)]
    for i, cid in enumerate(ids):
        await s.aput(
            cfg("alist-thread"),
            mk_checkpoint(cid, {"step": i}),
            {"source": "loop", "tag": f"t{i % 2}"},
            {},
        )

    def ids_of(tuples: list[Any]) -> list[str]:
        return [t.checkpoint["id"] for t in tuples]

    sync_all = list(s.list(cfg("alist-thread")))
    async_all = [t async for t in s.alist(cfg("alist-thread"))]
    assert ids_of(async_all) == ids_of(sync_all) == ids[::-1]
    assert [t.checkpoint["channel_values"] for t in async_all] == [
        t.checkpoint["channel_values"] for t in sync_all
    ]
    assert [t.config for t in async_all] == [t.config for t in sync_all]
    assert [t.metadata for t in async_all] == [t.metadata for t in sync_all]

    assert (
        ids_of([t async for t in s.alist(cfg("alist-thread"), limit=2)])
        == ids_of(list(s.list(cfg("alist-thread"), limit=2)))
        == ids[::-1][:2]
    )

    assert (
        ids_of([t async for t in s.alist(cfg("alist-thread"), before=cfg("alist-thread", ids[2]))])
        == ids_of(list(s.list(cfg("alist-thread"), before=cfg("alist-thread", ids[2]))))
        == [
            ids[1],
            ids[0],
        ]
    )

    assert (
        ids_of([t async for t in s.alist(cfg("alist-thread"), filter={"tag": "t0"})])
        == ids_of(list(s.list(cfg("alist-thread"), filter={"tag": "t0"})))
        == [ids[2], ids[0]]
    )

    combined = {
        "before": cfg("alist-thread", ids[2]),
        "filter": {"tag": "t1"},
        "limit": 1,
    }
    assert (
        ids_of([t async for t in s.alist(cfg("alist-thread"), **combined)])
        == ids_of(list(s.list(cfg("alist-thread"), **combined)))
        == [ids[1]]
    )

    # A before config without checkpoint_id is silently ignored by both
    # twins (pinned current behaviour): the full newest-first list returns.
    sync_before_no_id = ids_of(list(s.list(cfg("alist-thread"), before=cfg("alist-thread"))))
    async_before_no_id = ids_of(
        [t async for t in s.alist(cfg("alist-thread"), before=cfg("alist-thread"))]
    )
    assert async_before_no_id == sync_before_no_id == ids[::-1]


@pytest.mark.asyncio
async def test_adelete_thread_matches_delete_thread(db: str) -> None:
    s = saver(db)
    keep_cfg = s.put(cfg("keep-thread"), mk_checkpoint(str(uuid.uuid4()), {"keep": 1}), {}, {})
    async_cfg = await s.aput(
        cfg("async-thread"), mk_checkpoint(str(uuid.uuid4()), {"gone": 1}), {}, {}
    )
    await s.aput_writes(async_cfg, [("node_a", "partial")], task_id="task_1")
    assert await s.aget_tuple(cfg("async-thread")) is not None

    assert await s.adelete_thread("async-thread") is None
    assert await s.aget_tuple(cfg("async-thread")) is None
    assert [t async for t in s.alist(cfg("async-thread"))] == []
    assert s.get_tuple(cfg("async-thread")) is None

    # Other threads are untouched.
    assert s.get_tuple(cfg("keep-thread")) is not None
    assert s.get_tuple(keep_cfg) is not None

    # Deleting a missing or already-deleted thread is a no-op in both twins.
    assert await s.adelete_thread("async-thread") is None
    assert await s.adelete_thread("never-existed") is None
    assert s.delete_thread("never-existed") is None


class _BrokenStore:
    """Storage stand-in whose connections always fail, to prove the async
    entry points propagate connection errors instead of swallowing them."""

    def _write(self) -> Any:
        raise RuntimeError("write connection failed")

    def _read(self) -> Any:
        raise RuntimeError("read connection failed")


@pytest.mark.asyncio
async def test_async_methods_propagate_broken_store_errors() -> None:
    broken = make_continuum_checkpointer(_BrokenStore())
    with pytest.raises(RuntimeError, match="write connection failed"):
        broken.delete_thread("t1")
    with pytest.raises(RuntimeError, match="write connection failed"):
        await broken.adelete_thread("t1")
    with pytest.raises(RuntimeError, match="write connection failed"):
        await broken.aput(cfg("t1"), mk_checkpoint(str(uuid.uuid4()), {}), {}, {})
    with pytest.raises(RuntimeError, match="write connection failed"):
        await broken.aput_writes(cfg("t1"), [("node_a", "value")], task_id="task_1")
    with pytest.raises(RuntimeError, match="read connection failed"):
        await broken.aget_tuple(cfg("t1"))
    with pytest.raises(RuntimeError, match="read connection failed"):
        [t async for t in broken.alist(cfg("t1"))]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sync_name,async_name",
    [
        ("get_tuple", "aget_tuple"),
        ("put", "aput"),
        ("put_writes", "aput_writes"),
        ("list", "alist"),
        ("delete_thread", "adelete_thread"),
    ],
)
async def test_async_delegation_propagates_sync_errors(
    db: str, monkeypatch: pytest.MonkeyPatch, sync_name: str, async_name: str
) -> None:
    s = saver(db)
    s.put(cfg("t1"), mk_checkpoint(str(uuid.uuid4()), {"step": 0}), {}, {})

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("sync delegate boom")

    monkeypatch.setattr(s, sync_name, boom)
    method = getattr(s, async_name)
    with pytest.raises(RuntimeError, match="sync delegate boom"):
        if async_name == "alist":
            [t async for t in method(cfg("t1"))]
        elif async_name == "adelete_thread":
            await method("t1")
        elif async_name == "aput":
            await method(cfg("t1"), mk_checkpoint(str(uuid.uuid4()), {}), {}, {})
        elif async_name == "aput_writes":
            await method(cfg("t1"), [("node_a", "value")], task_id="task_1")
        else:
            await method(cfg("t1"))
