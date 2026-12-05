"""Who may change a run through MCP.

The property under test: **an unlisted caller cannot mutate state, and a
rejected call writes nothing.** Read-only tools stay open to everyone, because
asking "is this safe to resume?" should never require permission.

This is authorization by declared identity, not authentication. ``clientInfo``
is asserted by the client at handshake and never verified, so these tests prove
that honestly-named agents are kept apart, not that a hostile one is stopped.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from continuum.mcp.authz import (
    ALIASES_ENV_VAR,
    ALLOW_ANY_CLIENT,
    ALLOW_ANY_CLIENT_ENV_VAR,
    AUTH_ENV_VAR,
    CLIENT_TOKENS_ENV_VAR,
    CONFIRM_ENV_VAR,
    POLICY_ENV_VAR,
    POLICY_ENV_VAR_ALIAS,
    POLICY_FILENAME,
    AuthorizationPolicy,
    AuthPolicy,
    ConfirmPolicy,
    NotAuthenticated,
    NotAuthorized,
    UnknownCaller,
    _extract_auth_token,
    _parse_client_tokens,
    caller_name,
    load_auth,
    load_client_policy,
    load_confirm,
    load_policy,
    token_from,
)
from continuum.mcp.server import build_server
from continuum.storage import SQLiteStorage
from tests.mcp_helpers import fake_context

ALLOWED = "trusted-agent"
STRANGER = "some-other-agent"


@pytest.fixture(autouse=True)
def _no_confirm_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stray CONTINUUM_MCP_CONFIRM_TOKEN must not flip any test here."""
    monkeypatch.delenv(CONFIRM_ENV_VAR, raising=False)


#: Each mutating tool with arguments valid for its own schema. Sending
#: malformed arguments would trip pydantic validation *before* the guard runs,
#: so the test would pass for the wrong reason.
MUTATING_CALLS: dict[str, dict[str, Any]] = {
    "continuum_record_progress": {"run_id": "run_1", "completed": 1},
    "continuum_checkpoint": {"run_id": "run_1"},
    "continuum_intercept_action": {"run_id": "run_1", "action_type": "x.do"},
    "continuum_complete_action": {"run_id": "run_1", "action_key": "k"},
    "continuum_fail_action": {"run_id": "run_1", "action_key": "k", "error": "boom"},
    "continuum_reconcile_action": {
        "run_id": "run_1",
        "action_key": "k",
        "occurred": True,
    },
    "continuum_compensate_action": {"run_id": "run_1", "action_key": "k"},
    "continuum_confirm": {"run_id": "run_1"},
    "continuum_complete_run": {"run_id": "run_1"},
    "continuum_record_summary": {
        "run_id": "run_1",
        "plan_stack": ["step"],
    },
    "continuum_record_plan": {
        "run_id": "run_1",
        "plan_id": "plan-1",
        "units": [{"id": "u1", "title": "t", "status": "pending"}],
    },
    "continuum_fork": {"run_id": "run_1", "reason": "branch"},
    "continuum_restore": {"run_id": "run_1", "reason": "revert", "anchor": 0},
    "continuum_rewind": {"run_id": "run_1", "to_checkpoint": "1", "dry_run": True},
    "continuum_amend": {"run_id": "run_1", "operation": "remove", "target_event_id": "ev_1"},
}
MUTATING = list(MUTATING_CALLS)
READ_ONLY = [
    "continuum_validate",
    "continuum_resume",
    "continuum_list_actions",
    "continuum_assess_recovery",
    "continuum_recovery_advisory",
]


@pytest.fixture
def store() -> Iterator[SQLiteStorage]:
    storage = SQLiteStorage(":memory:")
    yield storage
    storage.close()


@pytest.fixture
def server(store: SQLiteStorage) -> Any:
    srv, _ = build_server(storage=store, policy=AuthorizationPolicy([ALLOWED]))
    return srv


async def seed(server: Any) -> None:
    await server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 1, "total": 10, "goal": "g"},
        context=fake_context(ALLOWED),
    )


# --- the policy object ------------------------------------------------------ #


def test_an_empty_policy_permits_nobody() -> None:
    policy = AuthorizationPolicy()
    assert policy.denies_everything
    assert not policy.permits(ALLOWED)
    assert not policy.permits(None)


def test_a_listed_caller_is_permitted() -> None:
    policy = AuthorizationPolicy([ALLOWED])
    assert policy.permits(ALLOWED)
    assert not policy.permits(STRANGER)


def test_require_raises_for_a_stranger() -> None:
    with pytest.raises(NotAuthorized, match="not permitted"):
        AuthorizationPolicy([ALLOWED]).require(STRANGER, "continuum_checkpoint")


def test_require_distinguishes_an_unidentified_connection() -> None:
    """ "Who are you?" and "you may not" are different problems."""
    with pytest.raises(UnknownCaller, match="did not identify itself"):
        AuthorizationPolicy([ALLOWED]).require(None, "continuum_checkpoint")


def test_the_refusal_explains_how_to_fix_it() -> None:
    with pytest.raises(NotAuthorized) as excinfo:
        AuthorizationPolicy([ALLOWED]).require(STRANGER, "continuum_checkpoint")
    message = str(excinfo.value)
    # Points at the preferred variable name, not merely a working one.
    assert POLICY_ENV_VAR_ALIAS in message
    assert POLICY_FILENAME in message
    assert "Read-only tools remain available" in message
    assert ALLOWED in message  # who *is* permitted


def test_blank_names_are_ignored_not_treated_as_a_grant() -> None:
    policy = AuthorizationPolicy(["", "  ", ALLOWED])
    assert policy.allowed == frozenset({ALLOWED})
    assert not policy.permits("")
    assert not policy.permits("   ")


def test_a_caller_name_folds_to_the_grant_it_is_written_as() -> None:
    """One spelling of a client name is one identity (#1598).

    Clients do not agree with each other -- or with themselves across releases
    -- on capitalisation, so the allowlist compares folded names. Before the
    fold the token map accepted a name the allowlist refused and vice versa,
    and the caller's only symptom was a refusal blaming an unregistered name.
    """
    policy = AuthorizationPolicy(["Cursor"])
    assert policy.permits("Cursor")
    assert policy.permits("cursor")
    assert policy.permits("CURSOR")
    assert policy.permits(" Cursor ")  # trailing space in a config is not a client
    assert not policy.permits("vscode")
    # A stranger is still a stranger folded or not.
    assert AuthorizationPolicy([ALLOWED]).permits(ALLOWED.upper())
    assert not AuthorizationPolicy(["cursor"]).permits("vscode")


