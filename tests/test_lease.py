"""Tests for the lease coordinator (B2.2).

Covers the single-process and the SQLite implementations against the same
contract: a lease is exclusive while held, renewable only by its holder,
released on demand, and reclaimable once it expires. Two SQLite coordinators
sharing one file prove the cross-process contract, and a fuzz loop hammers
contention for many runs.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from continuum.concurrency.lease import (
    InMemoryLeaseCoordinator,
    LeaseCoordinator,
    SQLiteLeaseCoordinator,
    _resolve,
    _to_epoch,
)


def _controllable_clock(start: datetime) -> tuple[callable, callable]:
    """A clock that only moves when ``advance`` is called."""
    state = {"now": start}

    def now() -> datetime:
        return state["now"]

    def advance(delta: timedelta) -> None:
        state["now"] = state["now"] + delta

    return now, advance


# --------------------------------------------------------------------------- #
# Shared behavioral contract, exercised by both implementations
# --------------------------------------------------------------------------- #


def _run_contract(coordinator: LeaseCoordinator) -> None:
    # Free run is acquirable.
    assert coordinator.acquire("run_1", "agent_a") is True
    assert coordinator.holder("run_1") == "agent_a"
    assert coordinator.is_held("run_1", "agent_a") is True
    assert coordinator.is_available("run_1") is False

    # A second holder cannot take it while held.
    assert coordinator.acquire("run_1", "agent_b") is False
    assert coordinator.holder("run_1") == "agent_a"

    # Renewal by a non-holder fails; by the holder succeeds.
    assert coordinator.renew("run_1", "agent_b") is False
    assert coordinator.renew("run_1", "agent_a") is True

    # Release only works for the actual holder.
    coordinator.release("run_1", "agent_b")
    assert coordinator.holder("run_1") == "agent_a"
    coordinator.release("run_1", "agent_a")
    assert coordinator.holder("run_1") is None
    assert coordinator.is_available("run_1") is True


def test_inmemory_contract():
    _run_contract(InMemoryLeaseCoordinator())


def test_sqlite_contract(tmp_path: Path):
    _run_contract(SQLiteLeaseCoordinator(url=str(tmp_path / "contract.db")))


# --------------------------------------------------------------------------- #
# Expiry
# --------------------------------------------------------------------------- #


def test_inmemory_expired_lease_is_reclaimable():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    now, advance = _controllable_clock(start)
    coord = InMemoryLeaseCoordinator(clock=now, default_ttl=timedelta(seconds=60))

    assert coord.acquire("run_1", "agent_a") is True
    # Jump past the 60s default TTL; the lease is now expired.
    advance(timedelta(seconds=120))
    assert coord.acquire("run_1", "agent_b") is True
    assert coord.holder("run_1") == "agent_b"


def test_inmemory_short_ttl_expires():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    now, advance = _controllable_clock(start)
    coord = InMemoryLeaseCoordinator(clock=now, default_ttl=timedelta(seconds=15))

    coord.acquire("run_1", "agent_a", ttl=timedelta(seconds=15))
    # Still within TTL at +10s.
    advance(timedelta(seconds=10))
    assert coord.is_held("run_1", "agent_a") is True
    # Past TTL at +20s.
    advance(timedelta(seconds=10))
    assert coord.holder("run_1") is None


def test_sqlite_expired_lease_is_reclaimable(tmp_path: Path):
    db = tmp_path / "leases.db"
    start = datetime(2026, 1, 1, tzinfo=UTC)
    now, advance = _controllable_clock(start)

    a = SQLiteLeaseCoordinator(url=str(db), clock=now, default_ttl=timedelta(seconds=60))
    b = SQLiteLeaseCoordinator(url=str(db), clock=now, default_ttl=timedelta(seconds=60))

    assert a.acquire("run_1", "agent_a") is True
    advance(timedelta(seconds=120))  # past TTL on both coordinators
    assert b.acquire("run_1", "agent_b") is True
    assert b.holder("run_1") == "agent_b"
    a.close()
    b.close()


# --------------------------------------------------------------------------- #
# Cross-process contention + fuzz
# --------------------------------------------------------------------------- #


def test_two_sqlite_coordinators_contend(tmp_path: Path):
    db = tmp_path / "leases.db"
    a = SQLiteLeaseCoordinator(url=str(db))
    b = SQLiteLeaseCoordinator(url=str(db))

    assert a.acquire("run_1", "agent_a") is True
    # The other coordinator sees the lease as taken.
    assert b.acquire("run_1", "agent_b") is False
    assert b.holder("run_1") == "agent_a"

    a.release("run_1", "agent_a")
    # Now the competitor can take it.
    assert b.acquire("run_1", "agent_b") is True
    assert a.holder("run_1") == "agent_b"
    a.close()
    b.close()


def test_fuzz_contention_across_coordinators(tmp_path: Path):
    """Two coordinators racing for many runs leave each run with one holder."""
    db = tmp_path / "leases.db"
    a = SQLiteLeaseCoordinator(url=str(db))
    b = SQLiteLeaseCoordinator(url=str(db))

    random.seed(1234)
    runs = [f"run_{i}" for i in range(40)]
    for _ in range(200):
        coord = a if random.random() < 0.5 else b
        holder = f"agent_{random.randint(0, 1)}"
        run = random.choice(runs)
        coord.acquire(run, holder)

    # Invariant: no run is held by more than one agent.
    for run in runs:
        holders = {a.holder(run), b.holder(run)}
        holders.discard(None)
        assert len(holders) <= 1, f"{run} claimed by {holders}"
    a.close()
    b.close()


def test_sqlite_takes_over_expired_held_by_other(tmp_path: Path):
    db = tmp_path / "leases.db"
    start = datetime(2026, 1, 1, tzinfo=UTC)
    now, advance = _controllable_clock(start)

    a = SQLiteLeaseCoordinator(url=str(db), clock=now, default_ttl=timedelta(seconds=60))
    b = SQLiteLeaseCoordinator(url=str(db), clock=now, default_ttl=timedelta(seconds=60))

    assert a.acquire("run_1", "agent_a") is True
    # agent_a's lease is now expired; agent_b should be able to take over.
    advance(timedelta(seconds=120))
    assert b.acquire("run_1", "agent_b") is True
    assert b.holder("run_1") == "agent_b"
    a.close()
    b.close()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def test_to_epoch_aware_datetime_matches_timestamp():
    aware = datetime(2026, 1, 1, 12, 30, 45, tzinfo=UTC)
    assert _to_epoch(aware) == aware.timestamp()


def test_to_epoch_naive_datetime_is_treated_as_utc():
    naive = datetime(2026, 1, 1, 12, 30, 45)
    # The naive wall time is assumed to already be UTC, not local time, so the
    # epoch matches the same wall time stamped with UTC.
    assert _to_epoch(naive) == _to_epoch(naive.replace(tzinfo=UTC))
    assert _to_epoch(naive) == 1767270645.0


def test_to_epoch_offsets_collapse_to_the_same_instant():
    # A naive midnight and a +05:00 05:00 describe the same instant once the
    # naive value is pinned to UTC.
    naive_midnight = datetime(2026, 1, 1, 0, 0, 0)
    offset = datetime(2026, 1, 1, 5, 0, 0, tzinfo=timezone(timedelta(hours=5)))
    assert _to_epoch(naive_midnight) == _to_epoch(offset) == 1767225600.0


def test_resolve_strips_sqlite_scheme():
    assert _resolve("sqlite:///tmp/test.db") == "/tmp/test.db"


def test_resolve_accepts_paths():
    db = Path("/tmp") / "test.db"
    # Paths pass through as their platform-native string, scheme-free.
    assert _resolve(db) == str(db)


def test_resolve_empty_or_root_urls_mean_in_memory():
    assert _resolve("sqlite://") == ":memory:"
    assert _resolve("sqlite:///") == ":memory:"
    assert _resolve("/") == ":memory:"
    assert _resolve("") == ":memory:"


def test_sqlite_close_releases_the_connection(tmp_path: Path):
    coord = SQLiteLeaseCoordinator(url=str(tmp_path / "leases.db"))
    assert coord.acquire("run_1", "worker_1") is True
    coord.close()

    # Every operation after close goes through the closed handle.
    with pytest.raises(sqlite3.ProgrammingError):
        coord.acquire("run_1", "worker_1")
    with pytest.raises(sqlite3.ProgrammingError):
        coord.holder("run_1")


def test_sqlite_close_releases_in_memory_default():
    coord = SQLiteLeaseCoordinator()  # the default in-memory sidecar
    assert coord.acquire("run_1", "worker_1") is True
    coord.close()
    with pytest.raises(sqlite3.ProgrammingError):
        coord.acquire("run_1", "worker_1")


def test_sqlite_closed_coordinator_does_not_block_a_peer(tmp_path: Path):
    db = tmp_path / "leases.db"
    a = SQLiteLeaseCoordinator(url=str(db))
    b = SQLiteLeaseCoordinator(url=str(db))
    assert a.acquire("run_1", "agent_a") is True

    a.close()
    # Closing one coordinator leaves the file usable for everyone else.
    assert b.holder("run_1") == "agent_a"
    assert b.acquire("run_1", "agent_b") is False
    b.close()
