## Core Concepts

### Semantic Checkpoints

Not a conversation dump. Not a full state snapshot. A compact, inspectable, versioned representation of what the agent actually needs to continue:

```json
{
  "run_id": "run_4821",
  "goal": {
    "description": "Analyze 10,000 documents for evidence supporting hypothesis X",
    "version": 3
  },
  "progress": { "completed": 3421, "pending": 6579, "failed": 3 },
  "decisions": [
    {
      "decision": "Only include peer-reviewed studies",
      "reason": "User requirement",
      "evidence": ["user_instruction_001"],
      "status": "valid"
    }
  ],
  "findings": [
    {
      "id": "finding_17",
      "claim": "Strong correlation observed in dataset subset A",
      "evidence": ["paper_128"],
      "confidence": 0.91
    }
  ],
  "pending_work": [
    "Search 2019-2022 literature",
    "Resolve contradictory evidence"
  ],
  "external_dependencies": [
    { "resource": "dataset", "version": "v3" }
  ]
}
```

### State Validation

CONTINUUM never blindly trusts an old checkpoint. Before recovery, every component is independently verified:

```
CHECKPOINT
     |
     v
STATE VALIDATOR
     |
     +-- environment unchanged?
     +-- dependencies unchanged?
     +-- permissions unchanged?
     +-- external actions still valid?
     +-- evidence still available?
     +-- goals still valid?
     +-- previous decisions still valid?
             |
             v
       VALID / STALE / CONFLICT
```

Every semantic state component carries a status:

| Component    | Status       |
|:------------|:------------|
| Goal         | `VALID`      |
| Progress     | `VALID`      |
| Decision #12 | `STALE`      |
| Evidence #81 | `VALID`      |
| Dataset      | `CONFLICTED` |
| Approval     | `EXPIRED`    |

### Idempotent Action Ledger

External side effects are tracked. If the agent crashes after creating GitHub issue #481, CONTINUUM prevents re-creation on recovery:

```
Agent:     Create GitHub issue.
CONTINUUM: Action already completed. External ID: #481. Returning previous result.
```

Action states: `PLANNED` > `STARTED` > `COMPLETED` / `FAILED` / `UNKNOWN` / `COMPENSATED` / `REQUIRES_REVIEW`

If the outcome of a side effect is uncertain, CONTINUUM raises `UNKNOWN_SIDE_EFFECT` instead of silently retrying.

### Recovery Modes

| Mode               | Trigger                           |
|:-------------------|:----------------------------------|
| `RESUME`           | Checkpoint fully valid            |
| `REPAIR_AND_RESUME`| Checkpoint partially stale        |
| `ROLLBACK`         | Critical state corrupted          |
| `WAIT`             | Dependency temporarily unavailable|
| `REQUEST_HUMAN`    | Side effect outcome uncertain     |
| `REPLAN`           | Re-run recovery from a recorded plan |
| `ABORT`            | Unrecoverable conflict            |

### Commitment Graph and Restore-Point Admissibility

A checkpoint can be locally valid yet semantically invalid to resume from
when downstream committed work depended on state produced after it. This is
the DART admissibility problem (arXiv:2605.23311). CONTINUUM records for
each completed action which inputs it consumed: checkpoint version,
event positions, component ids and prior action ids. On resume, the validator
walks forward from the checkpoint: if any completed action consumed an input
after the checkpoint, the checkpoint is inadmissible for plain RESUME. The
engine maps this to REPAIR_AND_RESUME when the commitment is re-derivable
(event or component) and to REQUEST_HUMAN when it involves the prior action
graph. The sealed contract lists each blocking commitment with its chain
position, so the refusal is machine-readable and auditable. Empty or absent
consumed_inputs remains admissible for backward compatibility.

### Recovery Contract

Before allowing resume, CONTINUUM generates a deterministic, machine-readable contract:

```json
{
  "run_id": "run_4821",
  "recovery_status": "SAFE_TO_RESUME",
  "verified": ["goal", "completed_documents", "evidence"],
  "invalidated": ["dataset_v3"],
  "required_actions": ["revalidate experiment results"],
  "next_allowed_action": "revalidate_dataset"
}
```

### Constraint Pinning

Standing governance constraints live in the operator-owned
`.continuum/constraints.json` registry, outside the agent's context. The
loader in `continuum.security.constraints` validates the schema and rejects
anything not operator-authored: pins whose origin is self-certified
(`EXTERNAL_AGENT`, `LLM`, `IMPORTED`) never load, matching the
no-self-certification guarantee used everywhere else. Each pin is recorded
in the hash-chained log as `CONSTRAINT_PINNED` with a digest of its text.

At compaction and checkpoint boundaries, `reinject_constraint_pins` verifies
each pin against the live tail, re-injects the pinned text verbatim through
the checkpoint manager hook, and records the outcome as
`CONSTRAINT_PINS_VERIFIED` or `CONSTRAINT_PIN_DROPPED`. The seams that
render recovery context (resume briefing, dashboard, MCP read tools, and
the CLI report paths) surface pin status through the shared
`constraint_pins_payload`, including the confirmation deadline computed from
`pinned_at + grace_seconds`. A dropped, unanchored, or violated `hard` pin
escalates the open branch to `REQUIRES_REVIEW` in the recovery engine
(issue #1414); softer pins report status without changing the verdict.

Limitations, honestly: pinning defends the boundary CONTINUUM controls.
It cannot defend against an adversary who can also suppress the pin buffer,
rewrite the registry file, or flood the context so aggressively that every
seam is bypassed before verification runs. It preserves the operator's
rules across compaction; it does not make the agent obey them, and it is
not a memory system: pinned constraints are operator-authored rules, not
learned facts. The full guide, including the fault-injection tests that
simulate the volume and summarizer-injection compaction variants, is in
[docs/guides/constraint-pinning.md](../docs/guides/constraint-pinning.md).

### Liveness Watchdog

Silence is a recovery signal. A run whose last event is older than its
cadence contract allows may be deadlocked, wedged on a hung tool call, or
killed outside CONTINUUM's visibility, and no event-driven trigger can
fire to notice. The cadence contract (`.continuum/liveness.json`, loaded by
`continuum.recovery.health.load_cadence_contract`) declares
`max_silence_seconds` plus per-phase overrides such as `open_claim`, and is
operator-editable per run. Read paths (validate, resume, dashboard, MCP
read tools, and `continuum watch`) evaluate the contract against the last
append timestamp with an injectable clock, so tests never sleep.

`continuum watch` is the active form: on a breach it appends
`LIVENESS_SILENCE_DETECTED` to the hash-chained log, on recovery
`LIVENESS_RECOVERED`, and it can notify by webhook with fail-open
delivery. The recovery engine maps a breach to `WAIT`, never an automatic
rollback: silence is an observable fact, not a diagnosis, and waking a
stale run needs a human decision. Resume contracts therefore carry a
liveness section (last append age, breach state) for the fresh session.

Limitations, honestly: watchdog granularity is bounded by whoever runs
the read path. A fully isolated crashed host is invisible until something
polls it, and a run that keeps appending heartbeats without progressing
looks alive to this signal. The watchdog asserts that nothing happened;
it never infers why, and it never kills, restarts, or supervises the run.
The operator guide is in
[docs/guides/liveness-watch.md](../docs/guides/liveness-watch.md).

---