def test_require_folds_the_caller_before_checking_the_allowlist() -> None:
    # `permits` and `require` are the two entry points; both must fold, or the
    # refusal path would answer a different identity than the boolean one.
    AuthorizationPolicy(["Cursor"]).require("cursor", "continuum_checkpoint")
    with pytest.raises(NotAuthorized, match="not permitted"):
        AuthorizationPolicy(["Cursor"]).require("Vscode", "continuum_checkpoint")


def test_the_allowlist_folds_unicode_not_just_ascii() -> None:
    # `str.lower` is not the fold: "Straße".lower() == "straße" while
    # "STRASSE".lower() == "strasse", so a lower-only comparison would keep the
    # two spellings apart. casefold maps both to "strasse".
    assert AuthorizationPolicy(["Straße"]).permits("STRASSE")
    assert AuthorizationPolicy(["STRASSE"]).permits("straße")
    assert not AuthorizationPolicy(["Straße"]).permits("strass")


# --- the names real hosts send (issue #1595) -------------------------------- #
#
# `continuum mcp install --host cursor` bakes
# CONTINUUM_MCP_MUTATING_CLIENTS=cursor. Probed against the live server, the
# clientInfo.name it actually presented was one of the four rows in
# OBSERVED_NAMES, and on an exact-match allowlist the three that were not the
# baked string silently lost 10 of the 13 MCP tools. No error at install time,
# no diagnostic, the agent looked connected, and the loss only surfaced at the
# first thing the agent tried to write.

INSTALL_BAKED = "cursor"

OBSERVED_NAMES = ("cursor", "cursor-vscode", "Cursor", "visual-studio-code")

#: One host profile declaring every name that client is known to send.
DECLARED_ALIASES = f"{INSTALL_BAKED}:cursor-vscode,Cursor,visual-studio-code"


def test_the_baked_name_is_still_an_exact_match() -> None:
    """The row of the probe that already worked must keep working."""
    assert AuthorizationPolicy([INSTALL_BAKED]).permits(INSTALL_BAKED)


def test_a_case_variant_is_the_same_client() -> None:
    """Cursor and cursor are one client, and both are granted.

    A host is free to capitalise its own product name, and a comparison that
    calls ``Cursor`` a stranger to ``cursor`` has isolated nothing.
    """
    policy = AuthorizationPolicy([INSTALL_BAKED])
    assert policy.permits("Cursor")
    assert policy.permits("CURSOR")
    # Padding is stripped rather than turned into a second identity.
    assert policy.permits("  Cursor  ")


@pytest.mark.parametrize("observed", OBSERVED_NAMES)
def test_the_probe_does_not_degrade_silently(observed: str) -> None:
    """The four-row probe, as a regression test.

    Every name the host was observed sending is honoured once the host profile
    declares them. Three of the four were not the baked string, so before the
    fix each of them connected successfully with only 3 of 13 tools.
    """
    policy = AuthorizationPolicy([INSTALL_BAKED], aliases=[DECLARED_ALIASES])
    assert policy.permits(observed), observed


def test_a_configured_alias_is_honoured() -> None:
    policy = AuthorizationPolicy([INSTALL_BAKED], aliases=[f"{INSTALL_BAKED}:cursor-vscode"])
    assert policy.permits("cursor-vscode")
    assert policy.permits("CURSOR-VSCODE")
    assert policy.aliases == frozenset({"cursor-vscode"})


def test_the_alias_env_var_honours_every_declared_name(tmp_path: Path) -> None:
    policy = load_policy(
        root=tmp_path,
        env={POLICY_ENV_VAR_ALIAS: INSTALL_BAKED, ALIASES_ENV_VAR: DECLARED_ALIASES},
    )
    assert policy.source == POLICY_ENV_VAR_ALIAS
    for observed in OBSERVED_NAMES:
        assert policy.permits(observed), observed


def test_aliases_resolve_from_the_policy_file(tmp_path: Path) -> None:
    path = tmp_path / POLICY_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"allow": [INSTALL_BAKED], "aliases": DECLARED_ALIASES}))
    policy = load_policy(root=tmp_path, env={})
    for observed in OBSERVED_NAMES:
        assert policy.permits(observed), observed


@pytest.mark.parametrize(
    "entry",
    ["cursor=cursor-vscode", "cursor=cursor", "=cursor", "cursor="],
)
def test_inline_alias_syntax_in_the_allowlist_is_refused(entry: str) -> None:
    """``cursor=cursor-vscode`` is not an alias, it is a client named that.

    The allowlist is split on commas and whitespace, so an inline alias would
    be shredded into standalone entries and the operator's intent applied,
    misread, with nothing to say so. The form is ``canonical:alias`` in a
    separate variable, and the refusal says so.
    """
    with pytest.raises(ValueError) as excinfo:
        AuthorizationPolicy([entry])
    message = str(excinfo.value)
    assert ALIASES_ENV_VAR in message
    assert "<canonical>:<alias>" in message


def test_inline_alias_syntax_from_the_env_var_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=ALIASES_ENV_VAR):
        load_policy(root=tmp_path, env={POLICY_ENV_VAR_ALIAS: "cursor=cursor-vscode"})


def test_the_wildcard_is_never_a_default(tmp_path: Path) -> None:
    policy = load_policy(root=tmp_path, env={})
    assert policy.denies_everything
    assert not policy.allow_any
    assert not policy.permits("a-client-nobody-has-seen")


def test_the_wildcard_env_var_permits_every_named_client(tmp_path: Path) -> None:
    policy = load_policy(root=tmp_path, env={ALLOW_ANY_CLIENT_ENV_VAR: "1"})
    assert policy.allow_any
    assert policy.source == ALLOW_ANY_CLIENT_ENV_VAR
    assert policy.permits("a-client-nobody-has-seen")
    assert not policy.denies_everything


@pytest.mark.parametrize(
    "value", ["0", "false", "no", "off", "FALSE", "Off", "no thanks", "  ", "maybe"]
)
def test_the_wildcard_env_var_is_not_set_by_a_negative_spelling(tmp_path: Path, value: str) -> None:
    """Writing the variable off must not switch the wildcard on.

    It used to be read as presence, so ``CONTINUUM_MCP_ALLOW_ANY_CLIENT=0``
    authorized every named client to mutate, which is the exact opposite of
    what the operator wrote and the opposite of what this variable is for. With
    no allowlist beside it the safe answer and the dangerous one differed only
    by a character, and the dangerous one was what shipped.

    The result here is the default deny, not an error: a value that is not an
    opt-in is a value that is not set, so the policy falls through to whatever
    the rest of the environment and the policy file say.
    """

    policy = load_policy(root=tmp_path, env={ALLOW_ANY_CLIENT_ENV_VAR: value})

    assert not policy.allow_any, f"{value!r} read as an opt-in"
    assert policy.source == "default (deny)"
    assert not policy.permits("a-client-nobody-has-seen")
    assert policy.denies_everything


