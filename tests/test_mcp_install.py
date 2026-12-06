"""Tests for ``continuum mcp install`` / ``mcp remove`` (issue #834).

The command exists for the failure states the issue reproduced: on Windows a
committed ``.mcp.json`` points at a POSIX path that does not exist, and a bare
command name is resolved by ``CreateProcess`` against the *host's* PATH, so a
healthy install surfaces as ``CONNECTION_CLOSED``. The fix is resolution at
install time, baked absolute, so every test here reads back what was actually
baked and, in the end-to-end case, spawns it exactly as a host would.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from continuum.cli import ExitCode, main
from continuum.mcp import install as mcp_install

#: The venv's script directory, the place the console script lives next to the
#: interpreter running the tests.
SCRIPTS_DIR = Path(sys.executable).parent

PROTOCOL_VERSION = "2024-11-05"
#: Fourteen tools: three read-only, eleven mutating (``docs/api/mcp.md``). Main
#: gained ``continuum_compensate_action`` (#1260) after this test was written,
#: so the count is rechecked against the live server by
#: ``test_mcp_entrypoint.py``.
TOOL_COUNT = 20


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(list(argv), out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def _imported_continuum(cwd: Path, env: dict[str, str]) -> Path | None:
    """The ``continuum`` package a subprocess started here would import.

    Resolved, so a symlinked venv and a real directory compare equal. ``None``
    when the import fails at all, which callers treat as a finding rather than
    as a reason to skip.
    """
    proc = subprocess.run(
        [sys.executable, "-c", "import continuum; print(continuum.__file__)"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip()).resolve().parent


def _fake_missing_mcp(tmp_path: Path) -> Path:
    """A directory whose ``mcp`` package raises on import, like a missing extra.

    PYTHONPATH entries precede site-packages, so the fresh subprocess the
    install command probes sees this shadow instead of the real SDK -- the
    state the extra being absent leaves the machine in.
    """
    package = tmp_path / "shadow" / "mcp"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        'raise ModuleNotFoundError("No module named \'mcp\'", name="mcp")\n',
        encoding="utf-8",
    )
    return package.parent


def _install(settings: Path, *extra: str) -> tuple[int, str, str]:
    return run("--json", "mcp", "install", "--settings", str(settings), *extra)


def _local_entry(settings: Path) -> dict[str, Any]:
    """The registration ``--scope local`` (the default) writes, from the file."""
    data = json.loads(settings.read_text(encoding="utf-8"))
    return data["projects"][str(Path.cwd())]["mcpServers"]["continuum-mcp"]


def test_install_bakes_the_resolved_command_and_an_absolute_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What lands in the file is absolute end to end: command and db both.

    The exact form depends on the environment (script when a console script is
    installed, module fallback otherwise), so the test pins the invariants
    that make the registration host-independent rather than one machine's
    resolution: an absolute command, an absolute ``--db``, and a file that
    matches the command the CLI reported baking.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "claude.json"

    code, out, err = _install(settings, "--db", "continuum.db")
    assert code == ExitCode.OK, err

    payload = json.loads(out)
    entry = _local_entry(settings)
    assert entry["command"] == payload["command"][0]
    assert entry["args"] == [*payload["command"][1:], "--db", payload["db"]]
    assert Path(entry["command"]).is_absolute()
    assert Path(payload["db"]).is_absolute()
    assert entry["env"] == {"CONTINUUM_MCP_MUTATING_CLIENTS": "claude-code"}
    assert payload["status"] == "installed"
    # Editing host config must not open a run's storage as a side effect.
    assert not list(tmp_path.glob("*.db"))


def test_module_fallback_when_no_console_script_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No executable anywhere means the interpreter-plus-module form, absolute.

    This is the form that makes Windows work with zero PATH assumptions: the
    host spawns an absolute interpreter with ``-m continuum.mcp``, so neither
    ``CreateProcess``'s PATH resolution nor the spawn cwd can break it.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_install, "_sibling_script", lambda: None)
    monkeypatch.setattr(mcp_install.shutil, "which", lambda name: None)
    settings = tmp_path / "claude.json"

    code, out, err = _install(settings)
    assert code == ExitCode.OK, err

    payload = json.loads(out)
    assert payload["form"] == "module"
    entry = _local_entry(settings)
    assert entry["command"] == sys.executable
    assert entry["args"][:3] == ["-u", "-m", "continuum.mcp"]


def test_a_script_on_path_but_not_beside_the_interpreter_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no sibling script, PATH's answer is what gets baked.

    The sibling lookup misses whenever the interpreter has no console script
    beside it (a base interpreter with the package's scripts elsewhere, or a
    checkout driven through ``python -m``), and that is the case where PATH
    resolution is the thing doing the work. What it resolves is still an
    absolute command, so it is still safe to bake.
    """
    monkeypatch.chdir(tmp_path)
    on_path = tmp_path / "elsewhere" / ("continuum-mcp.exe" if os.name == "nt" else "continuum-mcp")
    on_path.parent.mkdir()
    on_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(mcp_install, "_sibling_script", lambda: None)
    monkeypatch.setattr(mcp_install.shutil, "which", lambda name: str(on_path))
    settings = tmp_path / "claude.json"

    code, out, err = _install(settings)
    assert code == ExitCode.OK, err

    payload = json.loads(out)
    assert payload["form"] == "script"
    assert payload["command"] == [str(on_path)]
    assert _local_entry(settings)["command"] == str(on_path)


