"""Coverage for the action-index backfill's walk and skip arms (#2286).

``_backfill_action_index_v3`` seeds ``action_index`` from the log while a v1
database is migrated forward. The nearest existing test file
(``test_storage_migrations.py``) pins the happy path for a single event; these
cases cover the arms it leaves untested: a payload that is not valid JSON, a
payload that decodes but that ``index_entry_from_payload`` refuses, and the
last-write-per-key walk in ``(timestamp, run_id, sequence)`` order that
reproduces the fold's overwrite semantics.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from continuum.storage.actionindex import index_order_for
from continuum.storage.migrations import SCHEMA_VERSION, _backfill_rendered_key_v7, migrate_schema


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


# The same plausible older (v1) shape the migration tests use: the core tables
# a v1 database carries, without the ``versions`` table, the per-event
# provenance columns, or any of the later projections. The backfill reads only
# ``events`` and writes only ``action_index``.
_LEGACY_V1_SCHEMA = """
CREATE TABLE continuum_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE runs (
    run_id     TEXT PRIMARY KEY,
    goal       TEXT NOT NULL,
    status     TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata   TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE events (
    run_id          TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    sequence        INTEGER NOT NULL,
    event_id        TEXT NOT NULL UNIQUE,
    type            TEXT NOT NULL,
    timestamp       TEXT NOT NULL,
    payload         TEXT NOT NULL,
    causer_event_id TEXT,
    hash            TEXT NOT NULL,
    PRIMARY KEY (run_id, sequence)
);

CREATE TABLE checkpoints (
    checkpoint_id  TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    version        INTEGER NOT NULL,
    trigger        TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    integrity_hash TEXT NOT NULL,
    body           TEXT NOT NULL
);
"""


def _seed_run(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute(
        "INSERT INTO runs(run_id, goal, status, created_at, updated_at) "
        "VALUES (?, 'g', 'started', '2026-09-01T10:00:00+00:00', "
        "'2026-09-01T10:00:00+00:00')",
        (run_id,),
    )


def _seed_event(
    conn: sqlite3.Connection,
    run_id: str,
    sequence: int,
    event_type: str,
    timestamp: str,
    payload: str,
) -> None:
    conn.execute(
        "INSERT INTO events(run_id, sequence, event_id, type, timestamp, payload, hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (run_id, sequence, f"e-{run_id}-{sequence}", event_type, timestamp, payload, "h"),
    )


def _action_payload(key: str, run_id: str, action_id: str, status: str) -> str:
    return json.dumps(
        {"key": key, "action": {"run_id": run_id, "action_id": action_id, "status": status}}
    )


def _migrated_v1_log(
    *event_specs: tuple[str, str, str, str],
) -> sqlite3.Connection:
    """Stamp a v1 database holding ``(run_id, event_type, timestamp, payload)`` rows and migrate it.

    Returns the migrated connection, with ``action_index`` seeded by
    ``_backfill_action_index_v3`` exactly as a real upgrade would leave it.
    """
    conn = _connect()
    conn.executescript(_LEGACY_V1_SCHEMA)
    sequences: dict[str, int] = {}
    for run_id, event_type, timestamp, payload in event_specs:
        if run_id not in sequences:
            _seed_run(conn, run_id)
            sequences[run_id] = 0
        sequences[run_id] += 1
        _seed_event(conn, run_id, sequences[run_id], event_type, timestamp, payload)
    conn.execute("INSERT INTO continuum_meta(key, value) VALUES ('schema_version', '1')")
    assert migrate_schema(conn) == SCHEMA_VERSION
    return conn


def _indexed(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    return {
        row["key"]: row
        for row in conn.execute(
            "SELECT key, run_id, action_id, status, updated_seq, action_json FROM action_index"
        )
    }


def test_backfill_indexes_each_keyed_action_event() -> None:
    # Success path: two runs, one keyed ACTION_* event each, both land in the
    # index carrying the fold's own ordering number of their event timestamp.
    conn = _migrated_v1_log(
        (
            "r1",
            "ACTION_RECORDED",
            "2026-09-01T10:00:01+00:00",
            _action_payload("doc:a", "r1", "a1", "claimed"),
        ),
        (
            "r2",
            "ACTION_RECONCILED",
            "2026-09-01T10:00:02+00:00",
            _action_payload("doc:b", "r2", "b1", "done"),
        ),
    )
    try:
        rows = _indexed(conn)
        assert set(rows) == {"doc:a", "doc:b"}
        assert rows["doc:a"]["run_id"] == "r1"
        assert rows["doc:a"]["action_id"] == "a1"
        assert rows["doc:a"]["status"] == "claimed"
        assert rows["doc:a"]["updated_seq"] == index_order_for("2026-09-01T10:00:01+00:00")
        assert rows["doc:a"]["action_json"] == json.dumps(
            {"run_id": "r1", "action_id": "a1", "status": "claimed"}, sort_keys=True
        )
        assert rows["doc:b"]["status"] == "done"
        assert rows["doc:b"]["updated_seq"] == index_order_for("2026-09-01T10:00:02+00:00")
    finally:
        conn.close()


def test_backfill_last_write_per_key_wins() -> None:
    # Later writes overwrite earlier ones, reproducing the fold's
    # last-write-per-key: the surviving row carries the later event's status
    # and its ordering number, not the first event's.
    conn = _migrated_v1_log(
        (
            "r1",
            "ACTION_RECORDED",
            "2026-09-01T10:00:01+00:00",
            _action_payload("doc:a", "r1", "a1", "claimed"),
        ),
        (
            "r1",
            "ACTION_RECONCILED",
            "2026-09-01T10:00:02+00:00",
            _action_payload("doc:a", "r1", "a1", "done"),
        ),
    )
    try:
        rows = _indexed(conn)
        assert set(rows) == {"doc:a"}
        assert rows["doc:a"]["status"] == "done"
        assert rows["doc:a"]["updated_seq"] == index_order_for("2026-09-01T10:00:02+00:00")
    finally:
        conn.close()


def test_backfill_breaks_same_timestamp_ties_by_run_id() -> None:
    # Boundary of the walk's ORDER BY: two runs write the same key inside the
    # same timestamp, so run_id decides which write lands last, exactly as
    # the merged-stream fold would order them.
    conn = _migrated_v1_log(
        (
            "r1",
            "ACTION_RECORDED",
            "2026-09-01T10:00:01+00:00",
            _action_payload("doc:a", "r1", "a1", "claimed"),
        ),
        (
            "r2",
            "ACTION_RECORDED",
            "2026-09-01T10:00:01+00:00",
            _action_payload("doc:a", "r2", "a2", "done"),
        ),
    )
    try:
        rows = _indexed(conn)
        assert set(rows) == {"doc:a"}
        assert rows["doc:a"]["run_id"] == "r2"
        assert rows["doc:a"]["status"] == "done"
    finally:
        conn.close()


def test_backfill_skips_events_whose_payload_is_not_json() -> None:
    # A corrupt payload row must be skipped without aborting the backfill:
    # the migration completes and the healthy events on either side of it are
    # still seeded.
    conn = _migrated_v1_log(
        (
            "r1",
            "ACTION_RECORDED",
            "2026-09-01T10:00:01+00:00",
            _action_payload("doc:healthy", "r1", "a1", "claimed"),
        ),
        ("r1", "ACTION_RECORDED", "2026-09-01T10:00:02+00:00", "{not json"),
        (
            "r1",
            "ACTION_RECONCILED",
            "2026-09-01T10:00:03+00:00",
            _action_payload("doc:after", "r1", "a2", "done"),
        ),
    )
    try:
        rows = _indexed(conn)
        assert set(rows) == {"doc:healthy", "doc:after"}
        assert rows["doc:after"]["status"] == "done"
    finally:
        conn.close()


@pytest.mark.parametrize(
    "refused_payload",
    [
        pytest.param(
            {"action": {"run_id": "r1", "action_id": "a1", "status": "claimed"}},
            id="key-missing",
        ),
        pytest.param(
            {"key": "", "action": {"run_id": "r1", "action_id": "a1", "status": "claimed"}},
            id="key-empty",
        ),
        pytest.param(
            {"key": "doc:unindexed", "action": "not-a-mapping"},
            id="action-not-a-mapping",
        ),
    ],
)
def test_backfill_skips_events_the_entry_builder_refuses(
    refused_payload: dict[str, object],
) -> None:
    # A payload that decodes but has no usable ledger identity yields None
    # from ``index_entry_from_payload`` and must be skipped for the same
    # reason: the index must never disagree with the log, so a half-row is
    # worse than a missing one. The healthy row beside it is still seeded.
    conn = _migrated_v1_log(
        (
            "r1",
            "ACTION_RECORDED",
            "2026-09-01T10:00:01+00:00",
            _action_payload("doc:healthy", "r1", "a1", "claimed"),
        ),
        ("r1", "ACTION_RECORDED", "2026-09-01T10:00:02+00:00", json.dumps(refused_payload)),
    )
    try:
        rows = _indexed(conn)
        assert set(rows) == {"doc:healthy"}
    finally:
        conn.close()


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE events (
            timestamp TEXT NOT NULL,
            run_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            type TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE TABLE events_archive (
            timestamp TEXT NOT NULL,
            run_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            type TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE TABLE action_index (
            key TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            action_id TEXT NOT NULL,
            status TEXT NOT NULL,
            updated_seq INTEGER NOT NULL,
            action_json TEXT NOT NULL,
            rendered_key TEXT
        );
        """
    )
    return conn