@pytest.mark.parametrize("value", ["*", "1", "true", "yes", "on", "TRUE", " on "])
def test_the_wildcard_env_var_still_honours_every_affirmative_spelling(
    tmp_path: Path, value: str
) -> None:
    """Closing the negative case must not close the positive one.

    The docs recommend ``*`` and the tests have always asserted ``1`` and
    ``yes``, so all three keep working, along with the other spellings an
    operator would reach for.
    """

    policy = load_policy(root=tmp_path, env={ALLOW_ANY_CLIENT_ENV_VAR: value})

    assert policy.allow_any, f"{value!r} stopped being an opt-in"
    assert policy.source == ALLOW_ANY_CLIENT_ENV_VAR


def test_the_wildcard_env_var_is_read_as_not_set_when_absent(tmp_path: Path) -> None:
    """Absence, and only absence, is the same as writing it off."""

    policy = load_policy(root=tmp_path, env={})
    assert not policy.allow_any
    assert policy.denies_everything


def test_a_negative_spelling_still_defers_to_the_allowlist_beside_it(
    tmp_path: Path,
) -> None:
    """Not opting in is not opting out of everything.

    The negative spelling drops the wildcard and the ordinary allowlist
    variables still apply, so an operator who set ``=false`` alongside a
    real allowlist gets the allowlist rather than a lockout.
    """

    policy = load_policy(
        root=tmp_path,
        env={ALLOW_ANY_CLIENT_ENV_VAR: "0", POLICY_ENV_VAR: "cursor"},
    )

    assert not policy.allow_any
    assert policy.permits("cursor")
    assert not policy.permits("anything-else")


def test_the_wildcard_grants_names_not_the_absence_of_one(tmp_path: Path) -> None:
    """It waives the comparison; it does not make an unidentified caller a grant."""
    policy = load_policy(root=tmp_path, env={ALLOW_ANY_CLIENT_ENV_VAR: "yes"})
    assert not policy.permits(None)
    assert not policy.permits("")
    assert not policy.permits("   ")


def test_the_wildcard_token_in_the_allowlist_permits_every_named_client() -> None:
    policy = AuthorizationPolicy([ALLOW_ANY_CLIENT])
    assert policy.allow_any
    assert policy.allowed == frozenset()
    assert not policy.denies_everything
    assert policy.permits("anything-at-all")


def test_an_explicit_allowlist_narrows_the_wildcard_env_var(tmp_path: Path) -> None:
    """Precedence is unchanged: the argument beats every environment variable."""
    policy = load_policy([INSTALL_BAKED], root=tmp_path, env={ALLOW_ANY_CLIENT_ENV_VAR: "1"})
    assert not policy.allow_any
    assert policy.permits(INSTALL_BAKED)
    assert not policy.permits("someone-else")


def test_a_caller_cannot_declare_itself_the_wildcard() -> None:
    """The token is configuration, not a claim."""
    policy = AuthorizationPolicy([INSTALL_BAKED], aliases=[DECLARED_ALIASES])
    assert not policy.permits(ALLOW_ANY_CLIENT)
    assert not policy.permits("*:*")


def test_a_wildcard_alias_is_rejected() -> None:
    """``cursor:*`` would turn one client's grant into every client's grant."""
    with pytest.raises(ValueError, match=ALLOW_ANY_CLIENT_ENV_VAR):
        AuthorizationPolicy([INSTALL_BAKED], aliases=[f"{INSTALL_BAKED}:{ALLOW_ANY_CLIENT}"])


def test_the_refusal_names_what_was_observed_and_how_to_fix_it() -> None:
    """The part the operator cannot work out alone.

    The registration they wrote and the clientInfo.name the host sent can
    disagree for reasons no configuration file records. Quoting the observed
    name back turns a silent loss of tools into a one-line fix.
    """
    policy = AuthorizationPolicy([INSTALL_BAKED], aliases=["cursor:cursor-vscode"])
    with pytest.raises(NotAuthorized) as excinfo:
        policy.require("visual-studio-code", "continuum_checkpoint")
    message = str(excinfo.value)
    assert "'visual-studio-code'" in message  # the observed name, quoted
    assert INSTALL_BAKED in message  # the accepted names
    assert "cursor-vscode" in message  # including the declared aliases
    assert POLICY_ENV_VAR_ALIAS in message  # the exact variable to set
    assert POLICY_FILENAME in message  # or the file to edit
    assert ALIASES_ENV_VAR in message  # how to declare a second name
    # The advertised alias form is the colon form, not an inline '='.
    assert "<canonical>:<alias>" in message
    assert "canonical=" not in message
    assert "Read-only tools remain available" in message


def test_an_unidentified_connection_still_gets_a_remedy() -> None:
    with pytest.raises(UnknownCaller) as excinfo:
        AuthorizationPolicy([INSTALL_BAKED]).require(None, "continuum_checkpoint")
    message = str(excinfo.value)
    assert POLICY_ENV_VAR_ALIAS in message
    assert POLICY_FILENAME in message
    assert "Read-only tools remain available" in message


#: Characters either side of a real name, and the alias syntax itself. None of
#: these may reach a grant that the declared names did not.
NEAR_MISSES = (
    "cur",
    "curs",
    "cursors",
    "cursorx",
    "x-cursor",
    "my-cursor-impersonator",
    "cursor-vs",
    "cursor-vscode-extra",
    "visual-studio",
    "cursor:cursor-vscode",
    "cursor,cursor-vscode",
    "*",
    "**",
    "*cursor",
    "cursor*",
    "ANY",
    "all",
)


@pytest.mark.parametrize("near_miss", NEAR_MISSES)
def test_near_miss_names_are_refused(near_miss: str) -> None:
    """No prefix, suffix or substring rule, with or without declared aliases.

    ``cur`` and ``cursors`` are refused because nothing about them is a
    spelling of ``cursor``. A rule accepting either would hand the grant to
    anyone who typed the right characters, which is why there is no such rule:
    a second name is a declared alias or it is a refusal, never an inference.
    """
    policy = AuthorizationPolicy([INSTALL_BAKED], aliases=[DECLARED_ALIASES])
    assert not policy.permits(near_miss), near_miss


