"""Shared recovery presentation components across CLI, TUI, and web dashboard."""

from __future__ import annotations

import html
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from continuum.models import RecoveryMode, StateStatus

__all__ = [
    "VALID_STYLES",
    "human_steps_for_decision",
    "render_attempt_lessons",
    "render_constraint_pins",
    "render_contract",
    "render_decision",
    "render_fatigue_advisory",
    "render_human_steps",
    "render_informed_retry",
    "render_liveness_advisory",
    "render_prefix_trust",
    "render_trajectory_report",
]

VALID_STYLES = ("cli", "tui", "web")


def _validate_style(style: str) -> str:
    if style not in VALID_STYLES:
        raise ValueError(
            f"unsupported render style {style!r}; expected one of {', '.join(VALID_STYLES)}"
        )
    return style


def human_steps_for_decision(
    decision: Any,
    run_id: str,
    *,
    strict_config: bool = False,
) -> list[str]:
    """Derive executable next steps for ``decision`` from live host config."""
    from continuum.gate import DEFAULT_GATE_CONFIG_PATH
    from continuum.reconcilers import (
        DEFAULT_RECONCILERS_PATH,
        ReconcilerConfigError,
        load_reconcilers,
    )
    from continuum.recovery.guidance import human_steps_for

    config_error: str | None = None
    try:
        probed: list[str] = list(load_reconcilers(Path(DEFAULT_RECONCILERS_PATH)))
    except ReconcilerConfigError as exc:
        if strict_config:
            raise
        probed = []
        config_error = str(exc)
    except Exception:
        probed = []

    steps = human_steps_for(
        decision,
        run_id=run_id,
        probed_types=probed,
        gate_configured=Path(DEFAULT_GATE_CONFIG_PATH).exists(),
    )
    return [f"error: {config_error}"] + steps if config_error else steps


def _decision_lines(
    decision: Any,
    *,
    steps: Sequence[str] = (),
    family_blocked: bool = False,
    family_rationale: Sequence[str] = (),
) -> list[str]:
    """Canonical text lines for one RecoveryDecision across CLI and TUI."""
    lines = [
        "CONTINUUM RECOVERY",
        "",
        f"Run: {decision.run_id}",
        f"Checkpoint: v{decision.contract.checkpoint_version}",
        "",
        "State validation:",
    ]
    for entry in decision.validation.report.statuses:
        mark = "[ok]" if entry.status is StateStatus.VALID else "[!!]"
        label = entry.component.value.replace("_", " ")
        identifier = f" {entry.component_id}" if entry.component_id else ""
        detail = f" - {entry.detail}" if entry.detail else ""
        rule = f" [rule:{entry.rule}]" if entry.rule else ""
        lines.append(f"  {mark} {label}{identifier}{detail}{rule}")

    if decision.uncertain_actions:
        lines.append("")
        lines.append("Action ledger:")
        for action in decision.uncertain_actions:
            lines.append(
                f"  [!!] {action.action_type}: outcome unknown (id {action.action_id[:14]})"
            )
    elif decision.restored.from_checkpoint:
        lines.append("")
        lines.append("Action ledger:  [ok] no uncertain side effects")

    lines += ["", f"Recovery decision: {decision.mode.value.upper()}"]
    for reason in decision.rationale:
        lines.append(f"  because {reason}")
    if decision.contract.triggering_risks:
        lines.append("Triggering risks:")
        lines += [f"  {risk_id}" for risk_id in decision.contract.triggering_risks]

    if decision.plan:
        lines += ["", "Repairs required:", decision.plan.render()]

    permitted = decision.next_allowed_action or (
        "continue"
        if decision.mode is RecoveryMode.RESUME
        else "none (settle the repairs above first)"
    )
    lines += ["", f"Next permitted action: {permitted}"]

    if family_blocked and decision.mode is RecoveryMode.RESUME:
        text = "\n".join(lines)
        text = text.replace(
            "Recovery decision: RESUME", "Recovery decision: REQUEST_HUMAN"
        ).replace(
            "Next permitted action: continue",
            "Next permitted action: none (settle the children below first)",
        )
        lines = text.split("\n")
    if family_blocked and family_rationale:
        lines += ["", "FAMILY BLOCKED: children of this run are not resumable."]
        lines += [f"  !! {reason}" for reason in family_rationale]

    if steps:
        lines += ["", "Next steps:"] + [f"  {i}. {step}" for i, step in enumerate(steps, 1)]

    return lines


