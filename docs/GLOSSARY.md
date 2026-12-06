# Glossary of Recovery Terms

Every term here is used in issues and in code. Definitions point to the implementation so they can be verified, not inferred.

- **Anchor**  
  A checkpoint or ledger entry that must survive cleanup and compaction. In code a checkpoint with `trigger in ANCHOR_TRIGGERS` (`src/continuum/checkpoint/policy.py:82`) -- `CheckpointTrigger.RECOVERY` (`src/continuum/checkpoint/policy.py:74`) for the state a decision judged unsafe to continue from, or `CheckpointTrigger.COMPACTION` for the seal a compacted run's live tail starts from -- and a ledger entry with `anchor == True` (`src/continuum/recovery/ledger.py:234`) are anchors.
  `CheckpointManager.prune` and `RecoveryLedger.compact` keep anchors while dropping older ephemeral entries. See `src/continuum/recovery/cleanup.py:24` for the cleanup rule that preserves referenced anchors.

- **Lease**  
  A short lived, per run ownership claim that prevents two recoveries from acting as authority at once. Implemented by `LeaseCoordinator` in `src/continuum/concurrency/lease.py:53`. The recovery ledger can be constructed with a `LeaseCoordinator` (`src/continuum/recovery/ledger.py:554`) so `append_decision` and `record_attempt` acquire the lease for the run. `Phase 4` added the `RECOVERY` trigger to `CheckpointTrigger` and the `StateCheckpoint.reason` field so a lease protected anchor can be created atomically via `CheckpointManager.checkpoint_on_recovery`.

- **Contract**  
  The machine readable verdict `RecoveryContract` (`src/continuum/models.py:1677`) sealed by hash. It carries `recovery_status`, `checkpoint_version`, `verified` and `invalidated` lists, `required_actions`, a single `next_allowed_action`, plus the Phase 1 fields `evidence` and `reason`. Built by `build_contract` in `src/continuum/recovery/contract.py:377` and surfaced by `RecoveryEngine.assess`. The contract is the single permitted next step. Rendering is in `src/continuum/recovery/contract.py`.

- **Provenance**  
  The three orthogonal axes that trace a fact back to its origin: `Origin` (who asserted it, `src/continuum/models.py:220`), `TrustLevel` (how verified it is, `src/continuum/security/provenance.py:27`), and `StateStatus` (what validity state it is in, `src/continuum/models.py:117`). `src/continuum/provenance_map.py:60` projects these onto `CanonicalProvenance` without deleting the source enums. `ProvenanceView` carries all three source values alongside the canonical labels.

- **Checkpoint**  
  A sealed `StateCheckpoint` (`src/continuum/models.py:1766`) bundling the projected `SemanticState` at a version, the event cursor it covers, and the `EnvironmentSnapshot` it was verified against. Created in `src/continuum/checkpoint/manager.py:226` via `checkpoint`, restored via `restore` which replays events recorded after the checkpoint. The checkpoint policy that decides when to write lives in `src/continuum/checkpoint/policy.py:54`.

- **EnvironmentSnapshot**  
  A capture of the current external world for a run (`src/continuum/models.py:1630`). Each `EnvResource` (`src/continuum/models.py:1618`) records a named resource and its version or checksum. Comparison of a checkpoint environment and a live environment drives `EnvironmentDiff` and the validator's staleness propagation.

- **Validation**  
  `StateValidator` in `src/continuum/state/validator.py:259` decides per component whether the checkpointed state is still true against the live environment. Staleness propagates `dependency -> evidence -> finding -> decision`. This propagation is mirrored by the `DependencyGraph` in `src/continuum/recovery/impact.py:53` for localized repair.

- **Ledger**  
  The append only, tamper evident `RecoveryLedger` (`src/continuum/recovery/ledger.py:547`) over a `LedgerBackend` (memory or JSONL file). Entries are hash chained from `GENESIS`. `verify` reports the last trusted index. `record_attempt` tracks retry counts and writes an anchored `human_required` gate when a threshold is reached. `compact` drops a prefix while re sealing the chain. Reconciliation (`reconcile`) detects drift between the ledger chain and the live state version.

- **Repair plan**  
  `RepairPlan` in `src/continuum/recovery/planner.py:148` listing ordered `RepairStep`s derived from validation statuses and uncertain actions (`plan_repairs`). Steps are ordered so inputs are re-derived before consumers.

- **Adapter action**  
  `AdapterAction` (`src/continuum/adapters/actions.py:31`) is the uniform `name + params + dep_scope` operation that every adapter emits. `AdapterResult` carries the outcome. `run_action` is the facade over `AgentAdapter.intercept_action` where the ledger provides idempotency and the telemetry hook (`on_event`, issue 162) can observe each execution.

- **Telemetry**
  Optional observer callback `on_event` on `run_action` (`src/continuum/adapters/actions.py:86`). Disabled by default. Receives `(AdapterAction, AdapterResult)` for every execution, whether completed or failed. A raising observer is suppressed so observability cannot break the action it observes.

- **Liveness**
  Silence as a recovery signal. Cadence contracts in `src/continuum/recovery/health.py` declare how long each phase may go quiet; `continuum watch` evaluates the log against them, appending `LIVENESS_SILENCE_DETECTED` on breach and `LIVENESS_RECOVERED` on recovery (`src/continuum/events.py`). Breach is advisory: it informs the engine decision without replacing validation.

- **Admissibility**
  Whether a restore point is safe to resume from. `check_admissibility` in `src/continuum/state/validator.py` verifies the checkpoint against ledger history, and the engine refuses an inadmissible anchor (`src/continuum/recovery/engine.py:459`) instead of resuming into a commitment the log contradicts.