@pytest.mark.parametrize("observed", ("cursor-vscode", "visual-studio-code"))
def test_an_undeclared_variant_is_refused_by_name_not_by_guesswork(observed: str) -> None:
    """No declaration, no grant: the alias set is the only way in.

    Tolerance for naming variants must not become tolerance for naming
    anything. These two names are real, and they are still strangers until a
    host profile says which client sends them.
    """
    policy = AuthorizationPolicy([INSTALL_BAKED])
    assert not policy.permits(observed)
    with pytest.raises(NotAuthorized) as excinfo:
        policy.require(observed, "continuum_record_progress")
    message = str(excinfo.value)
    assert repr(observed) in message  # what was actually seen
    assert INSTALL_BAKED in message  # what is accepted
    assert POLICY_ENV_VAR_ALIAS in message  # the exact variable to set


def test_the_empty_allowlist_still_refuses_everyone() -> None:
    """The refuse-all default is untouched by everything above."""
    policy = AuthorizationPolicy()
    assert policy.denies_everything
    assert not policy.allow_any
    for name in (INSTALL_BAKED, *OBSERVED_NAMES, *NEAR_MISSES):
        assert not policy.permits(name), name


def test_an_alias_is_not_a_client_in_its_own_right() -> None:
    """Declaring the alias does not replace the canonical grant.

    ``aliases`` says "this identity also answers to that", so a server that
    allows nobody has nothing for an alias to attach to.
    """
    policy = AuthorizationPolicy(aliases=[DECLARED_ALIASES])
    assert policy.denies_everything
    assert not policy.permits("cursor-vscode")
    assert not policy.permits(INSTALL_BAKED)


def test_an_alias_whose_canonical_is_not_allowed_grants_nothing() -> None:
    """The obvious way in: allow something else, declare cursor's aliases."""
    policy = AuthorizationPolicy(["gemini-cli"], aliases=[DECLARED_ALIASES])
    assert policy.aliases == frozenset()
    assert not policy.permits("cursor-vscode")
    assert not policy.permits(INSTALL_BAKED)


@pytest.mark.parametrize("declaration", ["cursor-vscode", ":cursor-vscode", "cursor:"])
def test_a_malformed_alias_declaration_raises(declaration: str) -> None:
    """A declaration that grants nothing must say so, not pass silently."""
    with pytest.raises(ValueError, match=ALIASES_ENV_VAR):
        AuthorizationPolicy([INSTALL_BAKED], aliases=[declaration])


def test_a_malformed_alias_key_in_the_policy_file_raises(tmp_path: Path) -> None:
    path = tmp_path / POLICY_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"allow": [INSTALL_BAKED], "aliases": {"cursor": "x"}}))
    with pytest.raises(ValueError, match="aliases"):
        load_policy(root=tmp_path, env={})


# --- resolving the policy --------------------------------------------------- #


def test_an_unconfigured_server_denies_every_mutation(tmp_path: Path) -> None:
    policy = load_policy(root=tmp_path, env={})
    assert policy.denies_everything
    assert "deny" in policy.source


def test_the_env_var_grants_access(tmp_path: Path) -> None:
    policy = load_policy(root=tmp_path, env={POLICY_ENV_VAR: "a, b c"})
    assert policy.allowed == frozenset({"a", "b", "c"})
    assert policy.source == POLICY_ENV_VAR


def test_the_alias_env_var_resolves_identically(tmp_path: Path) -> None:
    """CONTINUUM_MCP_MUTATING_CLIENTS is an alias, not a second config source.

    The name is preserved from the closed PR #3, where it read better than
    CONTINUUM_MCP_ALLOW: it says what is being allowed.
    """
    via_alias = load_policy(root=tmp_path, env={POLICY_ENV_VAR_ALIAS: "a, b c"})
    via_primary = load_policy(root=tmp_path, env={POLICY_ENV_VAR: "a, b c"})

    assert via_alias.allowed == via_primary.allowed == frozenset({"a", "b", "c"})
    assert via_alias.source == POLICY_ENV_VAR_ALIAS
    assert via_primary.source == POLICY_ENV_VAR


def test_the_alias_wins_when_both_env_vars_are_set(tmp_path: Path) -> None:
    """Ambiguity has to resolve one way; the more precise name wins.

    Someone who followed PR #3's history reaches for the longer name first,
    and silently preferring the vaguer one would surprise them. `source`
    reports which was used so the choice is never invisible.
    """
    policy = load_policy(
        root=tmp_path,
        env={POLICY_ENV_VAR_ALIAS: ALLOWED, POLICY_ENV_VAR: STRANGER},
    )
    assert policy.permits(ALLOWED)
    assert not policy.permits(STRANGER)
    assert policy.source == POLICY_ENV_VAR_ALIAS


def test_an_empty_alias_falls_through_to_the_primary(tmp_path: Path) -> None:
    """An exported-but-empty variable is not a grant of nothing."""
    policy = load_policy(root=tmp_path, env={POLICY_ENV_VAR_ALIAS: "", POLICY_ENV_VAR: ALLOWED})
    assert policy.permits(ALLOWED)
    assert policy.source == POLICY_ENV_VAR


def test_a_policy_file_grants_access(tmp_path: Path) -> None:
    path = tmp_path / POLICY_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"allow": [ALLOWED]}))
    policy = load_policy(root=tmp_path, env={})
    assert policy.permits(ALLOWED)
    assert str(path) in policy.source


def test_a_policy_file_may_be_a_bare_list(tmp_path: Path) -> None:
    path = tmp_path / POLICY_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([ALLOWED]))
    assert load_policy(root=tmp_path, env={}).permits(ALLOWED)


def test_an_explicit_argument_wins_over_everything(tmp_path: Path) -> None:
    policy = load_policy([STRANGER], root=tmp_path, env={POLICY_ENV_VAR: ALLOWED})
    assert policy.permits(STRANGER)
    assert not policy.permits(ALLOWED)


def test_a_malformed_policy_file_raises_rather_than_guessing(tmp_path: Path) -> None:
    """A file that exists is a statement of intent; ignoring a typo in it
    would either baffle the owner or silently widen access."""
    path = tmp_path / POLICY_FILENAME
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    with pytest.raises(ValueError, match="cannot read MCP policy"):
        load_policy(root=tmp_path, env={})

    path.write_text(json.dumps({"allow": "not-a-list"}))
    with pytest.raises(ValueError, match="must be a list"):
        load_policy(root=tmp_path, env={})


@pytest.mark.parametrize(
    ("payload", "expected_match"),
    [
        ("123", 'must be a list of client names or an object with an "allow" key'),
        ('"string-root"', 'must be a list of client names or an object with an "allow" key'),
        (json.dumps({"allow": [ALLOWED], "aliases": [123]}), "'aliases' must be a list of strings"),
        (
            json.dumps({"allow": [ALLOWED], "aliases": 456}),
            "'aliases' must be a string or a list of strings",
        ),
    ],
)
def test_load_client_policy_schema_validation_refusals(
    tmp_path: Path, payload: str, expected_match: str
) -> None:
    path = tmp_path / POLICY_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(ValueError, match=expected_match):
        load_client_policy(path)


