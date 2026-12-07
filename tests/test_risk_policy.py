"""RISK_OBSERVED ingestion and risk-policy mapping (issue #563)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from continuum.events import EventType
from continuum.models import Origin, Run
from continuum.recovery.risk import (
    RiskPolicyError,
    evaluate_risk,
    ingest_risk,
    ingest_risk_json_line,
    is_more_conservative,
    load_risk_policy,
)
from continuum.storage import SQLiteStorage


def test_ingest_risk_records_event(tmp_path: Path) -> None:
    db = str(tmp_path / "risk_ingest.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_ingest"
        store.create_run_started(Run(run_id=run_id, goal="test risk"))
        ok = ingest_risk(store, run_id, {"trigger": "loop", "score": 0.8, "detail": "repetition"})
        assert ok is True
        events = store.read_events(run_id)
        assert events[-1].type == EventType.RISK_OBSERVED
        assert events[-1].source == Origin.EXTERNAL_MONITOR
        assert events[-1].payload["trigger"] == "loop"
        assert events[-1].payload["score"] == 0.8


def test_ingest_risk_fail_open_on_garbage(tmp_path: Path) -> None:
    db = str(tmp_path / "risk_failopen.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_failopen"
        store.create_run_started(Run(run_id=run_id, goal="failopen"))
        # Missing trigger
        assert ingest_risk(store, run_id, {"score": 1}) is False
        # Empty trigger
        assert ingest_risk(store, run_id, {"trigger": ""}) is False
        # Malformed JSON line
        assert ingest_risk_json_line(store, run_id, "not json") is False
        assert ingest_risk_json_line(store, run_id, "") is False
        # No event should have been added beyond RUN_STARTED
        assert len(store.read_events(run_id)) == 1


def test_ingest_risk_keeps_caller_supplied_ts(tmp_path: Path) -> None:
    # Issue #1075: a payload carrying ts but no timestamp took the
    # mint-server-now branch, silently replacing the probe's observation
    # time with CONTINUUM's ingestion time.
    db = str(tmp_path / "risk_ts.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_ts"
        store.create_run_started(Run(run_id=run_id, goal="caller ts"))
        observed = "2020-01-01T00:00:00+00:00"
        assert ingest_risk(store, run_id, {"trigger": "latency_anomaly", "ts": observed}) is True
        assert store.read_events(run_id)[-1].payload["ts"] == observed


def test_ingest_risk_honours_timestamp_spelling(tmp_path: Path) -> None:
    # Issue #1075: a payload carrying timestamp but no ts took neither
    # branch, so the recorded event had no ts at all.
    db = str(tmp_path / "risk_timestamp.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_timestamp"
        store.create_run_started(Run(run_id=run_id, goal="timestamp spelling"))
        observed = "2020-02-02T00:00:00+00:00"
        assert (
            ingest_risk(store, run_id, {"trigger": "token_runaway", "timestamp": observed}) is True
        )
        assert store.read_events(run_id)[-1].payload["ts"] == observed


def test_ingest_risk_mints_ts_only_when_caller_supplies_none(tmp_path: Path) -> None:
    db = str(tmp_path / "risk_mint.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_mint"
        store.create_run_started(Run(run_id=run_id, goal="mint"))
        assert ingest_risk(store, run_id, {"trigger": "loop"}) is True
        assert store.read_events(run_id)[-1].payload.get("ts")


def test_policy_defaults_and_conservative(tmp_path: Path) -> None:
    # Defaults are loaded when file missing
    missing = tmp_path / "no_policy.json"
    policy = load_risk_policy(missing)
    assert policy["loop"] == "replan"
    assert policy["error_cascade"] == "wait"
    assert policy["meltdown"] == "rollback"
    # Conservative check
    assert (
        is_more_conservative("wait", "replan") is True
    )  # WAIT more severe than REPLAN? Check severity ordering
    # Actually SEVERITY: REPLAN=2, WAIT=3, so WAIT > REPLAN, so more conservative
    # Downgrade should be refused
    assert is_more_conservative("replan", "wait") is False
    assert is_more_conservative("annotate", "wait") is False
    assert is_more_conservative("wait", "annotate") is True


def test_policy_file_validation(tmp_path: Path) -> None:
    # Valid file
    p = tmp_path / "risk-policy.json"
    p.write_text(json.dumps({"loop": "replan", "meltdown": "rollback"}), encoding="utf-8")
    policy = load_risk_policy(p)
    assert policy["loop"] == "replan"
    # Invalid mode
    p.write_text(json.dumps({"loop": "invalid_mode"}), encoding="utf-8")
    with pytest.raises(ValueError, match="must be one of"):
        load_risk_policy(p)
    # Downgrade attempt: loop defaults to replan, downgrade to annotate should fail
    p.write_text(json.dumps({"loop": "annotate"}), encoding="utf-8")
    with pytest.raises(ValueError, match="downgrades"):
        load_risk_policy(p)
    # Upgrade is allowed: loop replan -> wait is more severe? Check
    # REPLAN=2, WAIT=3, so wait is more severe, should be allowed
    p.write_text(json.dumps({"loop": "wait"}), encoding="utf-8")
    policy2 = load_risk_policy(p)
    assert policy2["loop"] == "wait"


def test_load_risk_policy_fail_closed_on_unreadable_content(tmp_path: Path) -> None:
    # A file that exists but cannot be decoded as UTF-8 is not a JSON syntax
    # problem, so the broad read arm answers with the same fail-closed
    # message shape the invalid-JSON arm uses.
    unreadable = tmp_path / "not-utf8.json"
    unreadable.write_bytes(b"\xff\xfe{}")
    with pytest.raises(RiskPolicyError, match="invalid risk policy") as exc_info:
        load_risk_policy(unreadable)
    assert "'utf-8' codec" in str(exc_info.value)


def test_load_risk_policy_fail_closed_on_a_directory(tmp_path: Path) -> None:
    # A directory exists but read_text cannot read it: the same broad read
    # arm, on a shape an operator can really leave behind by pointing the
    # policy at the config folder instead of the file inside it.
    with pytest.raises(RiskPolicyError, match="invalid risk policy"):
        load_risk_policy(tmp_path)


def test_load_risk_policy_fail_closed_on_blank_keys(tmp_path: Path) -> None:
    # A JSON object whose key is empty or only whitespace names no trigger,
    # so the loader refuses the file rather than guessing which trigger the
    # author meant. Both spellings must fail closed.
    blank = tmp_path / "blank-key.json"
    blank.write_text(json.dumps({"": "replan"}), encoding="utf-8")
    with pytest.raises(RiskPolicyError, match="keys must be non-empty strings"):
        load_risk_policy(blank)
    blank.write_text(json.dumps({"   ": "replan"}), encoding="utf-8")
    with pytest.raises(RiskPolicyError, match="keys must be non-empty strings"):
        load_risk_policy(blank)


def test_load_risk_policy_normalizes_whitespace_around_a_real_key(tmp_path: Path) -> None:
    # Boundary of the blank-key refusal: a real trigger with surrounding
    # whitespace is trimmed and lowercased like every other key, so the
    # refusal stops exactly at the keys that name nothing.
    padded = tmp_path / "padded-key.json"
    padded.write_text(json.dumps({"  loop ": "wait"}), encoding="utf-8")
    policy = load_risk_policy(padded)
    assert policy["loop"] == "wait"


def test_evaluate_risk_mapping(tmp_path: Path) -> None:
    policy = load_risk_policy(tmp_path / "missing.json")
    assert evaluate_risk("loop", policy) == "replan"
    assert evaluate_risk("loop_persisting", policy) == "rollback"
    assert evaluate_risk("error_cascade", policy) == "wait"
    assert evaluate_risk("latency_anomaly", policy) is None
    assert evaluate_risk("meltdown", policy) == "rollback"
    assert evaluate_risk("governance_decay", policy) == "request_human"
    assert evaluate_risk("unknown_trigger", policy) is None
    assert evaluate_risk("", policy) is None


def test_risk_events_are_hash_chained(tmp_path: Path) -> None:
    db = str(tmp_path / "risk_chain.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_chain"
        store.create_run_started(Run(run_id=run_id, goal="chain"))
        ingest_risk(store, run_id, {"trigger": "loop"})
        ingest_risk(store, run_id, {"trigger": "meltdown"})
        report = store.verify_events(run_id)
        assert report.ok is True
        assert report.trusted_through[run_id] == 3


def test_risk_rationale_names_every_trigger_of_the_winning_mode(tmp_path: Path) -> None:
    # Issue #1057: equal-severity triggers each landed in triggering_risks
    # but only the first was named in the rationale that becomes the sealed
    # reason, leaving contributor event ids unexplained.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_multi.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_multi"
        store.create_run_started(Run(run_id=run_id, goal="multi trigger"))
        ingest_risk(store, run_id, {"trigger": "error_cascade", "score": 0.9})
        # Sub-threshold on purpose: at 0.8 token_runaway escalates to abort and
        # stops being a wait-severity contributor to this rationale.
        ingest_risk(store, run_id, {"trigger": "token_runaway", "score": 0.5})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "wait"
    assert len(decision.contract.triggering_risks) == 2
    assert "risk error_cascade, token_runaway triggers wait" in decision.rationale
    assert decision.contract.reason == "risk error_cascade, token_runaway triggers wait"


def test_risk_rationale_names_only_the_winning_mode_contributors(tmp_path: Path) -> None:
    # A trigger proposing a less severe mode is not a contributor: the
    # rollback winner's reason names the rollback trigger alone.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_severe.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_severe"
        store.create_run_started(Run(run_id=run_id, goal="severity ordering"))
        ingest_risk(store, run_id, {"trigger": "error_cascade"})
        ingest_risk(store, run_id, {"trigger": "meltdown"})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "rollback"
    assert decision.contract.reason == "risk meltdown triggers rollback"


def test_risk_rationale_dedupes_a_repeated_trigger(tmp_path: Path) -> None:
    # The same trigger observed twice is one sentence, not two (#1042's
    # failure mode must not be reintroduced by naming every contributor).
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_repeat.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_repeat"
        store.create_run_started(Run(run_id=run_id, goal="repeat trigger"))
        ingest_risk(store, run_id, {"trigger": "error_cascade"})
        ingest_risk(store, run_id, {"trigger": "error_cascade"})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.contract.reason == "risk error_cascade triggers wait"
    assert decision.contract.reason.count("error_cascade") == 1


def test_risk_rationale_locates_repeating_steps(tmp_path: Path) -> None:
    # Issue #1426: a loop verdict that names the trigger but not the steps
    # leaves the replanning agent no way to avoid the repetition it was warned
    # about. The step ids the feed supplied must ride along with the verdict.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_steps.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_steps"
        store.create_run_started(Run(run_id=run_id, goal="located guidance"))
        # Two distinct steps, observed in this order, with a repeat: the
        # guidance must read as one set in first-seen order.
        for step in ("analyze", "report", "analyze"):
            ingest_risk(store, run_id, {"trigger": "loop", "step_id": step})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "replan"
    assert decision.contract.reason == (
        "risk loop triggers replan; repeating steps to avoid: analyze, report"
    )
    assert decision.contract.reason.count("analyze") == 1


def test_risk_rationale_omits_step_guidance_when_feed_gave_none(tmp_path: Path) -> None:
    # A trigger that carries no step id must not gain an empty guidance clause:
    # "repeating steps to avoid:" with nothing after it is not guidance.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_no_steps.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_no_steps"
        store.create_run_started(Run(run_id=run_id, goal="unlocated"))
        ingest_risk(store, run_id, {"trigger": "meltdown", "score": 0.99})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "rollback"
    assert decision.contract.reason == "risk meltdown triggers rollback"
    assert "repeating steps to avoid" not in decision.contract.reason


def test_risk_step_id_from_a_losing_trigger_is_not_guidance(tmp_path: Path) -> None:
    # A less severe trigger loses, so the step it located must not survive into
    # the winner's guidance: guidance describes what the winning verdict covers.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_losing.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_losing"
        store.create_run_started(Run(run_id=run_id, goal="severity wins"))
        ingest_risk(store, run_id, {"trigger": "loop", "step_id": "analyze"})
        ingest_risk(store, run_id, {"trigger": "meltdown", "score": 0.99})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "rollback"
    assert decision.contract.reason == "risk meltdown triggers rollback"
    assert "analyze" not in decision.contract.reason


def test_risk_step_id_ignored_when_blank_or_absent(tmp_path: Path) -> None:
    # The feed is fail-open, so a probe that sent a blank or missing step id
    # contributes no location rather than an empty or bogus one. A numeric id
    # is normalized to a string at ingestion, which is a real step reference.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_blank_step.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_blank_step"
        store.create_run_started(Run(run_id=run_id, goal="malformed step id"))
        ingest_risk(store, run_id, {"trigger": "loop", "step_id": "   "})
        ingest_risk(store, run_id, {"trigger": "loop"})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "replan"
    assert "repeating steps to avoid" not in decision.contract.reason

    db = str(tmp_path / "risk_numeric_step.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_numeric_step"
        store.create_run_started(Run(run_id=run_id, goal="numeric step id"))
        ingest_risk(store, run_id, {"trigger": "loop", "step_id": 42})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.contract.reason == ("risk loop triggers replan; repeating steps to avoid: 42")


def test_engine_escalates_token_runaway_at_the_configured_threshold(tmp_path: Path) -> None:
    # The engine used to look up the mapped mode only, so a token_runaway the
    # monitor was 0.95 confident about still proposed wait and an operator's
    # token_runaway_threshold never reached a decision. Assessment now reads
    # the event's score (review of #1422).
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_escalate.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_escalate"
        store.create_run_started(Run(run_id=run_id, goal="escalation"))
        ingest_risk(store, run_id, {"trigger": "token_runaway", "score": 0.95})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "abort"
    assert decision.contract.reason == "risk token_runaway triggers abort"


def test_engine_keeps_a_subthreshold_token_runaway_at_wait(tmp_path: Path) -> None:
    # The escalation is threshold-gated: below 0.8 the mapped mode stands.
    from continuum.recovery import RecoveryEngine

    db = str(tmp_path / "risk_no_escalate.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_no_escalate"
        store.create_run_started(Run(run_id=run_id, goal="no escalation"))
        ingest_risk(store, run_id, {"trigger": "token_runaway", "score": 0.4})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    assert decision.mode.value == "wait"


def test_engine_falls_back_to_defaults_on_an_invalid_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An invalid policy file used to raise out of the whole risk block, which
    # the broad handler answered by clearing every recorded risk: an unhandled
    # meltdown could then read as safe to resume. Loading now fails over to the
    # conservative defaults instead, so the severe-trigger protections survive a
    # misconfiguration (review of #1422).
    from continuum.observability import RISK_POLICY_LOAD_FALLBACK, get_metrics, reset_metrics
    from continuum.recovery import RecoveryEngine

    # A policy file that the loader must reject: an unknown trigger.
    policy_dir = tmp_path / "policy-cwd"
    policy_dir.mkdir()
    (policy_dir / ".continuum").mkdir()
    (policy_dir / ".continuum" / "risk-policy.json").write_text(
        json.dumps({"meltdown": "rollback", "typo_trigger": "wait"}),
        encoding="utf-8",
    )
    monkeypatch.chdir(policy_dir)
    reset_metrics()

    db = str(tmp_path / "risk_fallback.db")
    with SQLiteStorage(db) as store:
        run_id = "run_risk_fallback"
        store.create_run_started(Run(run_id=run_id, goal="invalid policy"))
        ingest_risk(store, run_id, {"trigger": "meltdown", "score": 0.9})
        ingest_risk(store, run_id, {"trigger": "side_effect_duplicate", "score": 0.9})
        decision = RecoveryEngine(store).assess(run_id, replay=False)

    # The duplicate-side-effect abort survived the rejected policy, and the
    # fallback is visible as a counter rather than silent.
    assert decision.mode.value == "abort"
    assert get_metrics().snapshot()["counters"].get(RISK_POLICY_LOAD_FALLBACK) == 1


def test_risk_policy_to_dict_returns_plain_copy_with_threshold() -> None:
    from continuum.recovery.risk_policy import RiskPolicy

    policy = RiskPolicy({"loop": "wait"}, token_runaway_threshold=0.5)
    as_dict = policy.to_dict()

    assert type(as_dict) is dict
    assert as_dict["loop"] == "wait"
    assert as_dict["token_runaway_threshold"] == 0.5

    as_dict["loop"] = "abort"
    as_dict["token_runaway_threshold"] = 0.1
    assert policy["loop"] == "wait"
    assert policy.token_runaway_threshold == 0.5
