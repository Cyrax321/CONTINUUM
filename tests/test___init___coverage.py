"""Targeted coverage tests for continuum.benchmark._checkpoint_bytes (issue #2306)."""

from __future__ import annotations

from types import SimpleNamespace

from continuum.benchmark import _checkpoint_bytes


def test_checkpoint_bytes_counts_utf8_bytes_from_canonical_json() -> None:
    checkpoint = SimpleNamespace(canonical_json=lambda: '{"note":"café"}')

    assert _checkpoint_bytes(checkpoint) == len('{"note":"café"}'.encode())


def test_checkpoint_bytes_returns_zero_on_missing_or_failing_canonical_json() -> None:
    assert _checkpoint_bytes(None) == 0
    assert _checkpoint_bytes(object()) == 0

    def broken() -> str:
        raise RuntimeError("serialization failed")

    assert _checkpoint_bytes(SimpleNamespace(canonical_json=broken)) == 0
    assert _checkpoint_bytes(SimpleNamespace(canonical_json=lambda: 123)) == 0
