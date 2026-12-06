"""CLI degrade-by-fallback helpers (issue #2121).

Each test forces the delegate the CLI helper imports on its healthy path to
raise, then pins the hand-written fallback byte for byte. A fallback that
starts rendering the wrong thing (a breach as ok, a refusal without its
marker, a pin block hiding a failure) should show up here as a diff.

The delegates have moved since the issue was filed: ``_liveness_text`` now
goes through ``recovery.render.render_liveness_advisory`` and
``_human_steps`` through ``recovery.render.human_steps_for_decision`` with
``strict_config=True``. The patches below target those current seams.
"""

from __future__ import annotations

import argparse
import importlib
import io
import sqlite3
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from continuum.cli.exitcodes import ExitCode
from continuum.reconcilers import ReconcilerConfigError
from continuum.storage import SchemaVersionError, StorageError

# ``continuum.cli.main`` is also the name of the exported ``main`` function, so
# attribute access on the package returns the function. ``sys.modules`` holds
# the module itself; fetch it from there.
cli_main = importlib.import_module("continuum.cli.main")


@pytest.fixture(autouse=True)
def _isolate_terminal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep NO_COLOR / TERM=dumb in the host shell out of these tests.

    The colouriser tests use a recording palette with ``enabled=True``, which
    bypasses environment checks entirely, so this only guards against a
    future edit quietly making them depend on ``Palette.for_stream``.
    """
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")


def _raiser(exc: BaseException) -> Any:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return boom


# --- _liveness_advisory / _liveness_text fallbacks -------------------------- #


def test_liveness_advisory_fallback_when_delegate_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "continuum.recovery.health.advisory_for_storage",
        _raiser(RuntimeError("health down")),
    )

    assert cli_main._liveness_advisory(object(), "run_1") == {  # type: ignore[arg-type]
        "breached": False,
        "silence_seconds": None,
        "threshold_seconds": None,
    }


def test_liveness_advisory_returns_delegate_result_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = {"breached": True, "silence_seconds": 9.0, "threshold_seconds": 5}
    seen: dict[str, Any] = {}

    def fake(storage: Any, run_id: str, *, now: Any = None) -> dict[str, Any]:
        seen.update(storage=storage, run_id=run_id, now=now)
        return sentinel

    monkeypatch.setattr("continuum.recovery.health.advisory_for_storage", fake)
    storage = object()

    assert cli_main._liveness_advisory(storage, "run_1") is sentinel  # type: ignore[arg-type]
    assert seen == {"storage": storage, "run_id": "run_1", "now": None}


@pytest.mark.parametrize(
    "advisory,expected",
    [
        (
            {"breached": False, "silence_seconds": None, "threshold_seconds": 600},
            "Liveness: no events yet, no silence to evaluate.",
        ),
        (
            {
                "breached": True,
                "silence_seconds": 700.0,
                "threshold_seconds": 600,
                "phase": "open_claim",
            },
            "Liveness: BREACHED, silence 700.0s exceeds threshold 600s "
            "(phase open_claim). Advisory only.",
        ),
        (
            {"breached": True, "silence_seconds": 700.5, "threshold_seconds": 600},
            "Liveness: BREACHED, silence 700.5s exceeds threshold 600s "
            "(phase otherwise). Advisory only.",
        ),
        (
            {
                "breached": False,
                "silence_seconds": 100.0,
                "threshold_seconds": 600,
                "phase": "open_claim",
            },
            "Liveness: ok, silence 100.0s within threshold 600s (phase open_claim).",
        ),
        (
            {"breached": False, "silence_seconds": 42.0, "threshold_seconds": 60},
            "Liveness: ok, silence 42.0s within threshold 60s (phase otherwise).",
        ),
    ],
)
def test_liveness_text_fallback_when_delegate_raises(
    monkeypatch: pytest.MonkeyPatch, advisory: dict[str, Any], expected: str
) -> None:
    monkeypatch.setattr(
        "continuum.recovery.render.render_liveness_advisory",
        _raiser(RuntimeError("render down")),
    )

    assert cli_main._liveness_text(advisory) == expected


def test_liveness_text_returns_delegate_result_on_success(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(advisory: dict[str, Any], *, style: str) -> str:
        seen.update(advisory=advisory, style=style)
        return "delegate text"

    monkeypatch.setattr("continuum.recovery.render.render_liveness_advisory", fake)
    advisory = {"breached": False, "silence_seconds": 1.0, "threshold_seconds": 60}

    assert cli_main._liveness_text(advisory) == "delegate text"
    assert seen == {"advisory": advisory, "style": "cli"}


# --- pin / refusal / preserved fallbacks ------------------------------------ #


def test_constraint_pins_block_fallback_when_context_build_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "continuum.checkpoint.context.build_recovery_context",
        _raiser(RuntimeError("context down")),
    )

    decision = SimpleNamespace(state=object())
    assert cli_main._constraint_pins_block(decision) == {
        "pins": {},
        "flagged": [],
        "grace_seconds": None,
    }


def test_constraint_pins_block_fallback_when_payload_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_payload(state: Any, rendered: str) -> Any:
        seen.update(state=state, rendered=rendered)
        raise RuntimeError("payload down")

    monkeypatch.setattr(
        "continuum.checkpoint.context.build_recovery_context",
        lambda state: SimpleNamespace(render=lambda: "rendered-state"),
    )
    monkeypatch.setattr("continuum.state.semantic.constraint_pins_payload", fake_payload)
    state = object()
    decision = SimpleNamespace(state=state)

    assert cli_main._constraint_pins_block(decision) == {
        "pins": {},
        "flagged": [],
        "grace_seconds": None,
    }
    assert seen == {"state": state, "rendered": "rendered-state"}


@pytest.mark.parametrize(
    "rationale,expected",
    [
        (
            {"edit_type": "fork", "anchor_sequence": 3},
            "[!!] fork refused for run run_1: {'edit_type': 'fork', 'anchor_sequence': 3}",
        ),
        ({}, "[!!] edit refused for run run_1: {}"),
    ],
)
def test_precondition_refusal_text_fallback_when_delegate_raises(
    monkeypatch: pytest.MonkeyPatch, rationale: dict[str, Any], expected: str
) -> None:
    monkeypatch.setattr(
        "continuum.recovery.gate.render_refusal_text",
        _raiser(RuntimeError("gate render down")),
    )

    assert cli_main._precondition_refusal_text(rationale, "run_1") == expected


@pytest.mark.parametrize(
    "carry_set,expected",
    [
        ({"b", "a"}, "fork preserved preconditions: carried forward: a, b at anchor 7"),
        (set(), "restore preserved preconditions: carried forward: none at anchor 3"),
    ],
)
def test_precondition_preserved_line_fallback_when_delegate_raises(
    monkeypatch: pytest.MonkeyPatch, carry_set: set[str], expected: str
) -> None:
    monkeypatch.setattr(
        "continuum.recovery.gate.render_preserved_summary",
        _raiser(RuntimeError("gate render down")),
    )
    anchor = 7 if carry_set else 3
    edit_type = "fork" if carry_set else "restore"

    assert cli_main._precondition_preserved_line({}, carry_set, anchor, edit_type) == expected


# --- _human_steps degrade ----------------------------------------------------- #


def test_human_steps_degrades_to_no_probes_on_generic_load_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_guidance(
        decision: Any, *, run_id: str, probed_types: Any, gate_configured: Any
    ) -> Any:
        captured.update(
            decision=decision,
            run_id=run_id,
            probed_types=list(probed_types),
            gate_configured=gate_configured,
        )
        return ["only step"]

    monkeypatch.setattr(
        "continuum.reconcilers.load_reconcilers",
        _raiser(OSError("registry on a gone drive")),
    )
    monkeypatch.setattr("continuum.recovery.guidance.human_steps_for", fake_guidance)
    decision = object()

    assert cli_main._human_steps(decision, "run_1") == ["only step"]
    assert captured["decision"] is decision
    assert captured["run_id"] == "run_1"
    assert captured["probed_types"] == []


def test_human_steps_reraises_reconciler_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "continuum.reconcilers.load_reconcilers",
        _raiser(ReconcilerConfigError("bad registry shape")),
    )
    monkeypatch.setattr(
        "continuum.recovery.guidance.human_steps_for",
        _raiser(AssertionError("guidance must not run when the registry is refused")),
    )

    with pytest.raises(ReconcilerConfigError) as exc_info:
        cli_main._human_steps(object(), "run_1")
    assert str(exc_info.value) == "bad registry shape"


def test_human_steps_malformed_registry_file_propagates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed JSON is a ReconcilerConfigError to the loader.

    The CLI asks for ``strict_config=True``, so that error propagates out of
    ``_human_steps`` instead of degrading to ``probed = []``. Pinning the
    current behaviour here because it differs from the issue wording.
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".continuum").mkdir()
    (tmp_path / ".continuum" / "reconcilers.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ReconcilerConfigError) as exc_info:
        cli_main._human_steps(object(), "run_1")
    assert "not valid JSON" in str(exc_info.value)


# --- _colourise arms ---------------------------------------------------------- #


class _RecordingPalette:
    """Palette stand-in that records every call and tags its output."""

    enabled = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def _record(self, name: str, text: str) -> str:
        self.calls.append((name, text))
        return f"<{name}>{text}</{name}>"

    def ok(self, text: str) -> str:
        return self._record("ok", text)

    def bad(self, text: str) -> str:
        return self._record("bad", text)

    def warn(self, text: str) -> str:
        return self._record("warn", text)

    def grey(self, text: str) -> str:
        return self._record("grey", text)

    def heading(self, text: str) -> str:
        return self._record("heading", text)

    def bold(self, text: str) -> str:
        return self._record("bold", text)

    def status(self, text: str, state: str) -> str:
        self.calls.append(("status", text, state))
        return f"<status>{text}</status>"


def test_colourise_reaches_every_marker_arm() -> None:
    palette = _RecordingPalette()
    lines = [
        "[ok] fine",
        "[!!] broken",
        "[human] act",
        "[auto] skip",
        "CONTINUUM RECOVERY report",
        "Recovery decision: RESUME",
        "Safe to resume: yes",
        "Safe to resume: no",
        "INTEGRITY FAILURE chain broken",
        "Event chain verified ok",
        "please reconcile before resuming.",
        "RUN run_1",
        "VERSION 2",
        "STATUS stale",
        "+ added",
        "~ changed",
        "- removed",
        "! flagged",
        "plain unchanged",
    ]

    out = cli_main._colourise("\n".join(lines), palette)  # type: ignore[arg-type]

    assert out.split("\n") == [
        "<ok>[ok]</ok> fine",
        "<bad>[!!]</bad> broken",
        "<warn>[human]</warn> act",
        "<grey>[auto]</grey> skip",
        "<heading>CONTINUUM RECOVERY report</heading>",
        "<bold>Recovery decision</bold>:<status> RESUME</status>",
        "<bold>Safe to resume</bold>:<ok> yes</ok>",
        "<bold>Safe to resume</bold>:<bad> no</bad>",
        "<bad>INTEGRITY FAILURE chain broken</bad>",
        "<ok>Event chain verified ok</ok>",
        "<warn>please reconcile before resuming.</warn>",
        "<bold>RUN run_1</bold>",
        "<bold>VERSION 2</bold>",
        "<bold>STATUS stale</bold>",
        "<ok>+</ok> added",
        "<warn>~</warn> changed",
        "<bad>-</bad> removed",
        "<bad>!</bad> flagged",
        "plain unchanged",
    ]
    # The seven arms the issue calls out, by the exact text each one wraps.
    for call in (
        ("warn", "[human]"),
        ("grey", "[auto]"),
        ("ok", " yes"),
        ("bad", " no"),
        ("bad", "INTEGRITY FAILURE chain broken"),
        ("warn", "please reconcile before resuming."),
        ("heading", "CONTINUUM RECOVERY report"),
        ("bold", "RUN run_1"),
        ("bold", "VERSION 2"),
        ("bold", "STATUS stale"),
    ):
        assert call in palette.calls


def test_colourise_disabled_palette_passes_text_through_untouched() -> None:
    palette = _RecordingPalette()
    palette.enabled = False
    text = "[human] act\nSafe to resume: yes\nplain"

    assert cli_main._colourise(text, palette) == text  # type: ignore[arg-type]
    assert palette.calls == []


# --- _page_bounds / _parse_duration ------------------------------------------- #


def test_page_bounds_refuses_negative_offset() -> None:
    err = io.StringIO()

    assert cli_main._page_bounds(total=10, limit=None, offset=-1, err=err) is None
    assert err.getvalue() == "--offset must be 0 or more (got -1)\n"


def test_page_bounds_offset_zero_returns_whole_range() -> None:
    err = io.StringIO()

    assert cli_main._page_bounds(total=10, limit=None, offset=0, err=err) == (0, 10, 0)
    assert err.getvalue() == ""


def test_page_bounds_refuses_zero_limit() -> None:
    err = io.StringIO()

    assert cli_main._page_bounds(total=10, limit=0, offset=0, err=err) is None
    assert err.getvalue() == "--limit must be 1 or more (got 0)\n"


def test_parse_duration_passes_int_through() -> None:
    assert cli_main._parse_duration(30) == 30  # type: ignore[arg-type]
    assert cli_main._parse_duration("3600") == 3600
    assert cli_main._parse_duration("30m") == 1800


@pytest.mark.parametrize("value", ["abc", "xm"])
def test_parse_duration_rejects_garbage_with_exact_message(value: str) -> None:
    with pytest.raises(ValueError) as exc_info:
        cli_main._parse_duration(value)
    assert str(exc_info.value) == (
        f"invalid duration {value!r}, expected e.g. 30m, 1h, 3600 or 10s"
    )


# --- _load_dotted errors -------------------------------------------------------- #

_PLUGIN_MODULE = "cli2121plugin"


@pytest.fixture
def plugin_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    (tmp_path / f"{_PLUGIN_MODULE}.py").write_text(
        "class Good:\n"
        "    def __init__(self):\n"
        "        self.ready = True\n"
        "\n"
        "class BadInit:\n"
        "    def __init__(self):\n"
        "        raise RuntimeError('init exploded')\n"
        "\n"
        "def helper():\n"
        "    return 'helper called'\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, _PLUGIN_MODULE, raising=False)
    module = importlib.import_module(_PLUGIN_MODULE)
    yield module
    sys.modules.pop(_PLUGIN_MODULE, None)


@pytest.mark.parametrize(
    "spec",
    ["cli2121plugin", ":Good", "cli2121plugin:", ""],
)
def test_load_dotted_rejects_malformed_specs(plugin_module: ModuleType, spec: str) -> None:
    with pytest.raises(ValueError) as exc_info:
        cli_main._load_dotted(spec)
    assert str(exc_info.value) == (
        f"invalid reconciler specification '{spec}', expected 'module:ClassName'"
    )


def test_load_dotted_import_failure_names_the_module() -> None:
    with pytest.raises(ValueError) as exc_info:
        cli_main._load_dotted("nosuchmodule2121:NoClass")
    assert str(exc_info.value).startswith("failed to import module 'nosuchmodule2121': ")
    assert "No module named 'nosuchmodule2121'" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ModuleNotFoundError)


def test_load_dotted_missing_attribute_names_module_and_class(
    plugin_module: ModuleType,
) -> None:
    with pytest.raises(ValueError) as exc_info:
        cli_main._load_dotted("cli2121plugin:NoSuchClass")
    assert str(exc_info.value) == "module 'cli2121plugin' has no attribute 'NoSuchClass'"
    assert isinstance(exc_info.value.__cause__, AttributeError)


def test_load_dotted_instantiation_failure_names_the_spec(
    plugin_module: ModuleType,
) -> None:
    with pytest.raises(ValueError) as exc_info:
        cli_main._load_dotted("cli2121plugin:BadInit")
    assert str(exc_info.value) == "failed to instantiate 'cli2121plugin:BadInit': init exploded"
    assert isinstance(exc_info.value.__cause__, RuntimeError)


def test_load_dotted_instantiates_a_real_class(plugin_module: ModuleType) -> None:
    obj = cli_main._load_dotted("cli2121plugin:Good")

    assert isinstance(obj, plugin_module.Good)
    assert obj.ready is True


def test_load_dotted_returns_non_type_targets_without_calling(
    plugin_module: ModuleType,
) -> None:
    assert cli_main._load_dotted("cli2121plugin:helper") is plugin_module.helper


# --- _bare_invocation unopenable store ------------------------------------------ #


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _interactive_bare(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[argparse.ArgumentParser, argparse.Namespace, _Tty, io.StringIO]:
    monkeypatch.setattr(cli_main, "_stream_is_a_tty", lambda out: True)
    monkeypatch.setattr(cli_main, "_curses_available", lambda: True)
    monkeypatch.setattr(
        "continuum.tui.run_tui",
        _raiser(AssertionError("tui must not open for an unopenable store")),
    )
    args = argparse.Namespace(db="broken.db", json=False)
    return cli_main.build_parser(), args, _Tty(), io.StringIO()


@pytest.mark.parametrize(
    "exc",
    [
        StorageError("store gone"),
        ValueError("bad path"),
        NotImplementedError("not implemented here"),
        RuntimeError("runtime gone"),
    ],
)
def test_bare_invocation_reports_unopenable_store_and_errors(
    monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    parser, args, out, err = _interactive_bare(monkeypatch)
    monkeypatch.setattr(cli_main, "open_storage", _raiser(exc))

    assert cli_main._bare_invocation(parser, args, out, err) == ExitCode.ERROR
    assert err.getvalue() == f"error: {exc}\n"
    assert out.getvalue() == ""


def test_bare_invocation_reports_sqlite_failure_with_the_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser, args, out, err = _interactive_bare(monkeypatch)
    monkeypatch.setattr(cli_main, "open_storage", _raiser(sqlite3.Error("disk I/O error")))

    assert cli_main._bare_invocation(parser, args, out, err) == ExitCode.ERROR
    assert err.getvalue() == "error: cannot open storage at 'broken.db': disk I/O error\n"
    assert out.getvalue() == ""


def test_bare_invocation_opens_splash_for_incompatible_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser, args, out, err = _interactive_bare(monkeypatch)
    seen: dict[str, Any] = {}

    def fake_run_tui(storage: Any, **kwargs: Any) -> int:
        seen.update(storage=storage, **kwargs)
        return 77

    monkeypatch.setattr("continuum.tui.run_tui", fake_run_tui)
    monkeypatch.setattr(
        cli_main,
        "open_storage",
        _raiser(SchemaVersionError("database schema v99 is from the future")),
    )

    assert cli_main._bare_invocation(parser, args, out, err) == 77
    assert seen["storage"] is None
    assert seen["database_error"] == "database schema v99 is from the future"
    assert seen["err"] is err
    assert err.getvalue() == ""