def render_decision(
    decision: Any,
    style: str = "cli",
    *,
    steps: Sequence[str] = (),
    family_blocked: bool = False,
    family_rationale: Sequence[str] = (),
) -> str:
    """Render a ``RecoveryDecision`` for ``cli``, ``tui``, or ``web``."""
    _validate_style(style)
    if style in ("cli", "tui"):
        return "\n".join(
            _decision_lines(
                decision,
                steps=steps,
                family_blocked=family_blocked,
                family_rationale=family_rationale,
            )
        )

    effective_mode = (
        RecoveryMode.REQUEST_HUMAN
        if (family_blocked and decision.mode is RecoveryMode.RESUME)
        else decision.mode
    )
    permitted = (
        "none (settle the children below first)"
        if (family_blocked and decision.mode is RecoveryMode.RESUME)
        else (
            decision.next_allowed_action
            or (
                "continue"
                if effective_mode is RecoveryMode.RESUME
                else "none (settle the repairs above first)"
            )
        )
    )

    rationale_html = ""
    if decision.rationale:
        rationale_html = (
            "<ul>"
            + "".join(f"<li>because {html.escape(r)}</li>" for r in decision.rationale)
            + "</ul>"
        )

    risk_html = ""
    if decision.contract.triggering_risks:
        risk_html = (
            "<p><b>Triggering risks:</b> "
            + ", ".join(
                f"<code>{html.escape(r)}</code>" for r in decision.contract.triggering_risks
            )
            + "</p>"
        )

    uncertain_html = ""
    if decision.uncertain_actions:
        items = "".join(
            f"<li>[!!] {html.escape(a.action_type)}: outcome unknown (id {html.escape(a.action_id[:14])})</li>"
            for a in decision.uncertain_actions
        )
        uncertain_html = f"<p><b>Action ledger:</b></p><ul>{items}</ul>"
    elif decision.restored.from_checkpoint:
        uncertain_html = "<p><b>Action ledger:</b> [ok] no uncertain side effects</p>"

    repairs_html = ""
    if decision.plan:
        repairs_html = (
            f"<p><b>Repairs required:</b></p><pre>{html.escape(decision.plan.render())}</pre>"
        )

    family_html = ""
    if family_blocked and family_rationale:
        family_items = "".join(f"<li>!! {html.escape(r)}</li>" for r in family_rationale)
        family_html = (
            '<div class="continuum-family-blocked">'
            "<p><b>FAMILY BLOCKED:</b> children of this run are not resumable.</p>"
            f"<ul>{family_items}</ul></div>"
        )

    validation_rows = "".join(
        f"<tr><td>{html.escape(e.component.value)}</td>"
        f"<td>{'[ok]' if e.status is StateStatus.VALID else '[!!]'} {html.escape(e.status.value)}</td>"
        f"<td>{html.escape(e.detail or '')}</td></tr>"
        for e in decision.validation.report.statuses
    )
    validation_html = (
        '<h2>Validation</h2><table border="1" cellpadding="4">'
        "<tr><th>Component</th><th>Status</th><th>Detail</th></tr>"
        f"{validation_rows}</table>"
    )

    steps_html = render_human_steps(steps, style="web")
    retry_html = render_informed_retry(getattr(decision, "informed_retry", None), style="web")

    return (
        '<div class="continuum-decision">'
        f"<h2>Recovery decision: {html.escape(effective_mode.value.upper())}</h2>"
        f"<p>Run: <code>{html.escape(str(decision.run_id))}</code> | "
        f"Checkpoint: v{decision.contract.checkpoint_version} | "
        f"Next permitted action: <code>{html.escape(str(permitted))}</code></p>"
        f"{rationale_html}{risk_html}{uncertain_html}{repairs_html}"
        f"{family_html}{steps_html}{retry_html}{validation_html}</div>"
    )


def render_contract(contract: Any, style: str = "cli") -> str:
    """Render a ``RecoveryContract`` in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    from continuum.recovery.contract import render_contract as _render_contract_text

    text = _render_contract_text(contract)
    if style in ("cli", "tui"):
        return text
    return f'<div class="continuum-contract"><pre>{html.escape(text)}</pre></div>'


def render_human_steps(steps: Sequence[str], style: str = "cli") -> str:
    """Render numbered operator next steps in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if not steps:
        return ""
    if style in ("cli", "tui"):
        return "Next steps:\n" + "\n".join(f"  {i}. {step}" for i, step in enumerate(steps, 1))
    items = "".join(f"<li>{html.escape(step)}</li>" for step in steps)
    return f'<div class="continuum-next-steps"><b>Next steps:</b><ol>{items}</ol></div>'


def render_informed_retry(block: dict[str, Any] | None, style: str = "cli") -> str:
    """Render an informed-retry summary block in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if not block:
        return ""
    from continuum.recovery.summary import render_informed_retry as _render_retry_lines

    lines = _render_retry_lines(block)
    if not lines:
        return ""
    if style in ("cli", "tui"):
        return "What previous attempts changed (informed retry):\n" + "\n".join(
            f"  {line}" for line in lines
        )
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return (
        '<div class="continuum-informed-retry">'
        "<b>What previous attempts changed (informed retry):</b>"
        f"<ul>{items}</ul></div>"
    )


def render_attempt_lessons(lessons: Sequence[Any] | None, style: str = "cli") -> str:
    """Render attempt lessons in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if not lessons:
        return ""
    from continuum.recovery.summary import render_attempt_lesson

    lines: list[str] = []
    for lesson in lessons:
        lines.extend(render_attempt_lesson(lesson))
    if not lines:
        return ""
    if style in ("cli", "tui"):
        return "Attempt lessons:\n" + "\n".join(f"  {line}" for line in lines)
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return f'<div class="continuum-attempt-lessons"><b>Attempt lessons:</b><ul>{items}</ul></div>'