def test_missing_extra_refuses_to_write_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the ``mcp`` extra absent, install names the fix and writes nothing.

    The probe is a real subprocess, so the PYTHONPATH shadow reaches it: a
    registration whose server cannot start is worse than no registration,
    because it turns a clear install problem into an opaque CONNECTION_CLOSED.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "PYTHONPATH",
        os.pathsep.join(
            [str(_fake_missing_mcp(tmp_path)), os.environ.get("PYTHONPATH", "")]
        ).rstrip(os.pathsep),
    )
    settings = tmp_path / "claude.json"

    code, out, err = _install(settings)

    assert code == ExitCode.ERROR
    assert 'pip install "continuum-agent[mcp]"' in err
    assert not settings.exists(), "a refused install must not touch the config file"


def test_reinstall_is_idempotent_and_repoints_a_moved_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-running install never duplicates; a moved venv is repointed.

    Idempotency is what makes ``mcp install`` something a setup script can
    run unconditionally, and repointing is what keeps a moved virtualenv from
    leaving every host spawning a path that no longer exists.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "claude.json"

    code, out, _ = _install(settings)
    assert code == ExitCode.OK
    code, out, _ = _install(settings)
    assert code == ExitCode.OK
    assert json.loads(out)["status"] == "present"
    assert list(_local_entry(settings)) is not None
    assert len(json.loads(settings.read_text())["projects"][str(Path.cwd())]["mcpServers"]) == 1

    moved = tmp_path / "venv2" / ("continuum-mcp.exe" if os.name == "nt" else "continuum-mcp")
    monkeypatch.setattr(mcp_install, "_sibling_script", lambda: moved)
    code, out, err = _install(settings)
    assert code == ExitCode.OK, err
    assert json.loads(out)["status"] == "updated"
    assert _local_entry(settings)["command"] == str(moved)


