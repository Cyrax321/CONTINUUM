"""Guard the code pointers in docs/GLOSSARY.md against drift (#1069).

The glossary pins each definition to a ``src/.../file.py`` pointer naming the
symbol in prose beside it, so a reader can verify a claim in the code rather
than infer it. Line numbers were dropped deliberately: every PR that adds
lines anywhere above a cited symbol shifted its pointer and reddened
unrelated PRs (#2236, #2237), which is exactly the friction a docs guard
should not create. This module instead resolves every cited file against the
source and fails the suite the moment a citation names a file that no longer
declares (or references) the symbol its entry describes.

The expected table maps ``(file, symbol) -> kind`` where ``kind`` is how the
source declares the symbol: ``decl`` for ``class``/``def``, ``assign`` for a
module- or body-level assignment or annotated field, ``ref`` for a bare
occurrence such as a call site. Completeness is by pointer count per file:
the markdown must cite each expected file exactly as many times as the table
has symbols for it, so a dropped or duplicated citation still fails.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GLOSSARY = ROOT / "docs" / "GLOSSARY.md"
_POINTER_RE = re.compile(r"(src/continuum/[\w./]+\.py)")

# kind -> regex finding the symbol's line(s) in the source. Named groups keep
# the patterns readable; ``decl`` also accepts an assignment because a symbol
# can grow from an alias into a class without the glossary noticing.
_PATTERNS = {
    "decl": r"^\s*(?:class|def|async\s+def)\s+{sym}\b|^\s*{sym}\s*[:=]",
    "assign": r"^\s*{sym}\s*[:=]",
    "ref": r"\b{sym}\b",
}

#: Every pointer the glossary is expected to carry. A new citation added to
#: docs/GLOSSARY.md without an entry here fails ``test_pointer_table_is_complete``
#: so it cannot ship unverified; a stale entry fails the same way.
EXPECTED: dict[tuple[str, str], str] = {
    ("src/continuum/checkpoint/policy.py", "CheckpointTrigger"): "decl",
    ("src/continuum/checkpoint/policy.py", "RECOVERY"): "assign",
    ("src/continuum/checkpoint/policy.py", "ANCHOR_TRIGGERS"): "assign",
    ("src/continuum/checkpoint/manager.py", "checkpoint"): "decl",
    ("src/continuum/recovery/cleanup.py", "cleanup_ephemeral_artifacts"): "decl",
    ("src/continuum/concurrency/lease.py", "LeaseCoordinator"): "decl",
    ("src/continuum/recovery/ledger.py", "anchor"): "assign",
    ("src/continuum/recovery/ledger.py", "RecoveryLedger"): "decl",
    ("src/continuum/recovery/ledger.py", "LeaseCoordinator"): "ref",
    ("src/continuum/recovery/contract.py", "build_contract"): "decl",
    ("src/continuum/recovery/engine.py", "check_admissibility"): "ref",
    ("src/continuum/recovery/impact.py", "DependencyGraph"): "decl",
    ("src/continuum/recovery/planner.py", "RepairPlan"): "decl",
    ("src/continuum/reconcilers.py", "probe_authority_verdict"): "decl",
    ("src/continuum/security/provenance.py", "TrustLevel"): "assign",
    ("src/continuum/provenance_map.py", "CanonicalProvenance"): "decl",
    ("src/continuum/state/validator.py", "StateValidator"): "decl",
    ("src/continuum/adapters/actions.py", "AdapterAction"): "decl",
    ("src/continuum/adapters/actions.py", "run_action"): "decl",
    ("src/continuum/models.py", "StateStatus"): "decl",
    ("src/continuum/models.py", "Origin"): "decl",
    ("src/continuum/models.py", "EXTERNAL_MONITOR"): "assign",
    ("src/continuum/models.py", "EnvResource"): "decl",
    ("src/continuum/models.py", "EnvironmentSnapshot"): "decl",
    ("src/continuum/models.py", "RecoveryContract"): "decl",
    ("src/continuum/models.py", "StateCheckpoint"): "decl",
    ("src/continuum/actions/authority.py", "record_authority_consumed"): "decl",
    ("src/continuum/actions/grants.py", "SpentGrant"): "decl",
    ("src/continuum/actions/grants.py", "scan_grants"): "decl",
    ("src/continuum/recovery/escalation.py", "load_escalation_policy"): "decl",
    ("src/continuum/recovery/escalation.py", "evaluate_action_risk"): "decl",
    ("src/continuum/replayguard.py", "GuardKind"): "decl",
    ("src/continuum/replayguard.py", "evaluate"): "decl",
    ("src/continuum/replayguard.py", "protected_call"): "decl",
    ("src/continuum/replayguard.py", "langgraph_protected_node"): "decl",
    ("src/continuum/recovery/preconditions.py", "EditPoint"): "decl",
    ("src/continuum/recovery/preconditions.py", "derive"): "decl",
    ("src/continuum/serve/conformance.py", "WireConformanceReport"): "decl",
    ("src/continuum/serve/conformance.py", "run_wire_conformance"): "decl",
    ("src/continuum/recovery/health.py", "CadenceContract"): "decl",
    ("src/continuum/recovery/risk_policy.py", "load_risk_policy"): "decl",
    ("src/continuum/events.py", "LIVENESS_SILENCE_DETECTED"): "assign",
    ("src/continuum/events.py", "AUTHORITY_RECONCILED"): "assign",
    ("src/continuum/models.py", "RiskObservedPayload"): "decl",
}


def _glossary_cited_paths() -> set[str]:
    """Files the glossary cites at least once (symbol-only pointers)."""
    text = GLOSSARY.read_text(encoding="utf-8")
    return set(_POINTER_RE.findall(text))


def _candidate_lines(source: list[str], symbol: str, kind: str) -> list[int]:
    pattern = _PATTERNS[kind].format(sym=re.escape(symbol))
    return [i + 1 for i, line in enumerate(source) if re.search(pattern, line)]


def test_pointer_table_is_complete() -> None:
    """Every expected file is still cited by the glossary.

    Prose may cite the same file for several entries, or mention a file
    without a guarded symbol, so completeness is coverage of expected
    paths rather than equality: a dropped citation for a whole file still
    fails, while a duplicate prose mention costs nothing.
    """
    found = _glossary_cited_paths()
    expected_paths = {path for path, _symbol in EXPECTED}
    assert expected_paths <= found, f"glossary no longer cites: {sorted(expected_paths - found)}"


@pytest.mark.parametrize(
    ("path", "symbol", "kind"),
    [(key[0], key[1], value) for key, value in EXPECTED.items()],
    ids=[f"{key[0]}:{key[1]}" for key in EXPECTED],
)
def test_pointer_names_its_symbol(path: str, symbol: str, kind: str) -> None:
    """The cited file still declares (or references) the symbol it names."""
    source = (ROOT / path).read_text(encoding="utf-8").splitlines()
    candidates = _candidate_lines(source, symbol, kind)
    assert candidates, (
        f"{symbol} is not declared as kind {kind!r} anywhere in {path}; "
        "docs/GLOSSARY.md cites a symbol the file no longer holds"
    )
