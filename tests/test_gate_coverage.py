"""Pin the gate registry loader's refusal arms (#2250).

``load_gate_config`` distinguishes an absent registry (``None``) from one
that exists and is broken: the latter raises ``GateConfigError`` naming the
resolved path rather than degrading into a silently permissive gate. A
missing file, invalid JSON and an object-less ``tools`` shape already had
tests; this module pins the structural arms the loader still left
uncovered: non-object roots, tools without a string ``key_template``,
non-string ``action_type`` and an invalid per-tool ``second_model``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from continuum.gate import GateConfigError, load_gate_config


def _write(path: Path, raw: object) -> Path:
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_gate_config(tmp_path / "missing.json") is None


def test_non_object_root_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "gate.json", ["not", "an", "object"])
    with pytest.raises(GateConfigError, match=r"expected \{'tools': \{\.\.\.\}\}"):
        load_gate_config(path)


def test_non_object_tools_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "gate.json", {"tools": "wide open"})
    with pytest.raises(GateConfigError, match=r"expected \{'tools': \{\.\.\.\}\}"):
        load_gate_config(path)


def test_absent_tools_defaults_to_no_tools(tmp_path: Path) -> None:
    path = _write(tmp_path / "gate.json", {})
    assert load_gate_config(path) == {}


def test_tool_spec_that_is_not_an_object_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "gate.json", {"tools": {"edit": "open"}})
    with pytest.raises(GateConfigError, match="needs a string 'key_template'"):
        load_gate_config(path)


def test_tool_without_a_string_key_template_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path / "gate.json", {"tools": {"edit": {"key_template": 3}}})
    with pytest.raises(GateConfigError, match="needs a string 'key_template'"):
        load_gate_config(path)


def test_non_string_action_type_is_refused(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "gate.json", {"tools": {"edit": {"key_template": "x-{id}", "action_type": 7}}}
    )
    with pytest.raises(GateConfigError, match="'action_type' must be a string"):
        load_gate_config(path)


def test_invalid_tool_second_model_is_refused(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "gate.json",
        {"tools": {"edit": {"key_template": "x-{id}", "second_model": {"model": ""}}}},
    )
    with pytest.raises(GateConfigError, match="second_model"):
        load_gate_config(path)


def test_a_valid_minimal_registry_loads(tmp_path: Path) -> None:
    path = _write(tmp_path / "gate.json", {"tools": {"edit": {"key_template": "x-{id}"}}})
    assert load_gate_config(path) == {"edit": {"key_template": "x-{id}"}}