# --- reading the caller's identity ------------------------------------------ #


def test_caller_name_reads_the_handshake() -> None:
    assert caller_name(fake_context(ALLOWED)) == ALLOWED


def test_caller_name_is_none_when_absent() -> None:
    assert caller_name(None) is None
    assert caller_name(fake_context(None)) is None
    assert caller_name(object()) is None


# --- enforcement through the server ----------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", MUTATING)
async def test_a_stranger_cannot_use_any_mutating_tool(server: Any, tool: str) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    # continuum_confirm authenticates before authorizing (CodeRabbit review,
    # PR #206), so a tokenless caller hits its confirmation refusal rather
    # than the allowlist one. Either way the mutation is refused.
    with pytest.raises(ToolError, match="not permitted|CONTINUUM_MCP_CONFIRM_TOKEN"):
        await server.call_tool(tool, MUTATING_CALLS[tool], context=fake_context(STRANGER))


@pytest.mark.asyncio
async def test_an_unidentified_connection_cannot_mutate(server: Any) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="did not identify itself"):
        await server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1},
            context=fake_context(None),
        )


@pytest.mark.asyncio
async def test_an_authorized_caller_succeeds(server: Any, store: SQLiteStorage) -> None:
    result = await server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 3, "total": 10, "goal": "g"},
        context=fake_context(ALLOWED),
    )
    assert json.loads(result.content[0].text)["completed"] == 3
    assert store.get_run("run_1").goal == "g"


@pytest.mark.asyncio
async def test_a_refused_call_writes_nothing(server: Any, store: SQLiteStorage) -> None:
    """The denial must precede the side effect, not follow it."""
    from mcp.server.mcpserver.exceptions import ToolError

    await seed(server)
    before = store.last_sequence("run_1")

    with pytest.raises(ToolError):
        await server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 999},
            context=fake_context(STRANGER),
        )

    assert store.last_sequence("run_1") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", READ_ONLY)
async def test_read_only_tools_stay_open_to_anyone(
    server: Any, store: SQLiteStorage, tool: str
) -> None:
    """Asking "is this safe to resume?" must never require permission.

    A stranger denied read access could not even discover why its writes are
    failing, and the information disclosed (a run's goal and progress) is
    already readable by anyone holding the database file.
    """
    await seed(server)
    result = await server.call_tool(tool, {"run_id": "run_1"}, context=fake_context(STRANGER))
    assert not result.is_error


@pytest.mark.asyncio
async def test_an_unconfigured_server_is_effectively_read_only(
    store: SQLiteStorage,
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    srv, _ = build_server(storage=store, policy=AuthorizationPolicy())

    with pytest.raises(ToolError, match="not permitted|did not identify"):
        await srv.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(ALLOWED),
        )


@pytest.mark.asyncio
async def test_identity_cannot_be_forged_through_tool_arguments(
    server: Any,
) -> None:
    """The name comes from the handshake, not from anything the caller sends.

    Verified against the live transport too: a client calling itself
    "attacker" while passing clientInfo={"name": "claude-code"} in tool
    arguments is still seen as "attacker".
    """
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="not permitted"):
        await server.call_tool(
            "continuum_record_progress",
            {
                "run_id": "run_1",
                "completed": 1,
                "goal": "g",
                "clientInfo": {"name": ALLOWED},
            },
            context=fake_context(STRANGER),
        )


@pytest.mark.asyncio
async def test_both_halves_of_the_handshake_agree_on_a_folded_name(
    store: SQLiteStorage,
) -> None:
    """The allowlist and the per-client token map answer one identity (#1598).

    The reporter's case: a host sending ``Cursor`` while its secret is
    registered under ``cursor`` passed authorization and then failed
    authentication, so the first mutating tool landed and the second was
    refused with a message blaming the name as unregistered. Both halves now
    fold, so both tools land.
    """
    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy(["cursor"]),
        auth=AuthPolicy(tokens={"cursor": "tok-cursor"}),
    )

    for tool, kwargs in (
        ("continuum_record_progress", {"run_id": "r", "completed": 1, "total": 2, "goal": "g"}),
        ("continuum_checkpoint", {"run_id": "r"}),
    ):
        result = await srv.call_tool(
            tool, kwargs, context=fake_context("Cursor", auth_token="tok-cursor")
        )
        assert not result.is_error, f"{tool} was refused for a folded name"

    # Failing closed is untouched: the same caller with a wrong secret is
    # refused, and a caller holding a real secret it never registered is too.
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="registered for this caller"):
        await srv.call_tool(
            "continuum_checkpoint",
            {"run_id": "r"},
            context=fake_context("Cursor", auth_token="tok-other"),
        )
    with pytest.raises(ToolError, match="not registered"):
        await srv.call_tool(
            "continuum_checkpoint",
            {"run_id": "r"},
            context=fake_context("Vscode", auth_token="tok-cursor"),
        )


# --- authentication (issue #1) ---------------------------------------------- #


def test_a_disabled_auth_policy_is_a_no_op() -> None:
    auth = AuthPolicy()
    assert auth.disabled
    # Must not raise, and must not require anything.
    auth.verify(STRANGER, None)
    auth.verify(None, "anything")


def test_a_configured_secret_is_required() -> None:
    auth = AuthPolicy("actual-token-value")
    assert not auth.disabled
    # Correct secret passes.
    auth.verify(ALLOWED, "actual-token-value")
    # Missing, empty, or wrong secret refuses.
    with pytest.raises(NotAuthenticated, match="shared secret") as exc_info:
        auth.verify(ALLOWED, None)
    assert "CONTINUUM_MCP_TOKEN" in str(exc_info.value)
    assert "_meta.authToken" in str(exc_info.value)
    assert "actual-token-value" not in str(exc_info.value)
    with pytest.raises(NotAuthenticated, match="shared secret"):
        auth.verify(ALLOWED, "")
    with pytest.raises(NotAuthenticated, match="shared secret"):
        auth.verify(ALLOWED, "wrong")


def test_auth_fails_closed_when_required_but_unset() -> None:
    """The past mistake (PR #3) was a guard that authorized on ValueError.

    An empty expected secret must refuse, never open the door.
    """
    auth = AuthPolicy("")
    # "" is not a usable secret, so verification refuses rather than passing.
    with pytest.raises(NotAuthenticated):
        auth.verify(ALLOWED, "")


