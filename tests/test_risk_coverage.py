"""Coverage pins for ingest_risk_stream's decoder-fault fallback (#2279)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping

import pytest

from continuum.events import EventType
from continuum.models import Run
from continuum.recovery.risk import ingest_risk_stream
from continuum.storage import Storage, open_storage


class _ExplodingMapping(Mapping[str, str]):
    """A Mapping whose iteration raises: a decoder bug, not a feed fault."""

    def __getitem__(self, key: str) -> str:
        return "x"

    def __iter__(self) -> Iterator[str]:
        raise RuntimeError("decoder exploded")

    def __len__(self) -> int:
        return 1


@pytest.fixture
def store() -> Iterator[Storage]:
    with open_storage(":memory:") as storage:
        storage.create_run(Run(run_id="r1", goal="do X"))
        yield storage


def _risk_events(store: Storage) -> list[object]:
    return [e for e in store.read_events("r1") if e.type is EventType.RISK_OBSERVED]


def test_decoder_bug_is_dropped_as_invalid_record_and_batch_survives(
    store: Storage,
) -> None:
    """A non-RiskRecordError exception records as invalid_record (#2279)."""
    good = json.dumps({"trigger": "loop", "score": 0.8})
    summary = ingest_risk_stream(store, "r1", [_ExplodingMapping(), good])

    assert summary["accepted"] == 1
    assert summary["dropped"] == 1
    assert summary["dropped_by_reason"] == {"invalid_record": 1}
    assert len(_risk_events(store)) == 1


def test_whitespace_bytes_are_skipped_not_dropped(store: Storage) -> None:
    """A blank record is a separator: skipped without a drop count."""
    good = json.dumps({"trigger": "loop", "score": 0.8})
    summary = ingest_risk_stream(store, "r1", [b"\n", good])

    assert summary["accepted"] == 1
    assert summary["skipped"] == 1
    assert summary["dropped"] == 0
    assert len(_risk_events(store)) == 1


def test_limit_truncates_without_dropping_extra_records(store: Storage) -> None:
    """Boundary: the limit caps what the call takes from the iterable."""
    records = [json.dumps({"trigger": f"t{i}"}) for i in range(3)]
    summary = ingest_risk_stream(store, "r1", records, limit=2)

    assert summary["accepted"] == 2
    assert summary["truncated"] is True
    assert summary["dropped"] == 0
