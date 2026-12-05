"""Trust gate for the secure planning loop (Extension 1).

SPECIFIED, NOT SHIPPED: this module is complete and tested but has no product
caller (no code in the recovery engine or validator consults it,
issue #1030). CONTINUUM today revalidates at crash/resume only; the routing below
exists as a staging area for the wiring decision, which is a maintainer call
about recovery semantics. Until it is wired (or removed), "Extension 1" means
"specified and tested, not present in any run's behaviour".

Combines a planner-emitted :class:`PlanBranch` with a perception
:class:`ObservationProvenance`. A high-risk branch resolved by anything other
than a ``verified`` observation, or any ``environment_observed`` claim that is
``contested``, is routed to ``REQUIRES_REVIEW`` and must not execute. Low-risk
or ``verified`` branches proceed.

This is additive: it is a second trigger alongside the existing
``Origin.EXTERNAL_AGENT`` review path, not a replacement. See docs/PROBLEM.md.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from continuum.adapters.verification import (
    ConsensusResult,
    SecondModelConfig,
    build_consensus_prompt,
    call_second_model,
    parse_second_model_config,
)
from continuum.events import Event, EventType
from continuum.models import Origin
from continuum.security.hashing import make_id
from continuum.security.provenance import ObservationProvenance, PlanBranch

__all__ = [
    "ConsensusResult",
    "ReviewGate",
    "SecondModelConfig",
    "verify_action",
    "verify_observation",
    "resolve_branch",
    "record_observation",
    "record_memory_observation",
]


def _default_dom_consistency(claim: str, dom_snapshot: str) -> bool:
    """Best-effort check: does the claim's text appear in the DOM/accessibility tree?

    A real deployment would parse the tree and compare the specific element the
    claim refers to. The default is deliberately simple so the gate is usable
    without a browser; inject a domain-specific check for production.
    """
    return claim.strip() != "" and claim.strip() in dom_snapshot


def _second_model_consensus(
    *,
    action: str,
    context: Mapping[str, Any] | str,
    primary_reasoning: str = "",
    claim: str = "",
    screenshot_hash: str = "",
    config: SecondModelConfig | Mapping[str, Any] | None = None,
    verifier: Callable[[str], Any] | None = None,
) -> ConsensusResult:
    """Evaluate an action or claim through an independent second model."""
    if config is None and verifier is None:
        return ConsensusResult(
            agreed=False,
            reason="second-model consensus is not configured (fail_closed)",
            confidence=0.0,
            status="error",
            fallback_applied="fail_closed",
        )
    if config is None:
        resolved = SecondModelConfig(provider="callable", model="custom", verifier=verifier)
    else:
        resolved = parse_second_model_config(config)
    prompt = build_consensus_prompt(
        action=action,
        context=context,
        primary_reasoning=primary_reasoning,
        claim=claim,
        screenshot_hash=screenshot_hash,
    )
    return call_second_model(prompt, resolved, verifier=verifier)


def verify_action(
    action: str,
    context: Mapping[str, Any] | str = "",
    *,
    primary_reasoning: str = "",
    config: SecondModelConfig | Mapping[str, Any] | None = None,
    verifier: Callable[[str], Any] | None = None,
) -> ConsensusResult:
    """Verify a proposed side-effect action via second-model consensus."""
    return _second_model_consensus(
        action=action,
        context=context,
        primary_reasoning=primary_reasoning,
        config=config,
        verifier=verifier,
    )


class ReviewGate:
    """The verdict of :func:`resolve_branch`."""

    __slots__ = ("requires_review", "branch", "observation", "event")

    def __init__(
        self,
        requires_review: bool,
        branch: PlanBranch,
        observation: ObservationProvenance,
        event: Event | None,
    ) -> None:
        self.requires_review = requires_review
        self.branch = branch
        self.observation = observation
        self.event = event

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"ReviewGate(requires_review={self.requires_review}, branch={self.branch.branch_id})"


def verify_observation(
    claim: str,
    screenshot_hash: str,
    dom_snapshot: str | None = None,
    *,
    storage: object | None = None,
    run_id: str | None = None,
    q_vlm_model: str = "unknown",
    dom_check: object | None = None,
    consensus_check: object | None = None,
    second_model: SecondModelConfig | Mapping[str, Any] | None = None,
    model_verifier: Callable[[str], Any] | None = None,
    primary_reasoning: str = "",
) -> ObservationProvenance:
    """Score a perception claim's trust from independent checks.

    The trust tier follows the spec: both checks pass -> ``verified``; a single
    or absent signal -> ``unverified``; two signals that disagree or both fail
    -> ``contested``. Checks are injectable via ``dom_check`` /
    ``consensus_check``, or run through a configured ``second_model`` /
    ``model_verifier``.
    """
    dom_fn = dom_check if callable(dom_check) else _default_dom_consistency

    checks: list[bool] = []
    ran_dom = False
    ran_consensus = False

    if dom_snapshot is not None:
        checks.append(bool(dom_fn(claim, dom_snapshot)))
        ran_dom = True

    if callable(consensus_check):
        checks.append(bool(consensus_check(claim, screenshot_hash)))
        ran_consensus = True
    elif second_model is not None or model_verifier is not None:
        consensus = _second_model_consensus(
            action="verify_observation",
            context={"claim": claim, "dom_snapshot": dom_snapshot or ""},
            primary_reasoning=primary_reasoning,
            claim=claim,
            screenshot_hash=screenshot_hash,
            config=second_model,
            verifier=model_verifier,
        )
        checks.append(consensus.agreed)
        ran_consensus = True

    # A single signal can never fully verify: only when two independent checks
    # both pass do we trust the claim. Two signals that disagree (or both fail)
    # are contested, the strongest manipulation signal.
    if len(checks) <= 1:
        trust = "unverified"
    elif all(checks):
        trust = "verified"
    else:
        trust = "contested"

    if ran_dom and ran_consensus:
        verifier: str | None = "dom+consensus"
    elif ran_dom:
        verifier = "dom_consistency"
    elif ran_consensus:
        verifier = "consensus_only"
    else:
        verifier = None

    obs = ObservationProvenance(
        observation_id=make_id("obs"),
        source="environment_observed",
        trust_level=trust,
        verifier=verifier,
        content_hash=screenshot_hash,
        q_vlm_model=q_vlm_model,
        raw_claim=claim,
    )

    if storage is not None and run_id is not None:
        record_observation(storage, run_id, obs)

    return obs


def record_memory_observation(
    storage: object,
    run_id: str,
    content_hash: str,
    raw_claim: str,
    *,
    observation_id: str | None = None,
) -> Event:
    """Record a memory-derived observation as unverified.

    Memory retrievals are external observations whose trust cannot be
    assumed. Like any ``PERCEPTION_OBSERVED`` they start as
    ``unverified`` and a high-risk plan branch gated on them escalates
    per the Secure Planning Loop. Callers should use the content hash
    of the retrieved record as ``content_hash`` so forensic joins can
    later link a poisoned ``origin_digest`` back to this observation.

    Returns the appended ``PERCEPTION_OBSERVED`` event.
    """
    obs = ObservationProvenance(
        observation_id=observation_id or make_id("obs"),
        source="environment_observed",
        trust_level="unverified",
        verifier="memory_retrieval",
        content_hash=content_hash,
        q_vlm_model="memory",
        raw_claim=raw_claim,
    )
    return record_observation(storage, run_id, obs)


def record_observation(storage: object, run_id: str, obs: ObservationProvenance) -> Event:
    """Append a ``PERCEPTION_OBSERVED`` event carrying the provenance."""
    # storage is a continuum Storage; typed loosely to avoid an import cycle in
    # callers that only hold a duck-typed handle.
    append = storage.append_event  # type: ignore[attr-defined]
    return append(  # type: ignore[no-any-return]
        run_id,
        EventType.PERCEPTION_OBSERVED,
        obs.model_dump(),
        source=Origin.EXTERNAL_AGENT,
    )


def resolve_branch(
    branch: PlanBranch,
    obs: ObservationProvenance,
    *,
    storage: object | None = None,
    run_id: str | None = None,
) -> ReviewGate:
    """Decide whether a branch may proceed or must be reviewed.

    Returns a :class:`ReviewGate`. When ``requires_review`` is true the caller
    must not execute the branch; route it to a human (the existing
    ``request_human`` recovery path), exactly as the spec's
    ``route_to_request_human`` does.
    """
    requires_review = (branch.risk_tier == "high" and obs.trust_level != "verified") or (
        obs.source == "environment_observed" and obs.trust_level == "contested"
    )

    event: Event | None = None
    if storage is not None and run_id is not None:
        append = storage.append_event  # type: ignore[attr-defined]
        event = append(
            run_id,
            EventType.BRANCH_RESOLVED,
            {
                "branch": branch.model_dump(),
                "observation": obs.model_dump(),
                "requires_review": bool(requires_review),
            },
            source=Origin.DETERMINISTIC,
        )

    return ReviewGate(
        requires_review=bool(requires_review),
        branch=branch,
        observation=obs,
        event=event,
    )