def test_per_client_tokens_map_a_secret_to_a_name() -> None:
    auth = AuthPolicy(tokens={ALLOWED: "a-secret"})
    assert not auth.disabled
    auth.verify(ALLOWED, "a-secret")
    # An unregistered caller is refused even with a plausible token.
    with pytest.raises(NotAuthenticated, match="not registered"):
        auth.verify(STRANGER, "a-secret")
    # A registered caller with the wrong token is refused.
    with pytest.raises(NotAuthenticated, match="registered for this caller") as exc_info:
        auth.verify(ALLOWED, "nope")
    assert "CONTINUUM_MCP_TOKEN" not in str(exc_info.value)
    assert "_meta.authToken" in str(exc_info.value)


def test_argument_auth_names_the_matching_client_field() -> None:
    auth = AuthPolicy("a-secret", source="argument")

    with pytest.raises(NotAuthenticated, match="embedding application") as exc_info:
        auth.verify(ALLOWED, "nope")
    assert "CONTINUUM_MCP_TOKEN" not in str(exc_info.value)
    assert "_meta.authToken" in str(exc_info.value)


def test_per_client_tokens_fold_the_caller_name() -> None:
    """A secret answers every spelling of the name it is registered under (#1598).

    The allowlist folds; the token map did not, so a caller the allowlist had
    just accepted hit ``caller 'Cursor' is not registered for authentication``
    while holding exactly the right secret.
    """
    auth = AuthPolicy(tokens={"cursor": "tok-cursor"})
    for spelling in ("Cursor", "cursor", "CURSOR", " Cursor "):
        auth.verify(spelling, "tok-cursor")

    # Failing closed survives the fold: the right name with a wrong secret is
    # still refused, and so is an unregistered caller holding a real secret.
    with pytest.raises(NotAuthenticated, match="registered for this caller"):
        auth.verify("Cursor", "tok-other")
    with pytest.raises(NotAuthenticated, match="not registered"):
        auth.verify("Vscode", "tok-cursor")


def test_per_client_tokens_fold_the_registered_names() -> None:
    # The fold is on the map's keys, not only on the incoming caller: an entry
    # written in one case answers a caller spelled in another.
    auth = AuthPolicy(tokens={"Cursor": "tok-cursor"})
    auth.verify("cursor", "tok-cursor")


def test_load_auth_folds_per_client_token_names() -> None:
    auth = load_auth(env={CLIENT_TOKENS_ENV_VAR: "Cursor:tok-cursor"})
    auth.verify("cursor", "tok-cursor")
    with pytest.raises(NotAuthenticated):
        auth.verify("cursor", "wrong")


def test_load_auth_reads_the_env_var() -> None:
    auth = load_auth(env={AUTH_ENV_VAR: "s3cr3t"})
    assert not auth.disabled
    assert auth.source == AUTH_ENV_VAR
    auth.verify(ALLOWED, "s3cr3t")
    with pytest.raises(NotAuthenticated):
        auth.verify(ALLOWED, "nope")


def test_per_client_env_auth_names_the_matching_configuration() -> None:
    auth = load_auth(env={CLIENT_TOKENS_ENV_VAR: f"{ALLOWED}:a-secret"})

    with pytest.raises(NotAuthenticated, match=CLIENT_TOKENS_ENV_VAR) as exc_info:
        auth.verify(ALLOWED, "nope")
    assert "CONTINUUM_MCP_TOKEN" not in str(exc_info.value)
    assert "_meta.authToken" in str(exc_info.value)
    assert "a-secret" not in str(exc_info.value)


def test_load_auth_is_disabled_without_a_secret() -> None:
    auth = load_auth(env={})
    assert auth.disabled
    # Argument wins over env and over the disabled default.
    assert not load_auth("x", env={}).disabled


def test_load_auth_reads_per_client_tokens_env() -> None:
    auth = load_auth(env={CLIENT_TOKENS_ENV_VAR: "trusted-agent:tok-a,kilo:tok-k"})
    assert not auth.disabled
    assert auth.source == CLIENT_TOKENS_ENV_VAR
    # Each caller's secret is bound to its own name.
    auth.verify("trusted-agent", "tok-a")
    auth.verify("kilo", "tok-k")
    with pytest.raises(NotAuthenticated):
        auth.verify("trusted-agent", "tok-k")  # another client's token
    with pytest.raises(NotAuthenticated):
        auth.verify("stranger", "tok-a")  # unregistered caller


def test_load_auth_rejects_malformed_client_tokens() -> None:
    with pytest.raises(ValueError, match="name:secret"):
        load_auth(env={CLIENT_TOKENS_ENV_VAR: "no-colon-here"})


@pytest.mark.parametrize("malformed", [":secret", "name:", "  :secret", "client:  "])
def test_parse_client_tokens_rejects_empty_name_or_secret(malformed: str) -> None:
    with pytest.raises(ValueError, match="needs a non-empty name and secret"):
        _parse_client_tokens(malformed)


def test_load_auth_with_explicit_tokens_argument() -> None:
    policy = load_auth(tokens={"test_agent": "secret123"})
    assert policy.source == "argument"
    assert not policy.disabled
    assert policy.tokens == {"test_agent": "secret123"}
    assert policy.expected is None
    policy.verify("test_agent", "secret123")
    with pytest.raises(NotAuthenticated):
        policy.verify("test_agent", "wrong_secret")


def test_load_auth_per_client_tokens_win_over_shared_secret_env() -> None:
    auth = load_auth(
        env={
            CLIENT_TOKENS_ENV_VAR: "trusted-agent:tok-a",
            AUTH_ENV_VAR: "shared",
        }
    )
    assert auth.source == CLIENT_TOKENS_ENV_VAR
    auth.verify("trusted-agent", "tok-a")
    with pytest.raises(NotAuthenticated):
        auth.verify("trusted-agent", "shared")


def test_token_from_reads_the_handshake_meta() -> None:
    assert token_from(fake_context(ALLOWED, auth_token="tok")) == "tok"
    assert token_from(fake_context(ALLOWED)) is None
    assert token_from(None) is None


def test_extract_auth_token_handles_malformed_context() -> None:
    # Context without session attribute or where context.session raises AttributeError
    assert _extract_auth_token(SimpleNamespace()) is None

    # context.session where client_params is missing or raises AttributeError
    assert _extract_auth_token(SimpleNamespace(session=SimpleNamespace())) is None

    class ExplodingSession:
        @property
        def client_params(self) -> Any:
            raise AttributeError("no client params")

    assert _extract_auth_token(SimpleNamespace(session=ExplodingSession())) is None

    # params.meta is present but not a dictionary (e.g. a string or list)
    for bad_meta in ["not_a_dict", [1, 2, 3], 123, True]:
        params = SimpleNamespace(meta=bad_meta)
        context = SimpleNamespace(session=SimpleNamespace(client_params=params))
        assert _extract_auth_token(context) is None
        assert token_from(context) is None