def render_trajectory_report(report: Any | None, style: str = "cli") -> str:
    """Render a trajectory report in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if report is None:
        return ""
    from continuum.analysis.trajectory_report import render_trajectory_report as _render_lines

    lines = _render_lines(report)
    if not lines:
        return ""
    text = "\n".join(lines)
    if style in ("cli", "tui"):
        return text
    return f'<div class="continuum-trajectory"><pre>{html.escape(text)}</pre></div>'


def render_liveness_advisory(advisory: dict[str, Any] | None, style: str = "cli") -> str:
    """Render a liveness health advisory in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if advisory is None:
        return ""
    from continuum.recovery.health import advisory_text

    text = advisory_text(advisory)
    if style in ("cli", "tui"):
        return text
    css = "#c00" if advisory.get("breached") else "#0a0"
    body = text[len("Liveness: ") :] if text.startswith("Liveness: ") else text
    return (
        f'<div style="margin:8px 0;padding:8px;border:1px solid {css}">'
        f"<b>Liveness:</b> {html.escape(body)}"
        f"</div>"
    )


def render_fatigue_advisory(advisory: dict[str, Any] | None, style: str = "cli") -> str:
    """Render a reviewer fatigue advisory in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if advisory is None:
        return ""
    from continuum.recovery.fatigue import advisory_text

    text = advisory_text(advisory)
    if style in ("cli", "tui"):
        return text
    css = "#c00" if advisory.get("fatigued") else "#0a0"
    body = text[len("Reviewer fatigue: ") :] if text.startswith("Reviewer fatigue: ") else text
    return (
        f'<div style="margin:8px 0;padding:8px;border:1px solid {css}">'
        f"<b>Reviewer fatigue:</b> {html.escape(body)}"
        f"</div>"
    )


def render_constraint_pins(block: dict[str, Any] | None, style: str = "cli") -> str:
    """Render constraint pin verification status in ``cli``, ``tui``, or ``web`` style."""
    _validate_style(style)
    if not block:
        return ""
    pins = block.get("pins", {})
    flagged = block.get("flagged", [])
    if style in ("cli", "tui"):
        if not flagged:
            return ""
        lines = ["CONSTRAINT PINS: flagged pins require attention"]
        for pin_id in sorted(flagged):
            info = pins.get(pin_id, {}) if isinstance(pins, dict) else {}
            status = info.get("status", "unknown")
            prefix = info.get("sha256_prefix", "????????")
            flag = info.get("flag")
            suffix = f" -- {flag}" if flag else ""
            lines.append(f"  [!!] {pin_id}:{prefix} {status}{suffix}")
        return "\n".join(lines)

    if not pins:
        return ""
    rows = ""
    for pin_id in sorted(pins.keys()):
        info = pins[pin_id]
        status = html.escape(str(info.get("status", "")))
        prefix = html.escape(str(info.get("sha256_prefix", "")))
        is_flagged = " flagged" if pin_id in flagged else ""
        rows += (
            f"<tr><td>{html.escape(str(pin_id))}</td>"
            f"<td>{status}</td><td>{prefix}</td><td>{is_flagged}</td></tr>"
        )
    flagged_str = ", ".join(html.escape(str(p)) for p in flagged) if flagged else "none"
    return (
        '<div style="margin:8px 0;padding:8px;border:1px solid #c00">'
        f"<b>Constraint pins:</b> flagged: {flagged_str}"
        '<table border="1" cellpadding="4"><tr><th>Pin</th><th>Status</th>'
        f"<th>Prefix</th><th>Flag</th></tr>{rows}</table></div>"
    )


def render_prefix_trust(advisory: dict[str, Any] | None, style: str = "cli") -> str:
    """Render advisory prefix-trust breakdown across CLI, TUI, and dashboard."""
    _validate_style(style)
    if not advisory:
        return ""
    breakdown = advisory.get("breakdown", {})
    score = float(advisory.get("trust_score", 1.0))
    role = float(breakdown.get("role", 1.0))
    goal = float(breakdown.get("goal", 1.0))
    evidence = float(breakdown.get("evidence", 1.0))
    if style in ("cli", "tui"):
        return (
            f"Prefix trust: {score:.3f} (role={role:.3f} goal={goal:.3f} evidence={evidence:.3f})"
        )
    return (
        '<div style="margin:8px 0;padding:8px;border:1px solid #ccc">'
        f"<b>Advisory prefix trust:</b> {score:.3f} "
        f"(role={role:.3f} goal={goal:.3f} evidence={evidence:.3f})"
        "</div>"
    )