def test_backfill_rendered_key_v7_skips_bad_json_and_none_entry_and_updates_archive_row() -> None:
    conn = _make_conn()
    conn.executemany(
        "INSERT INTO action_index(key, run_id, action_id, status, updated_seq, action_json, rendered_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            ("digest_mem", "run_1", "act_1", "completed", 1, "{}", None),
            ("digest_nomem", "run_1", "act_2", "completed", 2, "{}", None),
        ],
    )

    archive_payload = json.dumps(
        {
            "key": "digest_mem",
            "rendered_key": "memory:tenant-1:pref",
            "action": {
                "run_id": "run_1",
                "action_id": "act_1",
                "action_type": "memory_write",
                "status": "completed",
                "arguments": {},
            },
        }
    )
    no_rendered_payload = json.dumps(
        {
            "key": "digest_nomem",
            "action": {
                "run_id": "run_1",
                "action_id": "act_2",
                "action_type": "send_email",
                "status": "completed",
                "arguments": {},
            },
        }
    )

    conn.execute(
        "INSERT INTO events_archive(timestamp, run_id, sequence, type, payload) VALUES (?, ?, ?, ?, ?)",
        ("2026-12-07T00:00:01+00:00", "run_1", 1, "ACTION_RECORDED", archive_payload),
    )
    conn.executemany(
        "INSERT INTO events(timestamp, run_id, sequence, type, payload) VALUES (?, ?, ?, ?, ?)",
        [
            ("2026-12-07T00:00:02+00:00", "run_1", 2, "ACTION_RECORDED", "{not-json"),
            ("2026-12-07T00:00:03+00:00", "run_1", 3, "ACTION_RECORDED", "{}"),
            ("2026-12-07T00:00:04+00:00", "run_1", 4, "ACTION_RECORDED", no_rendered_payload),
        ],
    )

    _backfill_rendered_key_v7(conn)

    rows = {
        row["key"]: row["rendered_key"]
        for row in conn.execute("SELECT key, rendered_key FROM action_index").fetchall()
    }
    assert rows == {
        "digest_mem": "memory:tenant-1:pref",
        "digest_nomem": None,
    }