# --- authentication through the server -------------------------------------- #


@pytest.fixture
def authed_server(store: SQLiteStorage) -> Any:
    """A server that requires the shared secret and allows one caller."""
    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED]),
        auth=AuthPolicy("secret"),
    )
    return srv


@pytest.mark.asyncio
async def test_a_mutating_call_needs_the_secret(authed_server: Any) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    # No token at all: refused, and nothing is written.
    with pytest.raises(ToolError, match="shared secret"):
        await authed_server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(ALLOWED),
        )


@pytest.mark.asyncio
async def test_the_wrong_secret_is_refused(authed_server: Any) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="shared secret"):
        await authed_server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(ALLOWED, auth_token="wrong"),
        )


@pytest.mark.asyncio
async def test_the_right_secret_and_name_succeeds(authed_server: Any, store: SQLiteStorage) -> None:
    result = await authed_server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 3, "total": 10, "goal": "g"},
        context=fake_context(ALLOWED, auth_token="secret"),
    )
    assert json.loads(result.content[0].text)["completed"] == 3
    assert store.get_run("run_1").goal == "g"


@pytest.mark.asyncio
async def test_a_stranger_with_the_secret_is_still_unauthorized(
    authed_server: Any,
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    # Possessing the secret is necessary but not sufficient: the name must
    # also be on the allowlist. Auth passes, authorization still fails.
    with pytest.raises(ToolError, match="not permitted"):
        await authed_server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(STRANGER, auth_token="secret"),
        )


@pytest.mark.asyncio
async def test_read_only_tools_do_not_require_the_secret(
    authed_server: Any, store: SQLiteStorage
) -> None:
    """Authentication gates mutating tools only, matching authorization."""
    await authed_server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 1, "total": 10, "goal": "g"},
        context=fake_context(ALLOWED, auth_token="secret"),
    )
    result = await authed_server.call_tool(
        "continuum_resume", {"run_id": "run_1"}, context=fake_context(STRANGER)
    )
    assert not result.is_error


@pytest.mark.asyncio
async def test_load_auth_wires_per_client_tokens_into_the_server(
    store: SQLiteStorage,
) -> None:
    """The env-driven per-client policy must reach the running server (issue #7)."""
    from mcp.server.mcpserver.exceptions import ToolError

    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED, "kilo"]),
        auth=load_auth(env={CLIENT_TOKENS_ENV_VAR: f"{ALLOWED}:tok-a,kilo:tok-k"}),
    )
    # The right caller with its own token succeeds.
    result = await srv.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 3, "total": 10, "goal": "g"},
        context=fake_context(ALLOWED, auth_token="tok-a"),
    )
    assert json.loads(result.content[0].text)["completed"] == 3
    # Replaying another client's token against this name is refused.
    with pytest.raises(ToolError, match="registered for this caller|not registered"):
        await srv.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(ALLOWED, auth_token="tok-k"),
        )


@pytest.fixture
def per_client_server(store: SQLiteStorage) -> Any:
    """A server that issues a distinct secret to each allowed caller (issue #7)."""
    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED, "kilo"]),
        auth=AuthPolicy(tokens={ALLOWED: "tok-a", "kilo": "tok-k"}),
    )
    return srv


@pytest.mark.asyncio
async def test_per_client_secret_is_bound_to_its_name(per_client_server: Any) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    # Correct caller and its own token: allowed.
    result = await per_client_server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 3, "total": 10, "goal": "g"},
        context=fake_context(ALLOWED, auth_token="tok-a"),
    )
    assert json.loads(result.content[0].text)["completed"] == 3
    # A different client's token replayed under this name is refused.
    with pytest.raises(ToolError, match="registered for this caller|not registered"):
        await per_client_server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(ALLOWED, auth_token="tok-k"),
        )
    # The other client succeeds with its own token.
    result = await per_client_server.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 5, "total": 10, "goal": "g"},
        context=fake_context("kilo", auth_token="tok-k"),
    )
    assert json.loads(result.content[0].text)["completed"] == 5


@pytest.mark.asyncio
async def test_an_unregistered_caller_is_refused_even_with_a_token(
    per_client_server: Any,
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="shared secret|not registered"):
        await per_client_server.call_tool(
            "continuum_record_progress",
            {"run_id": "run_1", "completed": 1, "goal": "g"},
            context=fake_context(STRANGER, auth_token="tok-a"),
        )


# --- every tool must be classified ------------------------------------------ #


@pytest.mark.asyncio
async def test_every_tool_is_covered_by_this_suite(server: Any) -> None:
    """A tool added without a policy decision should fail here, not in prod."""
    registered = {t.name for t in await server.list_tools()}
    assert registered == set(MUTATING) | set(READ_ONLY)


@pytest.mark.asyncio
async def test_the_gate_matches_the_declared_annotations(server: Any) -> None:
    """Enforcement is driven by read_only_hint, so the two cannot drift."""
    for tool in await server.list_tools():
        read_only = bool(tool.annotations and tool.annotations.read_only_hint)
        assert read_only == (tool.name in READ_ONLY), tool.name


# --- confirmation is a separate grant (issue #201) ---------------------------
#
# The allowlist that permits recording progress must not silently permit
# confirming it. continuum_confirm sits behind its own secret, refused by
# default, so the self-certification exploit (record_progress -> checkpoint ->
# confirm -> resume with safe=True) is unreachable for an agent that only has
# the ordinary mutating grant.


def test_a_default_confirm_policy_refuses_everything() -> None:
    """Fail closed: no configured secret means every confirmation refuses."""
    policy = load_confirm(env={})
    assert policy.disabled
    with pytest.raises(NotAuthenticated, match=CONFIRM_ENV_VAR):
        policy.verify(None)
    with pytest.raises(NotAuthenticated, match=CONFIRM_ENV_VAR):
        policy.verify("anything")


def test_load_confirm_reads_the_env_var() -> None:
    policy = load_confirm(env={CONFIRM_ENV_VAR: "human-only"})
    assert not policy.disabled
    assert policy.source == CONFIRM_ENV_VAR
    policy.verify("human-only")
    with pytest.raises(NotAuthenticated, match="confirmation secret"):
        policy.verify(None)
    with pytest.raises(NotAuthenticated, match="confirmation secret"):
        policy.verify("wrong")


def test_an_explicit_confirm_argument_wins_over_the_env() -> None:
    policy = load_confirm("arg-secret", env={CONFIRM_ENV_VAR: "env-secret"})
    policy.verify("arg-secret")
    with pytest.raises(NotAuthenticated):
        policy.verify("env-secret")