def test_remove_deletes_only_what_install_wrote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Remove takes out our entry and nothing else in the file.

    The per-user settings file holds configuration for other projects and
    other servers; an uninstall that pruned those would be a one-way door.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "claude.json"
    settings.write_text(
        json.dumps(
            {
                "numStartups": 41,
                "projects": {
                    "/elsewhere": {"allowedTools": ["Bash"]},
                    str(Path.cwd()): {
                        "mcpServers": {"weather": {"command": "/usr/local/bin/weather"}}
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    code, _, err = _install(settings)
    assert code == ExitCode.OK, err

    code, out, err = run("--json", "mcp", "remove", "--settings", str(settings))
    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is True

    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["numStartups"] == 41
    assert data["projects"]["/elsewhere"] == {"allowedTools": ["Bash"]}
    assert data["projects"][str(Path.cwd())]["mcpServers"] == {
        "weather": {"command": "/usr/local/bin/weather"}
    }

    # Removing twice is a quiet no-op, and the empty container is gone.
    code, out, err = run("--json", "mcp", "remove", "--settings", str(settings))
    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is False


def test_remove_prunes_the_containers_it_emptied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A remove leaves the file as if the install had never happened.

    A local-scope registration sits three containers deep (``projects`` ->
    this project -> ``mcpServers``), a project-scope one two (``mcpServers``).
    When our entry is the only thing in all of them, all of them go; the
    alternative is a per-user settings file left permanently holding an empty
    project keyed by an absolute path, which is exactly the kind of residue a
    user notices and files a bug about.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "claude.json"

    code, _, err = _install(settings)
    assert code == ExitCode.OK, err
    assert "projects" in json.loads(settings.read_text(encoding="utf-8"))

    code, out, err = run("--json", "mcp", "remove", "--settings", str(settings))
    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is True
    assert settings.read_text(encoding="utf-8") == "{}\n"

    # Project scope prunes its own container the same way.
    committed = tmp_path / ".mcp.json"
    code, _, err = run("--json", "mcp", "install", "--scope", "project")
    assert code == ExitCode.OK, err
    assert "mcpServers" in json.loads(committed.read_text(encoding="utf-8"))

    code, out, err = run("--json", "mcp", "remove", "--scope", "project")
    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is True
    assert committed.read_text(encoding="utf-8") == "{}\n"


def test_remove_is_a_quiet_noop_when_the_settings_file_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Removing from a file that was never written reports nothing to fix.

    The command is documented as safe to run unconditionally from a setup
    script, so the nothing-registered state has to be a clean no-op rather
    than a "file not found" the caller has to guard for.
    """
    monkeypatch.chdir(tmp_path)
    missing = tmp_path / "claude.json"

    code, out, err = run("--json", "mcp", "remove", "--settings", str(missing))

    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is False
    assert not missing.exists()


def test_a_settings_file_the_command_cannot_read_is_never_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A malformed file is reported, not recreated.

    The settings files are hand-edited and hold unrelated configuration, so
    every shape that is not the one expected raises instead of being
    replaced: silently recreating a file a typo broke would trade a one-line
    fix for a whole settings file gone. This is the same contract as the
    foreign-entry case above, one layer down -- the file itself, not an entry
    in it.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "claude.json"

    # Not JSON at all.
    settings.write_text("{not json", encoding="utf-8")
    code, _, err = _install(settings)
    assert code == ExitCode.ERROR
    assert "not valid JSON" in err
    assert settings.read_text(encoding="utf-8") == "{not json"

    # Valid JSON, but not an object.
    settings.write_text("[]\n", encoding="utf-8")
    code, _, err = _install(settings)
    assert code == ExitCode.ERROR
    assert "does not contain a JSON object" in err
    assert settings.read_text(encoding="utf-8") == "[]\n"

    # An object, but a container the registration needs is taken. Each shape is
    # built as a value and serialised, never interpolated into a JSON string:
    # a project key is an absolute path, and on Windows its backslashes would
    # make the hand-rolled string invalid JSON.
    cwd = str(Path.cwd())
    for scope, contents in (
        ("project", {"mcpServers": ["not a dict"]}),
        ("local", {"projects": "a string"}),
        ("local", {"projects": {cwd: "not a dict"}}),
        ("local", {"projects": {cwd: {"mcpServers": ["not a dict"]}}}),
    ):
        settings.write_text(json.dumps(contents), encoding="utf-8")
        code, _, err = _install(settings, "--scope", scope)
        assert code == ExitCode.ERROR, (scope, contents)
        assert "is not an object" in err, (scope, contents)


def test_remove_leaves_the_committed_registration_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The committed ``.mcp.json`` entry was not written by this command.

    Its path expression and cwd-relative db are not the shapes install bakes,
    so ``mcp remove`` must leave it byte-identical: unregistering it would
    unplug the server for everyone who clones the repository.
    """
    monkeypatch.chdir(tmp_path)
    committed = tmp_path / ".mcp.json"
    committed.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "continuum-mcp": {
                        "command": "${CLAUDE_PROJECT_DIR:-.}/.venv/bin/continuum-mcp",
                        "args": ["--db", "continuum.db"],
                        "env": {"CONTINUUM_MCP_MUTATING_CLIENTS": "claude-code"},
                    }
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    before = committed.read_text(encoding="utf-8")

    code, out, err = run("--json", "mcp", "remove", "--scope", "project")

    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is False
    assert committed.read_text(encoding="utf-8") == before


def test_a_foreign_entry_under_our_name_is_never_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-registered server under ``continuum-mcp`` is intent, not clutter.

    The docs' remedy 2 tells operators to register an absolute path with a
    cwd-relative db by hand; that shape is close to ours but not ours, and
    replacing it to save a name collision would delete configuration the
    operator wrote.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / ".mcp.json"
    hand_written = {
        "type": "stdio",
        "command": "/opt/manual/continuum-mcp",
        "args": ["--db", "continuum.db"],
        "env": {"CONTINUUM_MCP_MUTATING_CLIENTS": "claude-code"},
    }
    settings.write_text(
        json.dumps({"mcpServers": {"continuum-mcp": hand_written}}, indent=2) + "\n",
        encoding="utf-8",
    )

    code, out, err = run("mcp", "install", "--scope", "project", "--settings", str(settings))

    assert code == ExitCode.ERROR
    assert "did not write" in err
    assert json.loads(settings.read_text(encoding="utf-8"))["mcpServers"] == {
        "continuum-mcp": hand_written
    }


def test_project_scope_writes_the_shared_mcp_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--scope project`` lands in ``.mcp.json`` in the project root."""
    monkeypatch.chdir(tmp_path)

    code, out, err = run("--json", "mcp", "install", "--scope", "project")
    assert code == ExitCode.OK, err

    entry = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"][
        "continuum-mcp"
    ]
    assert Path(entry["command"]).is_absolute()
    assert entry["args"][-1] == str((tmp_path / "continuum.db").resolve())


def test_install_local_warns_and_reports_the_effective_scope_without_nesting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gemini has no per-project location, so 'local' cannot be honoured (#1761).

    ``--scope local`` writes into ``~/.gemini/settings.json``, which Gemini
    reads for every project on the machine, while the command used to print
    "(local scope)" and mean it. The write is not refused: an operator may
    want exactly that registration. What changes is that the command warns,
    and names the scope it effectively wrote.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)

    code, out, err = run("mcp", "install", "--host", "gemini")
    assert code == ExitCode.OK, err
    assert "per-project location" in err, err
    assert "(user scope)" in out, out

    # The written settings file carries no project key: the registration is
    # user-wide, exactly as the warning says.
    written = (tmp_path / "home" / ".gemini" / "settings.json").read_text(encoding="utf-8")
    assert "projects" not in json.loads(written)

    code, out, err = run("--json", "mcp", "install", "--host", "gemini")
    assert code == ExitCode.OK, err
    payload = json.loads(out)
    assert payload["scope"] == "local"
    assert payload["effective_scope"] == "user"


def test_install_local_warning_names_the_hosts_own_project_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The remedy must point at the file the host reads, not at .mcp.json (#1761).

    Six of the eight hosts do not use ``.mcp.json`` at project scope -- Cursor
    reads ``.cursor/mcp.json`` -- so a warning that names ``.mcp.json`` sends
    the operator after a file their host never opens.
    """
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)

    code, out, err = run("mcp", "install", "--host", "cursor")
    assert code == ExitCode.OK, err
    assert ".cursor/mcp.json" in err, err

    # --settings pointing to the host's project settings file is project scope,
    # with no warning claiming the registration is user-wide (#1761).
    project_target = tmp_path / ".cursor" / "mcp.json"
    project_target.parent.mkdir(parents=True, exist_ok=True)
    code, out, err = run("mcp", "install", "--host", "cursor", "--settings", str(project_target))
    assert code == ExitCode.OK, err
    assert "per-project location" not in err, err
    assert "(project scope)" in out, out
    code, out, err = run(
        "--json", "mcp", "install", "--host", "cursor", "--settings", str(project_target)
    )
    assert code == ExitCode.OK, err
    assert json.loads(out)["effective_scope"] == "project"

    # --settings pointing to the user settings file is user scope and warns.
    user_target = tmp_path / "home" / ".cursor" / "mcp.json"
    user_target.parent.mkdir(parents=True, exist_ok=True)
    code, out, err = run("mcp", "install", "--host", "cursor", "--settings", str(user_target))
    assert code == ExitCode.OK, err
    assert "per-project location" in err, err
    assert "(user scope)" in out, out
    code, out, err = run(
        "--json", "mcp", "install", "--host", "cursor", "--settings", str(user_target)
    )
    assert code == ExitCode.OK, err
    assert json.loads(out)["effective_scope"] == "user"

    # Running from HOME where project_dest and user_dest coincide is user-wide.
    monkeypatch.chdir(tmp_path / "home")
    code, out, err = run("mcp", "install", "--host", "cursor", "--settings", ".cursor/mcp.json")
    assert code == ExitCode.OK, err
    assert "per-project location" in err, err
    assert "(user scope)" in out, out
    monkeypatch.chdir(tmp_path)

    # An unknown custom destination warns that its scope is unknown.
    target = tmp_path / "custom" / "settings.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    code, out, err = run("mcp", "install", "--host", "cursor", "--settings", str(target))
    assert code == ExitCode.OK, err
    assert "unknown scope" in err, err
    assert "(unknown scope)" in out, out
    code, out, err = run("--json", "mcp", "install", "--host", "cursor", "--settings", str(target))
    assert code == ExitCode.OK, err
    assert json.loads(out)["effective_scope"] == "unknown"


def test_scope_available_for_non_local_scopes() -> None:
    """Non-local scopes are always available; local depends on project nesting."""
    assert mcp_install.scope_available("gemini", "user") is True
    assert mcp_install.scope_available("gemini", "project") is True
    assert mcp_install.scope_available("gemini", "local") is False
    assert mcp_install.scope_available("claude-code", "local") is True


def test_install_local_is_reported_as_local_where_the_host_supports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude-code nests by project, so its local scope is real and needs no caveat."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)

    code, out, err = run("mcp", "install")
    assert code == ExitCode.OK, err
    assert "per-project location" not in err, err
    assert "(local scope)" in out, out

    code, out, err = run("--json", "mcp", "install")
    assert code == ExitCode.OK, err
    assert "effective_scope" not in json.loads(out)


@pytest.mark.parametrize(
    ("entry", "ours"),
    [
        # What install bakes: both forms, absolute db. The POSIX spellings are
        # only absolute on POSIX -- a drive-less path is not absolute on
        # Windows, so the predicate rightly rejects them there and the
        # expectation follows the platform the suite runs on.
        (
            {"command": "/venv/bin/continuum-mcp", "args": ["--db", "/proj/continuum.db"]},
            sys.platform != "win32",
        ),
        (
            {
                "command": "/venv/bin/python",
                "args": ["-u", "-m", "continuum.mcp", "--db", "/proj/continuum.db"],
            },
            sys.platform != "win32",
        ),
        # Windows spellings of the same two shapes; the drive-letter paths are
        # only absolute where they are real paths, so the expectation follows
        # the platform the suite runs on.
        (
            {
                "command": "C:\\venv\\Scripts\\continuum-mcp.exe",
                "args": ["--db", "C:\\proj\\continuum.db"],
            },
            sys.platform == "win32",
        ),
        (
            {
                "command": "C:\\venv\\Scripts\\python.exe",
                "args": ["-u", "-m", "continuum.mcp", "--db", "C:\\proj\\continuum.db"],
            },
            sys.platform == "win32",
        ),
        # The committed .mcp.json: path expression, cwd-relative db.
        (
            {
                "command": "${CLAUDE_PROJECT_DIR:-.}/.venv/bin/continuum-mcp",
                "args": ["--db", "continuum.db"],
            },
            False,
        ),
        # Remedy 2 in the docs: hand-registered absolute path, relative db.
        (
            {
                "command": "/opt/manual/continuum-mcp",
                "args": ["--db", "continuum.db"],
            },
            False,
        ),
        # Bare name (what CONNECTION_CLOSED usually means) and garbage.
        ({"command": "continuum-mcp", "args": ["--db", "/proj/continuum.db"]}, False),
        ({"command": "/venv/bin/continuum-mcp"}, False),
        # Absolute command and db, but the args are not all strings; a
        # hand-edit that drops a value into args must not become deletable.
        ({"command": "/venv/bin/continuum-mcp", "args": ["--db", None]}, False),
        # No --db at all: ours always bakes one, so this is not ours.
        ({"command": "/venv/bin/continuum-mcp", "args": []}, False),
        ("not even a dict", False),
    ],
)
def test_recognition_is_narrow(entry: Any, ours: bool) -> None:
    """Only the two shapes install bakes count as ours, on every platform.

    This predicate is what ``mcp remove`` deletes on, so its narrowness is a
    safety property, not a style choice; the parametrisation pins each edge a
    reviewer would otherwise have to take on faith.
    """
    assert mcp_install._is_managed_server(entry) is ours


def test_the_baked_registration_connects_from_a_foreign_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acceptance case (issue #834): the entry a host reads actually serves.

    The server is spawned exactly as a host would spawn it -- the command and
    args read back out of the settings file, from a working directory that is
    not the project root, with the install environment's script directory
    stripped from PATH -- and must still complete ``initialize`` and
    ``tools/list``. That is the property registration exists to provide.
    """
    monkeypatch.chdir(tmp_path)
    settings = tmp_path / "claude.json"
    code, _, err = _install(settings, "--db", str(tmp_path / "baked.db"))
    assert code == ExitCode.OK, err
    entry = _local_entry(settings)
    command = [entry["command"], *entry["args"]]

    # Not the project root, and no install scripts reachable through PATH.
    foreign = tmp_path / "elsewhere"
    foreign.mkdir()
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(
        p for p in env.get("PATH", "").split(os.pathsep) if p and Path(p) != SCRIPTS_DIR
    )

    # The spawned entry point imports whatever ``continuum`` this environment
    # resolves, which is not always the tree under test. One case is the
    # environment and one is a defect, and they are told apart by asking the
    # repo root as well: a relative ``PYTHONPATH`` resolves the tree from the
    # repo root and stops resolving once the child runs from a foreign cwd,
    # whereas a genuinely misdirected install resolves another copy in both
    # places. Only the first may be tolerated, because the code under test is
    # still this tree; the second is a real failure and must be reported, not
    # skipped. The probe uses ``sys.executable``, the interpreter whose script
    # directory ``SCRIPTS_DIR`` already names, so it asks the same install the
    # console script will.
    tree = (Path(__file__).resolve().parents[1] / "src" / "continuum").resolve()
    from_root = _imported_continuum(Path(__file__).resolve().parents[1], env)
    from_child = _imported_continuum(foreign, env)
    if from_child is None or from_child != tree:
        if from_root == tree:
            pytest.skip(
                "a relative PYTHONPATH stops resolving from the foreign cwd this test "
                f"uses, so the child would import {from_child} instead of {tree}; run "
                "the suite with an absolute PYTHONPATH or install this tree"
            )
        pytest.fail(
            f"the spawned entry point imports {from_child}, not this checkout ({tree}), "
            "and the same is true from the repo root: this environment does not use the "
            "tree under test, so the install has to be repaired before this test can "
            "mean anything"
        )

    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=foreign,
        env=env,
        text=True,
        bufsize=1,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None

        def request(payload: dict[str, Any]) -> dict[str, Any]:
            proc.stdin.write(json.dumps(payload) + "\n")  # type: ignore[union-attr]
            proc.stdin.flush()  # type: ignore[union-attr]
            line = proc.stdout.readline()  # type: ignore[union-attr]
            assert line, "server closed the connection before answering"
            return json.loads(line)

        reply = request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "install-test", "version": "0"},
                },
            }
        )
        assert reply["result"]["serverInfo"]["name"] == "continuum-mcp"
        proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        proc.stdin.flush()
        listed = request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = [tool["name"] for tool in listed["result"]["tools"]]
        assert len(tools) == TOOL_COUNT, tools
    finally:
        if proc.stdin:
            proc.stdin.close()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# --------------------------------------------------------------------------- #
# every host profile, end to end (issue #1597)
# --------------------------------------------------------------------------- #

from continuum.mcp import configfmt  # noqa: E402

#: Formats whose parser is an optional dependency, so a run without one
#: reports the profile as unsupported instead of failing on an ImportError.
_FORMAT_AVAILABLE = {
    "json": True,
    "toml": importlib.util.find_spec("tomli_w") is not None,
    "yaml": importlib.util.find_spec("yaml") is not None,
}

#: An unrelated key each host's file already carried before we touched it. It
#: is the canary for the one property a per-host test has to prove: that
#: nothing outside the managed entry moves.
_UNRELATED = {"unrelatedSetting": {"keepMe": True}, "numStartups": 41}


def _settings_for(host: str, scope: str) -> Path:
    """The path the CLI will resolve for ``host`` and ``scope``.

    Mirrors ``cli.main._mcp_settings_path`` on purpose. That function does not
    expanduser the project scope, so a profile whose project file is not
    repo-relative resolves differently, and the test has to see the same path
    the command does rather than the one the profile suggests.
    """
    profile = mcp_install.HOST_PROFILES[host]
    if scope == "project":
        return Path(profile["project_settings"])
    return Path(profile["user_settings"]).expanduser()


def _scope_for(host: str) -> str:
    """The scope that means something for ``host``.

    A host with no project-level file cannot have one registered, so those
    profiles are exercised through the scope they do document.
    """
    return (
        "project"
        if not mcp_install.HOST_PROFILES[host]["project_settings"].startswith("~")
        else "user"
    )


def _read(host: str, path: Path) -> dict[str, Any]:
    return configfmt.read_document(mcp_install.host_format(host), path)


@pytest.mark.parametrize("host", sorted(mcp_install.HOST_PROFILES))
def test_every_host_installs_reads_back_reinstalls_and_removes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """The whole cycle, against the file the CLI itself picks.

    Install, read back what actually landed, install again and prove nothing
    duplicated, then remove and prove only our entry went. Every host in the
    table goes through the same code path with only its profile differing,
    which is what makes "adding a host is one dict entry" a checked claim
    rather than a docstring.
    """
    if not _FORMAT_AVAILABLE[mcp_install.host_format(host)]:
        pytest.skip(
            f"{host} writes {mcp_install.host_format(host)}, whose parser is an optional extra"
        )

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    scope = _scope_for(host)
    settings = _settings_for(host, scope)
    shape = mcp_install.host_shape(host)

    # Seed the file the way the host would have left it, so the canary key has
    # something to survive.
    settings.parent.mkdir(parents=True, exist_ok=True)
    configfmt.write_document(mcp_install.host_format(host), settings, dict(_UNRELATED))

    code, out, err = run("--json", "mcp", "install", "--host", host, "--scope", scope)
    assert code == ExitCode.OK, err
    assert json.loads(out)["status"] == "installed"

    written = _read(host, settings)
    entry = shape.find(written, scope, tmp_path, "continuum-mcp")
    assert entry is not None, (host, sorted(written))
    assert shape.argv_of(entry) == [*json.loads(out)["command"], "--db", json.loads(out)["db"]]
    assert entry[shape.env_key] == {
        "CONTINUUM_MCP_MUTATING_CLIENTS": mcp_install.HOST_PROFILES[host]["mutating_clients"]
    }
    assert _UNRELATED.items() <= written.items(), (host, sorted(written))

    # Reinstall: the same command twice must be a no-op, not a second entry.
    code, out, err = run("--json", "mcp", "install", "--host", host, "--scope", scope)
    assert code == ExitCode.OK, err
    assert json.loads(out)["status"] == "present"

    after = _read(host, settings)
    container = shape.container_at(after, scope, tmp_path, create=False)[1]
    entries = [container] if shape.container == "dict" else container
    assert len(entries) == 1, (host, entries)
    assert after == written, host

    code, out, err = run("--json", "mcp", "remove", "--host", host, "--scope", scope)
    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is True

    gone = _read(host, settings)
    assert shape.find(gone, scope, tmp_path, "continuum-mcp") is None, host
    assert _UNRELATED.items() <= gone.items(), (host, sorted(gone))
    # A list-shaped host keeps its now-empty container, because an empty list
    # is how Continue's own docs show an agent with no servers. Anything else
    # has to come back to exactly what was there before.
    if shape.container == "dict":
        assert gone == _UNRELATED, host
    else:
        assert gone["mcpServers"] == [], (host, gone)


@pytest.mark.parametrize("host", sorted(mcp_install.HOST_PROFILES))
def test_removing_twice_is_a_quiet_noop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """The command is documented as safe to run unconditionally.

    A second remove has to report nothing to fix rather than an error a setup
    script has to guard for, on every host and not only the JSON ones.
    """
    if not _FORMAT_AVAILABLE[mcp_install.host_format(host)]:
        pytest.skip(
            f"{host} writes {mcp_install.host_format(host)}, whose parser is an optional extra"
        )

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    scope = _scope_for(host)

    code, out, err = run("--json", "mcp", "install", "--host", host, "--scope", scope)
    assert code == ExitCode.OK, err

    code, out, err = run("--json", "mcp", "remove", "--host", host, "--scope", scope)
    assert code == ExitCode.OK, err
    code, out, err = run("--json", "mcp", "remove", "--host", host, "--scope", scope)
    assert code == ExitCode.OK, err
    assert json.loads(out)["removed"] is False


@pytest.mark.parametrize("host", sorted(mcp_install.HOST_PROFILES))
def test_no_host_writes_outside_the_file_it_was_pointed_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """One host's install creates exactly one file, and no stray ``~`` tree.

    ``--scope project`` is the one path the CLI does not expanduser, so a
    profile whose project file is written with a leading tilde would quietly
    create a directory literally named ``~`` inside the user's repository.
    """
    if not _FORMAT_AVAILABLE[mcp_install.host_format(host)]:
        pytest.skip(
            f"{host} writes {mcp_install.host_format(host)}, whose parser is an optional extra"
        )

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)

    code, _, err = run("--json", "mcp", "install", "--host", host, "--scope", "project")
    assert code == ExitCode.OK, err

    created = sorted(p.relative_to(project).as_posix() for p in project.rglob("*") if p.is_file())
    assert len(created) == 1, (host, created)
    assert "~" not in created[0], (host, created)
    assert not created[0].endswith(".db"), (host, created)


#: The tree this suite ships in, so the guard below reads the committed copy.
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _tracked_paths() -> set[str] | None:
    """What git tracks at the repository root, or ``None`` off a checkout.

    ``git ls-files`` rather than a directory walk: a file can sit on disk and
    be ignored, and it is the committed copy every other clone receives.
    """
    try:
        proc = subprocess.run(["git", "ls-files"], cwd=_REPO_ROOT, capture_output=True, text=True)
    except FileNotFoundError:
        # No git on PATH: ``subprocess`` raises instead of exiting non-zero,
        # so this is the skip path, not a crash (#1803).
        return None
    if proc.returncode != 0:
        return None
    return set(proc.stdout.split())


def test_tracked_paths_returns_none_when_git_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """_tracked_paths returns None instead of raising when git is missing (#1803)."""

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        """Simulate missing git executable by raising FileNotFoundError."""
        raise FileNotFoundError(2, "No such file or directory: 'git'")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert _tracked_paths() is None


@pytest.mark.parametrize("host", sorted(mcp_install.HOST_PROFILES))
def test_no_baked_host_registration_is_committed(host: str) -> None:
    """A project-scope registration is baked for one machine, so it is never committed.

    ``--scope project`` writes the file ``HOST_PROFILES`` names, with an
    absolute command and an absolute ``--db`` resolved by
    :func:`continuum.mcp.install.resolve_command` on the machine that ran the
    install. Committed, that registration points every other clone at a binary
    that does not exist there, which is the ``CONNECTION_CLOSED`` shape
    ``docs/api/mcp.md`` documents, and it is why ``continuum doctor`` reported
    this repository itself as ``stale`` (`.continue/config.yaml` in #1618).
    ``.mcp.json`` is the one tracked registration and it is a path expression
    the host expands rather than a resolved path, so it is not subject to this.
    """
    tracked = _tracked_paths()
    if tracked is None:
        pytest.skip("not a git checkout, so the committed tree cannot be read")

    project_file = mcp_install.HOST_PROFILES[host]["project_settings"]
    if project_file == ".mcp.json":
        pytest.skip(f"{host} shares the tracked, host-expanded .mcp.json")

    assert project_file not in tracked, (
        f"{host}'s project registration {project_file} is committed with a "
        "baked absolute command; run `continuum mcp remove --host "
        f"{host} --scope project`, and the file is gitignored"
    )


def test_the_host_help_names_every_host_the_choices_accept() -> None:
    """The help sentence and the choices line cannot drift apart (#1765).

    A reader who checks ``continuum mcp install --help`` learns which hosts are
    supported from the prose sentence, so a sentence naming a subset next to a
    choices line naming the rest teaches the wrong answer next to the right
    one. The sentence is derived from the same profile table the choices come
    from, and this test is what keeps the derivation honest.
    """
    from continuum.cli.main import build_parser

    top = build_parser()._subparsers._group_actions[0].choices
    install = top["mcp"]._subparsers._group_actions[0].choices["install"]

    host_help = next(
        action.help for action in install._actions if action.option_strings == ["--host"]
    )
    for host in mcp_install.HOST_PROFILES:
        assert host in (host_help or ""), f"--host help omits {host}, which the parser accepts"


# --------------------------------------------------------------------------- #
# VS Code's settings path, per platform (issue #1604)
# --------------------------------------------------------------------------- #


def _rebind_vscode_profile(monkeypatch: pytest.MonkeyPatch, *, home: Path) -> Path:
    """Point the vscode profile at a sandboxed home, and return it.

    ``HOST_PROFILES`` binds its vscode paths at import, from whatever
    environment imported it, so patching the variables alone is too late: the
    profile still holds the real machine's path. Rebinding the two entries in
    place is what makes the sandboxed values the ones the CLI resolves, and
    ``setitem`` restores the real ones afterwards. ``HOME`` and ``USERPROFILE``
    are both set because ``expanduser`` reads the one the running platform
    honours, and this helper has to work under both.
    """
    appdata = home / "AppData" / "Roaming"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(appdata))
    for key in ("local_settings", "user_settings"):
        monkeypatch.setitem(
            mcp_install.HOST_PROFILES["vscode"], key, mcp_install._vscode_user_settings()
        )
    return home


def test_the_vscode_settings_path_follows_the_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The three paths VS Code's documentation names, one per platform.

    One macOS path for every platform was issue #1604: on Windows and Linux the
    registration was written into a file no VS Code reads. Each expectation
    here is the documented location for its platform, resolved under a
    sandboxed home so the real profile never enters the comparison. On a
    machine running one platform the others are still checked, because the
    point is that the answer is not this machine's.
    """
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(appdata))

    assert mcp_install._vscode_user_settings(platform="win32") == str(
        appdata / "Code" / "User" / "settings.json"
    )
    assert (
        mcp_install._vscode_user_settings(platform="darwin")
        == "~/Library/Application Support/Code/User/settings.json"
    )
    assert (
        mcp_install._vscode_user_settings(platform="linux") == "~/.config/Code/User/settings.json"
    )

    # XDG_CONFIG_HOME is ignored on purpose: VS Code hardcodes ~/.config
    # (upstream microsoft/vscode#38476), so honouring the variable would write
    # where VS Code does not read, which is the bug this guards against.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "elsewhere"))
    assert (
        mcp_install._vscode_user_settings(platform="linux") == "~/.config/Code/User/settings.json"
    )

    # With APPDATA at its standard roaming directory under the profile home, the
    # answer stays `~`-relative rather than absolute: `agents/diagnose.py` weaves
    # a caller's `home` override into `~`-prefixed paths only, so an absolute
    # binding would send the doctor to the developer's real %APPDATA% instead of
    # the sandbox a scan passes.
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    assert (
        mcp_install._vscode_user_settings(platform="win32")
        == "~/AppData/Roaming/Code/User/settings.json"
    )

    # A session without APPDATA (a service account, a hardened shell) still
    # names the roaming directory, from the profile home rather than a guess,
    # and keeps the `~`-relative form for the same reason.
    monkeypatch.delenv("APPDATA")
    assert Path(mcp_install._vscode_user_settings(platform="win32")).expanduser() == (
        home / "AppData" / "Roaming" / "Code" / "User" / "settings.json"
    )

    # An environment that cannot resolve a profile home at all must not crash:
    # HOST_PROFILES binds this function at import, and 3.13's Path.home()
    # raises there (a subprocess whose environment carries no USERPROFILE, the
    # case test_agents_cli.py::test_help_lists_both_new_commands runs). The
    # answer stays `~`-relative so each consumer's expanduser resolves it.
    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(mcp_install.Path, "home", no_home)
    assert (
        mcp_install._vscode_user_settings(platform="win32")
        == "~/AppData/Roaming/Code/User/settings.json"
    )
    # APPDATA, being absolute already, still wins when it is genuinely set.
    monkeypatch.setenv("APPDATA", str(tmp_path / "redirected"))
    assert mcp_install._vscode_user_settings(platform="win32") == str(
        tmp_path / "redirected" / "Code" / "User" / "settings.json"
    )


def test_vscode_install_lands_where_this_platforms_vs_code_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The acceptance case (issue #1604): the file written is the file VS Code opens.

    The install command used to write a macOS-only path on every platform,
    growing a ``Library/Application Support/Code/User`` tree under the user's
    profile on Windows and Linux while reporting ``status: installed``. The
    registration now lands in the settings file the running VS Code actually
    reads, and that tree is not created on platforms that do not use it.
    """
    home = _rebind_vscode_profile(monkeypatch, home=tmp_path / "home")

    code, out, err = run("--json", "mcp", "install", "--host", "vscode", "--scope", "user")
    assert code == ExitCode.OK, err

    expected = Path(mcp_install.HOST_PROFILES["vscode"]["user_settings"]).expanduser()
    settings = Path(json.loads(out)["settings"])
    assert settings == expected, (settings, expected)
    assert settings.is_file()
    entry = json.loads(settings.read_text(encoding="utf-8"))["mcpServers"]["continuum-mcp"]
    assert Path(entry["command"]).is_absolute()

    # The default (local) scope is the same file, for the reason the profile
    # records: VS Code has no per-project user settings file to point at. The
    # file is removed first, so the default-scope call has to write the
    # registration itself: a branch that only reported the path while writing
    # nothing would pass a mere exit-code and path check.
    settings.unlink()
    monkeypatch.chdir(tmp_path)
    code, out, err = run("--json", "mcp", "install", "--host", "vscode")
    assert code == ExitCode.OK, err
    assert Path(json.loads(out)["settings"]) == expected
    assert settings.is_file(), (
        "the default scope must write the registration, not just name its file"
    )
    entry = json.loads(settings.read_text(encoding="utf-8"))["mcpServers"]["continuum-mcp"]
    assert Path(entry["command"]).is_absolute()

    if sys.platform != "darwin":
        assert not (home / "Library").exists(), (
            "a non-macOS platform must not grow a macOS settings tree"
        )