- **Risk policy**
  The `.continuum/risk-policy.json` mapping from external risk names to recovery modes, loaded by `load_risk_policy` in `src/continuum/recovery/risk.py`. Operators may only tighten defaults, never loosen them. Matching risks arrive as `RISK_OBSERVED` events and land in the contract's `triggering_risks` section.
- **RiskObservedPayload / observed_risks**
  The typed schema for a `RISK_OBSERVED` payload (`src/continuum/models.py`, issue #1421) and the list of folded observations on `SemanticState`. A signal records what a monitor *saw*: it lands in `observed_risks` without minting a state version, since an observation changes what the projection knows rather than what the run is.

- **Escalation policy**
  The `.continuum/escalation.json` file that budgets human attention instead of spending it: an `hourly_prompt_cap`, a `batch_window_seconds` buffering window, a `blast_radius_threshold` above which an item skips batching and interrupts at once, and `risk_weights` per action type or resource class. Loaded by `load_escalation_policy` and scored by `evaluate_action_risk` in `src/continuum/recovery/escalation.py`. A missing file means the fail-safe default; a present but invalid file raises `EscalationPolicyError` rather than guessing a risk posture the operator never chose. Nothing reads it yet: the deferred review queue (#1410) and the fatigue telemetry (#1411) are its consumers.

- **Authority probes**
  External subprocess checks that settle whether a consumed authority is still valid. Configured in `reconcilers.json` and executed by `probe_authority_verdict` in `src/continuum/reconcilers.py:498`, fed the recorded consumption payload on stdin so verification never depends on the agent being assessed.

- **EXTERNAL_MONITOR**
  The `Origin` value (`src/continuum/models.py:255`) for facts observed by outside systems rather than asserted by the agent: risk witnesses, probe verdicts, liveness readings. Marks data the run consumes but no agent self-certified.

- **AUTHORITY_RECONCILED**
  The event (`src/continuum/events.py`) recording a probe's verdict on a consumed authority. A definitive valid verdict clears the consumed mark and unblocks resume; anything else keeps the run blocked. Every probe result is hash-chained, so the audit trail preserves each one.

- **Authority lifecycle**  
  Consumed credentials and single-use grants, tracked so a restore cannot resurrect authority the world has already spent. `record_authority_consumed` in `src/continuum/actions/authority.py:25` appends one `AUTHORITY_CONSUMED` event per use, hash-chained and bounded, so consumption is recorded on the log rather than asserted from checkpointed state. `scan_grants` (`src/continuum/actions/grants.py:100`) folds the action events into a per-key view of `SpentGrant` (`src/continuum/actions/grants.py:89`): a grant whose attempt reached a terminal status counts as spent, and the ledger refuses a later claim carrying the same grant with `GrantDenied` before anything fires.

- **Reviewer fatigue**  
  The human gate's interruption budget. A run that interrupts a reviewer for every action the ledger cannot settle floods them, and a flooded reviewer approves without reading, which makes the gate worth less than no gate at all. `load_escalation_policy` in `src/continuum/recovery/escalation.py:131` reads a declarative `.continuum/escalation.json` (hourly prompt cap, batching window, blast-radius threshold, risk weights per action type) and `evaluate_action_risk` (`src/continuum/recovery/escalation.py:195`) scores each action against it: the cheap batch behind the window, only the ones whose blast radius clears the threshold interrupt at once.

- **Replay guard**  
  A portable verdict table for code a framework re-executes (issue #237). LangGraph re-runs a node on interrupt-resume, so a side effect inside it fires twice. `evaluate` in `src/continuum/replayguard.py:136` classifies the intended action against the folded ledger into a `GuardKind` (`src/continuum/replayguard.py:49`): `ALLOW` (live claim, execute now), `SKIP_DUPLICATE` (completed already, return the memoised result), `BLOCK_UNCERTAIN` (outcome in doubt, reconcile first), `DENY_UNCLAIMED` (no claim registered), `DENY_RECLAIM` (attempt closed). `protected_call` (`src/continuum/replayguard.py:270`) is the reference claim-execute-settle wrapper, and `langgraph_protected_node` (`src/continuum/replayguard.py:371`) turns it into a graph-node decorator so an interrupt-resume replay becomes a cache hit.

- **Precondition gate**  
  What a fork, restore, or merge must account for before it executes (issue #406). `derive` in `src/continuum/recovery/preconditions.py:197` is a pure, deterministic, read-only fold over the event prefix bounded by `EditPoint` (`src/continuum/recovery/preconditions.py:89`). It reports approvals granted in the span and never revoked (`unsettled_authorizations`), completed actions a surviving step still references (`depended_results`), and ledger slots still holding an unresolved outcome (`uncertain_slots`), each item carrying the sequence number of the event that asserts it, so a caller can refuse to cut a branch across an unresolved side effect instead of discovering it afterwards.

- **Wire conformance**  
  A black-box check that any CONTINUUM server speaks the documented protocol. `run_wire_conformance` in `src/continuum/serve/conformance.py:292` drives a live server over HTTP -- versioned headers, `/healthz`, `/openapi.json`, the idempotent claim and replay endpoints, the checkpoint and resume contract, the audit log, and the canonical error schema -- and collects the verdicts into a `WireConformanceReport` (`src/continuum/serve/conformance.py:46`). Every request and response is validated against the OpenAPI document the server itself serves (#1895), so a handler that demands a parameter its spec omits, or omits a field its spec requires, fails the suite rather than passing on status codes alone.

Reference from the master plan: these terms appear throughout `docs/CONTINUUM_MASTER_PLAN.md` and `docs/ARCHITECTURE_EVOLUTION.md`. The walkthrough in `docs/recovery_walkthrough.md` shows them interacting in one concrete failure.