def test_an_empty_confirm_secret_refuses_rather_than_opening_the_door() -> None:
    """The PR #3 lesson applies here too: a misconfiguration refuses."""
    policy = ConfirmPolicy("")
    assert policy.disabled
    with pytest.raises(NotAuthenticated, match=CONFIRM_ENV_VAR):
        policy.verify("")
    with pytest.raises(NotAuthenticated, match=CONFIRM_ENV_VAR):
        policy.verify(None)


@pytest.mark.asyncio
async def test_an_allowlisted_agent_cannot_confirm_without_the_secret(
    server: Any, store: SQLiteStorage
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    await seed(server)
    before = store.last_sequence("run_1")

    with pytest.raises(ToolError, match=CONFIRM_ENV_VAR):
        await server.call_tool(
            "continuum_confirm", {"run_id": "run_1"}, context=fake_context(ALLOWED)
        )

    # The refusal precedes the write: no REVIEW_CONFIRMED event exists.
    assert store.last_sequence("run_1") == before


@pytest.mark.asyncio
async def test_confirmation_over_mcp_needs_the_dedicated_secret(
    store: SQLiteStorage,
) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED]),
        auth=AuthPolicy("session-secret"),
        confirm_auth=ConfirmPolicy("confirm-secret"),
    )

    # The session secret alone is not enough; the confirm secret is distinct.
    with pytest.raises(ToolError, match="confirmation secret"):
        await srv.call_tool(
            "continuum_confirm",
            {"run_id": "run_1"},
            context=fake_context(ALLOWED, auth_token="session-secret"),
        )
    with pytest.raises(ToolError):
        await srv.call_tool(
            "continuum_confirm",
            {"run_id": "run_1"},
            context=fake_context(ALLOWED, auth_token=None),
        )

    # Other mutating tools still demand the session secret...
    result = await srv.call_tool(
        "continuum_record_progress",
        {"run_id": "run_1", "completed": 1, "goal": "g"},
        context=fake_context(ALLOWED, auth_token="session-secret"),
    )
    assert json.loads(result.content[0].text)["completed"] == 1

    # ...and presenting the dedicated confirm secret confirms the run.
    result = await srv.call_tool(
        "continuum_confirm",
        {"run_id": "run_1"},
        context=fake_context(ALLOWED, auth_token="confirm-secret"),
    )
    payload = json.loads(result.content[0].text)
    assert "mode" in payload


# --- one secret must not unlock both progress and confirmation (PR #206) -----


def test_a_confirm_secret_matching_the_session_secret_is_refused_at_startup(
    store: SQLiteStorage,
) -> None:
    """Reusing the session secret as the confirm secret makes the gate a no-op.

    Every holder of a mutating credential would also hold the confirmation
    credential, so build_server refuses the configuration instead of running
    with a boundary that protects nothing.
    """
    with pytest.raises(ValueError, match=CONFIRM_ENV_VAR):
        build_server(
            storage=store,
            policy=AuthorizationPolicy([ALLOWED]),
            auth=AuthPolicy("same-secret"),
            confirm_auth=ConfirmPolicy("same-secret"),
        )


def test_a_confirm_secret_matching_a_per_client_token_is_refused_at_startup(
    store: SQLiteStorage,
) -> None:
    with pytest.raises(ValueError, match="trusted-agent"):
        build_server(
            storage=store,
            policy=AuthorizationPolicy([ALLOWED]),
            auth=AuthPolicy(tokens={ALLOWED: "tok-a"}),
            confirm_auth=ConfirmPolicy("tok-a"),
        )


def test_a_distinct_confirm_secret_starts_normally(store: SQLiteStorage) -> None:
    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED]),
        auth=AuthPolicy("session-secret"),
        confirm_auth=ConfirmPolicy("confirm-secret"),
    )
    assert srv is not None


def test_an_unconfigured_confirm_secret_never_conflicts(store: SQLiteStorage) -> None:
    """The refusing default has no secret to collide with."""
    srv, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED]),
        auth=AuthPolicy("session-secret"),
    )
    assert srv is not None


# --- a refusal has to say why -------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_refusal_is_raised_as_tool_error_carrying_its_reason(
    store: SQLiteStorage,
) -> None:
    """The reason must survive the SDK's error wrapping, not just exist.

    Refusing is part of this server's contract, so the caller has to be told
    which refusal it hit. The SDK decides that by exception type: from mcp 2.1.0
    an exception it does not recognise becomes UnexpectedToolError whose message
    is only "Error executing tool <name>", with the cause demoted to __cause__.
    Authz raises PermissionError subclasses, so on 2.1.0 a refused caller learned
    nothing: not that it was a permissions problem, and not the env var that
    grants access. This asserts the message itself, because asserting only the
    type would have passed throughout that regression.
    """
    from mcp.server.mcpserver.exceptions import ToolError

    server, _ = build_server(storage=store, policy=AuthorizationPolicy([ALLOWED]))

    with pytest.raises(ToolError) as caught:
        await server.call_tool(
            "continuum_record_progress",
            {"run_id": "r", "completed": 1, "total": 2, "goal": "g"},
            context=fake_context("a-stranger"),
        )
    message = str(caught.value)
    assert "not permitted" in message, message
    assert CLIENT_TOKENS_ENV_VAR in message or "CONTINUUM_MCP_MUTATING_CLIENTS" in message, message


@pytest.mark.asyncio
async def test_a_validation_refusal_also_carries_its_reason(store: SQLiteStorage) -> None:
    """Same contract for the caller's own mistakes, not only for authz.

    A progress counter that breaks its own arithmetic is a refusal the caller can
    act on, so the numbers have to reach it. These are ValueError, which the SDK
    also treats as unexpected.
    """
    from mcp.server.mcpserver.exceptions import ToolError

    server, _ = build_server(storage=store, policy=AuthorizationPolicy([ALLOWED]))

    with pytest.raises(ToolError, match="exceeds total"):
        await server.call_tool(
            "continuum_record_progress",
            {"run_id": "r", "completed": 999, "total": 10, "goal": "g"},
            context=fake_context(ALLOWED),
        )


@pytest.mark.asyncio
async def test_confirm_handler_refusal_carries_its_reason(store: SQLiteStorage) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    server, _ = build_server(
        storage=store,
        policy=AuthorizationPolicy([ALLOWED]),
        confirm_auth=ConfirmPolicy("confirm-secret"),
    )

    with pytest.raises(ToolError, match="no such run: 'missing'"):
        await server.call_tool(
            "continuum_confirm",
            {"run_id": "missing"},
            context=fake_context(ALLOWED, auth_token="confirm-secret"),
        )
