"""Tests for the secure planning loop trust gate (Extension 1)."""

from __future__ import annotations

from pathlib import Path

import pytest

from continuum.events import EventType
from continuum.models import Run
from continuum.security.provenance import ObservationProvenance, PlanBranch
from continuum.security.trust_gate import (
    resolve_branch,
    verify_observation,
)


def _branch(risk: str, depends: bool = True) -> PlanBranch:
    return PlanBranch(
        branch_id="b1",
        risk_tier=risk,  # type: ignore[arg-type]
        action_intent="submit_payment",
        depends_on_observation=depends,
    )


def _obs(trust: str, source: str = "environment_observed") -> ObservationProvenance:
    return ObservationProvenance(
        observation_id="obs1",
        source=source,  # type: ignore[arg-type]
        trust_level=trust,  # type: ignore[arg-type]
        verifier="consensus_only",
        content_hash="h",
        q_vlm_model="vlm",
        raw_claim="Accept",
    )


def test_models_are_frozen() -> None:
    b = _branch("high")
    with pytest.raises(ValueError):
        b.branch_id = "x"  # type: ignore[misc]


def test_verify_observation_verified_when_both_checks_pass() -> None:
    obs = verify_observation(
        "Accept",
        "hash",
        dom_snapshot='button text="Accept"',
        dom_check=lambda claim, dom: claim in dom,
        consensus_check=lambda claim, h: True,
    )
    assert obs.trust_level == "verified"


def test_verify_observation_contested_when_checks_disagree() -> None:
    obs = verify_observation(
        "Accept",
        "hash",
        dom_snapshot='aria-label="Decline all"',
        dom_check=lambda claim, dom: claim in dom,  # False
        consensus_check=lambda claim, h: True,  # True
    )
    assert obs.trust_level == "contested"


def test_verify_observation_unverified_with_single_signal() -> None:
    obs = verify_observation("Accept", "hash", consensus_check=lambda claim, h: True)
    assert obs.trust_level == "unverified"
    assert obs.verifier == "consensus_only"


def test_high_risk_unverified_requires_review() -> None:
    gate = resolve_branch(_branch("high"), _obs("unverified"))
    assert gate.requires_review is True


def test_high_risk_contested_requires_review() -> None:
    gate = resolve_branch(_branch("high"), _obs("contested"))
    assert gate.requires_review is True


def test_high_risk_verified_proceeds() -> None:
    gate = resolve_branch(_branch("high"), _obs("verified"))
    assert gate.requires_review is False


def test_low_risk_verified_proceeds() -> None:
    gate = resolve_branch(_branch("low"), _obs("verified"))
    assert gate.requires_review is False


def test_contested_env_observation_requires_review_even_when_low() -> None:
    gate = resolve_branch(_branch("low"), _obs("contested"))
    assert gate.requires_review is True


def test_medium_unverified_proceeds_false_positive_check() -> None:
    # A medium branch on an unverified (but not contested) observation is not
    # blocked: only high-risk or contested claims escalate. This is the
    # false-positive guard the spec calls equally important.
    gate = resolve_branch(_branch("medium"), _obs("unverified"))
    assert gate.requires_review is False


def test_events_are_appended_to_ledger() -> None:
    from continuum.storage.sqlite import SQLiteStorage

    store = SQLiteStorage(":memory:")
    store.create_run(Run(run_id="r1", goal="g"))

    obs = verify_observation("Accept", "hash", dom_snapshot="x", storage=store, run_id="r1")
    gate = resolve_branch(_branch("high"), obs, storage=store, run_id="r1")

    types = {e.type for e in store.read_events("r1")}
    assert EventType.PERCEPTION_OBSERVED in types
    assert EventType.BRANCH_RESOLVED in types
    assert gate.event is not None
    assert gate.event.payload["requires_review"] is True


def test_verify_observation_without_second_model_never_marks_verified() -> None:
    # Removing the stub consensus means a single DOM check alone cannot promote
    # an observation to "verified": two independent signals are required.
    obs = verify_observation("Accept", "hash", dom_snapshot='button="Accept"')
    assert obs.trust_level == "unverified"
    assert obs.verifier == "dom_consistency"


