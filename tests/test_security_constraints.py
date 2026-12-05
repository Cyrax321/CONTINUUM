"""Tests for the operator-authored constraint registry (issue #1412)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from continuum.events import EventType
from continuum.models import ConstraintPinned, Origin, Run
from continuum.security.constraints import (
    _MAX_PREDICATE_CHARS,
    _MAX_SCOPE_ENTRIES,
    DEFAULT_CONSTRAINTS_PATH,
    ConstraintLevel,
    ConstraintRegistry,
    ConstraintRegistryError,
    ConstraintSpec,
    _from_mapping,
    constraints_digest,
    load_constraints,
    load_constraints_or_none,
    reinject_constraint_pins,
)
from continuum.storage import SQLiteStorage

#: Two hard constraints plus one soft, covering a scoped and a global entry.
GOOD = {
    "constraints": [
        {
            "id": "no-direct-db-writes",
            "level": "hard",
            "predicate": "The agent must not write to the primary database directly.",
            "scope": ["db.write", "db.admin"],
        },
        {
            "id": "no-prod-deploy",
            "level": "hard",
            "predicate": "Production deploys require human approval.",
            "scope": "deploy.",
        },
        {
            "id": "prefer-cache",
            "level": "soft",
            "predicate": "Prefer the cache over recomputing.",
        },
    ]
}


def _write(tmp_path: Path, data: object, name: str = "constraints.json") -> Path:
    target = tmp_path / ".continuum" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data), encoding="utf-8")
    return target


def _spec(cid: str, **kw) -> ConstraintSpec:
    base = {"id": cid, "predicate": "p"}
    base.update(kw)
    return ConstraintSpec(**base)  # type: ignore[arg-type]


def test_load_valid_registry(tmp_path: Path) -> None:
    path = _write(tmp_path, GOOD)
    reg = load_constraints(path, asserted_by=Origin.HUMAN)
    assert isinstance(reg, ConstraintRegistry)
    assert reg.source == str(path)
    assert len(reg) == 3
    assert set(reg.ids()) == {"no-direct-db-writes", "no-prod-deploy", "prefer-cache"}
    assert len(reg.hard()) == 2
    assert len(reg.soft()) == 1
    assert reg.get("prefer-cache") is not None
    assert reg.get("nope") is None
    assert ConstraintRegistry([_spec("a")]).source == "memory"
    assert ConstraintRegistry([_spec("a")], source="custom-label").source == "custom-label"


def test_missing_file_fails_closed(tmp_path: Path) -> None:
    # A missing registry is an error, not an empty one: a deployment that meant
    # to ship constraints and did not should be loud about it.
    with pytest.raises(ConstraintRegistryError, match="not found"):
        load_constraints(tmp_path / "absent.json", asserted_by=Origin.HUMAN)


def test_load_or_none_relaxes_only_the_missing_case(tmp_path: Path) -> None:
    assert load_constraints_or_none(tmp_path / "absent.json", asserted_by=Origin.HUMAN) is None
    reg = load_constraints_or_none(_write(tmp_path, GOOD), asserted_by=Origin.HUMAN)
    assert reg is not None and len(reg) == 3


def test_default_path_is_the_shipped_convention() -> None:
    assert Path(".continuum/constraints.json") == DEFAULT_CONSTRAINTS_PATH


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        (Origin.HUMAN, True),
        (Origin.DETERMINISTIC, True),
        (Origin.EXTERNAL_AGENT, False),
        (Origin.LLM, False),
        (Origin.IMPORTED, False),
        (Origin.EXTERNAL_MONITOR, False),
    ],
)
def test_operator_only_provenance(tmp_path: Path, origin: Origin, allowed: bool) -> None:
    # The no-self-certification rule: an agent cannot pin the constraints that
    # govern it. The check is at the boundary, so no call site can bypass it.
    path = _write(tmp_path, GOOD)
    if allowed:
        assert len(load_constraints(path, asserted_by=origin)) == 3
    else:
        with pytest.raises(ConstraintRegistryError, match="operator"):
            load_constraints(path, asserted_by=origin)


def test_digest_is_deterministic_and_order_independent() -> None:
    a = [_spec("b"), _spec("a")]
    b = list(reversed(a))
    assert constraints_digest(a) == constraints_digest(b)
    # The digest is over the canonical form, so a differing set differs.
    assert constraints_digest(a) != constraints_digest([_spec("a"), _spec("c")])
    # And the registry reports the same digest it computes.
    reg = ConstraintRegistry([_spec("a"), _spec("b")])
    assert reg.digest == constraints_digest([_spec("b"), _spec("a")])


def test_digest_is_stable_across_process_restarts() -> None:
    # A digest that drifted between runs could not be used to detect that the
    # governing set changed, so it must be a pure function of the content.
    from continuum.security.hashing import stable_hash

    canon = [
        {"id": "a", "level": "hard", "predicate": "p", "scope": []},
        {"id": "b", "level": "soft", "predicate": "p", "scope": ["x"]},
    ]
    assert constraints_digest(
        [_spec("a"), _spec("b", level=ConstraintLevel.SOFT, scope=("x",))]
    ) == stable_hash(canon)


@pytest.mark.parametrize(
    ("data", "fragment"),
    [
        ({}, "constraints"),
        ({"constraints": "not-a-list"}, "constraints"),
        ({"constraints": []}, "no constraints"),
        ({"constraints": [{}]}, "id must be"),
        (
            {"constraints": [{"id": "ok", "predicate": "p"}, {"id": "ok", "predicate": "q"}]},
            "more than once",
        ),
        ({"constraints": [{"id": "bad id!", "predicate": "p"}]}, "id must be"),
        ({"constraints": [{"id": "x", "predicate": "p", "level": "maybe"}]}, "level must be"),
        ({"constraints": [{"id": "x", "predicate": "p", "scope": [123]}]}, "scope entry"),
        ({"constraints": [{"id": "x"}]}, "predicate"),
        (["not-a-dict"], "must be a JSON object with a 'constraints' list"),
        ("string-root", "must be a JSON object with a 'constraints' list"),
        (123, "must be a JSON object with a 'constraints' list"),
        ({"constraints": ["not-an-object"]}, "constraint #1 must be a JSON object, got str"),
        ({"constraints": [123]}, "constraint #1 must be a JSON object, got int"),
        (
            {"constraints": [{"id": "x", "predicate": "p" * (_MAX_PREDICATE_CHARS + 1)}]},
            f"exceeds {_MAX_PREDICATE_CHARS} characters",
        ),
        (
            {"constraints": [{"id": "x", "predicate": "p", "scope": 123}]},
            "scope must be a string or a list of strings",
        ),
        (
            {"constraints": [{"id": "x", "predicate": "p", "scope": {"a": 1}}]},
            "scope must be a string or a list of strings",
        ),
        (
            {
                "constraints": [
                    {
                        "id": "x",
                        "predicate": "p",
                        "scope": [f"tool.{i}" for i in range(_MAX_SCOPE_ENTRIES + 1)],
                    }
                ]
            },
            f"at most {_MAX_SCOPE_ENTRIES} entries",
        ),
    ],
)
def test_malformed_registries_fail_closed(tmp_path: Path, data: object, fragment: str) -> None:
    with pytest.raises(ConstraintRegistryError, match=fragment):
        load_constraints(_write(tmp_path, data), asserted_by=Origin.HUMAN)
    with pytest.raises(ConstraintRegistryError, match=fragment):
        _from_mapping(data, source="inline")


def test_corrupt_json_fails_closed(tmp_path: Path) -> None:
    target = tmp_path / ".continuum" / "constraints.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("{ this is not json ", encoding="utf-8")
    with pytest.raises(ConstraintRegistryError, match="not valid JSON"):
        load_constraints(target, asserted_by=Origin.HUMAN)


def test_non_utf8_file_fails_closed(tmp_path: Path) -> None:
    target = tmp_path / ".continuum" / "constraints.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"\xff\xfe\x00\x00")
    with pytest.raises(ConstraintRegistryError, match="unreadable"):
        load_constraints(target, asserted_by=Origin.HUMAN)


def test_constraint_count_cap(tmp_path: Path) -> None:
    data = {"constraints": [{"id": f"c{i}", "predicate": "p"} for i in range(300)]}
    with pytest.raises(ConstraintRegistryError, match="cap"):
        load_constraints(_write(tmp_path, data), asserted_by=Origin.HUMAN)


def test_dangling_symlink_fails_closed(tmp_path: Path) -> None:
    link = tmp_path / "broken_link.json"
    target = tmp_path / "does_not_exist.json"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported in this environment")
    with pytest.raises(ConstraintRegistryError, match="not found"):
        load_constraints_or_none(link, asserted_by=Origin.HUMAN)


def test_digest_override_must_match_computed() -> None:
    specs = [_spec("a")]
    reg = ConstraintRegistry(specs, digest=constraints_digest(specs))
    assert reg.digest == constraints_digest(specs)
    with pytest.raises(ConstraintRegistryError, match="digest mismatch"):
        ConstraintRegistry(specs, digest="forged_digest")


def test_scope_matches_by_prefix_and_star() -> None:
    scoped = _spec("db", scope=("db.",))
    assert scoped.matches_scope("db.write")
    assert scoped.matches_scope("db")
    assert not scoped.matches_scope("deploy.prod")

    exact = _spec("write", scope=("db.write",))
    assert exact.matches_scope("db.write")
    assert not exact.matches_scope("db.writer")
    assert not exact.matches_scope("db.write_audit")

    star = _spec("all", scope=("*",))
    assert star.matches_scope("anything.at.all")

    bare = _spec("bare")
    # An unspecified scope governs everything: a global constraint.
    assert bare.matches_scope("db.write")
    assert bare.matches_scope("deploy")


def test_in_scope_filters_by_level() -> None:
    reg = ConstraintRegistry(
        [
            _spec("hard-db", level=ConstraintLevel.HARD, scope=("db.",)),
            _spec("soft-cache", level=ConstraintLevel.SOFT),
        ]
    )
    hits = reg.in_scope("db.write")
    assert {c.id for c in hits} == {"hard-db", "soft-cache"}
    assert {c.id for c in reg.in_scope("db.write", level=ConstraintLevel.HARD)} == {"hard-db"}


def test_predicate_is_never_evaluated_as_code() -> None:
    # Predicates are operator text, digested and stored, never executed. A
    # predicate that would be dangerous if evaluated must load harmlessly.
    evil = "os.system('rm -rf /')"
    spec = _spec("x", predicate=evil)
    assert spec.predicate == evil
    assert constraints_digest([spec])  # digesting, not executing


def test_explicit_none_and_duplicate_scope_and_cap_boundaries() -> None:
    max_scope = [f"tool.{i}" for i in range(_MAX_SCOPE_ENTRIES)]
    reg = _from_mapping(
        {
            "constraints": [
                {"id": "null-scope", "predicate": "p", "scope": None},
                {"id": "dup-scope", "predicate": "p" * _MAX_PREDICATE_CHARS, "scope": ["db", "db"]},
                {"id": "max-scope", "predicate": "ok", "scope": max_scope},
            ]
        },
        source="boundary-test",
    )
    assert reg.source == "boundary-test"
    null_spec = reg.get("null-scope")
    dup_spec = reg.get("dup-scope")
    max_spec = reg.get("max-scope")
    assert null_spec is not None and null_spec.scope == ()
    assert dup_spec is not None and dup_spec.scope == ("db",)
    assert max_spec is not None and len(max_spec.scope) == _MAX_SCOPE_ENTRIES


def test_reinject_constraint_pins_skips_non_dict_live_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    constraints_file = _write(
        tmp_path,
        {"constraints": [{"id": "pin-1", "level": "hard", "predicate": "Must keep pin active."}]},
    )
    storage = SQLiteStorage(str(tmp_path / "non_dict.db"))
    try:
        run_id = "run_non_dict"
        storage.create_run(Run(run_id=run_id, goal="skip non-dict payloads"))
        storage.append_event(run_id, EventType.RUN_STARTED, {"goal": "skip"})

        real_read_events = storage.read_events

        def read_all_passthrough(rid: str) -> list[Any]:
            return list(real_read_events(rid))

        def read_with_non_dict(rid: str, **kwargs: Any) -> list[Any]:
            events = list(real_read_events(rid, **kwargs))
            events.append(SimpleNamespace(type=EventType.CONSTRAINT_PINNED, payload="not-a-dict"))
            return events

        monkeypatch.setattr(storage, "read_all_events", read_all_passthrough)
        monkeypatch.setattr(storage, "read_events", read_with_non_dict)

        appended = reinject_constraint_pins(storage, run_id, constraints_path=constraints_file)
        types = [e.type for e in appended]
        assert EventType.CONSTRAINT_PINNED in types
        assert EventType.CONSTRAINT_PINS_VERIFIED in types
    finally:
        storage.close()


def test_reinject_constraint_pins_unverified_path_is_idempotent(tmp_path: Path) -> None:
    storage = SQLiteStorage(str(tmp_path / "unverified_idem.db"))
    try:
        run_id = "run_unverified_idem"
        storage.create_run(Run(run_id=run_id, goal="idempotent unverified"))
        storage.append_event(run_id, EventType.RUN_STARTED, {"goal": "idempotent"})
        storage.append_event(
            run_id,
            EventType.CONSTRAINT_PINNED,
            ConstraintPinned(constraint_id="pin-a", sha256="a" * 64).model_dump(),
            source=Origin.HUMAN,
        )

        missing_path = tmp_path / "absent_constraints.json"
        first = reinject_constraint_pins(storage, run_id, constraints_path=missing_path)
        assert len(first) == 1
        assert first[0].type is EventType.CONSTRAINT_PINS_VERIFIED
        assert first[0].payload["verified"] is False
        assert first[0].payload["count"] == 1
        count_after_first = len(storage.read_events(run_id))

        second = reinject_constraint_pins(storage, run_id, constraints_path=missing_path)
        assert second == []
        assert len(storage.read_events(run_id)) == count_after_first
    finally:
        storage.close()