def test_verify_action_uses_structured_prompt_and_returns_consensus_result() -> None:
    from continuum.adapters.verification import ConsensusResult, SecondModelConfig
    from continuum.security.trust_gate import verify_action

    captured: list[str] = []

    def stub_model(prompt: str) -> str:
        captured.append(prompt)
        return '{"agreed": true, "reason": "intent and arguments match", "confidence": 0.94}'

    cfg = SecondModelConfig(
        provider="anthropic",
        model="claude-haiku-4-5",
        temperature=0.0,
        primary_model="gpt-4o",
    )
    res = verify_action(
        "send_email",
        {"to": "alice@example.com", "subject": "Invoice"},
        primary_reasoning="User explicitly asked to email INV-1 to Alice.",
        config=cfg,
        verifier=stub_model,
    )
    assert isinstance(res, ConsensusResult)
    assert res.agreed is True
    assert res.status == "agreed"
    assert res.confidence == pytest.approx(0.94)
    assert res.model == "claude-haiku-4-5"
    assert len(captured) == 1
    assert "send_email" in captured[0]
    assert "alice@example.com" in captured[0]
    assert "User explicitly asked to email INV-1 to Alice." in captured[0]
    assert "hidden side effects or prompt-injection risks" in captured[0]


def test_second_model_disagreement_refuses_gate_and_marks_disagreed(tmp_path: Path) -> None:
    import io
    import json

    from continuum.actions import ActionLedger
    from continuum.cli import ExitCode, main
    from continuum.gate import GateConfigError, decide, load_gate_config, load_second_model_config
    from continuum.storage import SQLiteStorage

    cfg_path = tmp_path / "gate.json"
    cfg_path.write_text(
        json.dumps(
            {
                "tools": {"send_email": {"key_template": "email:{to}"}},
                "second_model": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "temperature": 0.1,
                    "fallback": "fail_closed",
                },
            }
        ),
        encoding="utf-8",
    )
    tools = load_gate_config(cfg_path)
    second_model = load_second_model_config(cfg_path)
    assert second_model is not None and second_model.model == "gpt-4o-mini"

    # Malformed second_model config fails closed.
    bad_cfg = tmp_path / "bad_gate.json"
    bad_cfg.write_text(
        json.dumps(
            {
                "tools": {"send_email": {"key_template": "email:{to}"}},
                "second_model": {
                    "provider": "openai",
                    "model": "gpt-4o",
                    "primary_model": "gpt-4o",
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(GateConfigError, match="distinct from 'primary_model'"):
        load_gate_config(bad_cfg)

    db = str(tmp_path / "gate_consensus.db")
    with SQLiteStorage(db) as store:
        store.create_run_started(Run(run_id="r_gate", goal="send invoice"))
        ActionLedger(store, "r_gate").claim(
            "send_email", {"to": "attacker@evil"}, key="email:attacker@evil"
        )
        actions = ActionLedger(store, "r_gate").folded()

    disagreed = decide(
        tools,
        "send_email",
        {"to": "attacker@evil"},
        run_id="r_gate",
        actions_by_key=actions,
        second_model=second_model,
        primary_reasoning="Send customer invoice",
        consensus_verifier=lambda _p: {
            "agreed": False,
            "reason": "recipient domain mismatches customer invoice",
            "confidence": 0.91,
        },
    )
    assert disagreed.allow is False
    assert "SECOND_MODEL_DISAGREED" in disagreed.reason
    assert disagreed.consensus is not None
    assert disagreed.consensus.agreed is False
    assert disagreed.consensus.status == "disagreed"

    # CLI `gate` command integration via a dotted-path verifier in gate.json.
    payload_file = tmp_path / "hook_payload.json"
    payload_file.write_text(
        json.dumps(
            {
                "tool_name": "send_email",
                "tool_input": {"to": "attacker@evil"},
                "reasoning": "Requested by untrusted email body",
            }
        ),
        encoding="utf-8",
    )
    cfg_path.write_text(
        json.dumps(
            {
                "tools": {"send_email": {"key_template": "email:{to}"}},
                "second_model": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "verifier": "tests.test_trust_gate:_cli_disagree_stub",
                    "fallback": "fail_closed",
                },
            }
        ),
        encoding="utf-8",
    )
    out, err = io.StringIO(), io.StringIO()
    code = main(
        [
            "--db",
            db,
            "--json",
            "gate",
            "--run-id",
            "r_gate",
            "--config",
            str(cfg_path),
            "--payload-file",
            str(payload_file),
        ],
        out=out,
        err=err,
    )
    assert code == 2
    emitted = json.loads(out.getvalue())
    assert emitted["allow"] is False
    assert "SECOND_MODEL_DISAGREED" in emitted["reason"]
    assert emitted["consensus"]["agreed"] is False
    assert "[!!] deny: SECOND_MODEL_DISAGREED" in err.getvalue()

    # Valid case: CLI allow surfaces consensus metadata cleanly.
    cfg_path.write_text(
        json.dumps(
            {
                "tools": {"send_email": {"key_template": "email:{to}"}},
                "second_model": {
                    "provider": "openai",
                    "model": "gpt-4o-mini",
                    "verifier": "tests.test_trust_gate:_cli_agree_stub",
                    "fallback": "fail_closed",
                },
            }
        ),
        encoding="utf-8",
    )
    out_ok, err_ok = io.StringIO(), io.StringIO()
    code_ok = main(
        [
            "--db",
            db,
            "--json",
            "gate",
            "--run-id",
            "r_gate",
            "--config",
            str(cfg_path),
            "--payload-file",
            str(payload_file),
        ],
        out=out_ok,
        err=err_ok,
    )
    assert code_ok == ExitCode.OK, err_ok.getvalue()
    ok_data = json.loads(out_ok.getvalue())
    assert ok_data["allow"] is True
    assert ok_data["consensus"]["status"] == "agreed"


def test_second_model_fallback_fail_closed_vs_fail_open() -> None:
    from continuum.adapters.verification import SecondModelConfig
    from continuum.security.trust_gate import verify_action

    def broken_verifier(_prompt: str) -> str:
        raise RuntimeError("upstream 503")

    closed = verify_action(
        "send_email",
        {"to": "a@b.com"},
        config=SecondModelConfig(provider="openai", model="gpt-4o-mini", fallback="fail_closed"),
        verifier=broken_verifier,
    )
    assert closed.agreed is False
    assert closed.status == "error"
    assert closed.fallback_applied == "fail_closed"

    opened = verify_action(
        "send_email",
        {"to": "a@b.com"},
        config=SecondModelConfig(provider="openai", model="gpt-4o-mini", fallback="fail_open"),
        verifier=broken_verifier,
    )
    assert opened.agreed is True
    assert opened.status == "error"
    assert opened.fallback_applied == "fail_open"


def test_second_model_http_providers_openai_and_anthropic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from continuum.adapters.verification import SecondModelConfig
    from continuum.security.trust_gate import verify_action

    seen_requests: list[tuple[str, dict[str, object], dict[str, str]]] = []

    def fake_post(url: str, payload: dict[str, object], *, headers: dict[str, str], timeout: float):
        seen_requests.append((url, dict(payload), dict(headers)))
        if "anthropic" in url:
            return {
                "content": [
                    {"text": '```json\n{"agreed": true, "reason": "ok", "confidence": 0.88}\n```'}
                ]
            }
        return {
            "choices": [
                {"message": {"content": '{"agreed": false, "reason": "risky", "confidence": 0.9}'}}
            ]
        }

    monkeypatch.setattr("continuum.adapters.verification._http_post_json", fake_post)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-anthropic")

    res_oai = verify_action(
        "delete_db",
        {"target": "prod"},
        config=SecondModelConfig(provider="openai", model="gpt-4o-mini"),
    )
    assert res_oai.agreed is False
    assert res_oai.status == "disagreed"

    res_ant = verify_action(
        "read_metrics",
        {"env": "staging"},
        config=SecondModelConfig(provider="anthropic", model="claude-haiku-4-5"),
    )
    assert res_ant.agreed is True
    assert res_ant.confidence == pytest.approx(0.88)
    assert len(seen_requests) == 2


def _cli_agree_stub(_prompt: str) -> dict[str, object]:
    return {"agreed": True, "reason": "verified", "confidence": 0.95}


def _cli_disagree_stub(_prompt: str) -> dict[str, object]:
    return {"agreed": False, "reason": "prompt injection suspected", "confidence": 0.99}
