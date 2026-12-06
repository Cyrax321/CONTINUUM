# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Test counts: ~5450 collected on a minimal env.

### Added
- **Green-main CI fixes: adapter identity, glossary pointer, MCP tool counts.**
  `test_get_adapter_resolves_all_builtin_classes` now imports the OpenAI adapter
  inside the test (the no-SDK reload tests replace its class objects in
  `sys.modules`). Glossary pointer for `check_admissibility` corrected to
  `engine.py:459` in both `docs/GLOSSARY.md` and the test expectation table.
  Stale "14 tools" claims corrected to the served 20 (5 read-only, 15 mutating)
  in `docs/diagrams/architecture.md`, `docs/architecture.html`, and
  `docs/index.html`. Two Python 3.14 expectation updates: `Optional[str]`
  rendering and the TypeError wording.
- **Coverage for PLAN_UPSERT refusals, trajectory-report dedupe, and pin guards
  (#2120).**
  `tests/test_projection.py` asserts each of `plan_upsert`'s seven malformed-unit
  `ProjectionError` messages exactly, the status mapping and `depends_on`
  pass-through for a well-formed upsert, both `trajectory_report` dedupe arms
  plus window-end sorting, `project_incremental`'s unknown-mode `ValueError`,
  and `_condense`'s empty-reason fallback. `tests/test_projection_pins.py`
  covers `_pin_marker_for_id`, the exact `grace_deadline` computation and its
  overflow fallback to `None`, and pins the current naive-`pinned_at` raise.
  Tests only, no runtime change.
- **Provenance DOT paging and caused_by on evidence and finding payloads (#597).**
  `continuum provenance --dot --limit N --offset M` now pages DOT output the same
  display-only way as the text listing (edges appear only when both endpoints are
  on the page; invalid bounds are refused like the text path), and `to_dot` gained
  matching keyword-only `limit`/`offset` parameters with unchanged default output.
  `EVIDENCE_ADDED` and `FINDING_ADDED` payloads now carry `caused_by` under the same
  32-id, 1-128-char caps and unknown-id refusal as decisions and actions, via new
  `EvidencePayload` and `FindingPayload` models and writer validation on every
  storage backend. Covered by `tests/test_provenance_paging.py` and
  `tests/test_provenance_caused_by.py`.
- **MCP escalation policy and deferred review documentation (#296).**
  `docs/api/mcp.md` gains an Escalation policy and deferred review section: the
  `.continuum/escalation.json` schema and fail-safe defaults, deterministic risk
  scoring, `continuum_confirm` parking behaviour for below-threshold actions
  (authenticated and allowlisted, confirmation secret waived only because parking
  grants nothing), and the `continuum review` operator surface with its
  hash-chained fatigue telemetry events. Docs only; behaviour shipped in #1409 to #1411.
- **Liveness watchdog concept documentation (#302).**
  `references/concepts.md` gains a Liveness Watchdog section covering the cadence
  contract schema, read-path evaluation with injected clocks, the
  `LIVENESS_SILENCE_DETECTED` / `LIVENESS_RECOVERED` events, breach mapping to `WAIT`,
  `continuum watch` with fail-open webhooks, and honest limitations. Docs only.
- **Constraint pinning concept documentation (#301).**
  `references/concepts.md` gains a Constraint Pinning section covering the operator-owned
  registry and origin checks, `CONSTRAINT_PINNED` / `CONSTRAINT_PINS_VERIFIED` /
  `CONSTRAINT_PIN_DROPPED` events, hard-pin escalation to `REQUIRES_REVIEW`, pin status in
  recovery context, and an honest limitations paragraph. Docs only; behaviour was pinned
  by the #1412 to #1414 sub-issues and their tests.
- **Published token/storage cost table for the four durability strategies (#297).**
  `benchmarks/run.py` now aggregates `run_four_strategies_benchmark` results (checkpoint
  bytes written, bytes read at resume, revalidation calls, resume and replay token
  estimates, duplicate side effects) into a markdown table that the nightly publish
  regenerates inside the bench block of `references/bench.md` and the README.
  `references/bench.md` gains the methodology, a committed total=100 snapshot, and a
  crossover analysis measured at totals 50, 100, and 200. Tests pin the aggregation
  and the cost relationships between strategies on identical scenarios.
- **Versioned recovery-correctness scorecard envelope (#293).**
  The fault-injection and horizon emitters now stamp `schema_version: 1` on the shared
  report envelope (additive, documented in both emitter docstrings). `benchmarks/README.md`
  gains the grader contract: scenario format, scorecard metric formulas, driver protocol,
  out-of-band verification rule, and submission steps. The top-level README gains a
  "Benchmark your framework" section pointing at it. Tests pin the versioned envelope
  in both suites and that the two emitters agree on the version.
- **Contributor funnel: weekly good-first-issue generation.**
  `scripts/gen_good_first_issues.py` groups coverage gaps by function and drafts
  tests-only good-first issues in the house format, deduped against open issue titles;
  the weekly `contributor-funnel` workflow runs it in dry-run mode and uploads the
  drafts for maintainer review. `docs/contributor-outreach.md` is the operating
  playbook (supply, discovery, conversion loops). CONTRIBUTING gains claim expiry
  (7 days) and a 48-hour first-feedback target; issue template and README link
  GitHub Discussions. Tests pin grouping, dedupe, and draft contents.
- **Coverage for the lease coordinator's naive timestamps, URL resolution, and
  SQLite close (#2137).**
  `tests/test_lease.py` pins `_to_epoch`'s naive-datetime-as-UTC fallback (so naive
  wall times are never reinterpreted as local time), `_resolve`'s `sqlite://` scheme
  stripping and its empty/root-to-`:memory:` mapping, and
  `SQLiteLeaseCoordinator.close()` releasing the SQLite handle so any later
  `acquire`/`holder` call raises `sqlite3.ProgrammingError` while peers on the same
  file keep working. Tests only, no runtime change.
- **Coverage for lineage token naive timestamps, non-Ed25519 key errors, and
  parse validation guards (#2135).**
  `tests/test_lineage.py` now parses a naive ISO-8601 instant as UTC, refuses an
  RSA issuer key in `_issuer_public_key` and `_sign` with the Ed25519 diagnostic,
  asserts `_signature_is_valid` fails closed on an RSA public key (with the
  verifying case pinned alongside), and drives `parse_token`'s string, integer,
  and optional-field type guards including the boolean checkpoint version.
  Tests only, no runtime change.
- **Unit coverage for models bounded-collection validators, risk-detail clamp, and caused_by known-id checks (#1980).**
  `tests/test_models.py` covers bounded-list validators (`ConsumedInputs`, `DecisionPayload`,
  `ActionRecordPayload`), `validate_caused_by` known-id checks, `_risk_detail` folding and
  depth/key clamps, `_risk_ts` parsing and fallback arms, `AuthorityConsumed` and
  `AuthorityReconciled` bounds, `TrajectoryReport` digest matching, and semantic state lookups.
  Tests only, no runtime change.
- **Coverage for evidence export observation, record-only checkpoint, and
  verification failure paths (#1989).**
  `tests/test_interchange_evidence.py` now exports observation event types
  (`STATE_VALIDATED`, `PERCEPTION_OBSERVED`, `TOOL_COMPLETED`) and asserts the
  emitted `Observation` primitive carries `observed_at`, exports a checkpoint
  record stored without its `STATE_CHECKPOINTED` event through
  `EvidencePrimitive.for_checkpoint` with contiguous sequence numbers, and
  drives `verify_export` to False on a broken `prev_hash` link, a
  `content_hash` that disagrees with the recomputed `stable_hash`, and
  signature inputs `stable_hash` raises on. Tests only, no runtime change.
- **Coverage for the dashboard's advisory guards, HITL fallbacks, and POST
  refusals (#1924).**
  `tests/test_dashboard.py` and `tests/test_dashboard_hitl.py` now drive the
  advisory panels (`_advisory_trust_html`, `_liveness_html`, `_pins_html`)
  through projected and stored versions, unfoldable logs, failing reads, and a
  pin whose marker is missing from the reconstructed context; render the
  request_human confirm form with and without pending settle rows; tolerate
  `read_archived_events` and ledger-read failures; exercise GET /runs/ routing
  (200 and the 404 for unknown runs); cover `serve_dashboard`'s serve-then-close
  lifecycle; and refuse POSTs with a negative Content-Length, no Content-Length
  at all, a truncated oversize body, and a body that exceeds the drain limit.
  The module goes from 49 missed statements to none under these suites. Tests
  only, no runtime change.
- **Unit coverage for the LangChain adapter's checkpoint node arms and state
  converters (#1986).** `tests/test_adapters_langchain.py` now drives
  `checkpoint_node`'s unidentified-state early return, its fresh-run arm
  extracting the state from the dict fields, its run-with-events arm
  projecting the log and capturing the checkpoint, the custom
  `state_to_semantic` hook, the default extractor's per-field defaults and
  count parsing, `start_run`'s empty-log backfill and its
  archive-first-event acceptance after compaction, and
  `assess_langchain_recovery`. Tests only, no runtime change.
- **Coverage for checkpoint manager maintenance and recovery degradation (#1987).**
  `tests/test_checkpoint_manager.py` now covers `clear_resume_pointer` error and
  success branches, `_mark_corruption_refusal` handling of multiline and existing
  refusals, `_clean_prefix` sequence validation, `restore` degraded and raising paths
  under `CorruptedRecord` storage faults, and `prune` normalization with anchor preservation.
- **Unit coverage for precondition gate merged scans and refusal rendering (#1979).**
  `tests/test_restore_merge_gate.py` covers merged archive and live stream scans,
  event type and key filtering, validation fallbacks, and status flipping in
  `_filtered_depended_for_edit` and `_collect_completions`, cross-run transfer
  matching by `action_id` in `_cross_depended_for_merge`, human-readable
  refusal rendering across all three item blocks and empty audit rationales in
  `render_refusal_text`, preserved summary variants in `render_preserved_summary`
  and `render_precondition_text`, and internal assertions and anchor conversions in
  `check_merge_preconditions`. Brings `src/continuum/recovery/gate.py` to 100% coverage.
- **Unit coverage for trajectory report window fallbacks, shrink loop, and idempotency (#1978).**
  `tests/test_trajectory_report.py` covers anchor-parsing fallbacks, refusal
  paths, and empty-run detection in `_last_compaction_window`, archive-merge
  fallbacks and idempotent short-circuits in `record_trajectory_report` and
  `maybe_generate_trajectory_report`, the byte-cap shrink loop and digest
  recomputation in `build_trajectory_report`, and validation fallbacks in
  the scan helpers (`is_quiet_window`, `_latest_actions`, `_total_attempts`,
  `_top_failure_types`, `_attempts_in_window`, and `_history_window`). Tests
  only, bringing `src/continuum/analysis/trajectory_report.py` to 100% coverage.
- **Unit coverage for ActionLedger budget error and refusal paths (#1977).**
  `tests/test_budget_drawdown.py` exercises the budget accounting error arms in
  `ActionLedger`: unreadable or unwritable registries during claim commit and
  settlement, each step of `_budget_consume_settlement`, `BudgetConfigError`
  mapping to `LedgerError`, `get_remaining` failure fallback during refusal,
  and unbounded claims on unhashable argument shapes. Tests only, no runtime
  change.
- **Unit coverage for wire-conformance exception arms and schema-probe internals (#1976).**
  `tests/test_wire_conformance.py` exercises the exception-handling and mismatch
  failure paths across all twelve wire conformance checks, tests schema-probe
  key steering and fallback arms, and covers `_WireSpec` and `_example_value`
  defensive helpers directly. Tests only, no runtime change.

- **Unit coverage for the ledger-anchored authorization id (#1951).**
  `tests/test_idempotency_ledger_resolution.py` drives
  `resolve_authorization_id(..., ledger=...)` with in-memory ledger stand-ins and
  asserts the duck-typed ledger shapes, the run id and volatile strips, the
  containment and location verdicts, and the unique-match rule. Tests only, no
  runtime change.

- **Tenant memory enumeration and logical tombstoning via continuum forget (#1417).**
  `continuum forget` now queries the `action_index` projection for memory writes
  belonging to a specified tenant, extracts machine-readable external keys to
  purge from target vector databases, and appends `MEMORY_TOMBSTONED` events to
  seal the audit trail while keeping cryptographic hash chain verification
  green. Schema version 7 adds the `rendered_key` column and index to
  `action_index`, backfilling from live logs and archive.

- **Plan step locations on trajectory stall sites (#1463).**
  `TrajectoryReport.stall_sites` (`continuum report --trajectory`) now names
  the plan step enclosing repeated retries or failures as `action_type@step`,
  derived by joining action event sequences against `PLAN_UPSERT` step spans.
  Falls back to the bare action type when no plan is recorded.

- **Per-dependency human gate budget in RecoveryLedger (#1428).**
  `RecoveryLedger.record_attempt`, `RecoveryLedger.attempts`, and
  `RecoveryLedger.requires_human` now support deriving recovery dependencies
  directly from action strings and action objects, forwarding `action_type`
  through `RecoveryEngine` and `GenericAgentAdapter`. Scoped budgets prevent noisy
  external dependencies from exhausting the run-wide recovery ceiling.

- **Reviewer fatigue telemetry and audit events for human oversight (#1411, #1407, #296).**
  Add reviewer fatigue detection and telemetry for human-in-the-loop oversight.
  Introduces three audit-grade events (`REVIEW_PARKED`, `REVIEW_BATCH_APPROVED`,
  `FATIGUE_SIGNAL_RECORDED`) that maintain append-only hash chain integrity.
  Provides `FatigueContract` to enforce dwell time thresholds and complexity floors,
  integrating into `ActionLedger.flag_for_review`, `reconcile`, and `reconcile_batch`,
  CLI `health`, the HITL dashboard, and HTTP sidecar endpoints to surface advisory warnings
  when rapid rubber-stamped batch approvals occur.

- **Risk-informed recovery assessment emits located repair guidance (#1423).**
  `RecoveryEngine.assess()` already mapped `RISK_OBSERVED` triggers to recovery
  modes (#303); the winning risk events now also shape the repair plan through
  a typed `RiskSignal` projection (`continuum/recovery/risk.py`), so the
  planner stays a pure projection over typed inputs instead of duck-typing
  over free-form events. A `loop` signal yields `replan_excluding:<step or
  signature>` steps naming the repeating trajectory to avoid, plus a fallback
  step naming the trigger and episode when the monitor names nothing, where
  the previous plan was empty under a replan verdict. A `meltdown` signal
  yields a `human_review` step targeting the last verified fact-gathering
  step before the cascade, located by whole-token matching over plan steps
  and ranked by evidence, verification and proximity to the cascade; an
  explicit `last_verified_step`, `fact_gathering_step` or `rollback_target`
  in the risk detail always wins. When no honest anchor exists the step says
  so, rather than back-filling the step that was melting down and presenting
  it as the verified fact-gathering rollback point.

- **Wire specification and automated wire conformance suite.**
  Published OpenAPI 3.1 specification for the CONTINUUM sidecar wire protocol
  covering action interception and idempotency leases, completion, progress tracking,
  checkpoints, semantic resume, and human confirmation. The sidecar now serves the
  OpenAPI 3.1 document dynamically via `GET /openapi.json`, exposes health checks on
  `GET /healthz`, returns the canonical `Continuum-Version: 1.0` header on all responses,
  and structures wire errors with standardized error codes. Added the `continuum conformance`
  CLI tool (`continuum conformance --url <endpoint>`) to validate any server implementation
  against the full wire specification.

- **Sidecar trust and authentication hardening.**
  Separated review confirmation from normal agent credentials. An agent holding a
  normal client token cannot call `confirm` (`NotAuthorized`, HTTP 403), preventing
  self-certification bypasses of human-in-the-loop review. The sidecar now accepts
  dedicated confirm credentials via `CONTINUUM_SERVE_CONFIRM_TOKEN` and supports
  per-client tokens via `CONTINUUM_SERVE_CLIENT_TOKENS`. The HTTP wire transport
  accepts credentials via standard `Authorization: Bearer <token>` headers without
  embedding tokens into JSON request bodies, and token verification uses constant-time
  comparisons (`hmac.compare_digest`) against timing side channels. The HTTP listener
  bind address is configurable via `--bind` and `CONTINUUM_SERVE_BIND`, with tested
  reverse proxy configurations for Nginx and Caddy documented in `docs/guides/sidecar_tls_proxy.md`.

- **Atomic claim in storage eliminates concurrent duplicate actions.**
  `ActionLedger.claim` now resolves and records within a single atomic storage
  transaction (`atomic_claim`). On SQLite, a single `BEGIN IMMEDIATE` transaction
  wraps both claim resolution and event append, preventing race conditions where
  multiple writers observe an unclaimed key and both append. On PostgreSQL, an
  explicit transaction with `pg_advisory_xact_lock` on the action key enforces
  mutual exclusion. Concurrency race tests verify zero duplicate claims across 64
  threads, 16 processes, and crash fault injection (`kill -9`).

- **Good first issues and Hacktoberfest guidance in CONTRIBUTING.md (#1652).**
  Added an on-ramp section pointing to tracking issue #1661, ground rules for
  first pull requests, a Table of Contents, and a reference table for issue
  labels (including hacktoberfest, help wanted, and good first issue).

- **The replay guard can classify a side effect by semantic similarity, not
  just an exact key (#1029).** `replay_similarity.py` shipped three backends
  (exact, fuzzy token-set Jaccard, caller-supplied embedding) that nothing in
  `src/` imported, so a post-restore call that rephrased its arguments ("pay
  invoice INV-001" vs "settle INV-001") derived a different idempotency key,
  missed its own prior claim, and fired the side effect a second time.
  `replayguard.evaluate` now takes an optional `SimilarityConfig` and the call's
  arguments; on an exact miss a non-exact backend may recognise the paraphrase
  and answer from the prior action instead. The verdict still runs the ledger's
  status table on the matched record, so a paraphrase of an in-flight claim
  returns `BLOCK_UNCERTAIN` to wait for settlement without allowing an unclaimed
  concurrent execution, and a paraphrase of a failed one still demands a fresh claim.
  `gate.decide` threads the config through, and a tool opts in by adding
  `"similarity": {"kind": "fuzzy", "replay_threshold": 0.7}` to its registry
  entry; tools that do not are exact-only and unchanged. Only a `replay`-grade
  match is adopted, so a divergent call still reaches the fork-detection path
  with its approval hint. The scan fails closed: an unreadable registry, a bad
  threshold, or an embedder that raises degrades to the unclaimed verdict the
  exact miss already returns, never to an allow. `similarity_backend` resolves
  an `embedder` dotted path at config-load time, and validates that thresholds
  sit in `[0, 1]` with the fork band below the replay band, so a typo breaks
  the gate loudly instead of silently changing which calls it suppresses.
  Memory keys stay exact-only, because their duplicate check is cross-run and
  tenancy-scoped, where a paraphrase is not evidence of the same write.

- **Event-chain attestations can bind verifiable SPIFFE workload identities (#745).**
  `WorkloadIdentity` protocol and provider adapters allow attestation signatures
  to cryptographically bind workload identity claims (SPIFFE IDs) to an event chain.
  `continuum attest` accepts `--workload-identity` (a claim signed by the same
  key) and `--spiffe` (bind the SVID the Workload API issues to this workload),
  `continuum attest-verify` enforces identity constraints without silent downgrade, and
  `continuum resume --attest` verifies both chain integrity and any requested identity
  constraint before resuming, exiting non-zero on mismatch or unavailable provider.
  `--spiffe` pins the SPIFFE provider, so `CONTINUUM_WORKLOAD_PROVIDER` cannot
  silently downgrade it to the fake provider.

- **Correlate observed tool events with ledger action attempts (#785).** An
  optional bounded correlation identifier (`correlation_id`, 1-128 chars)
  is now shared between ledger action attempts (`claim()`, `complete()`,
  `reconcile()`, `Action`, `ActionRecordPayload`) and tool observations
  (`TOOL_CALLED`, `TOOL_COMPLETED`, `TOOL_FAILED`). `correlate_action_events`
  and `correlate_evidence` project read-only evidence chains (`EvidenceChain`),
  classifying relationships as `matched`, `unmatched_action`,
  `unmatched_observation`, `ambiguous`, or `missing_correlation`. Repeated
  similar actions are disambiguated by distinct correlation IDs without
  heuristic guesswork. The evidence chain survives compaction across archive
  boundaries and remains verifiable under hash-chain tamper detection. A
  correlated tool event never automatically settles an uncertain action,
  preserving safe-by-default recovery semantics. Includes CLI commands
  (`continuum evidence-chain <run-id>` and `continuum observe --correlation-id`)
  and MCP action tool support. A retry of a failed or compensated attempt may
  take a new correlation identifier (the ID names a single attempt); its
  evidence chain then spans every attempt's identifier, `ambiguous` is reserved
  for one identifier resolving to several distinct action keys, and action
  records without a key and tool observations without an identifier are still
  reported rather than dropped. The identifier is validated on every claim
  path (the retry branches settle via `model_copy`, which skips field
  validators), a malformed identifier supplied by a hook payload is dropped
  instead of failing the observation, and a `TOOL_CALLED` event is reported as
  `called` rather than `failed`. Evidence chains also carry every attempt's
  identifier (`correlation_ids`), so `--correlation-id` filtering and
  `correlate_action_events(..., correlation_id=...)` find the chain by any
  attempt's identifier, not just the latest one.

- **Observation provenance linkage and memory forensic lookup (#1416, #1407, #304).**
  Link motivating observation digests to external memory mutation claims in `ActionLedger`.
  The `Action` model and `ActionLedger.claim()` accept `origin_observation_digest` as an alias
  for `origin_digest`, persisting the linkage on ledger events and `action_index` projections
  so attribution survives event-log compaction. Added `get_memory_provenance()` to walk backward
  from a memory record key to its initiating observation event in the hash-chained log and
  enumerate sibling records originating from the same contaminated observation. The lookup
  resolves a short key by rank (exact key or action id, then a namespace suffix, then a
  substring) and raises `LedgerError` when two candidates tie, rather than blaming one of them
  by insertion order. Runs it cannot read are listed in the result's `skipped_runs` so a
  forensic answer never passes as complete when a log was unreadable.

- **Deferred review queue and priority batching for low-risk confirmations (#1410).**
  Repeated confirmations for low-risk actions during long-running workflows can
  interrupt agent progress unnecessarily. The recovery engine now provides a
  durable `ReviewQueue` (`src/continuum/recovery/review_queue.py`) that prioritizes
  review items by blocker status, consequence and risk score, dependency chain
  depth, and pending age. Low-risk confirmations are parked without halting
  execution, while high-risk actions remain immediate blockers. Durable events
  (`APPROVAL_REQUESTED`, `APPROVAL_GRANTED`, `APPROVAL_REVOKED`) track reviewer
  decisions in the event log. A new `continuum review <run_id>` CLI subcommand
  inspects the queue and supports individual (`--approve`) or low-risk batch
  (`--approve-low-risk`) approvals. The MCP `continuum_confirm` tool buffers
  low-risk items returning a parked batch status (`actionable=False`) without
  requiring an operator secret, while strictly refusing immediate high-risk
  confirmations without credentials. Action requests buffered through MCP are
  recorded with `EXTERNAL_AGENT` provenance, queue decisions capture
  `expected_sequence` before reading the item so a racing revocation cannot be
  overwritten by a later grant, and `Approval.parked` is only sealed into
  checkpoint and version bodies when it is set, so databases written before
  this entry still verify their integrity hashes.

- **Recovery-attempt budgets are scoped to the dependency that owns them (#744).**
  `RecoveryLedger` records an optional dependency scope on each attempt, so a
  repeatedly failing integration spends its own allowance instead of the run's:
  exhausting dependency A leaves dependency B's repair path open, which is what
  `docs/research/human_gate_minimization.md` asked for. `record_attempt`,
  `attempts`, `requires_human` and the new `budget` all take a scope; callers
  who never pass one get the previous run-wide behaviour unchanged, including
  the entries already on disk, whose sealed content omits the key when it is
  unset and therefore still verifies. The escalation marker is anchored and
  scoped, so it survives compaction and stops at its own dependency.
  Ownership is fail-closed by construction. `resolve_scope` accepts every
  signal the system already carries, an action's `dep_scope`, a dependency
  finding's component id, the resource set a scoped assessment was confined
  to, and charges the run-wide bucket whenever they are absent, malformed, or
  disagree. A scoped limit is additionally capped at the run-wide ceiling, so
  a per-dependency allowance can never buy more attempts than the run was ever
  allowed. `RepairStep` carries the scope the plan derived, and the contract's
  evidence names the budget scope with its remaining or exhausted allowance;
  the line carries counts and a dependency name only, never arguments, files
  or failure detail. `RecoveryEngine` takes an optional ledger and reads the
  budget read-only; without one every decision is unchanged.

- **External risk-signal feeds can be ingested fail-open (#1425).** A monitoring
  feed, a SNAGLINE sidecar, a webhook stream, or a background watchdog, is an
  external witness rather than a gatekeeper, so a feed that crashes, drops its
  connection, emits torn lines, or sends malformed JSON or undecodable bytes must
  never crash the agent, wedge the transaction lock, or halt the active run. The
  new sidecar method `ingest_risks` (`POST /ingest_risks`) and the new
  `continuum import-risks <run_id> [--file <stream>]` command ingest a
  newline-delimited stream of risk records, and every record is decoded, parsed,
  schema-validated and written on its own. Each of those four can fail without
  affecting the others or the run: the corrupt record is dropped and counted, and
  the well-formed record after it still lands.

  The drop is classified and reported rather than silent, because the two
  alternatives the issue rejects are a feed that fails closed and becomes a
  denial-of-service vector against the agent it monitors, and one that fails
  silently and leaves operators with no observability into what it cost them.
  Every call answers with the full accounting: accepted and dropped counts, a
  per-reason breakdown (`invalid_json`, `not_an_object`, `undecodable_utf8`,
  `oversized_record`, `schema_validation`, `write_failed`), bounded samples of
  the first failures, and the sequence of the last record that landed, so a
  caller can re-batch from there. The batch is capped (default 10000) so a feed
  faster than the fold cannot grow memory without bound, and a blank line is
  counted as a separator rather than a corrupt record.

  Two boundaries are what keep a sick feed off the durability plane. Risk events
  never project (#303) and are stamped `EXTERNAL_MONITOR` at write time, so no
  volume of garbage a feed sends can leave the log unprojectable, and the
  observation can never count as verification for the agent it describes. And the
  HTTP transport now bounds its body read: a caller that declares a body it stops
  writing is answered 408 and closed instead of holding its handler thread and
  the write transaction it opened, and a body that is not UTF-8 is answered 400
  rather than closing the connection with no response at all.

- **The escalation policy that budgets human attention (#1409).** Every action
  the ledger cannot settle on its own becomes `REQUIRES_REVIEW` and interrupts
  a human at once, and on a weeks-long run that floods the reviewer into
  approving without reading, which is a gate with no gate in it. This ships
  the schema, the loader and the deterministic scorer for the
  attention-budgeted human gate: an `hourly_prompt_cap`, a
  `batch_window_seconds` buffering window, a `blast_radius_threshold` above
  which an item skips batching and interrupts immediately, and `risk_weights`
  per action type or resource class. `load_escalation_policy` in
  `src/continuum/recovery/escalation.py` reads `.continuum/escalation.json`,
  falling back to a fail-safe default when the file is absent and raising
  `EscalationPolicyError` when it exists but cannot be honoured, so a broken
  policy never silently substitutes a risk posture the operator never chose.
  `evaluate_action_risk` scores an action as the highest applicable weight,
  because when two classifications disagree the more dangerous one should
  govern. Nothing consumes the policy yet: the deferred review queue (#1410)
  and the reviewer fatigue telemetry (#1411) are its wired consumers, so the
  scorer is shipped and tested on its own rather than arriving with a heuristic
  that moves while the queue is built.

- **Declarative risk policy schema and parser (#1422).**
  CONTINUUM now provides a declarative schema and validator in
  `src/continuum/recovery/risk_policy.py` for `.continuum/risk-policy.json`.
  The policy maps failure triggers (`loop`, `loop_persisting`, `error_cascade`,
  `latency_anomaly`, `token_runaway`, `silent_abort`, `meltdown`,
  `side_effect_duplicate`, `governance_decay`) to recovery actions with safe,
  conservative defaults when the configuration file is absent. Validation fails
  closed against invalid JSON, unknown triggers, and attempts to downgrade severe
  triggers below baseline safe thresholds. The `evaluate_risk_action` helper
  resolves triggers and confidence scores into recovery modes, including
  threshold-based escalations for token runaway. Assessment reads the event's
  score, so a token runaway at or above the configured threshold escalates to
  abort in the decision itself, and a policy file that fails validation falls
  back to the conservative defaults and counts a `risk_policy.load_fallback`
  marker rather than dropping every recorded risk.

- **Scalability stress harness, fault injection resilience suite, and action ledger caching (#1583).**
  Adds reproducible interleaved stress test workloads across 1,000 and 10,000 steps in
  `benchmarks/scalability/stress_workload.py`, comprehensive fault injection tests covering 7 failure
  scenarios in `tests/test_scalability_fault_injection.py`, and in-memory folded action caching
  with storage head invalidation in `ActionLedger` to avoid quadratic scan overhead during action claims.

- **Post-compaction constraint re-injection and verification hook (#1413).**
  When log compaction or harness pre-compaction executes (`continuum compact-run`
  or `continuum precompact`), early event history is archived and context pressure
  is reduced. Active constraint pins are now verified against the operator registry
  at `.continuum/constraints.json` and re-injected into the live anchor so that
  resuming agent sessions continue operating under governing invariants without
  governance decay. Two new event types record the audit fact in the hash-chained log:
  `CONSTRAINT_PINS_VERIFIED` (recording active constraint digest, count, and verification
  status) and `CONSTRAINT_PIN_DROPPED` (emitted when an active pin fails verification
  or cannot be re-anchored). A public `reinject_constraint_pins` helper in
  `continuum.security.constraints` is exposed for hooks and curation workflows.
- **Recovery escalates to REQUIRES_REVIEW on dropped or violated hard constraint pins (#1414).**
  If an operator enforces hard constraints via `.continuum/constraints.json` or
  event logs, but an active or resuming run drops a hard pin or violates a
  constraint predicate digest, resuming without review risks executing unauthorized
  side effects. `StateValidator` now inspects active constraint pins against current
  state and the event log, emitting `ComponentValidationEntry` with status
  `REQUIRES_REVIEW` on dropped or unverified hard pins (while soft pins remain
  advisory). `RecoveryEngine.assess()` escalates recovery proposals to `REQUEST_HUMAN`,
  recording the violated pin in sealed `RecoveryContract.invalidated` and
  `RecoveryContract.evidence` lists, alongside actionable human guidance and repair
  steps. Operator confirmation is supported via `continuum confirm <run_id> --scope pin`
  or `--scope constraints`, both accepted by the CLI argument parser. The pin audit
  also runs on scoped (`assess_scoped`) recoveries, since a dropped hard pin is a
  governance violation independent of the dependency scope, and a registry on disk
  alone no longer escalates every run: only constraints the run pinned, dropped,
  retracted, or scoped to an action it actually took are audited. A failed
  `CONSTRAINT_PINS_VERIFIED` audit invalidates earlier pin confirmations, and
  confirmations record the registry digests they cover, so a later predicate edit
  cannot be masked by an old confirmation. Verification events from untrusted
  origins (agent, LLM, imported) cannot clear a failed audit, and a re-pinned pin
  keeps its review status when the new predicate digest differs from the dropped
  one. `ConstraintPinDropped` gained an optional `level` field so soft drops stay
  advisory, and a hard drop stays sticky against a later soft drop for the same
  pin. An unreadable `.continuum/constraints.json` now produces guidance that names
  repairing the registry file and reassessing, rather than an unactionable
  `--scope pin` confirmation.

- **`continuum budget` reports per-dependency retry budget usage (#1460).**
  The command reported retry-budget usage per action type (#240) and per
  authorization (#413), but per-dependency budgets (#1428) were invisible in
  both JSON and text output. `cmd_budget` now reports a `dependency_budgets`
  section with attempts used, configured ceilings (resolved via
  `max_attempts_for_dependency`), remaining allowance, and exhaustion status.
  The recovery ledger directory is discovered across `--ledger-dir`,
  `CONTINUUM_LEDGER_DIR`, `.continuum/ledger`, `.continuum`, and
  `storage.storage_dir`, and degrades gracefully when no dependency budgets
  are configured.
### Fixed

- **`record-plan` no longer carries an unreachable plan-id branch (#2097).**
  `cmd_record_plan` read a `plan_id` back out of a `--file` document only when
  `--plan-id` was empty, but the function rejects an empty `--plan-id` a few
  lines earlier, so the assignment could never run. Removing it leaves one
  reader for the argument instead of two possible sources, and drops the last
  uncovered line in the command. No behaviour change: a file that carries a
  `plan_id` still records under the id given on the command line.
- **Windows runs stop reporting environment gaps as test failures.**
  Three Windows-only conditions were being read as defects. A suite run that
  calls the interpreter by path never puts the venv's `Scripts` directory on
  `PATH`, so `tests/test_agents_cli.py` and `tests/test_agents_doctor.py`
  asserted that `continuum-mcp` was missing while it sat next to the
  interpreter; both now resolve the script the way `mcp install` does, a
  `shutil.which` lookup followed by the interpreter's sibling, which is already
  the shape `tests/test_mcp_entrypoint.py` uses. A bare `continuum observe`
  hook cannot resolve without an activated venv, so that one case skips with a
  reason. `tests/test_mcp_doctor.py` skips the venv-symlink case when the OS
  refuses to create a symlink (`WinError 1314` needs Developer Mode or an
  administrator).   `tests/test_mcp_install.py` skips the spawned entry point only when a
  relative `PYTHONPATH` resolves this tree from the repo root but not from the
  child's cwd, which is the worktree case and still tests this tree's code. When
  the install does not use this tree from the root either, it fails with that
  diagnosis instead, so a misdirected or stale install cannot hide behind a
  skip. `tests/test_mcp_recovery_tools.py` is also reformatted, which
  `ruff format --check` had been failing on `main`.
- **The StateExtractor seam can carry the trust watermark its base folded
  with (#2039).** `#1933` seeded the watermark for the two shipped resume
  paths, but the exported extraction seam laundered the same way with no way
  to do the right thing: `ExtractionContext` carried no field for the seed,
  so `DeterministicExtractor.extract` folded onto the base unseeded and fell
  back to the per-fact approximation, stamping a derived fact appended after
  a weak non-projecting event DETERMINISTIC where a fresh read of the same
  log stamped it EXTERNAL_AGENT, breaking the incremental==full invariant on
  the seam `plugins/seams.py` documents as the extension point.
  `ExtractionContext` takes an optional `weakest_seed`, which
  `DeterministicExtractor` passes through to `project_incremental`, and
  `CompositeExtractor` forwards the accumulated watermark between stages
  rather than the caller's seed, which the first stage's fold has already
  weakened further. `weakest_origin_over` is exported from `continuum.state`
  and `continuum` so a caller holding the log can compute the exact seed next
  to the seam it feeds. Callers without a log keep today's behaviour; the
  regression is latent (no in-repo caller passes a base with a non-empty
  trajectory) but the seam is public API whose docstring advertises the
  base-plus-tail shape.
- **Protected calls record their arguments, so semantic replay and fork
  matching see protected nodes (#2031).** `replayguard.protected_call`
  claimed with `{}`, while claims opened through `continuum_intercept_action`
  and `adapters/generic.py` carried the real `arguments`, so two classes of
  claim for the same kind of work carried different ledger rows. Every
  consumer that reads `action.arguments` was blind to the protected ones:
  the semantic replay matching of #1029 scored 0.0 against an empty row for
  any input, so work that had already completed under `protected_call` was
  denied as unclaimed, re-routed through intercept, and the side effect fired
  a second time, the precise ACRFence hazard #1029 exists to stop; and
  `detect_fork_candidates` (#259) derived identity tokens from an empty dict,
  so the neighbour scan never saw the resources a protected node touched.
  `protected_call` now accepts the call's `arguments` (forwarded to `claim`,
  with the explicit key still the identity, exactly as for an intercept
  claim) and an optional `similarity` config handed to `evaluate`, and
  `langgraph_protected_node` records the state fields its identity hash is
  derived from and accepts `similarity` too. Call sites that pass neither are
  unchanged.
- **Reading a config file in a format the layer does not know fails by name
  (#1992).** `_parse` resolved its per-format refusal wording through a dict
  lookup *before* the try that guards the read, so an unknown format died as a
  bare `KeyError` at the lookup itself -- before the `ConfigError` naming it
  could fire. `read_document("ini", ...)` now raises the same
  "unknown config format 'ini' (expected one of json, toml, yaml)" refusal
  `render_document` already raised, so an install into a mis-spelled profile
  reports the profile name instead of a traceback.
- **Unreadable-registry guidance command and constraint ID prefix matching (#1969, #1970).**
  `human_steps_for` in `src/continuum/recovery/guidance.py` now matches the unreadable
  registry sentinel strictly by equality (`step.target == "registry"`), preventing
  constraint pin IDs that begin with `registry` (e.g. `registry_write_guard`) from being
  misidentified as an unreadable constraints file. The rerun guidance instruction now
  directs the operator to `continuum validate {run_id}` instead of the nonexistent `assess`
  subcommand.
- **Drifted post-checkpoint observations now escalate the recovery verdict
  (#208).** README guarantee #3 says resume "checks file digests, dependency
  versions, and model identity before saying safe", but the engine's own
  comment admitted the observation rows were "never a factor in the decision
  itself": `collect_observations` computed `verified`/`changed`/`missing`
  correctly and the contract surfaced them, yet a file observed and then
  tampered with still read `RESUME` with "all state verified against the
  environment". The hooks run outside model control precisely so a model
  cannot hide a change to a file it wrote (#210), so a digest that is reported
  but never enforced fails the one thing it exists to catch. `changed`/`missing`
  rows now become an `ObservationDrift` the planner turns into an automatic
  `reconcile_file:<path>` step (sorted after an uncertain external side effect,
  the file being local and re-readable where an external effect is not) and the
  engine escalates to `REPAIR_AND_RESUME`, counting changed and missing
  separately. Each path is judged against its **newest** observation, so a file
  the hooks recorded twice is not faulted for differing from the record the
  next logged write replaced; and the 50-row contract cap bounds only what is
  rendered, never what is compared, so drift cannot be hidden behind a large
  enough backlog of writes. The engine collects once: the rows the contract
  shows are the rows the verdict was computed from, instead of two independent
  reads that could each see a different disk.
- **The precondition gate skips an unreadable action row instead of crashing
  on it (#2090).** A single `ACTION_*` event whose `action` payload is not a
  valid `Action`, writable through the public `storage.append_event` seam,
  made `approve_restore` and `approve_fork` (and the `continuum restore` /
  `fork` and rewind paths behind them) raise a raw pydantic `ValidationError`
  out of the read-only fold in `derive()`, instead of evaluating the edit.
  Every other consumer of the same row already tolerates it: the action
  ledger's fold skips a non-dict `action`, and the gate's own completion
  folds wrap the identical parse in try/except. `derive()` now guards the
  parse the same way, so the row contributes no slot and therefore no
  uncertainty. Tests in `tests/test_edit_preconditions.py` cover the
  non-dict and missing-payload shapes plus the unpoisoned-slot follow-up,
  and `tests/test_restore_merge_gate.py` drives all three edit types past
  the gate with such a row in the log.

- **Evidence export verification cross-checks readable fields and stream
  bounds (#2083).** `verify_export` previously verified only sequence
  contiguity, `prev_hash` continuity, and
  `stable_hash(signature_inputs) == content_hash`, so any readable
  convenience field on a primitive (`payload`, `origin`, `timestamp`,
  `event_id`, `event_type`, `run_id`, `observed_at`, relation endpoints,
  checkpoint fields) could be altered without failing verification, and a
  tail-truncated export read as a consistent prefix. It now cross-checks
  every readable duplicated field against its anchored counterpart in
  `signature_inputs` for both event-backed primitives and standalone
  checkpoint records, and accepts `expected_count` and `expected_head` so a
  receiver detects truncation against the store's head. Relation endpoints
  and checkpoint metadata are read through helpers shared with construction,
  so the readable fields and their expected values cannot drift apart
  (#1155). Known limitation: an event-backed checkpoint primitive's
  `integrity_hash` is anchored nowhere on the event path, so it is only
  cross-checked on the record-backed path, where it must equal
  `content_hash`.

- **The daemon's active-run probe and detached startup deadline work on
  server-backed storage (#1855).** The probe gated on `Path(db).exists()`,
  which is never true for a `postgresql://` URL, so the daemon silently bound
  with `run_id=None` instead of the live run. Only SQLite is now gated on
  filesystem existence, since a missing SQLite file means nothing to probe and
  opening it would create it; server-backed URLs are probed through
  `open_storage` directly, and a probe that fails (no `psycopg` extra, an
  unreachable host) prints a warning rather than aborting the launch. The
  detached-process readiness deadline was hardcoded to 500ms, which Python
  startup alone routinely exceeds on Windows, so a healthy child was reported
  as started before it had bound. It is now five seconds and overridable via
  `CONTINUUM_DAEMON_STARTUP_TIMEOUT_S`, and a child that exits during the
  window is still reported as an error.

- **The OpenAPI 3.1 document now describes the wire the sidecar actually
  speaks (#1894).** The spec served at `GET /openapi.json` claimed a contract
  the reference server kept in neither direction, so a client generated from it
  was refused and then saw responses that failed its own validation:
  `record_progress` and `fail_action` demand `completed` and `error` that the
  document left optional, `complete_action` and `fail_action` return `action_id`
  where the document required `action_key`, and `CheckpointResponse` documented
  `sequence` and `hash` while the server answers `version`, `trigger`,
  `integrity_hash`, `completed`, and `source_sequence`. The document was
  corrected to the implementation, not the implementation to the document: the
  wire is the shipped, behaviour-tested surface. `resume`'s `run_id` is now
  documented as the optional field it always was (the `no_active_run` mode
  answers `run_id: null`), `CompleteActionRequest` documents the `external_id`
  the server reads, the request field the server never reads (`notes`) and the
  response fields it never sends (`reusable_result`, `reconciliation_required`)
  are gone, and `reconcile_action`, `compensate_action`, `/readyz`, and `/spec`
  are documented at last. `tests/test_openapi_wire_drift.py` drives every
  endpoint with exactly the request schema's `required` list and checks every
  200 body against the document's required fields, types, and observed
  properties, so the document and the handlers cannot drift apart again.

- **The wire conformance suite now validates request and response bodies
  against the served specification, not just status codes (#1895).** The suite
  judged a server by its HTTP statuses and a handful of individual field
  values, so it passed servers that violate the published contract in either
  direction: a 200 that omits a field the served spec marks required, or a
  handler that demands a parameter the request schema does not list, both
  ended in "All 10 conformance tests passed". The suite now resolves the
  OpenAPI document off `GET /openapi.json` itself and checks every request it
  sends and every response it receives against `components.schemas` (required
  fields, declared types, enums, `$ref` pointers, 3.1 list nullability), and
  probes every documented endpoint with a request carrying exactly the fields
  that document marks required, so a spec-generated client being refused 400
  fails the suite. Two tests join the run for this, `request_schema_conformance`
  and `response_schema_conformance`, and the suite reports 12 tests. The drift
  the companion issue documents (#1894) is exactly what these tests now catch,
  shown failing on the pre-fix suite by `tests/test_wire_conformance.py`.

- **A damaged event log yields an advisory verdict instead of a traceback
  (#1907).** `RecoveryEngine.assess` asks for `restore(...,
  on_unprojectable="degrade")` on purpose, but the degrade contract only
  covered events that could be read and then fail to fold: a row whose
  payload could not be parsed at all raised `CorruptedRecord` out of
  `storage.read_events` before projection ran, and out of the engine's
  auxiliary readers, so `assess` crashed on the one run it was built for.
  `CorruptedRecord` now locates the refusing row (`run_id` and `sequence`),
  `CheckpointManager.restore` folds the clean prefix that precedes it and
  marks the state `INVALID` at the refused sequence, and `assess` degrades
  its auxiliary readers (the all-events scan, the action ledger, the file
  observations, and the informed-retry account) instead of letting the read
  error escape. A checkpoint whose own `STATE_CHECKPOINTED` annotation row is
  the unreadable one falls back, under `"degrade"`, to the cursor a missing
  annotation already takes, instead of escaping before the pending read. An
  unreadable action ledger forces `REQUEST_HUMAN`, because
  an in-flight side effect that cannot be enumerated cannot be assumed
  resolved. Write paths keep the default `"raise"` behaviour and fail loudly
  on a log they cannot trust.

- **`ActionLedger.claim` guards its slot with a storage-level compare-and-set (#1889).**
  Claim folded the log, decided the slot was free, and recorded without checking
  that the log had not moved underneath it. When two workers resolved the same
  identity before either append landed, on a backend that does not wrap claim in
  an `atomic_claim` transaction or in a caller mixing leased and unleased
  ledgers, both saw an unoccupied slot and both opened one, so both performed the
  side effect. `claim` now captures the head sequence during resolution and
  passes it as `expected_sequence` to `append_event`; a concurrent advance
  rejects the stale write with `ConcurrentWriteError`, the losing worker re-folds
  against the new head, discovers the winning claim, marks it `UNKNOWN` and
  raises `UnknownSideEffect` instead of opening a second slot. An unrelated
  concurrent event is retried rather than reported as a conflict. Deterministic
  race coverage in `tests/test_claim_cas_concurrency.py` fails on the previous
  claim-then-check path and passes with the compare-and-set.

- **Compaction anchors no longer shadow the true rollback point (#1852).**
  `compact_run` stamped its anchor checkpoint `trigger=RECOVERY`, but it is
  written *after* the unsafe event at a higher version, so after a run was
  compacted `last_recovery_anchor` -- and `continuum restore
  --to-recovery-anchor` -- selected the compaction anchor and rolled back to
  a state the unsafe event had already happened in, skipping the real
  rollback point entirely. Compaction anchors now carry their own
  `CheckpointTrigger.COMPACTION`, so `last_recovery_anchor` keeps returning
  only true recovery anchors, and it reports `None` for a run that has only
  ever been compacted. The anchor-keeping rules -- `CheckpointManager.prune`
  and `cleanup_ephemeral_artifacts` -- use a shared `ANCHOR_TRIGGERS` set, so
  a compaction seal still survives cleanup and pruning as the live tail's
  starting state.

- **Benchmark report timestamps are timezone-aware UTC (#1823).** The Phase 6,
  fault-injection, and horizon benchmark runners now use the shared `utcnow()`
  helper, keeping report timestamps comparable across benchmark suites.

- **`continuum doctor` no longer calls a portable path expression a broken
  path (#1619).** A committed registration may bake
  `${CLAUDE_PROJECT_DIR:-.}/.venv/bin/continuum-mcp`, the form for POSIX
  environments, and `os.path.expandvars` does not speak the shell's
  `${VAR:-default}`, so the expression survived the doctor's expansion
  untouched, was not absolute, and fell through to `shutil.which`, which could
  not find it either. Every clean clone therefore reported `stale` and exited
  `REQUIRES_REPAIR`, and the remedy printed for it, re-running
  `continuum mcp install`, would have replaced the committed expression with
  one machine's absolute path, which is the exact thing the committed file
  exists to avoid. Resolution is now three-valued in
  `continuum.agents.diagnose`: a command that still contains a `$` after
  expansion is `unresolved`, a state the row carries next to `wired`,
  `stale` and `read-only-degraded`, and one that does not reach the exit code
  or carry a remedy. What the doctor *can* expand it now verifies, so a
  `${VAR}` form is checked against the path the host would spawn, and still
  reported `stale` when that path is gone. Hook commands get the same
  treatment, and the new state is exposed in the `--json` payload.

- **`verify_events` now accounts for archived events and keeps a verified
  archive prefix trusted (#1814).** On a compacted run the audit re-digested
  and chain-linked every archived row, but `checked` was incremented only in
  the live loop (8 instead of 13 on the issue's repro), so `continuum verify`
  and every report consumer understated the audit and contradicted
  `trusted_through`. `last_good` was also seeded at 0 rather than from the
  archive edge, so one tampered live row discarded a fully verified archived
  prefix and a recovery engine would rebuild from nothing instead of from the
  prefix that still holds. `_audit_archive` now returns how many archived
  rows it audited, `verify_events` folds that count into `checked`, and when
  the archive verifies in full `last_good` is seeded from the archive edge
  before the live walk, so a later live violation stops trust exactly where
  it should: at the last verified sequence. Both engines (SQLite and
  Postgres) carry the fix and a regression test each.

- **The nightly benchmark publish no longer pushes to `main` (#1641).** The
  job committed the refreshed tables and ran `git push`, and `main` is
  branch-protected, so the push was declined by the branch ruleset and the
  workflow failed every night: the published tables stopped tracking the
  benchmark on 2026-10-10. The refresh now commits to a branch the job owns
  and opens a pull request from it, and a night that finds nothing to change
  exits cleanly instead of pushing an empty commit. The `pull-requests: write`
  grant the push path never needed is scoped to the publishing job alone, the
  branch always builds on `main` rather than on whatever ref a manual dispatch
  happened to select, the `Generated:` timestamp the run rewrites every night
  no longer counts as a table change, and a night with nothing to publish
  closes the refresh request an earlier night left open instead of leaving it
  stale.

- **The daemon CLI no longer crashes when dispatched without storage (#1603).**
  `continuum daemon` was dispatched through the no-storage tuple, but called
  `storage.get_active_run()` unconditionally and raised an `AttributeError`
  before binding the gateway. It now handles `storage=None`, probing an active
  run from an existing database file when present and warning gracefully on
  unreadable databases. On non-fork platforms like Windows, `--detach` spawns
  a background process with detached process flags, verifies port availability
  and PID file writability beforehand, records the daemon's own PID safely,
  reports early child startup failures, and unlinks the PID file only when it
  matches the process's own PID on shutdown.

- **An observed client name is recorded as the one name the host sent (#1805).**
  `record_observed_client` split the `clientInfo.name` a single connection
  declared on the separators an allowlist uses (`[\s,]+`), so a host whose name
  contains spaces or commas was recorded as several names it never declared.
  One connection from VS Code's MCP client, which declares `"Visual Studio
  Code"`, wrote three entries: `Visual`, `Studio` and `Code`. The doctor's
  `client-name` finding then reported `hosts have connected as 'Code',
  'Studio', 'Visual'` against a registration that authorizes some other name,
  sending an operator hunting for clients that do not exist, and each fragment
  consumed its own slot in the 32-entry record and its own counter. Splitting
  belongs to the allowlist path in `authz`, where one declared value
  legitimately names several authorized callers; the record path now validates
  the name exactly the way `declared_client_name` does and stores it verbatim.
  `split_declared_names` had no other caller and is gone. A database that
  already saw a multi-word host keeps the fragments the splitting code wrote,
  so the observation file's schema version is bumped to 2: a reader treats the
  old file as unknown rather than parsing it, and the next observation
  replaces it, so an upgrade stops reporting the mismatch instead of carrying
  the fragments into the doctor's finding.

- **A Kubernetes namespace can run more than one `run_job`, ever (#1807).**
  `KubernetesAdapter.run_job` called `kubectl run` with the hardcoded pod
  name `continuum-job` and no `--rm`, so the completed pod stayed in the
  namespace and the API server refused the next call with
  `pods "continuum-job" already exists`: the first job succeeded, every job
  after it in the namespace failed, and two concurrent runs raced for the one
  name. The name is now derived from the run id plus the action's image and
  command, so distinct jobs get distinct names while a replay of the same
  job lands on its own name again, and the pod is created with `--rm`, the
  cleanup `docker run --rm` already gave the container adapter. Only hex
  digest characters reach the name, so a run id that kubernetes would reject
  as a DNS-1123 label cannot be passed through. The argv assertion in
  `tests/test_kubernetes_adapter.py` moved with the fix and gained tests
  for the second-call, replay, and invalid-name cases.

- **A digest-less `TOOL_COMPLETED` no longer makes rewind delete a
  pre-checkpoint file or freeze a post-checkpoint one (#1806).**
  `rewind_to_checkpoint` keyed its whole "which files survive" decision on
  whether a `TOOL_COMPLETED` observation carries a `sha256`, so an observation
  that carries none was treated exactly like "no observation at all". A path
  whose pre-checkpoint observation has no digest took the "created after the
  checkpoint" branch and was unlinked even though the checkpoint-era log
  records a write to it, with zero conflicts and `ok=True`. On the other side,
  a post-checkpoint observation without a digest left nothing to compare
  against, so the pre-delete check `file_digest(path) != expected_after` was
  always true and the file was reported as "digest changed before delete"
  forever; `--force` did not delete it either, because the `continue` skipped
  the unlink, so a forced rewind left post-checkpoint files in the workspace
  while reporting that it ran. Digest-less observations are honest evidence and
  reachable in an ordinary run: `observe_event_payload` records the path
  without `bytes`/`sha256` when the file cannot be read at hook time (the
  PostToolUse hook races the writer, the file can be held exclusively or
  unreadable, and a multi-step tool can move it between the write and the
  read), and the gateway's `TOOL_COMPLETED` never carries a digest at all. The
  pre-checkpoint side now distinguishes "an observation exists but records no
  digest" from "no observation": the first means the file was already there and
  cannot be restored, so it is left in place and reported as unrecoverable,
  never deleted. The post-checkpoint side no longer compares a digest it does
  not have: there is nothing to verify, so the file is deleted and listed in
  `deleted_files`. The same guard lifts an unkillable "digest changed before
  restore" conflict that blocked restoring a file whose post-checkpoint
  observation had no digest.

- **Replay similarity no longer matches non-completed prior actions (#1837).**
  `classify_call`'s exact-key path already restricted replay to actions whose
  status is `completed`, but the similarity scan compared against every prior
  action of the same type regardless of status. A post-restore call with
  arguments similar to a previously failed, started, unknown, or compensated
  action exceeded the replay threshold and was classified as a replay hit of
  that action, blocking re-execution of an operation that never succeeded. The
  scan now skips any action whose status is not `completed`, so such calls are
  classified `fresh` (or matched against a completed action when one exists)
  and the operation executes again.

- **The replay guard's closed-attempt refusal is raised as `ReplayBlocked`
  instead of a bare `AssertionError` (#1836).** `evaluate()` built its
  `DENY_RECLAIM` decision without `key=`, unlike every other branch of the
  decision table, so `decision.key` was `None` and `protected_call()` tripped
  `assert decision.key is not None` before it could reach the documented
  `raise ReplayBlocked(decision)`. A retry of an action whose previous attempt
  reached a closed status (`failed`, `compensated`) therefore surfaced as an
  internal assertion error callers could not catch, and under `python -O` the
  stripped assertion silently made `key_to_use` `None`. `DENY_RECLAIM` now
  carries its key, so the refusal reaches callers as `ReplayBlocked` with the
  decision and key, and the gate's closed-attempt message reports the real
  status instead of the `action is None` fallback. Regression tests mirror the
  `BLOCK_UNCERTAIN` coverage from #735.


- **`continuum status` now honours the global `--json` flag in its main view (#1785).**
  Running `continuum --json status <run>` without `--provenance` previously ignored
  `--json` and emitted plain text, while `--provenance` honoured it. The main view
  now threads `as_json=args.json` into its emitter and outputs a structured JSON
  payload containing `run_id`, `goal` (`description` and `version`), `version`,
  `progress` (`completed`, `pending`, `failed`, `total`), and `decisions`
  (`valid`, `total`). On an unprojectable run, the payload includes the
  `projection_failed_at` block and exits with code `ExitCode.CORRUPTED`.

- **A developer's own venv and scratch database are no longer committed as the
  project's Continue registration (#1618).** PR #1612 added
  `.continue/config.yaml` to the repository root, fully baked: a `command`
  inside one contributor's home directory and a `--db` under
  `/private/tmp/fix-1612/`. That path exists on one machine, so every other
  clone was wired to a server that cannot start, the `CONNECTION_CLOSED` shape
  `docs/api/mcp.md` documents, and `continuum doctor` ended at
  `REQUIRES_REPAIR` on a clean checkout because the baked command does not
  resolve. The file is gone, and the per-project files `continuum mcp install
  --scope project` writes, `.continue/config.yaml`, `.cursor/mcp.json`,
  `.codex/config.toml`, `.zed/settings.json` and `opencode.json`, are now
  gitignored so the same thing cannot recur. `.mcp.json` is the exception and
  stays tracked: it carries a path expression the host expands rather than a
  command resolved on one machine, which is why `install.py` resolves paths on
  the target machine in the first place. A test pins this per host, so a
  committed project registration fails CI instead of failing a clone.

- **PR Status Labels Apply no longer fails on comment reviews.** The workflow
  recorded no intent artifact on non-approval reviews (e.g. comment reviews),
  causing `actions/download-artifact` to exit with an error on every review
  comment across the repository. `pr-status-labels.yml` now records an explicit
  skip intent on non-approval reviews, and `pr-status-labels-apply.yml`'s download
  step is marked fault-tolerant with `continue-on-error: true` while the apply
  script cleanly skips non-actionable intents.

- **The documented test count is re-synced, so `main` builds again.** The
  collected total had drifted to 3,680 against a documented 3,636, past the
  30-test tolerance `test_documented_count_matches_suite` allows, so the
  guard failed every test job on `main` and would fail on any branch adding
  three or more tests for a reason that has nothing to do with the branch.
  Every doc that states the total now states 3,680: `README.md`, the five
  translated READMEs, `docs/CONTRIBUTING_ONBOARDING.md`, `docs/index.html`,
  `references/install.md`, `references/testing.md`. Four phrasings that
  contradicted the new figure on the same line are corrected with it, and one
  of them is why the drift was invisible: `README.md` stated a collected
  total in the form `3,636 collected` with no tilde, which no pattern in the
  guard matches, so that line drifted with the suite while every guarded line
  held.

- **The read-only MCP tools say "no such run" for an unknown run id.**
  `continuum_validate`, `continuum_resume` and `continuum_list_actions` were
  not wrapped in `_refusal_reaches_the_caller`, so under mcp 2.1.0 a mistyped
  id reached the caller as the bare `Error executing tool <name>`. They now
  carry a `refusals` decorator that applies the same conversion, and
  `continuum_validate` and `continuum_resume` look up the run row first so an
  unknown id is refused as `RunNotFound` (as `continuum_list_actions` already
  did) rather than as `run 'x' has no checkpoint and no events`.

- **Client names are now folded, so the mutating-tool allowlist and the
  per-client token map agree (#1598).** Both halves of the handshake key off
  the same `clientInfo.name` string, and neither normalised it, so the two
  could disagree: a host naming itself `Cursor` against a grant registered as
  `cursor` passed authorisation and then failed authentication, and the
  message blamed the name as unregistered rather than naming the mismatch.
  Every name comparison in `src/continuum/mcp/authz.py` now goes through one
  fold (whitespace-stripped, `casefold`), so one spelling of a client name is
  one identity across both halves. Secrets are still compared exactly, and
  the refusal paths still fail closed. The match is documented as
  case-insensitive in `docs/api/security.md`.

- **A probe that prints `occurred:false` is now told the separator is the
  problem.** A command probe's verdict contract was documented only in the
  module docstring, so the place an operator met it was the error, and the
  error said `probe could not determine the outcome from output 'occurred:false'`
  -- which sends someone hunting in their probe's logic when the cause is one
  character away. `occurred:false` is the natural shape for a shell `echo` and
  for most config formats, and it reads as unknown rather than as a verdict,
  because the separator is `=`. The message now names the colon and shows the
  line to print instead, and every other unparseable output carries the accepted
  forms with it. The output contract is documented next to the registry schema
  in `docs/api/cli.md` (the three verdicts, the JSON alternatives, the
  last-non-empty-line rule, and the colon trap), and the authority probe's
  `valid=` parser, which had the identical opaque message, gets the same
  diagnosis.

- **The gateway can finally reach a plain-HTTP upstream.** The transport was
  hardcoded: every route opened an `HTTPSConnection` and the recorded evidence
  stamped `https://` on the path, so an upstream that does not terminate TLS
  itself -- a local service on `localhost`, an internal address behind a
  TLS-terminating load balancer -- was unreachable at all. The handshake to its
  cleartext port failed as `WRONG_VERSION_NUMBER` before a byte was forwarded,
  the claim settled `UNKNOWN` (uncertain), and no `TOOL_COMPLETED` evidence was
  recorded, which is the worst answer the gateway can give: the effect looked
  unaccountable when the truth was that the proxy never tried.

  A route's upstream scheme is now data. `http://` on the host, or a `scheme`
  field naming it, selects the plain transport, and the recorded path reports
  the scheme the request actually travelled. A route without either still means
  `https`, so an existing `gateway.json` keeps the transport it was built for.
  The two spellings must agree and only `http`/`https` are accepted, both
  rejected at load time where the operator still has the file open. The scheme
  is stored off the host, which stays a bare authority, and the scheme's default
  port folds to absent so a client that spells it still reaches the route. The
  suite now drives a live plain-HTTP upstream through the real stack -- its
  module docstring had claimed one for a year while every upstream was either
  unreachable `example.com` or a canned connection that replaced the very class
  that chose the transport.
- **A padded argument token can no longer reset the authorization-bound retry
  budget (#1052).** The bucket was derived from every argument token, and the
  arguments are caller-controlled noise plus the real resource, so keeping the
  idempotency key fixed while varying one throwaway field (a `trace_id`, a
  request id) moved every retry into a fresh bucket at its full allowance. A
  `budgets.json` cap of 2 that refused a third identical attempt stayed open
  indefinitely while each retry carried a new token. `ActionLedger.claim` now
  derives the bucket from the record the claim defers to when one exists, which
  is the identity the ledger itself has already decided the attempt is, and
  settlement paths already derived from those same stored arguments, so a retry
  and its confirmation share one bucket by construction. Fresh-key minting for
  a fixed resource still shares the bucket as before (#390, #413). A caller
  minting both a fresh key and fresh noise per attempt presents no identity the
  ledger can see and remains on the token fallback -- the documented residual,
  since declaring such fields `volatile` at every call site is not a fix: a
  caller that wants around the cap simply forgets to declare them.

- **The doctor stops contradicting the server over client-name case (#1621).**
  `doctor._observation_finding` compared the baked client name against the
  names hosts actually sent with a raw `in`, while every comparison in
  `authz` goes through the fold. The `zed` profile makes the discrepancy
  visible immediately: `HOST_PROFILES["zed"]["mutating_clients"]` is `"Zed"`,
  capital Z, transcribed from zed's own source, and `docs/api/mcp.md` tells
  readers the comparison folds case. The server authorized the caller; the
  doctor said it had been refused and that install reported success.

  The comparison now folds both sides through the same normalisation, so the
  doctor agrees with the server. The normaliser is also exported as
  `authz.fold_client_name`, so there is one place to read the rule instead of
  re-deriving it. The `_fold` alias is kept so existing readers still resolve.


- **The doctor no longer reports a portable registration as stale (#1619).**
  `.mcp.json` in this repository bakes the form `docs/api/mcp.md` tells people
  to commit, `${CLAUDE_PROJECT_DIR:-.}/.venv/bin/continuum-mcp`.
  `os.path.expandvars` does not understand the shell's `${VAR:-default}`
  syntax, so the text reached `_resolves` unchanged, was not absolute, and fell
  through to a PATH lookup for a name no PATH will ever contain. The row came
  back `stale` on every machine, which is the state whose remedy is to re-bake
  the path, and re-baking replaces a portable committed expression with an
  absolute one tied to whichever machine ran it. A clean clone therefore
  exited `REQUIRES_REPAIR` (10) and printed advice that would have made the
  registration worse.

  A command carrying a shell expression is now reported as `unverified`, a
  third state carried on `IdeReport.unverified`. It is not stale, so it does
  not drive the repair exit code; the summary and the detail row say plainly
  that the host expands it at spawn and the doctor cannot check it. Detection
  is a literal `$` in the command, which also covers `$VAR` and `$HOME`: those
  expand to a real path when the variable is set and to a literal `$NAME` when
  it is not, so the unset case would otherwise have reported a path containing
  a `$` as broken. A genuinely deleted virtualenv is still `stale`, still
  exits `REQUIRES_REPAIR`, and still prints the re-bake remedy. The hook
  surface is untouched: it bakes absolute paths and has no expression form.

- **Resumes no longer launder derived trust upward (#1933).** The incremental
  fold clamps every derived fact's origin by a watermark that a live fold
  weakens from *every* consumed event, the non-projecting ones included, but a
  checkpoint's base state could not reconstruct it: approvals, attempt
  lessons, trajectory reports and model state carry no per-fact provenance,
  and non-projecting events leave no state trace at all. A run that filed one
  of those from a weak source before a checkpoint, then appended derived
  evidence after it, had that evidence stamped `deterministic` on every resume
  while a full projection of the same log stamped it `external_agent`, so
  after compaction the laundering was permanent. The resume paths
  (`CheckpointManager.restore` and `continuum replay` on an anchored run) now
  seed the watermark from the sources of the events the checkpoint folded,
  which reproduces the live fold exactly, and still fall back to the per-fact
  approximation when no log is at hand.

### Changed

- **The authority-resurrection check now goes through its own exported helper
  instead of being inlined twice (#1154).** `is_authority_consumed` was in
  `__all__` and documented but called nowhere; `decide` and the gateway's
  `match_route` each tested membership inline, and each also carried a
  `hasattr` ladder whose dict fallback could not run, because
  `collect_consumed_authorities` stores the `Event` itself as the map value and
  an `Event` always has `.sequence` and `.payload`. Both call sites now route
  through the helper and read those two attributes directly, with the
  map-holds-Events contract documented at its one definition. Behaviour is
  unchanged: the dead branches happened to compute the same values the live
  ones did, so no message, verdict, or sequence number moves. What goes away is
  that a security-sensitive block no longer reads as though it handles a
  dict-valued map it can never receive, so the next change to
  `collect_consumed_authorities` cannot silently select a different branch.
- **The TUI `tree` view fetches the run once instead of twice (#1157).**
  `family_lines` in `src/continuum/tui/model.py` called
  `storage.get_run(run_id)` twice and discarded the first result: the first
  call was the run-existence guard, the second fetched the record the header
  actually renders. Both hit storage for the same row, and on the SQLite and
  Postgres backends that is a round trip on a view an operator re-renders
  while watching a run tree. The assignment now does both jobs: `run =
  storage.get_run(run_id)` raises `RunNotFound` for a missing run exactly as
  the standalone guard did, so no behaviour changes beyond the spared query.
  The neighbouring views (`checkpoint_rows`, `action_rows`, `event_rows`,
  `budget_rows`) already fetched the row exactly once for the same guard
  purpose, so this removes the outlier.

- **The advisory verdict contract is now stated where a reader can find it (#1031).**
  `RecoveryDecision` and its `permits()` method describe themselves as
  advisory, not enforcing, and name the four enforcement seams a caller can
  opt into instead (host gate, HTTP gateway, replay guard, observation hooks),
  none of which is enabled by a plain install. README gains a "The verdict is
  advisory, not enforced" subsection under "What CONTINUUM Is Not", and
  `docs/recovery_walkthrough.md` gains "The verdict is advisory", which points
  out that the CLI exit code, not the verdict, is what gates a chained
  pipeline and that calling `CheckpointManager.restore` directly keeps the
  verdict but drops that enforcement. Behaviour is unchanged: `permits()` had
  no product caller and still has none, so this documents the existing
  contract rather than altering it.

- **The retry-budget gate now answers the same question `claim` does (#1080).**
  `continuum_intercept_action` guards the run-level retry budget (#240) before
  it calls `claim`, and the guard decided whether a claim needed a slot from the
  *derived* idempotency key alone. `claim` can answer from a different key: the
  drift-tolerant identity lookup recognises an already-recorded action when the
  argument hash misses, and an unscoped key can be held by another run. Whenever
  the two disagreed, the budget was counted against a key `claim` never records
  under, and an exhausted allowance refused with "raise the limit" in front of
  an answer that needed no retry at all. The settled set also omitted STARTED,
  so a claim interrupted mid-flight -- the case a recovery is most likely to
  meet first -- was gated as an attempt once its one slot was spent, and the run
  was told to raise a budget that was working as intended instead of being told
  an outcome is owed and unknown.

  The three lookups `claim` performs are extracted into
  `ActionLedger.resolve_prior` (exact key, then another run's record for an
  unscoped key, then the identity fallback, skipped when the caller asserted its
  own key), and the gate resolves through it. A claim is only counted as an
  attempt when it opens a slot, and the count uses the stored key `claim`
  settles against. Callers passing an explicit `key` are unaffected: no drift is
  possible and the derived key is the stored key.

### Added

- **Wired ActionLedger.compensate to MCP and sidecar transports (#1096).**
  `ActionLedger.compensate` records compensating transactions and emits
  `EventType.ACTION_COMPENSATED`, but had no transport. The verb is now
  exposed as `continuum_compensate_action` over MCP and `compensate_action`
  over the sidecar RPC server. Both mark the action `COMPENSATED`, append
  the compensating event to the log, and surface in recovery summary briefings.

### Removed

- **Dead `observations_evidence_lines` helper (#867).** The function in
  `src/continuum/recovery/observations.py` was defined once and called
  nowhere: leftover scaffolding from #208 whose engine-side rendering at
  `recovery/engine.py` formats the same evidence its own way. Dead code in a
  safety-critical path misled the next reader into thinking contract evidence
  flows through it. No callers, not exported through `__all__`; recoverable
  from history (355ba76) if a future surface needs that exact rendering.

- **Dead `restore_to_anchor` and `merge_to_anchor` wrappers (#1094).** Both
  were exported in their modules' `__all__` from the #408 precondition-gate
  work and neither ever gained a caller in `src/`, a script, or the CLI: the
  live paths (`approve_restore` and `approve_merge`, reached from the restore
  and merge commands) call the shared `check_preconditions` /
  `check_merge_preconditions` gate directly, and `recovery/__init__.py`
  re-exports only the `approve_*` entry points. `restore_to_anchor` was
  additionally dishonest about its own signature: it declared a keyword-only
  `reason` and never read it, so a caller passing an audit reason would have
  it silently dropped rather than recorded on the `RUN_RESTORED` event the way
  `approve_restore` records it. Both wrappers removed with their `__all__`
  entries; the three merge tests that exercised the wrapper now call
  `check_merge_preconditions` directly, so the gate's union behaviour stays
  covered. Recoverable from history if a one-call "check then approve"
  convenience ever earns a caller.

### Fixed

- **Postgres compaction no longer archives and deletes its own anchor marker
  (#1078).** `SQLiteStorage.compact_run` refused an explicit `through_sequence`
  at or above the anchor marker's sequence (#705), but `PostgresStorage.
  compact_run` computed `through` straight from the argument and ran the
  archive and delete over it, so a direct caller of the storage API could
  remove the marker and every live row after it. The next append then minted a
  fresh genesis with `prev_hash = None` and the live chain forked away from the
  archive, defeating the single-transaction marker-plus-move that both engines
  implement. The SQLite and Postgres engines now resolve the bound through one
  shared helper, `continuum.storage.compaction.
  resolve_compaction_bound`, so the anchor guard and the other safety checks
  cannot drift apart between backends again. The CLI still calls
  `compact_run` with no bound, so only a direct API caller could reach this;
  that remains a real hole for a library whose storage is a public interface.
  Behaviour on SQLite is unchanged, and the Postgres suite gains the anchor
  rejection test the SQLite suite already had.
- **Webhook dedup now survives a compaction inside the re-notify window
  (#1186).** `_within_dedup_window` scanned only the live event tail for the
  `NOTIFICATION_SENT` / `NOTIFICATION_FAILED` rows the dedup state lives in,
  but `compact_run` archives exactly those rows. A compaction inside an
  endpoint's re-notify window (default 3600s) therefore made the next blocked
  assessment deliver the same verdict again. This is the precise spam the dedup
  exists to prevent, and in the failure direction that always means more
  noise: an operator who was paged once and compacted the long blocked run to
  shrink the log, as the docs suggest, gets paged again for the same standing
  blockage, and once archived, on every subsequent assessment until the
  window expires. The scan now reads `read_all_events`, the merged
  archive-aware history every other durable-state consumer already uses
  (`ledger._replay`, `gateway`, `provenance_for_run`, the reconcilers).
  Archived rows keep their original timestamps, so the window computation
  itself is unchanged and the expired-window path still rings again on time.
- **The docs-count guard now reads `references/` and the translated READMEs,
  and the stale counts they held are re-synced (#1109, #1071).** The guard in
  `tests/test_docs_counts.py` watched only three files, so `references/testing.md`
  and `references/install.md` quietly stated a collected total of 2,241 while
  `README.md` stated 2,338, and all five translated READMEs still reported 2,195
  collected with a 1,380-test narrative. None of those files could fail the
  guard. Its scope is now the three required docs plus every `README*.md` and
  every `references/*.md`: a doc that states no total is skipped, and a doc
  that states a wrong one fails. The collected total is also matched in the
  `pytest -q` verify comment, whose shape every translation keeps even after
  all its prose is rephrased, so that one pattern reads all six READMEs.
  `references/testing.md`, `references/install.md`, and the translated READMEs
  now carry the same figures as `README.md`.

- **`load_reconcilers` now refuses a registry missing the `probes` wrapper
  instead of silently loading it as empty (#1062).** A file that maps action
  types at the top level (`{"send_invoice": {...}}`) instead of nesting them
  under `probes` is valid JSON, so `raw.get("probes", {})` and
  `raw.get("probes") or {}` both defaulted to `{}` and the loader returned an
  empty registry with no warning. Every uncertain action of that type then
  read as having no probe registered, and nothing in that message pointed at
  the missing wrapper as the cause. `load_reconcilers` now raises
  `ReconcilerConfigError` naming the top-level keys it found and the `probes`
  wrapper they belong under. An empty file (`{}`) is unaffected and still
  loads as a valid empty registry. `gate.py` has the identical pattern for its
  `tools` wrapper; left alone here since it's outside this issue's scope.

  The three guidance call sites that read the registry (`resume` in the CLI,
  the TUI's recovery view, and the MCP server's `continuum_resume`) each
  caught every exception around `load_reconcilers` and fell back to an empty
  probe list, so the new diagnostic above was getting silently absorbed the
  same way the old empty-dict default was. Each now lets `ReconcilerConfigError`
  through, matching how it already handles other errors: the CLI's existing
  top-level `ValueError` handler prints it and exits non-zero, the TUI
  prepends it to the rendered steps rather than dropping the run's guidance
  entirely, and the MCP server raises it as a `ToolError` so the calling agent
  sees it.

- **The horizon `abort_condition_year` scenario now reaches abort (#1028).**
  The scenario was labelled `correct_mode="abort"` but drove the abort through
  `DECISION_INVALIDATED`, an event the recovery engine never routes to `ABORT`
  (decision invalidation escalates to `REQUEST_HUMAN` instead). The scenario
  failed by construction and capped the published horizon accuracy at 0.60
  without any real regression in decision quality. `ABORT` is reachable only
  through the risk policy (`recovery/risk.py` maps `side_effect_duplicate` to
  `ABORT`), so the scenario now emits that `RISK_OBSERVED` event and exercises
  the mechanism that exists. Published accuracy moves 0.60 to 0.80, and
  `references/bench.md` plus the README bench section regenerate from the real
  run. Two tests pin the property: a fast unit test asserting the
  `side_effect_duplicate -> abort` mapping holds, and a slow benchmark test
  asserting the scenario reaches abort, so a future engine change that drops
  the risk path turns the suite red instead of silently deflating the figure.
  `quarterly_drift_year` still fails (label `repair`, actual `request_human`)
  and is deliberately left alone: whether dataset drift should be repaired
  rather than escalated is an open labelling question, not a defect.

### Added

- **Curated briefing by provenance (#742).** `continuum briefing` no longer
  rehydrates the newest agent-authored reasoning summary verbatim. A pure,
  deterministic curation layer (`continuum.recovery.briefing_curation`) builds
  the resume context from the sealed recovery contract, validated semantic
  state, system-derived attempt lessons (#313), trajectory reports (#393) and
  the engine-recorded informed-retry block (#265), each section labeled
  `verified` / `system` / `agent` with an inclusion reason, most trusted
  first. Stale, invalidated and requires-review evidence and findings are
  quarantined under a "do not trust" header with reasons instead of silently
  disappearing; agent summaries whose environment pins no longer hold are
  omitted from the rehydrated context and noted with the reason. The verbatim
  summary remains reachable through the explicit `continuum briefing
  --raw-summary` diagnostic. `tests/test_briefing_curation.py` pins ordering,
  provenance labels, quarantine, omission, determinism and the size caps;
  recovery verdicts and safety semantics are unchanged.

### Fixed

- **MCP and sidecar ledger writes now carry `EXTERNAL_AGENT` (#653).**
  `ContinuumMCP.ledger` and `SidecarServer._ledger` construct their
  `ActionLedger` with `source=AGENT_SOURCE`, matching the `EXTERNAL_AGENT`
  stamp both servers already put on their direct appends and widening the
  #612 thin-adapter fix to the remote-agent surfaces. Agent-asserted effects
  reported over MCP or the sidecar no longer self-certify as trusted local
  work: recovery verdicts for affected runs lean toward human review.
  `tests/test_mcp_sidecar_provenance.py` pins the new derivation; both tests
  fail on the old default. The bare `ActionLedger` default stays
  `DETERMINISTIC`, so local writers are unchanged.

- **Cleared the `noqa` backlog flagged by RUF100 (#951).** Removed 42 unused
  `# noqa` directives (rules not enabled in the repo's ruff `select`) from
  `src/`, `tests/`, and `examples/`, while keeping the ~26 that still suppress
  real, active violations (`F401`/`E402`/`B017`/`B018`) — optional-dependency
  availability probes and intentional mid-module imports in examples/tests.
  `ruff check`, `ruff format --check`, `mypy src/continuum`, and the pytest
  suite remain green.

### Changed

- **Unified StateExtractor protocol (#783).** `plugins/seams.py` previously
  declared its own `StateExtractor` Protocol with a `(trajectory, environment)`
  signature that was incompatible with the canonical `(ExtractionContext)`
  Protocol in `state/extractor.py`. The seams module now re-exports the
  canonical protocol from `state/extractor.py`, so the plugin registry and the
  core library share one contract. The `ExtractionContext` dataclass (with
  `base` for composite chaining) is now the single shape every extractor
  accepts. Covered by `tests/test_plugins.py` and `tests/test_extractor.py`.

### Added

- **Nightly bench publish CI (#570).** New `.github/workflows/bench-nightly.yml`
  runs the full benchmark suite on a nightly schedule (plus manual dispatch)
  and commits the refreshed tables when the numbers move. `benchmarks/run.py`
  grew a `--publish` flag that also refreshes a new latest-results block in
  `references/bench.md`; plain runs behave exactly as before, so local trees
  stay clean. Both tables regenerate idempotently between `BENCH` markers
  from real runner numbers only.

- **The installed `continuum-mcp` entry point is exercised over real stdio (#834).**
  `tests/test_mcp_entrypoint.py` spawns the console script a host actually
  spawns (by absolute path, through pipes, no shell) and drives
  `initialize` plus `tools/list`; the `python -m continuum.mcp` fallback form
  gets the same handshake. A Windows-only test pins the mechanism behind
  `CONNECTION_CLOSED` (#699): `CreateProcess` resolves a bare command name
  against the calling process's PATH, never the environment passed to the
  child, so the suite can now tell a broken entry point (#697) from an
  unreachable one.
- **Raw-wire framing is pinned by the suite (#839).** The smoke script already
  reports whether response frames end `LF` or `CRLF`; the gap was that no test
  asserted it. `tests/test_mcp_entrypoint.py` now drives `initialize` +
  `tools/list` over binary pipes (a text-mode pipe applies universal newlines
  and rewrites `\r\n` to `\n`, hiding the difference) and asserts every
  response frame ends `b"\r\n"` on Windows (the upstream SDK defect,
  modelcontextprotocol/python-sdk#2433, documented in `docs/api/mcp.md`) and
  `b"\n"` elsewhere, so an upstream fix or a local regression becomes a CI
  failure instead of a Windows-only user report. The frame parser accepts
  either terminator, pinning that client-side tolerance too. With the framing
  assertions the issue's test plan is complete: entry-point realism landed in
  #881, the install matrix (#837) runs the smoke over the console script on
  all three OSes, and this closes the raw-bytes half.
- **Completed actions record consumed inputs for restore-point admissibility (#558).**
  `ActionLedger.complete` and `reconcile` accept an optional `consumed_inputs`
  mapping (`checkpoint_seq`, `event_positions`, `component_ids`, `action_ids`),
  validated and stored on the action row and in the `action_index` projection.
  Rows written before the field existed load as empty and stay admissible. The
  MCP `complete` and `reconcile` tools and the sidecar `complete_action` and
  `reconcile_action` handlers forward the field, so agent-driven callers can
  declare what state an effect was computed from.
- **Plan-aware bench scenario reports zero duplicate work (#468).**
  `plan_aware_resume_skips_completed_units` starts a 5-unit linear plan via
  `PLAN_UPSERT`, completes 2 units, reprojects from the log as a post-crash
  resume would, and asserts units 1-2 never re-execute while 3-5 remain,
  recording the duplicate count in the report metrics. It runs in CI through
  the parametrized phase-6 suite.
- Shared signed webhook delivery primitive for human notification (#305).
  `continuum.recovery.notify` posts JSON with an HMAC-SHA256 signature when
  `CONTINUUM_WEBHOOK_SECRET` is set and plain JSON otherwise, always
  fail-open. The liveness watch webhook path now routes through it with
  identical wire behavior when unconfigured.

- **Documented three-file ruff rev lockstep (#689).** CONTRIBUTING.md now
  names all three places the ruff version lives (the `ruff==` pin in
  `pyproject.toml`, `rev` in `.pre-commit-config.yaml`, and the `rev` quoted
  in CONTRIBUTING.md itself) and the test that enforces them; the pin test's
  failure message says "version skew, not a broken test" and lists the three
  files to bump, so a dependabot PR that trips it (#627) is readable as
  drift. The pre-commit ecosystem's absence from dependabot is recorded in a
  comment there and pinned by a test: its updates cannot be grouped with pip
  bumps and would break the lockstep in their own PR.

- **External probe for consumed authorities via reconcilers.json (#557).**
  `reconcile --authority <id>` runs the configured authority probe with the
  recorded consumption payload on stdin; `valid=true` appends
  `AUTHORITY_RECONCILED` and clears the consumed mark, `valid=false` keeps it
  blocked, and anything else leaves it blocked. Covered by
  `tests/test_authority_probe.py`, including the negative test that a restore
  does not resurrect.

- **Liveness watchdog and risk-informed recovery (#302, #303).**
  Cadence contracts drive `continuum watch`, which appends
  `LIVENESS_SILENCE_DETECTED` on breach and `LIVENESS_RECOVERED` on recovery
  (webhook delivery is fail-open); `RISK_OBSERVED` ingestion maps through
  `.continuum/risk-policy.json` with risks arriving as `EXTERNAL_MONITOR`
  witnesses, and the contract carries a `triggering_risks` section. Covered
  by the liveness, risk, and watch suites.

- **Reconciler registry accepts documented shapes and refuses bool timeouts (#322).**
  Probe entries require a command and a positive numeric timeout; a boolean
  timeout is refused rather than read as seconds. The registry shape and the
  default timeout are pinned by `tests/test_reconcilers.py`.

- **Bench harness records byte counts, revalidation calls, and resume tokens (#568).**
  Per-strategy counters flow into the shared report envelope, covered by
  `tests/test_benchmark_counters.py`.

- **`examples/demo.ipynb`, the crash-recovery walkthrough as a notebook (#283).**
  The lowest-friction way to watch a recovery was `docker run`, which still wants
  a daemon; this wants a browser. Colab and Binder badges in the Quick Start
  table open it, and its first cell installs CONTINUUM only when the import
  fails, so the one file runs on both and from a clone unchanged. The walkthrough
  is the one `examples/crash_recovery_agent.py` prints, driven through the library
  instead of the CLI: a real child process is killed at document 400 by a real
  `os._exit(9)`, the dataset moves v3 to v4, `RecoveryEngine.assess` answers
  `REQUEST_HUMAN` and `continuum resume` would exit 20, a probe reconciles the
  side effect nobody could vouch for, and the run finishes at 1,000 documents
  with zero duplicates and one GitHub issue. It writes to a temporary directory,
  not to `demo-run/`, and deletes it in the last cell.
  `tests/test_demo_notebook.py` executes the cells as a plain script, so a
  renamed API cannot rot the first thing a new reader runs. No library change.

- **`.pre-commit-config.yaml`, pinned to the ruff CI runs (#537).**
  `CONTRIBUTING.md` described the file instead of shipping it, so
  `pre-commit install` on a fresh clone installed a hook that ran nothing and
  the first PR still met a red `ruff format --check src/ tests/ examples/`. The
  config now lives at the repo root with the `ruff-check` and `ruff-format`
  hooks, `rev` naming the same ruff version the `dev` extra pins so a hook and
  CI cannot format one file two ways, and both hooks scoped to `src/`, `tests/`
  and `examples/`, the three directories the lint job checks. `benchmarks/`,
  `demo-run/` and `_bugaudit/` are not ruff-clean and no gate checks them, so in
  scope they would fail `pre-commit run --all-files` on a tree nobody touched.
  mypy stays out, as `CONTRIBUTING.md` already explains: hooks run in isolated
  environments without the project's dependencies, where its results are not
  trustworthy. Contributor tooling, no runtime change.

- **`hooks install` wires the compaction checkpoint (#449).** Claude Code fires
  `PreCompact` immediately before it compacts the transcript: the one
  interruption the harness announces in advance, and until now the only
  lifecycle hook the installer left for the operator to hand-edit into
  `.claude/settings.json`. Forgetting it meant compaction could discard
  reasoning that was never recorded, which is the loss this project exists to
  prevent. `continuum hooks install claude-code` now writes a `PreCompact`
  entry running the new `continuum precompact` command, alongside the
  SessionStart and PostToolUse hooks; `--no-precompact` skips it and
  `hooks remove` takes it out with the rest. It is on by default, unlike
  `--with-gate`, because a gate can deny a tool call and so changes how the
  agent behaves, while this only seals state the run already has.

  The documented recipe could not be installed verbatim: it names one run
  (`continuum checkpoint my-task --reason "pre-compact"`) while `hooks install`
  runs once and runs come and go. So `continuum precompact` resolves the run
  itself, as `observe` and `briefing` do, and records the checkpoint with
  trigger `context_pressure` (the harness-side, involuntary form of the signal
  `ContextPressurePolicy` can only see when the agent volunteers its own token
  counts). Beside the checkpoint it writes the two snapshots the guide promises,
  at the paths the guide already names, so a recipe scripted against
  `.continuum/precompact-resume.json` or `.continuum/precompact-verify.json`
  keeps working. Those paths are reported in posix form on every platform, since
  the guide names one spelling and recipes read them straight out of the JSON.
  The checkpoint also refreshes `.continuum/resume.json`, which is what lets the
  next session's SessionStart briefing detect the interruption without opening
  the database at all.

  The hook never fails its host. With no active run it exits 0 having sealed
  nothing, and a snapshot it cannot write is reported in `failures` while the
  checkpoint stands: that is the durable half, and it is already in the
  hash-chained log. An explicit `--run-id` naming a run that does not exist is
  still an error, since an operator who baked the wrong id into a hook command
  needs to hear it.

  The compaction recipe the guide published for hand-editing is recognised as
  this project's own, so `hooks install` adopts it (one entry, repointed) instead
  of appending a second hook to fire beside it, and `hooks remove` takes it out
  rather than leaving a `continuum checkpoint` writing to a database the operator
  believes they detached from. It cannot be recognised by shape, the way every
  other installed hook is, because it predates the `precompact` subcommand and
  ends in a redirect; the snapshot filenames this project named are the
  fingerprint instead, and a command has to invoke the `continuum` CLI as well
  before either verb will touch it. `--no-precompact` now takes out an entry an
  earlier install wrote, rather than only declining to write one, and is the
  supported way to keep a hand-written recipe that pins a single run: it removes
  the command the installer writes and leaves what the operator wrote alone.

  Codex and Gemini get no `PreCompact` entry: neither harness exposes a
  compaction event, as both guides state, and wiring a hook to an event that
  never fires would look like durability without being any. Codex observation
  stays `^Bash$|^shell$`, now pinned by a test against both pages that document
  it, so the profile and the guides fail together instead of drifting apart.

- **Deterministic authorization identity from keys or resource tokens (#412,
  PR #430).** Budgets need a bucket that survives an agent minting a fresh
  idempotency key: with one bucket per key, a retry loop that re-renders its
  key gets a fresh allowance every attempt and the cap means nothing. New
  `resolve_authorization_id(action_type, key, arguments, *, volatile, ledger)`
  in `src/continuum/actions/idempotency.py` derives that identity with a stated
  precedence. An explicit key wins and arguments are ignored, so the id is
  `stable_hash({type, key})` and the same pair resolves the same on any
  machine. With no key, the id is the hash of the canonical leaf tokens of the
  arguments, which collapses the renderings of one operation that differ only
  in shape: a renamed field (`invoice_id` against `invoice`), a relative path
  against an absolute one, a derived form such as `INV-001.sent` against
  `INV-001`. A token under three characters or on the fixed weak/stopword lists
  (`sent`, `true`, `tmp`, `file`, `the`, `and`, and the rest) is dropped, so
  arguments made only of those resolve to `None`, as do arguments with neither
  a key nor a distinctive token; that leaves the caller unbound and
  byte-identical to before. When a ledger is supplied, only a *unique* completed
  or interrupted match anchors the id; an ambiguous
  multi-match returns `None` rather than guessing a bucket. Action-type drift
  is deliberately not bridged, because two different action types are two
  different operations. The helper reuses `identity_tokens`, `leaf_tokens`,
  `location_tokens` and the existing stem/suffix rule rather than introducing a
  second identity scheme, so a claim and a budget cannot disagree about what
  the same operation is. Covered by `tests/test_authorization_identity.py`.

- **Authorization-bound budget drawdown on claim (#413).** The identity above
  is what `ActionLedger` now binds budgets to. `_budget_authorization_id`
  deliberately passes neither the explicit key nor the ledger: passing the key
  would give each rotated key its own bucket and undo the cap fix, and
  anchoring on the ledger would let a prior failed attempt make its own retry
  look unbound. A malformed registry fails closed with `LedgerError` rather
  than proceeding unaccounted, while a `budgets.json` that does not exist means
  budgets are unconfigured and nothing is drawn down, so runs without an
  authorization registry stay byte-identical. `CONTINUUM_BUDGETS_PATH`
  overrides the registry location. `continuum budget <run>` gained an
  `AUTHORIZATION` table and a matching `authorization_budgets` JSON key, so a
  drawdown is observable without reading the raw registry. Covered by
  `tests/test_budget_drawdown.py`.

- **Docstrings on every function in `gateway.py`, `dashboard/app.py` and
  `cli/main.py` (#538).** The three files most recently hardened carried
  undocumented functions, and `cli/main.py` sat at 47/59 = 79.7%, just under the
  80% CodeRabbit threshold, so the next unrelated PR touching any of them
  inherited a failing pre-merge check for code it did not write. All 30 are now
  documented and each file reads 100%: 16/16, 12/12 and 59/59. The additions say
  what the caller needs rather than restating the signature - which surfaces are
  read-only, where an exit status carries the recovery verdict, why an oversized
  dashboard body is drained before the 413, why `benchmark` cannot touch the
  configured database, why a missing run answers 404 rather than 200. The
  issue's file list is partly stale: `gateway.py`'s `_body` and `_handle` are
  named as gaps but already documented on `main`, so the audit was rerun with an
  AST pass over the three files rather than taken from the list. Docstrings only,
  105 insertions and no deletions, no runtime change.

- **`references/adapters.md` covers the thin hook adapters and the two transport
  seams (#267).** The adapter reference documented the class-based adapters and
  stopped there, so three shipped integrations and two seams lived only in README
  bullets and source docstrings: `install_crewai_hooks`, `wrap_autogen_tool` and
  `wrap_pydantic_ai_hooks` in `src/continuum/adapters/thin.py`, the enforcing
  `continuum gateway` proxy, and the `continuum.otel` span processor. Someone who
  opened the reference to wire CrewAI found no mention of it and could reasonably
  conclude it was unsupported. Two new sections now mirror the README table, give
  a snippet per surface, and state the parts that are easy to get wrong: `key_fn`
  on a hook surface takes `(tool_name, args_dict)` rather than the wrapped
  function's `(*args, **kwargs)`, the gateway settles a claim from the real
  response status while the OTel bridge only observes and never blocks, and the
  `[otel]` extra pins `opentelemetry-api` while `make_span_processor` imports
  from `opentelemetry.sdk.trace`. Writing it surfaced one discrepancy, documented
  rather than papered over: `thin.py`'s module docstring says provenance is
  `EXTERNAL_AGENT`, but `ActionLedger` passes no source, so its events land with
  `append_event`'s `Origin.DETERMINISTIC` default and a thin-adapter run is not
  held for review the way an MCP-reported one is. Docs-only, no runtime change.

- **`src/continuum/adapters/thin.py` is fully documented (#680, follows #607).**
  The thin hook adapters carried 12 undocumented public names (14 counting the
  two async capability methods the issue's AST snippet misses because
  `ast.AsyncFunctionDef` is not `ast.FunctionDef`), including the entry points
  contributors actually call: the three `*_available` probes, the shared
  guard's `ledger`, `claim`, `complete` and `fail`, the CrewAI `before`/`after`
  hooks and their `uninstall`, the AutoGen `run_json_wrapped`, and
  `ContinuumPydanticHooks`. Every docstring says what a caller needs: what the
  name binds or settles, what it returns, and the pass-through/no-op rules that
  keep wrapping durability-only. Docstrings only, no runtime change.

- **`src/continuum/recovery/planner.py` is fully documented (#806).**
  The planner's `RepairStep` and `RepairPlan` classes carried 5 undocumented
  (or blank-docstring) public names: `RepairStep.render`, `RepairPlan.render` and
  `RepairPlan.requires_human`, `RepairPlan.blocking`, and `RepairPlan.of_kind`.
  Every docstring says what a caller needs: what `render` formats and how the
  `[auto]`/`[human]` prefix is chosen, what `requires_human` and `blocking`
  filter down to and in what order, and what `of_kind` matches on. Docstrings
  only, no runtime change.

### Fixed

- **Dashboard HITL actions remain visible after compaction (#809).** The dashboard
  now folds the full archived and live event history when listing uncertain
  actions, so an operator can still see and reconcile a claim whose action
  events moved into the archive.
- Thin-adapter ledger writes carry EXTERNAL_AGENT provenance (#612).
  `ContinuumToolGuard` claims about framework-executed tools were recorded
  `deterministic`, so agent-asserted effects laundered to trusted and derived
  provenance hid the writer. `ActionLedger` accepts a `source` (default
  unchanged) and the guard stamps `EXTERNAL_AGENT`, matching its docstring
  and the OpenAI adapter. Denial records stay deterministic as ledger verdicts.
- Provenance listings paginate with --limit/--offset, display only (#597).
  `continuum provenance` and `continuum impact` truncate the rendered nodes
  (JSON carries nodes_total/nodes_hidden and downstream totals) while the
  in-memory graph behind staleness stays whole. `--limit 0` is refused.
- FINDING_ADDED accepts caused_by causal links like decisions and actions (#597).
  Findings derived from evidence link back under the same 32-id, 1-128-char
  caps and unknown-id refusal, validated on every append path (memory log,
  SQLite, Postgres) behind one shared CAUSED_BY_TYPES constant. The graph
  fold already edges any node type, so finding-to-evidence edges appear with
  no projection change. PLAN_UPSERT nodes stay a separate design question.
- `watch --max-silence` override wins without an open claim (#670).
  The override kept the default phase scopes, so the `otherwise` scope
  (3600s) silently replaced the flag value. The override contract now
  carries empty scopes and falls back to the requested seconds.
- `health` and `watch` honor the global `--json` flag (#677).
  Both re-registered the flag on their subparser, whose default silently
  replaced the global value, so machine output never appeared. The subparser
  defaults are now SUPPRESS: both flag positions work and trailing `--json`
  keeps working.

- **`reconcile --auto` settles archived actions and probes authorities with
  full consumption context after compaction (#647).**
  `ActionLedger.pending` folds archived plus live events, but
  `reconcilers._key_for` folded only the live tail, so one action claimed
  before a compaction aborted the whole settle report with `LookupError`;
  `settle_authority` scanned only live events for the `AUTHORITY_CONSUMED`
  row, silently handing the probe a bare `authority_id` payload without
  `consumer_run_id`, `via_action_id`, or `sequence`. Both now read full
  history via `read_all_events`, the same archive-aware pattern the library
  reconciliation path already used. Covered by `tests/test_reconcilers.py`
  and `tests/test_authority_probe.py`.
- The missing-MCP-extra subprocess test now imports the working tree even when
  CONTINUUM is not installed or an older copy is installed (#810).
- Runs compact more than once: the anchor checkpoint folds full history (#648).
  It read only the live tail, so after the first compaction RUN_STARTED lived
  in the archive and the second compact died with ValueError: could not be
  anchored. Checkpointing a compacted run works again.

- Preserve archived action history in grant and authority enforcement, CLI and
  gateway gate decisions, cross-run action scans, and memory enumeration and
  forensic joins (#615, #616). Compaction no longer hides spent authority or
  memory records from those consumers. Existing uncertainty checks still govern
  unfinished retries; forgetting records continues to enumerate external deletion
  targets and append a tombstone, without deleting external data itself.

- **The published image's default command runs the demo again (#280).**
  `Dockerfile` installs the sources root-owned under `/opt/continuum` and then
  drops to an unprivileged user, while `examples/crash_recovery_agent.py` pinned
  its `demo-run` workspace to the source tree. So `docker run --rm
  ghcr.io/cyrax321/continuum`, the image's documented default command, died with
  `PermissionError: [Errno 13] Permission denied:
  '/opt/continuum/demo-run/worker.py'` before printing a line, while the publish
  workflow's `continuum --version` smoke test passed on that same image. The
  workspace is now resolved against the working directory, which `Dockerfile`
  already sets to a writable `/home/continuum` for exactly this reason. Every
  documented entry point (`./try-it.sh`, `try-it.ps1`, and the README's
  `python examples/crash_recovery_agent.py`) runs from the repository root, where
  the workspace resolves to the same `demo-run` directory as before, so local
  behaviour is unchanged.

- **`resolve_authorization_id` docstring matches the token predicate (#613).**
  The function claimed that "status words" never produce an id. There is no
  status-word category: a token is dropped only when it is shorter than three
  characters or appears in `_WEAK_TOKENS` or `_STOPWORDS`. Words such as
  `pending` and `queued` therefore bind an id, and the old sentence contradicted
  testing. The same false "status words" claim in `identity_tokens` is corrected
  for consistency. Wording only; no runtime change.

- Make `continuum complete` idempotent for runs that are already completed (#356).

- **Derived keys ignore surrounding whitespace in argument values (#361).**
  `render_key` substituted values verbatim, so a tool argument of `" 123 "` and
  one of `"123"` produced two different ledger keys for one resource. LLM output
  routinely carries a trailing space or newline, and with two keys the second
  call found no record of itself: the gate answered with claim instructions
  rather than the already-completed refusal, so the same side effect could fire
  twice. String values are now stripped before substitution in both `gate` and
  the enforcing `gateway`, which share one `normalize_key_value` rule so the
  hook and the proxy cannot derive different keys for the same operation.
  Non-string values are untouched, keeping templates that carry a format spec
  such as `{amount:.2f}` working. Keys are unchanged for values without
  surrounding whitespace; a run whose in-flight claim was recorded under a
  padded key will not match the stripped key derived after upgrading.

- **`mypy src/continuum` passes on a core install (#315).** `CONTRIBUTING.md`
  asks for three checks before a PR, and on a fresh `pip install -e .` clone the
  third opened with 26 errors: `cryptography`, `mcp`, `langgraph`, `agents` and
  `langchain_core` had no `[[tool.mypy.overrides]]` family, so every lazy import
  of an optional package read as a missing library. Nothing was wrong with the
  code, and the only way to a quiet run was to install the extras the core is
  built not to need, which is the opposite of what a dependency-free recovery
  library should ask of a first-time contributor. The five families are now
  excused the way `psycopg`, `playwright` and `kubernetes` already were, and the
  `opentelemetry` and `crewai` section that had drifted below the coverage
  tables moved back under `[tool.mypy]`.

  Excusing the import is half of it: the names it supplied become `Any`, and
  strict mode then refused the `BaseCheckpointSaver` and `RunHooks` subclasses
  and the twelve MCP tools registered through the server's own decorator. Those
  14 errors are answered by scoping `disallow_subclassing_any` off for
  `continuum.adapters.langgraph_store` and `continuum.adapters.openai`, and
  `disallow_untyped_decorators` off for `continuum.mcp.server`, the three
  modules that hold an optional seam. `strict = true` is untouched everywhere
  else, and CI checks all three with the packages installed, where the real
  signatures apply. `tests/test_mypy_overrides.py` walks the package's imports
  and fails when one has no family, so the next optional dependency cannot
  quietly put the 26 errors back.

- **The gateway answers malformed JSON with 400 instead of hiding it (#323).**
  `_body` caught `JSONDecodeError` and returned an empty mapping, so a request
  whose body never parsed was carried on to key derivation and refused with
  `key template 'invoice:{id}' needs body field(s) ['id']`. That sent the
  operator to look for a field they did send, in a body the gateway never read.
  A body that is not valid UTF-8 was worse: `json.loads` decodes before it
  parses, so `UnicodeDecodeError` escaped the handler and the connection closed
  with no response at all. Both now return
  `400 {"error": "invalid JSON in request body: ..."}` before any routing or
  ledger work. A genuinely empty body still becomes an empty mapping, so a route
  whose template needs no fields stays callable with no body.

- **One list of installed hook kinds, and the kind is read off the command
  (#484).** `hooks install` duplicated the `SessionStart` briefing hook on
  every run because the installer recognised an existing entry as its own only
  when the command ended in `observe` or `gate`, while `hooks remove` already
  knew about `briefing`: the two lists were written out separately, so the kind
  added in 7c6248d reached one and missed the other. #526 fixed the
  duplication by extending the installer's list. The kinds are now a single
  `_INSTALLED_KINDS` read by both the installer and the remover, so a future
  kind cannot be added to one and forgotten in the other, and the kind is
  derived from the command being installed rather than checked as a set: an
  install of one kind can no longer repoint an entry of another that happens
  to share the event and matcher, which would drop a hook the caller never
  named. A command this module did not build carries no kind and is appended,
  as before. A settings file that already holds duplicates is cleaned by
  `hooks remove` followed by `hooks install`.

- **`continuum tree --limit` truncates the child list instead of being ignored
  (#321).** The flag was registered with `help=argparse.SUPPRESS` and never
  read, so `--limit 5` was accepted and printed every child anyway: an operator
  with a wide family got the full wall of output and no error saying why. The
  flag now shows the newest `n` children and reports what it hid
  (`... 3 of 40 children hidden by --limit 5`), because a truncated tree that
  says nothing is indistinguishable from a small family. `--json` gained
  `children_total` and `children_hidden` alongside the truncated `children`
  list; output without `--limit` is unchanged. The truncation is display-only:
  `children_of` still returns every child, so the family safety roll-up behind
  `resume` cannot lose an uncertain child that scrolled off the printed list.
  A limit below `1` is refused with exit code 1 rather than clamped, since
  `--limit 0` would render a family with children as childless.

- **The MCP reference documents all twelve tools (#271).** `docs/api/mcp.md`
  carried eleven rows and summarised them as "three read-only, eight
  mutating", but `tools/list` has served twelve tools since
  `continuum_record_plan` was added: a client author reading the reference had
  no way to learn the plan tool exists. The table gains a
  `continuum_record_plan` row and the totals now match the server. Every other
  row's `read`/`mutate` kind was audited against the `read_only_hint` the
  server declares and needed no change. `tests/test_mcp_docs.py` now checks the
  table against `tools/list`, so a tool registered without a row fails the
  suite instead of shipping undocumented.
- **`hooks remove` resolves the settings path the same way `hooks install`
  does (#580).** Both subcommands share one `--settings` option that defaults
  to `None` and advertises "default: per client profile", but only the
  installer fell back to `CLIENT_PROFILES[client]["settings"]`. The remover
  passed the `None` straight to `Path`, so `continuum hooks remove
  claude-code`, the uninstall named in `docs/guides/embed-claude-code.md`, died
  with an uncaught `TypeError` before it read anything. Install was therefore a
  one-way door for every operator who had not written down the path it worked
  out for them: the only way back out was to repeat that path by hand. The
  remover now reads the profile default, so the pair resolves one file per
  client (`.claude/settings.json`, `.gemini/settings.json`,
  `.codex/hooks.json`), and a directory that was never wired reports that
  nothing was found instead of raising. The default path had no test on the
  remove side because every case passed `--settings` explicitly, which is the
  same reason the installer carried this bug once before; the profile default is
  now pinned for both halves. Removal itself is unchanged, as is the `--json`
  payload beyond the path it reports.

- **The removal report names every hook it took out, not just the observation
  hook (#580).** `remove_claude_code_hook` removes each kind in
  `_INSTALLED_KINDS`, so an operator who had installed the `--with-gate`
  PreToolUse hook was told "Removed observation hook" and could reasonably
  believe the gate still stood between their agent and an unclaimed side
  effect. The text now reads `Removed CONTINUUM hooks from <path>` (and `No
  CONTINUUM hooks found in <path>` when there was nothing to do), and the
  subcommand's `--help` line says what it removes. The `removed` boolean in
  `--json` is unchanged.

- **The serve HTTP transport fails closed on body framing (#533).** `do_POST`
  read the body as `int(self.headers.get("Content-Length") or 0)`, so
  `Content-Length: abc` raised `ValueError` out of the handler and the
  connection closed with no response at all: to the caller a refusal is
  indistinguishable from a dead sidecar. A `Content-Length` that is not a
  non-negative integer, including one that is present but blank, is now
  `400 {"error": "invalid Content-Length: ..."}`. Only that one connection was
  ever lost, since each is handled on its own thread, which is what made the
  crash quiet enough to go unnoticed.

  The same read never checked `Transfer-Encoding`. A client that omitted
  `Content-Length` and sent a chunked body had `length` read as `0`, so the
  request was dispatched as though its body were empty while the stream itself
  was never bounded, which is how a chunked body got past a cap the other two
  HTTP surfaces enforce. `chunked` (case-insensitive, anywhere in the comma
  list) is now refused with 400 rather than decoded, after draining up to
  `SIDECAR_DRAIN_LIMIT_BYTES` so the client can finish writing and read the
  refusal instead of dying on a broken pipe; framing that does not parse is
  `400 invalid chunked Transfer-Encoding`.

  The transport had no body cap at all, so `MAX_SIDECAR_BODY_BYTES` (1 MB,
  matching the dashboard rather than the gateway's 10 MB, since neither surface
  forwards a caller's payload anywhere) is refused with 413 from the header,
  before the body is read. The happy path is unchanged: an absent
  `Content-Length`, or a valid `0`, still dispatches the empty object, so a
  method that takes no params stays callable with no body.

  A refusal that leaves the body unread has to close the connection.
  `protocol_version` is `HTTP/1.1`, so the socket stays open unless the handler
  says otherwise, and two of the 400s answered without a trustable body
  boundary: unparseable chunk framing stops the drain mid-stream, and a
  `Content-Length` that is not a number cannot say how many bytes to discard.
  Whatever the client had already written was then read as the next request on
  that same connection, so a body crafted to look like a request line was
  dispatched as one. That is the request smuggling class rather than a plain
  desync, and it stayed invisible because every test sent `Connection: close`.
  Both branches now set `close_connection` before answering, matching the
  unbounded drain path. Refusals whose boundary is known still keep the
  connection alive: an oversize `Content-Length` drained in full, and a chunked
  body drained to its terminal chunk. To make that second guarantee real, the
  drain now checks that each chunk ends with its terminating CRLF instead of
  consuming two bytes blindly, so a missing terminator is `malformed` rather
  than a silent resync onto the middle of the next chunk header.

- **A valid-JSON request that is not a JSON object is answered on both sidecar
  transports instead of killing one and hanging up on the other (#582).** Body
  framing was already fail-closed; the payload *shape* was not, and each
  transport then failed in the way it had been written not to. On stdio,
  `rid = req.get("id")` sat one line above the guard whose own comment reads
  "report, never crash the loop", so a single `[]` line raised `AttributeError`
  where nothing was catching, exited the process 1, and took every later request
  on that long-lived session with it. On HTTP, `do_POST` already spelled out the
  right answer, but raised it inside a `try` that caught only
  `json.JSONDecodeError`, so the refusal escaped the handler and the connection
  closed with no response at all: the caller saw `RemoteDisconnected`, which is
  what a crashed sidecar looks like, three lines below code that knew the answer
  was 400. Both now reach one shared check, since these two had already drifted
  here: stdio answers `{"id": null, "error": {"type": "bad_request", "message":
  "body must be a JSON object"}}` and reads the next request, and HTTP answers
  `400 {"error": "body must be a JSON object"}`. The id is null because a
  non-object request has nowhere to put one. Object requests, absent and empty
  bodies (still the empty params object, so a method needing no params stays
  callable), and the existing answers for genuinely malformed JSON are
  unchanged.

### Tests

- **`resolve_compaction_bound` is covered (#1653).**
  `src/continuum/storage/compaction.py` was at 17%: the whole function body
  was unexercised, including all four `ValueError` branches, in the module
  both storage engines now share to decide what is safe to archive. That
  matters because the comparison against `anchor_sequence` is the guard that
  stops an explicit `through_sequence` from archiving the run's own anchor
  marker, which is the regression fix for #705 and #1078.
  `tests/test_storage_compaction_bound.py` drives a real `SQLiteStorage` in
  `tmp_path` (the resolver calls the private `storage._anchor_environment`, so
  a mock would skip the anchor logic under test) and covers the happy path,
  the three re-anchor triggers, and each refusal. Coverage of the module is
  97%, and removing the comparison fails three tests. Initial tests contributed
  by @fraware in #1671.
- **The liveness cadence contract is covered (#1656).**
  `src/continuum/recovery/health.py` was at 76%. `silence_seconds` had not a
  single line of coverage, both `load_cadence_contract` refusals were
  unexercised, and `CadenceContract._scopes_positive` had never been seen to
  raise, so a change that stopped rejecting a blank scope key or a zero-second
  scope would not have been caught. `tests/test_recovery_health_cadence.py`
  covers all three exits of `silence_seconds`, both refusals, every validator
  branch, `threshold_for` including the fallback for an absent scope,
  `to_dict`, and `advisory_text`, which had no test at all. The module is now
  at 90%. No test reads the operator's real `.continuum/liveness.json`; every
  load points at a file in `tmp_path`, which is what keeps the suite from
  depending on the machine it runs on. Additional cadence contracts and liveness
  evaluation tests contributed by @heyyReggiee in #1670.
- **The splash animation frame math is pinned (#1655).**
  `src/continuum/tui/animate.py` shipped with no test at all. Its only
  appearance in a coverage report was
  `tests/test_module_all_exports.py` importing it, which touches module-level
  lines and no function body. `tests/test_tui_animate.py` covers all six public
  functions and the exported constants, and asserts the `SETTLED` contract that
  makes them safe: a negative frame resolves to the complete, unemphasised
  result for every one of them. The module is still orphaned, and is left that
  way on purpose; wiring it up is a design question with its own issue.
  Coverage of the module is 100%.

## [0.1.2] - 2026-08-31

### Fixed

- **Version reconciliation after `v0.1.2` was tagged without the version bump
  (#838).** The `v0.1.2` tag and its GitHub Release (67 commits over
  `v0.1.0`: the `tree --limit` fix #544, the rewind carry-forward passthrough
  #531, the hook-installer refactor #536, and docs) shipped while
  `pyproject.toml` and `src/continuum/__init__.py` still declared `0.1.0`, so
  every artifact built from the tag self-reported as 0.1.0. This section and
  the version bump align the declared version with the newest tag, and the
  release checklist now compares `pyproject.toml`, the tag, and PyPI so the
  drift cannot recur silently. PyPI still serves 0.1.0 until the maintainer
  publishes the reconciling 0.1.2 build.

## [0.1.0] - 2026-08-27

### Added

- **Wheel artifacts on every push to main (#279).** Wheels were built only on
  release tags, so testing current `main` meant cloning it. The CI workflow
  gains a `build-wheel` job that runs on pushes to `main` in the canonical
  repository: `uv build`, then a smoke test that installs the fresh wheel into
  a clean virtualenv and runs `continuum --version` before the `dist/` output
  is uploaded as a workflow artifact. Tag and release behaviour is unchanged.

- **Semantic replay-or-fork at the tool boundary (#291).** Exact key
  matching fails when an LLM renders the same intent with different argument
  text. New `replay_similarity` module adds three comparison backends (exact,
  fuzzy token-set Jaccard, pluggable embeddings) and a `classify_call`
  function that classifies post-restore calls against prior completed actions
  of the same type. Above the replay threshold: return cached result.
  Between thresholds: divergent, require fork. Below: fresh claim. Cross-type
  matching is never performed. This implements ACRFence's proposed-but-unbuilt
  defence (arXiv:2603.20625) on top of CONTINUUM's existing gate + ledger.

- **Distribution without PyPI: Docker image, Codespaces, and git installs.**
  A `Dockerfile` publishes a slim image whose default command runs the
  crash-recovery demo end to end (`docker run --rm ghcr.io/cyrax321/continuum`)
  and whose entrypoint override exposes the CLI; CI builds and pushes it to
  GHCR on pushes to main and release tags (`.github/workflows/docker-publish.yml`,
  with a `continuum --version` smoke test). A `.devcontainer/devcontainer.json`
  gives one-click GitHub Codespaces with the dev toolchain preinstalled
  (port 8765 forwarded for the dashboard). The README Quick Start gains a
  zero-setup table: docker run, `uvx`/`pipx run` straight off the git URL,
  and pip/uv installs from git or a release-attached wheel. The PyPI publish
  job in the release workflow is now opt-in via the `PUBLISH_PYPI`
  repository variable, so tagging no longer fails while trusted publishing
  is unconfigured; wheels still land on the GitHub Release.

- **Multi-agent hierarchies: parent/child runs, aggregated contracts,
  A2A identity (#243).** `continuum start --parent <run_id>` attaches a
  child run to its supervisor (validated: parent must exist and not be
  completed; recorded in a new runs.parent_run_id column, schema v6 with
  index). The parent's resume composes the family's worst state: no RESUME
  while any non-terminal child holds uncertainty or requires review - the
  most cautious signal wins, house-style. Resume JSON gains family_rationale
  and children arrays naming exactly which child blocks and why.
  `continuum tree <parent>` renders the hierarchy with per-child recovery
  states. A2A task ids ride on run metadata via `start --a2a-task`, giving
  external agent-to-agent handoffs durable identity without claiming full
  protocol support. Siblings share nothing mutable: coordination stays in
  the ledger and contracts.

- **Citation audit for external-report references (#261).** An external
  Gemini-generated survey pitching a "CONTINUUM paradigm" cited works absent
  from our verified related-work list. Each candidate ID was resolved against
  the arXiv API on 2026-08-24 and the verdicts recorded in
  `references/citation-audit-2026-08-24.md`: Belayer (arXiv:2608.14635) is real
  but RL-training-scoped, so out of scope here; the transactional sandboxing
  paper (arXiv:2512.12806) is real with its 14.5% overhead figure confirmed;
  ReliabilityBench (arXiv:2601.06112) is real and accurately described, and is
  the model for the #258 stress surface; DAPH exists only as a self-published
  Medium post and its "(ICLR Workshop)" attribution has no supporting record,
  so it stays uncited. A full-text pass additionally proved the report's
  "10.6% task completion" figure for the sandboxing paper appears nowhere in
  that paper, and quoted ACRFence's own conclusion ("does not yet include an
  implementation of ACRFence itself") against the report's inverted claim of
  a 10/10 defence success rate. The report's unsourced statistics are documented as
  corrections. Two verified-relevant papers joined the README related-work
  list with abstract-backed descriptions.

- **Human-in-the-loop surface on the dashboard (#242).** request_human
  walls finally have a door with an audit row: the run page renders buttons
  for confirm (REVIEW_CONFIRMED, Origin.HUMAN), reconcile
  occurred=true/false through ActionLedger.reconcile, and complete (run row
  flipped to COMPLETED) whenever a run is blocked or has uncertain actions.
  Mutating POST endpoints are fail-closed - refused until
  CONTINUUM_DASHBOARD_TOKEN is set - and every action maps 1:1 onto the
  human CLI verb, landing identical event types and provenance. Reads stay
  open; unknown routes 404.

- **Version pinning on claims and summaries (#241).** Replay correctness
  needs environment identity: which prompt version, tool schema and model
  produced a decision (prompt-migration hazard, arXiv:2507.05573; Zylos
  survey lists pinning as part of replay correctness). New closed-set
  `pinning` dict - prompt_sha256, tool_schema_sha256, model_id,
  policy_version - accepted by `continuum intercept_action` and
  `continuum_record_summary`, stored verbatim with EXTERNAL_AGENT provenance
  on the ACTION_RECORDED STARTED record / summary payload. Values are
  validated (known keys only, 256-char cap: store the hash, not the
  artefact). `continuum resume --pinning '<json>'` diffs caller-supplied
  pins against the newest recorded set and surfaces drift as informational
  lines in text and JSON (`pinning_drift`) - degrade, never block. Pure
  helpers live in `continuum.pinning`.

- **Run-level retry budgets (#240).** Agent loops invent retries: a failing
  upstream gets hammered because the model re-plans after every failure, and
  each attempt opens a fresh ledger slot. New `.continuum/budgets.json`
  registry caps attempts per action type (with a default fallback); every
  ACTION_RECORDED claim slot counts as one attempt, so retries under the
  same key still consume budget. `continuum intercept_action` refuses claims
  beyond the budget with an instructive error, and new read-only command
  `continuum budget <run>` reports attempts/max/remaining per type.
  `backoff_delay` ships as a pure helper (exponential + cap; jitter is the
  caller's job) because CONTINUUM never performs retries itself - it counts
  and gates them.

- **Event-log compaction (#239).** `continuum compact <run>` bounds live-log
  growth for month-long runs: it appends an EVENT_LOG_ANCHORED marker, moves
  the pre-anchor prefix verbatim into a new `events_archive` table (schema
  v5, SQLite + Postgres), and leaves the live chain append-only with the
  anchor as its trusted genesis. verify walks anchored logs natively;
  resume/replay fold from the restored checkpoint plus post-anchor tail; and
  archived rows remain digest-auditable for deep checks. The anchor is
  created fresh at compaction time (forced checkpoint) because anchoring at
  an ancient version would leave almost everything in the live log. Payload
  offloading to blob storage is split into follow-up work.

- **Production server mode (#238).** Three pieces: (1) CI now runs a real
  Postgres 16 service container against the Postgres contract tests, and the
  contract tests themselves were rewritten against the modern surface: the
  originals predated strict enum validation and Goal models, passing raw
  strings that today's pydantic models rightly refuse - they had rotted in
  skip-guaranteed obscurity. The gateway backfill SQL was also fixed to
  Postgres jsonb operators (it previously used SQLite-only `json_extract`). (2) `continuum serve --transport http`
  exposes the full sidecar dispatch over POST /<method> JSON for non-Python
  agents: same handlers, same token auth (`CONTINUUM_SERVE_TOKEN`), errors
  mapped to status codes (404 unknown method, 403 unauthorized, 400 bad
  params, 500 storage failures) without killing the server. (3) Honest
  scoping note: duplicate reconciliation between concurrent workers is
  already impossible by construction (ledger claims commit inside IMMEDIATE
  transactions); run-level exclusivity leases remain available to adapters
  via LeaseCoordinator rather than being forced onto every surface.

- **Replay-safety guard as a portable primitive (#237).** The gate's
  decision table is extracted into `continuum.replayguard.evaluate`, a pure
  core over the folded ledger that the gate now delegates to (single source
  of truth). On top of it: `protected_call` executes a side effect at most
  once per stable key and returns the journalled result on replay, raising
  `ReplayBlocked` for uncertain or unclaimed states; and
  `langgraph_protected_node` wraps LangGraph nodes so interrupt/crash
  replays become cache hits instead of double-fired side effects - closing
  the re-execution window LangGraph documents (issue #6208; ACRFence
  arXiv:2603.20625). A chaos-matrix test encodes the crash points from the
  durable-execution survey as executable assertions.

- **Native LangGraph checkpointer (#236).** CONTINUUM now implements
  LangGraph's BaseCheckpointSaver over its own storage
  (`make_continuum_checkpointer(storage)`), so production LangGraph apps keep
  their native persistence API while gaining the hash-chained event log,
  provenance tagging, and everything else CONTINUUM provides. thread_id maps
  deterministically to a run (`lg-<thread>`); every put lands a
  STATE_CHECKPOINTED event with EXTERNAL_AGENT provenance; channel values
  round-trip through LangGraph's JsonPlusSerializer (pydantic models,
  datetimes). Schema v4 adds the two lg_* tables (additive migration plus
  baseline DDL). Seven tests cover put/get round trips with typed values,
  newest-first listing with limit/before/metadata-filter, parent chains and
  point-in-time gets, pending writes, total thread deletion, per-put
  provenance events, and a real StateGraph resuming across separately built
  graph instances.

- **Reasoning-context rehydration (#235).** Task-state recovery without
  cognitive-state recovery produces sessions that are safe yet amnesiac.
  New mutating MCP tool `continuum_record_summary` stores a bounded,
  self-authored summary of where the agent's reasoning stands - plan stack,
  decisions with rationale, open questions, working set - hard-capped at
  4096 serialized characters so it can never become a transcript dump.
  Summaries land as REASONING_SUMMARY events with EXTERNAL_AGENT provenance
  and are strictly informational: they never move mode or safety. The
  SessionStart briefing serves the newest summary verbatim ("where the last
  session left off"), so a fresh session inherits the dead session's plan
  instead of guessing from a progress bar.

- **README refresh.** The README predated this week's work in every
  direction users touch first: the Quick Start now leads with the two-minute
  harness-wiring path (start a run, `hooks install`, no CLAUDE.md); the
  Features table gains nine rows (gate, briefing, observations, reconciler
  probes, executable guidance, gateway, OTel bridge, action index);
  Framework Integration documents the CrewAI/AutoGen/Pydantic-AI thin hooks
  and the gateway/OTel fallback seams; the Roadmap marks the dashboard and
  the enforced-durability work complete; test counts are current
(3,672 collected, ~3,672 passed, ~0 skipped on a minimal env).
  <!-- generated via: pytest --collect-only -q; pytest -q -->

- **Gateway hardening and docs refresh.** The enforcing proxy now refuses
  request bodies above 10 MB with 413, draining (without buffering) up to a
  256 MB sanity bound so clients finish sending and read the refusal instead
  of dying on a broken pipe - a proxy that reads unbounded bodies into memory
  is a denial-of-service surface against the agent it protects. The CLI
  reference gains this week's commands plus an "executable configuration"
  warning: the `.continuum` registries reference commands that run with your
  user privileges and deserve the same scrutiny as cloned test scripts.

- **`continuum complete <run>`: close a run from the keyboard.** Found
  missing during live testing: MCP-driven runs close via adapter events, but
  there was no CLI way to finish a run, so finished work kept surfacing as
  the active run and hijacked every fresh session's resume. The command
  appends `REVIEW_CONFIRMED` plus `RUN_COMPLETED` (both human-sourced, so
  self-certification gates clear) and flips the run row to COMPLETED, with
  an optional `--summary` note. Terminal runs can never be offered for
  resume again; double-clicking is harmless; unknown runs exit NOT_FOUND.

- **Enforcing HTTP gateway (seam 4 of the universality roadmap, #213).**
  The last blind spot no harness hook can see: outbound HTTP calls made from
  agent code in any language. `continuum gateway` runs a local enforcing
  proxy; routes are registered in `.continuum/gateway.json` (host, methods,
  path prefix, action type, key template over JSON body fields). Decision
  semantics mirror the gate exactly: a matching request forwards to the real
  upstream only when a live STARTED ledger claim exists for its derived key;
  duplicates are refused because the effect already happened; unknown
  outcomes demand reconciliation. After forwarding, the gateway settles the
  claim itself - COMPLETED on 2xx/3xx with TOOL_COMPLETED evidence, FAILED-
  certain on upstream 4xx, FAILED-uncertain on 5xx and network errors (the
  effect may still have landed) - all inside the run's hash chain. Unknown
  hosts are refused fail-closed: a proxy that silently forwards anywhere
  would be an open relay wearing CONTINUUM's name.

- **Thin adapters for CrewAI, AutoGen and Pydantic AI (seam 1 extension,
  #213).** Three more production frameworks get the durability seam with
  their own verified interception surfaces, all routed through one shared
  `ContinuumToolGuard` over `ActionLedger`: CrewAI's global before/after
  tool-call hook registry (with an action-type filter and a working
  uninstaller), AutoGen's `FunctionTool.run_json` wrapped in place (agent
  construction code unchanged; failures recorded then re-raised), and Pydantic
  AI's async Hooks capability (`before_tool_call`/`after_tool_call` matching
  the documented protocol) registered via `capabilities=[...]`. Keys follow
  the MCP contract - resource identity via `key_fn`, argument-hash default -
  so exactly-once survives model drift. Framework imports stay lazy; every
  surface is tested against duck-typed stand-ins, no SDK required.

- **OpenTelemetry bridge (seam 5 of the universality roadmap, #213).**
  Production stacks already emit OTel; now those spans become CONTINUUM
  evidence with zero framework cooperation. `make_span_processor(storage)`
  returns a standard SpanProcessor to register on any TracerProvider: ended
  spans carrying a recognised tool-name attribute (`gen_ai.tool.name` per the
  GenAI semantic conventions plus common vendor spellings) are mirrored into
  the active run's hash-chained log as `TOOL_COMPLETED`/`TOOL_FAILED`,
  EXTERNAL_AGENT provenance, identical in shape to hook observations. The
  pure core (`observation_from_span`, `record_span`) is duck-typed and
  dependency-free; the SDK import is lazy with an actionable install hint,
  and the bridge ships behind the new `otel` extra. This covers frameworks
  CONTINUUM cannot wrap or hook - Rust/Go/TS agents, internal platforms -
  wherever they emit traces.

- **Session briefing: state without CLAUDE.md (#213 ergonomics follow-up).**
  The last two voluntary behaviours depending on per-repo prose were
  resume-on-start and knowing the active run at all. New read-only command
  `continuum briefing` prints exactly what a returning agent needs - active
  run, goal, progress, recovery verdict, executable next steps and recent
  disk-checked observations - as SessionStart-compatible context JSON.
  `hooks install` now wires it alongside observe on every supported client's
  session-start event (Claude Code, Gemini CLI, Codex), so a fresh session
  learns its durable state from deterministic injection instead of a prompt
  file. With no active run it says how to create one.

- **Actionable recovery guidance (`human_steps`).** The contract named what
  was blocked but not what to do about it, leaving every resuming agent to
  translate `reconcile_action:abc` into commands by hand. Resume and
  validate now render executable next steps derived from the plan plus live
  project automation: a reconcile step with a registered probe becomes one
  `continuum reconcile <run>` command; without one it names the external
  check and the exact `continuum_reconcile_action(...)` call, and says why
  it is manual; human review points at `continuum confirm`; dependency
  steps name the `--env` re-pin. Gate presence is surfaced as protocol
  guidance. Steps flow through CLI text/JSON, MCP `continuum_resume`, and
  the sidecar's mirrored payload. Guidance is rendering only: derived from
  existing state and config, never executed by CONTINUUM itself.

- **Client installers for Gemini CLI and Codex CLI (#209).** The observe and
  gate commands were already client-agnostic; wiring them into new clients is
  now data, not code. `CLIENT_PROFILES` describes each client's settings
  path, hook event names and tool matchers, and `continuum hooks
  install|remove` accepts all three clients: claude-code (PostToolUse/
  PreToolUse on Write|Edit), gemini (AfterTool/BeforeTool on
  write_file|replace, per the official hooks reference) and codex
  (PostToolUse/PreToolUse, Bash-only today because Codex's documented hook
  surface does not traverse apply_patch or MCP tools). Removal scans every
  event list rather than hardcoded names, so it works across clients while
  still touching only entries this tool installed. The installer surfaces
  Codex's `[features].codex_hooks = true` requirement as an explicit hint
  instead of hand-editing TOML. A regression test pins that each client's
  default settings path comes from its profile, closing a gap found live:
  every earlier test passed explicit paths, so a hardcoded CLI default was
  silently writing all clients' hooks into Claude Code's settings file.

- **Pre-action gate: host-enforced side-effect claims (#217).** The two-phase
  action protocol was a convention the model was asked to follow; nothing
  stopped an unclaimed side effect from firing, which degrades exactly-once
  to at-least-once-with-nothing. `continuum gate` is a pre-tool-use hook that
  makes the protocol physical: a call whose tool is registered in
  `.continuum/gate.json` may proceed only when a live ledger claim already
  exists for its derived key. Keys come from configuration templates
  (`{"tools": {"send_invoice": {"key_template": "invoice:{customer}:{id}"}}}`
  applied to the call's structured arguments), never from LLM-authored
  strings. The decision table mirrors the ledger exactly: no claim denies
  with instructions to route through `continuum_intercept_action`; a
  COMPLETED record denies as a duplicate (the dedup verdict made physical);
  UNKNOWN denies with reconcile instructions; closed attempts must be
  reclaimed; only STARTED passes. Exit 2 feeds the reason back through the
  harness so the model can comply on retry. `hooks install claude-code
  --with-gate` wires PreToolUse alongside PostToolUse observe: claim before,
  evidence after, both outside model control. Stated limitation: v1 gates
  structured tool surfaces only, not shell commands run inside Bash.
  Verified live over the real stdio MCP boundary: deny, claim via MCP,
  allow, complete, duplicate denied, observation recorded in one hash chain.

- **Lazy adapter imports (#214).** `continuum.adapters` sits on the critical
  path of every entry point, but eagerly imported the optional SDK adapters,
  so opening the MCP server cost roughly 3s before answering its first
  request, and every `continuum observe` hook subprocess paid it again. The
  dependency-free adapters stay eager; browser/container/kubernetes and the
  langchain/langgraph/openai names now resolve through module
  `__getattr__` (PEP 562) on first access, in both `continuum.adapters` and
  the top-level `continuum` package. The public import surface is unchanged.
  Measured on this machine: MCP server spawn-to-first-response drops from
  about 3s to about 0.1s, and importing either package leaves none of
  langgraph, langchain or openai in `sys.modules`. The full test suite also
  gets faster for the same reason. Tests in `tests/test_adapters_lazy.py`
  run their key assertions in subprocesses so earlier imports cannot mask a
  regression.

- **Action index: indexed cross-run idempotency lookups (#216).** Unscoped
  claims folded every other run's complete event log on a local miss,
  O(total logged events) per lookup. Schema v3 adds `action_index`, a derived
  projection of the `ACTION_*` events (one row per ledger key), maintained
  inside the same transaction as each event insert and backfilled from
  existing events by the migration, so v2 databases gain correct lookups on
  open. `ActionLedger` uses it whenever the engine provides one
  (`Storage.supports_action_index`) and keeps the historical scan as the
  fallback for engines without it; verdicts are identical because both read
  the same log semantics. The log remains the source of truth:
  `continuum verify --index` compares the projection against the fold and
  reports drift, `--repair-index` rebuilds rows from events. Measured at 300
  runs: foreign lookup ~19 ms scanning vs ~0.015 ms indexed, and the scan
  cost grows linearly with store size while the index does not. Tests in
  `tests/test_action_index.py` pin incremental maintenance across claims,
  completions and reopens, equivalence with the scan for completed,
  duplicate and uncertain-elsewhere cases, scoped-key isolation, drift
  detection and repair, the engineless fallback path, and v2 backfill.

- **Reconciler registry: probes settle uncertain side effects (#218).** An
  uncertain action blocked resume until a person checked the external
  system by hand, which does not scale past the first high-volume run.
  Projects can now register one probe per action type in
  `.continuum/reconcilers.json`; the probe receives the Action record as
  JSON on stdin and prints a verdict (`occurred=true|false|unknown` or a
  JSON object). `continuum reconcile <run>` runs the registered probes over
  every pending action: definitive verdicts are applied through the ledger
  and land as `ACTION_RECONCILED` events sourced `DETERMINISTIC` (local,
  registered, auditable); probe errors, timeouts, unparseable output and
  explicit unknowns leave actions untouched; types without a probe are
  skipped. Auto-settlement therefore only shrinks the human queue, never
  widens what an agent may certify itself. `--dry-run` reports without
  writing. The command is deliberately separate from validate/resume so
  those stay read-only under the exit-code safety contract. Verified live:
  a claim committed then the MCP server killed leaves `REQUEST_HUMAN`;
  after registering an outbox-checking probe, `reconcile` settles the
  action and resume returns `RESUME`. Tests in `tests/test_reconcilers.py`
  cover verdict parsing, the settle table, failure isolation, dry-run,
  provenance and exit codes.

- **Post-checkpoint observations surfaced in the recovery contract (#208).**
  The observation hooks (#210) recorded what landed on disk, but a resuming
  session had to know to inspect the raw event log to see it; the contract
  reported self-reported progress alone. `RecoveryContract` now carries
  `post_checkpoint_observations`: every file observation recorded after the
  latest state version's source sequence, newest first and capped at 50 with
  an explicit truncation marker, each disk-checked at assess time as
  `verified`, `changed`, `missing` or `recorded`. The rows appear in
  `continuum resume`/`validate` output and every rendered contract.
  Deliberately informational: provenance stays conservative per #207, so
  observations never move `mode`, `safe` or any required action; they tell
  the resuming agent what is true about the workspace without certifying
  anything. Verified live: an intact artifact shows `verified`, one modified
  after its observation shows `changed`, and the decision fields are
  byte-identical to a run without observations.

- **Host-side observation hooks close part of the durability gap (#207).**
  Recovery depends on the agent voluntarily calling the recording tools, so a
  kill between performing work and reporting it left the next session a
  contract that understated what had landed on disk (observed live with Claude
  Code on 2026-08-22: an artifact fully written, progress still 0/1, zero
  checkpoints). Two new CLI commands convert that voluntary recording into
  mandatory interception for Claude Code: `continuum observe` reads one
  PostToolUse hook payload from stdin (or `--payload-file`) and appends a
  `TOOL_COMPLETED` event carrying the tool name, mutated path, byte count and
  SHA-256 of the file as it exists right now; `continuum hooks install
  claude-code` wires file-mutating tool completions to it by editing
  `.claude/settings.json` in place (preserving unrelated settings,
  self-healing a stale baked-in binary path, refusing to touch a settings file
  that is not valid JSON), with `continuum hooks remove claude-code` to undo.
  Observations target the explicit `--run-id`, else the most recently active
  non-terminal run; with no run active they are dropped with exit 0 so hooks
  never disturb unrelated sessions. Events are sourced `EXTERNAL_AGENT`: they
  are evidence a resumed session can weigh, not a laundering path to trusted
  state. Tests in `tests/test_cli_observe.py` include driving the exact
  command string baked into settings.json through a real shell.

- **`scoped_to_run=False` now enforces global uniqueness (#34).** An unscoped
  idempotency key claims store-global identity but the ledger only replayed its
  own run's log, so two runs could each open a fresh slot for the same
  identity. `claim` now scans every other run in the store when an unscoped
  claim misses locally: a completed record anywhere deduplicates the claim
  (`fresh=False` with the stored result), and an unresolved attempt in another
  run raises `UnknownSideEffect` rather than opening a parallel slot, since a
  foreign record cannot be reconciled from this run's ledger. Certain failures
  and compensations elsewhere do not block. The scan is event-sourced through
  a shared `fold_action_events` helper so both ledgers read the log with
  identical semantics; it is paid only on the unscoped path after the local
  lookup missed. Regression tests cover cross-run dedup, the uncertain-elsewhere
  refusal, and the certain-failure pass-through.

- **Automatic durability for every harness (#191).** The file-derived progress
  hook and the policy-gated background checkpoint are now wired into
  `GenericAgentAdapter` itself instead of living only in examples. With the
  opt-in `auto_file` / `auto_total` constructor arguments set, every completed
  `intercept_action` mirrors file-derived progress into the log (gated on the
  derived count actually changing) and submits a checkpoint write to a shared
  background executor only when the checkpoint policy agrees, so the agent's
  turn never blocks on SQLite I/O. `LangChainAgentAdapter`,
  `LangGraphAgentAdapter` and `OpenAIAgentAdapter` forward both options to the
  base class, making the same zero-prompt durability available from all three
  frameworks. Supporting fixes in `continuum.hooks`: one shared executor with
  an `atexit` shutdown replaces the per-hook thread pool that leaked a worker,
  the async hook now returns whether the policy actually warranted a write
  instead of always True, `record_file_progress` appends `TASK_UPDATED` plus
  the `EVIDENCE_ADDED` tail only when the count changed, and the adapter path
  delegates to these hooks rather than duplicating them inline. Regression
  tests in `tests/test_harness_auto.py` cover tail evidence through the
  adapter path, no log bloat over unchanged files, non-blocking auto progress
  after an intercepted action, and subclass forwarding.

- **Localized recovery is now dep_scope-aware and file-aware (#184).**
  `RecoveryEngine.assess` respects `Action.dep_scope` when a scope is given: an
  uncertain side effect tagged to a dependency outside the scope no longer
  blocks that scoped decision, while untagged actions stay blocking. Passing the
  source-level `DependencyGraph` to `assess`/`assess_scoped` surfaces every file
  importing a scoped dependency as `RecoveryDecision.impacted_files`. Phase 6
  gains an `out_of_scope_side_effect` scenario covering both paths.

- **Leftover issue sweep (Phases 2, 3, and provenance).** Closed the remaining
  open issues from the master plan with working, tested code:
  - Source-level `DependencyGraph` (`continuum.analysis.depends`): reads
    `pyproject.toml`/`requirements.txt` and parses `import`/`from` via the stdlib
    `ast` module; `owner_of`/`files_using` plus stdlib vs third-party distinction
    (#100). Degrades gracefully when no manifest is present (#109).
  - `dep_scope` on `Action`, threaded through `ActionLedger.claim` and
    `AgentAdapter.intercept_action`, so operations can be tagged with the
    dependency they belong to (#103). (The plan's `OperationContext` does not
    exist in the current architecture, so the intent was applied to `Action`.)
  - `AdapterAction`/`AdapterResult` and `run_action`, a uniform facade over
    `AgentAdapter.intercept_action` so recovery treats every adapter the same
    (#112).
  - Environment adapters behind `AgentAdapter`: `FilesystemSandboxAdapter`
    (CI-safe default, #160), `PythonInProcAdapter` (CI-verified, #116), and
    guarded `ContainerAdapter` (#116), `BrowserAdapter` (#158, playwright), and
    `KubernetesAdapter` (#159, kubectl). The latter three import their optional
    dependency lazily and skip smoke tests when it is absent.
  - `continuum status --provenance` renders the canonical provenance projection
    per state item (#148).
  - Benchmark scripts `benchmarks/localized_repair.py` (#106) and
    `benchmarks/graph_build_overhead.py` (#111); both are synthetic and make no
    external-world claims.
  - CLI scoped-recovery smoke test and recovery-policy regression tests
    (#110, #104).

- **Recovery benchmarking and correctness scenarios (Phase 6).** The existing
  CONTINUUM-Bench (`src/continuum/benchmark/__init__.py`) already provides the
  harness, metrics schema, baseline strategies (continuum, replay,
  naive-checkpoint), and report. Phase 6 adds `continuum.benchmark.phase6`: 12
  recovery-correctness scenarios (dependency corruption, ledger tamper, lease
  exhaustion, checkpoint rollback, concurrent safety, adapter failure, and more)
  driven by a tiny timing harness that writes JSON and Markdown reports.
  `benchmarks/run.py` runs the suite; `tests/test_phase6.py` covers it. This
  turns the Phases 1-5 guarantees into observable, reproducible evidence.

- **Recovery ledger: append-only, tamper-evident, reconcilable (Phase 5).**
  `continuum.recovery.ledger` adds `RecoveryLedger`, a durable audit record of
  recovery decisions. Entries are hash-chained (tamper-evident, `verify` reports
  the last trusted index), `compact` drops old entries while preserving anchors
  and re-sealing the chain, `record_gate` / `pending_gate` persist a
  human-in-the-loop decision, `record_attempt` / `requires_human` enforce a
  recovery attempt budget before escalating to a human, and `reconcile` detects
  state-vs-ledger drift. The ledger takes an optional `LeaseCoordinator` for
  cross-process safety and ships `MemoryLedgerBackend` (tests) and
  `FileLedgerBackend` (JSONL). Tests in `tests/test_recovery_ledger.py`.

- **Automatic checkpointing: recovery anchors, anchor lookup, and pruning (Phase 4).**
  `CheckpointTrigger.RECOVERY` marks a checkpoint taken because a recovery
  decision judged the run unsafe to continue from. `CheckpointManager` gains
  `checkpoint_on_recovery` (the explicit hook to call after a non-RESUME
  decision), `last_recovery_anchor` (lookup the newest recovery anchor, optionally
  before a version), and `prune` (drop old checkpoints while keeping the newest
  `keep` and preserving RECOVERY anchors). `Storage.delete_checkpoint` is added to
  the ABC and implemented for SQLite and Postgres, and `StateCheckpoint` gains an
  optional `reason` field so an anchor is self-describing. The recovery engine
  stays read-only; auto-checkpointing is an opt-in call, not a hidden mutation.
  Tests in `tests/test_checkpoint_phase4.py`.

- **Portable interchange format (B4).** New `continuum.interchange` package turns
  durable output into a versioned, self-validating JSON envelope so external
  tools can read and verify CONTINUUM without embedding Python. `export_*` /
  `import_*` cover `SemanticState`, `RecoveryContract`, and `RecoveryDecision`
  (lossless round-trip, since every `RecoveryDecision` field is a pydantic
  model), `published_schema` returns the JSON Schema an external verifier can
  check, and `dump_payload` / `load_payload` handle files. Canonical example
  artifacts live in `examples/interchange/`. Stdlib-only beyond the existing
  pydantic dependency; tests in `tests/test_interchange.py`.

- **Forward schema migration (B2.1).** `SQLiteStorage` no longer refuses every
  older database. A new `continuum.storage.migrations` runner seeds a fresh
  database at `SCHEMA_VERSION`, forward-migrates a one-step-behind database
  (applying each registered, additive migration and recording it in a
  `schema_migrations` table), and still raises `SchemaVersionError` for a
  database written by a newer build or for an older shape with no registered
  path. The first migration (`v2`) adds the `versions` table and the per-event
  `source` / `prev_hash` provenance columns. Tests in
  `tests/test_storage_migrations.py`.

- **Lease / distributed-lock coordinator (B2.2).** New `continuum.concurrency`
  package guarantees "one agent resumes one run": a `LeaseCoordinator` ABC with
  `acquire` / `renew` / `release` / `holder`, an `InMemoryLeaseCoordinator`
  (single process / tests) and a `SQLiteLeaseCoordinator` over a dedicated
  sidecar database so separate processes coordinate through the filesystem.
  Leases are short-lived and renewable, and an expired lease is reclaimable by
  another holder. Tests in `tests/test_lease.py` cover the shared contract,
  expiry, cross-process contention, and a fuzz loop over many runs.

- **PostgreSQL storage backend (B2.3).** `open_storage` now routes
  `postgresql://` / `postgres://` URLs to a new `PostgresStorage`
  (`continuum.storage.postgres`), a synchronous `psycopg` implementation of the
  full `Storage` contract, so multiple agents or `continuum serve` sidecars can
  share one durable store. `psycopg` is pulled in via the optional `[postgres]`
  extra; without it, opening a Postgres URL fails clearly
  (`RuntimeError: ... psycopg ...`) instead of silently falling back to SQLite.
  Sequence allocation relies on the same `UNIQUE` constraints as the SQLite
  engine. `tests/test_storage_postgres.py` exercises the contract but skips
  cleanly when `CONTINUUM_TEST_POSTGRES_DSN` is unset or `psycopg` is absent, so
  it runs for real in CI against a Postgres service. **Local note:** this slice
  is unverified against a live Postgres here (no server / driver in this
  environment); it type-checks and its tests skip, matching the plan's "skip
  locally, run in CI" model, and should be validated in CI before relying on it.

- **Security Extension (additive).** New `continuum.security` package on the
  existing recovery and checkpoint substrate, without changing resume, replay,
  or the crash-time revalidation path:
  - *Secure Planning Loop* (`provenance.py`, `trust_gate.py`): observations carry
    provenance and are verified by two independent signals (`verified` /
    `unverified` / `contested`); a plan branch gated on an observation is
    escalated to `REQUIRES_REVIEW` when it is high risk and the observation is
    not fully verified, or when an environment observation is contested.
    Verification and branch resolution are recorded as `PERCEPTION_OBSERVED` and
    `BRANCH_RESOLVED` events.
  - *Periodic Revalidation* (`revalidation.py`): reuses `RecoveryEngine.assess`
    on a step interval (default 25) and on app switch, so mid-run environment
    drift is caught within one cycle instead of only at the next crash.
   - Docs: `docs/PROBLEM.md` (problem statement, honest scope) and
    `docs/RESULTS.md` (results; mini-benchmark pending). Tests:
    `tests/test_trust_gate.py`, `tests/test_revalidation_schedule.py`,
    `tests/test_toy_task_banner_attack.py`. All 740 tests pass; `ruff` and
    `mypy --strict` are clean.

- **MCP caller authentication (issue #1).** When `CONTINUUM_MCP_TOKEN` is set,
  the MCP server now refuses every mutating tool unless the caller presents that
  shared secret in the `initialize` handshake's `_meta.authToken`. The check is
  fail-closed: a missing, empty, or mismatched secret always refuses, and an
  empty configured secret refuses rather than opening the door (the closed PR
  #3 failed open on a `ValueError`). The default local, single-user, no-account
  behavior is unchanged when the variable is unset. `AuthPolicy`/`load_auth` in
  `src/continuum/mcp/authz.py`, wired into the tool `guard` in
  `src/continuum/mcp/server.py`; tests in `tests/test_mcp_authz.py`.

- **Plugin registry and capability seams (Tier 1, issue-adjacent).** New
  `continuum.plugins` package starts the "attach to any system" work from
  `references/integration-architecture.md`: a dependency-injected `Registry`
  (named services, reversible registration) and the four capability seams as
  `Protocol` interfaces, `EnvironmentProvider`, `StateExtractor`,
  `ActionReconciler`, `ValidationRule`. The first *discoverable*
  `EnvironmentProvider`, `GitProvider`, reads the current commit from a git
  repository instead of trusting a declared version, and never raises.
   Conformance tests in `tests/test_plugins.py`.

- **`continuum serve` sidecar (Tier 0 boundary, issue-adjacent).** A new,
  language-agnostic boundary so any external process or agent system can drive
  CONTINUUM's recovery operations without embedding Python or the `mcp` SDK.
  `continuum serve` speaks a tiny newline-delimited JSON protocol (request
  `{"id","method","params"}`, response `{"id","result"}` or
  `{"id","error":{"type","message"}}`) over stdio. The surface mirrors the MCP
  tool set: `record_progress`, `checkpoint`, `validate`, `resume`, `confirm`,
  `intercept_action`, `complete_action`, `fail_action`, `reconcile_action`,
  `list_actions`. Authentication is a fail-closed shared secret
  (`CONTINUUM_SERVE_TOKEN`) modeled on the MCP `AuthPolicy`. The server imports
  only the core (never `continuum.mcp`), and `serve_subprocess` launches a real
  `continuum serve` child and returns a connected client. Implementation in
  `src/continuum/serve/` (`server.py` protocol/handlers, `__init__.py` client and
  `cmd_serve` entry point wired into `src/continuum/cli/main.py`); tests in
  `tests/test_serve.py` (dispatch unit, stdio loop, and a real subprocess path).

- **CONTINUUM-Bench now proves issue #6 (idempotency under argument drift).**
  `continuum benchmark` gained a dedicated `argument_drift` scenario that drives
  the real `ActionLedger` (the same path the LangGraph/OpenAI/MCP adapters call)
  with an agent that re-attempts each external action twice using a different
  path shape (absolute vs relative). CONTINUUM dedups via a stable `key`
  (`continuum_key`) and via drift recognition (`continuum_drift`), each yielding
  0 duplicate side effects, while `naive_retry` and `replay` repeat every side
  effect (N duplicates for N actions). `IdempotencyResult`,
  `run_idempotency_benchmark`, and `render_idempotency` in
  `src/continuum/benchmark/__init__.py`; regression test in
  `tests/test_benchmark.py`. The observability half of A2 (metrics collector,
  Phase 14 dashboard, `--dashboard`) landed earlier via PR #60.

- **Real-LLM crash-and-resume harness.** `examples/langchain_real_llm_crash.py`
  drives the LangChain adapter against a live OpenRouter model through a hard crash:
  the `crash` subcommand lets the wrapped tool perform a real side effect and then
  hard-exits the process (`os._exit(137)`) before the ledger records completion; the `resume`
  subcommand runs a fresh process and asserts `RecoveryEngine.assess` blocks with
  `request_human` / `safe=False` and an outbox that still holds exactly one entry.
  `examples/openai_real_llm_crash.py` and `examples/langgraph_real_llm_crash.py`
  drive the identical contract for the OpenAI Agents SDK and LangGraph adapters. This
   proves the mid-side-effect crash contract with a live model for all three framework
   adapters. Documented in STATUS.md and `references/adapters.md`.

- **Real-LLM multi-step demo.** `examples/multitool_real_llm.py` drives the
  LangGraph adapter with one live-model prompt that orchestrates `lookup_order`,
  `notify_customer`, and `create_ticket`; each side effect is wrapped with a fixed
  idempotency key and a checkpoint is written after every tool result. It shows
  exactly-once survives the model's argument drift across a soft resume
  (`recovery: resume / safe=True`). Confirmed live that a key derived from the
  model's rendered arguments does NOT dedupe drift and must not be used. Documented
  in STATUS.md and `references/adapters.md`.

- **Framework adapters forward an explicit idempotency key.** The action ledger
  already supported a Stripe-style `key` (operation identity independent of
  argument text), but the adapters never forwarded it, so an LLM-driven tool that
  drifts its argument text between calls could not deduplicate. `GenericAgentAdapter.intercept_action`
  now forwards `key`, and all three framework adapters accept it:
  `LangChainAgentAdapter.wrap_tool`, `LangGraphAgentAdapter.wrap_tool`, and
  `OpenAIAgentAdapter.wrap_function_tool` each take `key` (a fixed string) or
  `key_fn` (derives the key from the call's `(*args, **kwargs)`); the two are
  mutually exclusive. This is the correct answer to LLM argument drift through the
  adapters, matching the `key` already accepted by `continuum_intercept_action`
  over MCP. Verified end to end against a live OpenRouter model via
  `examples/langchain_real_llm.py` (LangChain adapter); see STATUS.md for the
  recorded run. Regression tests:
  `tests/test_integration_langchain.py::TestLangChainArchitecture::test_explicit_key_deduplicates_against_argument_drift`
  and `test_key_fn_derives_key_from_call_arguments`, plus
  `tests/test_adapters_langgraph.py` and `tests/test_adapters_openai.py` key/key_fn
   forwarding tests.

- **CONTINUUM-Bench scenario suite expanded.** Added `partial_completion` and
  `early_crash` scenarios to `src/continuum/benchmark/__init__.py`, bringing the
  shipped suite to five controlled-failure scenarios. The new scenarios vary
  crash timing: `partial_completion` crashes late (most work already done) and
  `early_crash` crashes almost immediately (full replay wastes the most work).
  `tests/test_benchmark.py` asserts continuum still recovers with zero duplicate
  work and that full replay waste scales with crash timing. `model_switch` and
  the remaining spec scenarios (context compaction, tool failure, API timeout,
  file modification, permission change, stale decision) remain follow-up work
  that needs deeper harness modelling of side effects and model or decision state.

- **Dashboard bind testability (#270).** Server construction is split into
  `make_dashboard_server(storage, port, host)` so the bind address is a
  plain function of its arguments; `serve_dashboard` closes the listening
  socket on shutdown. Three new tests pin the loopback default, honour an
  explicit `0.0.0.0`, and smoke GET / over a real socket.

- **Seven-level testing guide (references/testing.md, #234).** New contributor-facing docs organize verification into seven escalating levels, from automated suite to live gateway, crash harness, benchmark and chaos matrix, so every seam has a reproducible test path. No runtime change.

- **Fork semantics: audited divergent continuations at the tool boundary (#259, #286).** Completes the replay-or-fork triad. A post-restore call whose intent genuinely diverges from any journalled intent is now surfaced as a fork candidate with nearest neighbours. An approved fork records a `RUN_FORKED` event on the parent log and creates a linked child run with its own ledger frontier, both verifiable. This is the third outcome alongside replay (cache hit) and gate reject.

- **Informed retry: engine-authored prior-attempt summaries (#265, #275).** After a non-trivial recovery, `continuum resume`, `continuum briefing` and the MCP and serve contracts include a bounded, engine-authored summary of what failed, what changed and what to avoid. The summary is deterministic (derived from validator findings, ledger reconciliations and planner steps), capped at 4 KB, informational only, and rides the hash chain. This implements the AgentRewind-informed retry loop without conflating agent-authored and engine-authored summaries.

- **Consumed-grant tracking, authority-resurrection denial (#269, #287).** Single-use authorization grants can now be registered on `continuum_intercept_action` and the adapter claim path. Completing or failing the action marks the grant spent, and a post-restore claim that tries to reuse a grant whose consumption sequence is after the restore point is rejected with a dedicated reason and audit event. This closes the Authority Resurrection class from ACRFence alongside the replay half.

- **Months-scale upgrade spec and live web synthesis (#339).** New docs `docs/UPGRADE_SPEC.md` plus supporting synthesis (`docs/ARCHITECTURE_EVOLUTION.md` section 19) and `STATUS.md` checklist make the months-long agent plan reviewable without re-deriving it. Docs-only, no runtime change.

- **Authorization-bound budget registry (#390, #411, #424).** `.continuum/budgets.json` gains an optional `authorization_bound` map, validated on load, plus pure helpers for per-type and per-key budget evaluation. The registry is strictly additive and prepares the schema for the authorization-bound budgets track. No behaviour binds to it yet, so existing runs are byte-identical.

- **Constraint pinning events with hash-only payloads (#391, #416, #425).** Two new event types `CONSTRAINT_PINNED` and `CONSTRAINT_RETRACTED` carry SHA-256 digests of constraint text and never the text itself. They are emitted through the normal event path, survive compaction and context reconstruction, and prepare the constraint-verified recovery track. Payloads are hash-only by construction.

- **Pure precondition derivation over event prefixes (#389, #406, #428).** New read-only module `continuum.recovery.precondition` derives, from any event prefix, the preconditions an edit must satisfy (dependence results judged by completion inside the span, not just presence). The derivation is pure, deterministic and never mutates the log, and is the precondition half of the recovery and fork path.

### Changed

- **Editable-install troubleshooting (#402).** `CONTRIBUTING.md` now explains
  that moving or renaming a clone leaves the old path in editable-install
  metadata and gives uninstall/reinstall commands to refresh it. `STATUS.md`
  records the clean-venv result confirming the package configuration already
  resolves the current repository correctly.

- **`continuum dashboard` binds 127.0.0.1 by default** (#270); pass
  `--host 0.0.0.0` to opt into network exposure. The previous
  all-interfaces bind exposed recovery contracts (goals, side-effect
  arguments and results, event payloads) unauthenticated to the local
  network.

- **MCP docs: the `CONNECTION_CLOSED` failure mode, and the eleventh tool.**
  `docs/api/mcp.md` promised that with `.mcp.json` present "Claude Code registers
  the server automatically". That holds only when the environment CONTINUUM was
  installed into is on the `PATH` the client inherited. When it is not, the client
  cannot spawn `continuum-mcp` at all and reports the failed spawn as
  `CONNECTION_CLOSED` - a message that reads like a server that crashed but
  describes an executable that was never found. No CONTINUUM code runs in that
  state, so the server cannot detect, report, or recover from it, and the whole
  diagnosis has to happen client-side. The registration section now states what a
  bare command name actually requires, and a new Troubleshooting section carries
  the diagnosis (`which` / `where.exe`, then `--help` through the full path) and
  two remedies: launch the client from the activated environment, or pin the
  absolute path with `claude mcp add --scope local`. The second also documents the
  conflicting-scopes diagnostic it produces and warns against
  `claude mcp remove continuum-mcp -s project`, which edits the committed
  `.mcp.json` and unregisters the server for every other clone. Registration is no
  longer described as instrumenting anything on its own: state is recorded when
  the agent calls the tools, or when the `PostToolUse` hook records a write
  outside the model's control.
- **MCP tool count corrected to eleven.** `continuum_record_summary` (#235)
  shipped with a CHANGELOG entry but never reached the reference docs. It is now
  in the `docs/api/mcp.md` tool table, and the count is corrected from ten to
  eleven - three read-only, eight mutating - in `README.md`, `docs/api/README.md`,
  `docs/research/token_floor.md`, `references/mcp.md`,
  `references/auto-resume-integration.md`, and `references/testing.md`.


- **README.** `Contents` laid out as a horizontal wrapping nav; Security
  Extension added to the Features table and table of contents; website link
  points to the live Vercel site; `How it works` diagram
  (`docs/assets/architecture.svg`) replaced with a complete view that includes
  the Security Extension.
- **CI.** `ruff` pinned to `0.16.2` and `ruff format` applied, so the lint
  job's format-check is reproducible (it had been failing on unpinned ruff).

- **README and STATUS.** Documented the current project structure as a module
  map (LOC per layer) in the README Architecture section and added a codebase
  snapshot to STATUS.md. The suite is now 900 tests (up from the 740 recorded
  earlier; the Postgres backend's tests skip without `CONTINUUM_TEST_POSTGRES_DSN`).

- **`docs/api/cli.md` now lists every CLI subcommand (#360).** The command
  table was missing 14 shipped subcommands (`start`, `status`, `complete`,
  `budget`, `tree`, `fork`, `compact`, `observe`, `gateway`, `briefing`,
  `gate`, `hooks`, `reconcile`, `dashboard`), so a newcomer had no reference
  for them even though README and the `--help` output list them. Each new row
  mirrors the `help=` string from `src/continuum/cli/main.py:build_parser`;
  the table now matches the parser exactly (33 rows, one per subcommand).

- **README CI and Codecov badges (#199).** The README badge row gains CI status and Codecov badges linking to the workflow runs, so the health of `main` is visible without opening Actions. Repo chrome, docs-only, counted as a gap conservatively.

- **README measured-count refresh and docs housekeeping (#273).** Corrects the README tool count, event-type count, test-suite size (about 1300 tests), lines-of-code recomputation and contributors list to match the live tree. Follow-up to the earlier ten-to-eleven correction, which already landed in the Changed section.

- **README restructure and install/related-work split (#274).** The README is tightened from 597 to 361 lines, moving dependency tables, extras matrix, Postgres setup and verification commands into `references/install.md`, `references/adapters.md` and `references/related-work.md`. The change also removes em dashes repository-wide. Docs-only.

- **STATUS full-gate audit and architecture docs (#299).** `STATUS.md` gains a dated full-gate audit section for `main` at 2026-08-24 (pytest, ruff, mypy, GHCR publish verification), the README measured counts are refreshed, and `docs/ARCHITECTURE_EVOLUTION.md` section 19 documents the #275 and #277 features otherwise unlogged. The citation-audit entry (#261) is unrelated and does not cover this.

- **CONTRIBUTING pre-commit example with ruff hooks (#337, #341).** `CONTRIBUTING.md` documents a pre-commit setup using `astral-sh/ruff-pre-commit` (ruff check and ruff-format hooks) so contributors can auto-check lint and format before committing. Contributor-facing docs-only.

### Fixed

- **`continuum_confirm` hid handler refusals (#371).** `confirm_gate` now
  invokes the handler inside `_refusal_reaches_the_caller`, so domain errors
  such as a missing run retain their useful `ToolError` message.

- **JSON booleans passed every integer check in the budget registry (#429).**
  `isinstance(True, int)` holds in Python, so `true` was accepted wherever
  `.continuum/budgets.json` requires a positive integer: as
  `default_max_attempts` or a per-type `max_attempts` it silently meant a cap of
  1, and an authorization-bound `counter` of `true` became 2 after one
  increment. A registry whose contract everywhere else is to fail loudly instead
  quietly meant something other than what was written. `load_budgets` now
  refuses booleans in all four positions with `BudgetConfigError`. This is a
  deliberate behaviour change rather than a coercion: a config that contains
  `true` in one of those positions loaded before and raises now, which is the
  point, because the value it was silently taking was not the one the operator
  wrote. Integer configs are unaffected. `evaluate_budget` also normalises a
  per-type limit through `int()` so a hand-built mapping cannot leak a bool into
  the `max_attempts` figure the `continuum budget` report renders.

- **`save_budgets` rewrote the registry in place, so a crash mid-write could
  truncate it (#427).** The write went through `Path.write_text`, which opens
  the target with mode `w` and truncates before writing, with no staging file and
  no `os.replace`. A crash, an OOM kill or power loss between truncation and
  flush left a zero-length or half-written `budgets.json`, and every later
  `load_budgets` then raised. Because the gate is fail-closed, that refused every
  budget-gated claim until an operator repaired the file by hand. The bytes now
  land in a sibling temporary file (same directory, so the rename stays within
  one filesystem), get flushed and fsynced, and are moved over the target with
  `os.replace`, which is atomic on POSIX and Windows alike. A save that dies
  leaves the previous registry intact and no litter behind. Losing the last
  increment on an abrupt exit is an acceptable price for a counter registry;
  losing the registry is not, and #413 turns this into a write per claim attempt.
  Two things the staging file must not change on its way in: `mkstemp` creates at
  0600 and `os.replace` carries those bits onto the target, so the staged file is
  chmod'ed to the existing registry's own mode first, or to `0o666 & ~umask` when
  there is no existing file - matching what `write_text` produced, because hooks,
  sidecars and CI steps read this registry under their own uid and a save that
  locks them out is worse than the truncation staging prevents. And the rename
  itself is a directory change, so the parent directory is fsynced after the
  replace; flushing only the staged file's contents left the new registry
  loseable by the very crash it guards against. Both steps are best effort: a
  filesystem without permission bits keeps the tighter 0600, and Windows (which
  cannot open a directory as a descriptor) is left exactly as durable as before.
  Swapping an inode for a rewritten one also changes two further things
  `write_text` did not, so both are re-established: the path is resolved before
  staging, because a `budgets.json` that is a symlink to a shared registry was
  written *through* by `write_text` and would be *replaced* by `os.replace`,
  leaving every other reader of the shared file - and `load_budgets`, which still
  reads through the link - on the counters from before; and the replaced inode's
  uid and gid are put back onto the staged file, because mode 0640 names a group
  without saying which one, and a fresh `mkstemp` inode belongs to whichever group
  the saving process sits in. Ownership is written before the mode, since `chown`
  clears setuid and setgid on some systems and a `chmod` running second would
  silently undo that. A refused `(uid, gid)` is retried as the gid alone, which is
  the half that grants access to anyone but the owner, and a `chown` that cannot be
  performed at all does not fail the save: as with the chmod and the flush, turning
  an unreproducible permission into a refused claim is the wrong direction for a
  fail-closed gate.

- **Budget rejections named the rule but not the offending value, and one still
  named the config by relative path (#326, #426).** "needs a positive integer
  `'max_attempts'`" was the same sentence for a missing field, a float, a string
  and a boolean, so a registry hand-converted from YAML with `3.0` where `3` was
  meant sent the operator back to re-read a line that looked correct. Every
  rejection now appends the value and its type (`got 3.0 (float)`), including the
  authorization-bound `counter` and `max_attempts` checks. Separately, the
  `action_types` failure interpolated the caller's `path` rather than the
  resolved one, the single straggler #351 and #333 left behind: an absolute input
  hid it, because the two spellings coincide there, but a hook, sidecar or CI
  step passing a cwd-relative path produced a message naming a file the reader
  could not open. It now resolves like every other message in the module.

- **One unprojectable event bricked every projecting command, with no route back (#383).**
  A log whose fold fails is intact as a chain but dead as a run: because the fold
  validates each intermediate state, no later event could correct an earlier bad
  one, so `status`, `resume`, `inspect`, `replay`, `show-contract`, `validate`,
  `briefing` and `compact` all raised on precisely the runs that needed them,
  while the action tools (which fold only ACTION_* events) kept authorising real
  side effects that recovery could not assess. The fold can now degrade instead
  of raising: `project` and `project_incremental` accept
  `on_unprojectable="raise"|"degrade"`, defaulting to `"raise"` so every existing
  caller sees byte-for-byte today's behaviour. Degrade mode stops at the earliest
  refused event and returns the last-good prefix marked
  `SemanticState.status = INVALID` with `unprojectable_at_sequence`,
  `unprojectable_event_type` and a condensed `unprojectable_reason`; it never
  skips past the break, and if nothing folds before the break it still raises,
  since a partial answer invented from nothing would be worse than an error. The
  recovery engine folds with degrade enabled, so a poisoned log yields a
  `request_human` verdict naming where folding stopped instead of a pydantic
  traceback, and CLI `status`, `inspect` and `replay` report the same break and
  exit non-zero. The break also reaches the machine-readable contract instead of
  living only in prose: a new `repair_log` repair step makes `required_actions`
  name real work, `next_allowed_action` points at it rather than falling through
  to a rendered "continue" over a `requires_human` verdict, `verified` entries
  are qualified with the last-good sequence, and `invalidated` records the
  projection itself. The diagnostic call sites opted in are the engine's restore
  path, the CLI status/inspect/replay surfaces, the serve sidecar's progress
  report and dependency dedup, and the benchmark's strategy readout; the MCP
  write-path guard `_project_candidate` and the checkpoint capture surfaces
  deliberately keep raising, because accepting or pinning a partial fold would
  launder it into authoritative state. Repair/amend and fork-from-last-good-prefix
  remain future work and are not attempted here.

- **`MODEL_CHANGED` had no writer, so `expected_model` could never validate (#370).**
  The event type was defined, treated as checkpoint-worthy by the trigger policy and
  projected into `SemanticState.model`, but nothing in `src/` ever emitted it. The
  validator's model component could therefore only ever answer "no model recorded
  for this run, cannot compare against ...", the `expected_model` parameter on
  `continuum_resume` and `continuum_validate` could never do anything, and
  `RepairKind.REVALIDATE_MODEL_STATE` with its "pass `--model <name>`" guidance was
  unreachable. A parameter that cannot be satisfied is worse than an absent one,
  because its presence implies the check is covered, and a different model resuming
  another model's work is exactly the drift the surrounding architecture exists to
  catch. `continuum_checkpoint` gains optional `model_id` and `provider`, emitting
  `MODEL_CHANGED` when the value actually changes, so drift now reports
  `requires_review` naming both models instead of `unknown`. Attached to
  checkpointing because it is the same kind of statement as `env`: here is what the
  world looked like when this state was saved. Recorded as `EXTERNAL_AGENT`, since
  an agent naming its own model is self-reporting, but the comparison against a
  later `expected_model` stays independent of that claim. `provider` carries forward
  when omitted, so naming the model alone cannot erase a provider recorded earlier,
  and omitting `model_id` records nothing rather than asserting absence.

- **The retry budget counted per action type, blocking work that never failed (#368).**
  `attempts_for_type` folded on `action_type` and ignored the idempotency key, so
  the limit capped a run's distinct unsettled work of a type rather than retries of
  one operation. Three different recipients each failing once, with zero retries
  anywhere, exhausted the default budget of three and refused a fourth that had
  never been attempted, so any fan-out with more failures than the limit deadlocked
  mid-run. The default applies with no config file present, so this was live in any
  project that had never configured budgets. New `attempts_by_key` counts per
  idempotency key, which is the operation's identity and is stable across retries
  because re-claiming after FAILED or COMPENSATED copies the existing action.
  `attempts_for_type` now reports the worst single operation, which is the figure
  the claim site compares against the limit, so `continuum budget` agrees with what
  is enforced; it is deliberately not the sum across keys, since that measures
  distinct work and nothing here caps that. The limit stays configured per type,
  because that is the unit an operator thinks in. The exhaustion message also fits
  the state it fires in: it names the specific operation, drops the advice to
  reconcile existing attempts (useless when every prior attempt is settled FAILED),
  and says the registry file may need creating rather than raising.

- **Same-named files in different directories collapsed into one action (#365).**
  With no explicit `key` the exact argument hash misses on two differently-spelled
  paths, so the identity fallback decides, and it compared basenames.
  `/tenants/acme/report.csv` and `/tenants/globex/report.csv` both reduced to
  `{report.csv, report}`, containment held both ways, and the second claim was
  answered `proceed=false` carrying acme's `external_id` and the guidance "Already
  performed. Reuse the previous result; do not repeat it." Globex was never
  notified, which is the silent swallow the fallback exists to prevent, and
  per-directory files with conventional names are a common fan-out shape. Leaf
  comparison was introduced so a re-rendered path (`invoices/INV-5.pdf` for
  `/data/invoices/INV-5.pdf`) would still deduplicate, so the container is now set
  aside rather than discarded: new `location_tokens` returns exactly what
  `leaf_tokens` drops, and `_identity_match` additionally requires the locations to
  agree. `same_location` compares by path suffix rather than equality, which is the
  shape drift actually takes, so the re-rendering case still matches while two
  fully-qualified paths agreeing on nothing but the filename do not. A side that
  names no path at all makes no claim about location and so contradicts nothing,
  which keeps the field-rename case working. Comparison stays purely lexical, with
  no filesystem or working-directory resolution, so the answer is identical on
  every machine.

- **`complete` could launder an `UNKNOWN` action into `COMPLETED` (#366).**
  `ActionLedger.complete` had no status guard, so a side effect whose real-world
  outcome nobody could determine, a charge that timed out after the request was
  sent, could be recorded as a clean success in one call: no evidence, no note,
  and an `ACTION_RECORDED` event indistinguishable from an ordinary first-time
  completion. `continuum_list_actions` then reported `unresolved: 0` and the
  recovery blocker was gone, with nothing in the log to show the decision had been
  made by assertion. The incentives pointed straight at it, because
  `continuum_complete_action` is the tool an agent is told to call routinely, sits
  on the same mutation allowlist as everything else, and accepts the key already in
  hand, while the evidence-gated route through `reconcile` was the harder one.
  `complete` now settles only a claim still in flight, plus a repeat report of one
  already `COMPLETED`, since a caller retrying after a dropped response asserts
  nothing new. `UNKNOWN`, `FAILED`, `COMPENSATED` and `REQUIRES_REVIEW` are refused
  with a message naming the status and pointing at `reconcile`, which takes the
  same decision but demands the caller stand behind it and records
  `ACTION_RECONCILED` with the note.

- **`continuum verify` certified a run whose log could not be projected (#382).**
  `verify` re-audits the hash chain, which is a statement about integrity, and an
  unprojectable log is perfectly intact: the offending event was written through
  the normal path and hashed like any other. Nothing in that audit evaluates
  whether the fold satisfies its own invariants, so the one health-shaped command
  an operator reaches for during an incident answered "13 events, no violations"
  for a run on which `resume`, `status`, `inspect`, `replay`, `validate` and
  `briefing` all failed. `verify` now reports both verdicts and exits non-zero
  when the fold fails, so `continuum verify "$RUN" && ./resume.sh` short-circuits.
  New `first_unprojectable_event` names the sequence, event type and the specific
  constraint that failed, folding one event at a time onto the previous state so
  the scan is a single linear pass rather than a re-projection per prefix.
  Archived events are folded alongside the live ones, because after compaction
  (#239) the live log starts at the anchor and no longer contains `RUN_STARTED`;
  reading only the tail would report every compacted run as broken. The
  projection is attempted only once the chain verifies, since folding a tampered
  log to say where it stops projecting would describe events that cannot be
  trusted to say anything. Repairing such a log is a separate gap, tracked in
  #383.

- **`self_report_guidance` said nothing was wrong over an unresolved action (#369).**
  The note exists to explain a `request_human` caused only by unverified
  self-reporting, and it is deliberately withheld when anything else is also
  blocking. Its predicate scanned `decision.validation.report.statuses`, but an
  uncertain action reaches `request_human` through `decision.uncertain_actions` and
  never appears in the report, so the check saw goal and progress alone and stayed
  true. The result was a single `continuum_resume` response whose contract read
  `recovery_status: requires_human` because a side effect's outcome was unknown,
  next to guidance reading "Nothing is wrong with this run" and "Work is not
  blocked", pointing the agent past the one thing the system exists to stop it
  walking past. The ledger is now part of the test. The dependency half of the
  predicate was already correct and is covered by a test that keeps it that way.

- **Recovery guidance named an identifier the settle tools rejected (#367).**
  `continuum_resume` reports uncertain actions by `action_id` in five places
  (`next_allowed_action`, the contract's `required_actions`, `human_steps`,
  `informed_retry.avoid` and the rendered report), and `human_steps` spelled out
  a `continuum_reconcile_action(action_key=<action_id>)` call. The ledger keyed
  only on the idempotency key, so following that instruction verbatim failed with
  `no action recorded for key ...`, and no MCP surface exposed the value that
  would have worked: `list_actions` and `uncertain_actions` reported `action_id`,
  the `UnknownSideEffect` response omitted the key entirely and left a
  12-character truncated prefix in free text as its only trace, `arguments_hash`
  from `continuum actions --json` looks like a key but is a different hash, and
  `continuum reconcile` needs a registered probe. An `UNKNOWN` action created
  over MCP was therefore unreconcilable through every documented interface.
  `ActionLedger.resolve_key` now accepts either space and `_require` returns the
  resolved key, so `complete`, `fail`, `reconcile`, `compensate` and
  `flag_for_review` all take an `action_id` or a key and settle under the fold's
  own key either way. `UnknownSideEffect` carries `action_key` and `action_id`,
  which `continuum_intercept_action` returns on the unknown path, and both
  `continuum_list_actions` rows and `continuum_resume`'s `uncertain_actions` gain
  `action_key`. The unmatched-identifier message names both spaces and says how
  to list them.

- **One `continuum_record_progress` call could permanently brick a run (#364).**
  The `completed + failed > total` guard only fired when `total` was passed in
  the same call. Omitting it skipped the guard while projection still folded the
  `total` recorded earlier, so the invariant was evaluated against a limit the
  call never mentioned. Worse, the handler appended before it projected, so the
  rejected event was already durable when validation failed, and because the
  fold validates each intermediate state no later event could correct it. Every
  projecting surface for that run then stayed dead permanently: `record_progress`,
  `checkpoint`, `validate` and `resume` over MCP, plus `status`, `inspect`,
  `replay`, `show-contract` and `briefing` over the CLI. The action tools kept
  working throughout, so the run could go on authorising real side effects while
  recovery was unable to say whether continuing was safe, and `continuum verify`
  still reported the chain as intact. The new `_project_candidate` helper folds
  the log with the candidate payload appended and commits only if that succeeds,
  so the write path now rejects exactly what the read path would reject rather
  than approximating it one field at a time. The cheap argument checks are kept
  ahead of it because they answer without touching storage and name the offending
  argument. The commit passes `expected_sequence`, because validation and append
  are two statements: a second writer landing `total=50` between the read and the
  write of a `completed=75` that omits `total` would otherwise compose a log
  neither payload would have been allowed to produce on its own. Losing that race
  re-validates against the new head and retries, bounded, since losing it says
  nothing about whether the update is valid.

- **`ActionLedger` could not serialise concurrent claims on one key (#345).**
  `claim()` deduplicates by folding the log and then appending, with nothing
  between the read and the write, so processes racing on one key could each be
  told to proceed: eight threads, eight go-aheads, eight charges. The outcome was
  decided purely by thread scheduling, and the event chain verified clean either
  way, so no integrity check could catch it. `docs/multi_agent_isolation.md`
  already specified the remedy ("one run, one owner at a time") and
  `RecoveryLedger` implemented it, but `ActionLedger` (the class whose entire
  purpose is at-most-once side effects) had no lease parameter. It now accepts an
  optional `LeaseCoordinator` and acquires the run's lease around `claim` and
  every settle method (`complete`, `fail`, `reconcile`, `compensate`,
  `flag_for_review`), so eight simultaneous claimants collapse to exactly one
  go-ahead and one `STARTED` slot; the losers raise the new `ClaimLockError`, or
  `UnknownSideEffect` where the winner's slot was already open, and neither
  performs the effect. The lease is reentrant for its own holder so an agent that
  correctly took the run lease first is not locked out of its own ledger, and
  `holder_id` is required rather than defaulted, because a shared default would
  make two processes look like one holder and silently defeat the protection.
  Omitting `lease` leaves the single-process path exactly as it was. Atomic
  claiming in storage, which would drop the caller's obligation entirely, remains
  open on #345.

- **Em dash in the CI lint job name.** The `mypy` step in `ci.yml` was named
  with an em dash, violating the no-em-dash house rule (#266); renamed with a
  comma. Found while editing the file for the wheel-artifact job.

- **Anchored verification trusted the first live row of a compacted run
  (PR #253 review, security).** After compaction, `verify_events` checked
  whether an EVENT_LOG_ANCHORED event existed anywhere in the live log and,
  if so, treated the first surviving row as a trusted genesis: its own
  `prev_hash` and sequence became the walk's starting point. Deleting the
  boundary events therefore left a "valid" chain, and verify returned success
  for a run whose anchor era had been erased. Both engines now read the
  newest `events_archive` row and require the live chain to continue it
  exactly (its hash as the expected `prev_hash`, its sequence plus one as
  the expected sequence), and SEQUENCE_GAP and BROKEN_CHAIN are enforced on
  anchored logs like any other. The archive itself is deep-audited in the
  same pass: every archived row is re-digested and chain-linked from sequence
  1, so editing or truncating history in `events_archive` fails verify
  instead of hiding behind a healthy live tail. Regression tests cover the
  tampered row, deleted boundary event, truncated archive and emptied archive
  cases through both `verify_events` and the CLI exit code.

- **`continuum compact` committed the anchor marker separately from the
  archive move (PR #253 review).** The marker append was one transaction and
  the INSERT/DELETE into `events_archive` another, so a crash between them
  left an anchored live log whose prefix never reached the archive, with
  verify then trusting a genesis that was never earned. Both engines now
  append EVENT_LOG_ANCHORED inside the same transaction as the archive move
  (SQLite through the shared IMMEDIATE transaction via a conn-taking
  `_append_chained` helper; Postgres through an explicit `transaction()`
  block around the three statements, since the connection runs in autocommit
  mode), and the docstrings document the real order: forced anchor checkpoint
  first, then the atomic marker-plus-move.

- **`replay` reported `verified: true` unconditionally for compacted runs
  (PR #253 review).** The anchored branch folded the restored checkpoint
  forward over the post-anchor tail but hardcoded the pass, so replay exited
  0 even when the folded state disagreed with the stored version; the
  corruption-detection contract was silently lost for every compacted run.
  The branch now re-folds only the stored version's own prefix and compares
  fingerprints exactly as the plain path's `_verify_against_stored` does,
  returning CORRUPTED with `verified: false` on mismatch. A dead
  `base is None` test (restore always returns a state) was removed along with
  the hardcoded flag.

- **Exactly-once reset at the compaction boundary (PR #253 review).** The
  action ledger folded only live events, so after compaction every archived
  ACTION_* claim vanished from the fold and a month-old completed side effect
  could be claimed fresh and fired again. `ActionLedger` now folds archived
  events too (`Storage.read_archived_events`, empty by default, implemented
  by both engines), `protected_call` takes its decision fold from the ledger
  rather than a raw event scan, and the old compaction test that exercised
  the guard with an unrelated key was replaced by one asserting an archived
  completed action is a cache hit that never re-runs the callback.

- Smaller PR #253 review items: EVENT_LOG_ANCHORED joined `_NON_PROJECTING`
  so anchored replays no longer count it under `ignored_types`; `compact`
  gates on a new `supports_compaction` capability flag instead of surfacing
  a raw NotImplementedError on engines without the archive table; and two
  copy-paste artifacts (a duplicated `MIGRATIONS` comment line, an incomplete
  clause in this changelog) were cleaned up.

- **The `continuum serve` sidecar exported a `MUTATING` constant describing an
  authentication policy it does not implement, and no test pinned the real one
  (issue #95, reported by @abyyxhek).** `MUTATING` names seven of the ten
  methods, and `_auth_check` gated the shared secret on membership in it, but
  `_auth_check` had no call sites anywhere in the tree, and `dispatch` calls
  `self.auth.verify` unconditionally, so `resume`, `validate` and `list_actions`
  do require a token despite being absent from the set. `SidecarAuth`'s docstring
  documented the same phantom rule ("every mutating call must present the
  matching `auth_token`"). The behaviour is the correct one and the description
  was wrong: unlike the MCP server, whose mutating-only policy is deliberate and
  pinned by `test_read_only_tools_stay_open_to_anyone`, the sidecar is reachable
  by any process that can speak to its pipe, and its reads are worth closing for
  what they return (`resume` hands back the goal string, `list_actions` the
  arguments and results of external side effects). Gating them costs nothing by
  default, since an unset `CONTINUUM_SERVE_TOKEN` disables authentication
  entirely. So the dead `_auth_check` is deleted, `MUTATING` keeps its export as
  descriptive write-vs-read metadata with a docstring stating that it does not
  govern authentication, and `SidecarAuth` and `dispatch` now document the real
  policy and why it diverges from the MCP server's. The gap was not only
  cosmetic: the existing auth tests all drove `record_progress`, so the suite was
  consistent with *both* policies, and reinstating the mutating-only gate in
  `dispatch` opened all three read-only methods to unauthenticated callers
  without turning a single existing test red. `tests/test_serve.py` gains three
  regression tests, twelve cases in all, every method in `list_methods()`
  refused without the secret, the read-only methods refused although `MUTATING`
  omits them, and a read-only method still succeeding with it, verified red
  against that reintroduced gate.

- **The `continuum serve` sidecar's `resume` had drifted from the MCP tool it
  mirrors, so a non-Python client could not resume hands-free (issue #91).** The
  module docstring promises "the protocol mirrors the MCP tool surface so the two
  stay in sync", but two capabilities added to `continuum_resume` never reached
  the sidecar: the run `goal` in the payload (PR #80) and an optional `run_id`
  that targets the most recently active run (PR #75). A sidecar client therefore
  learned `mode` and `completed/total` but never what the task *was*, and
  `_h_resume` raised `bad_params` on the omitted `run_id` that an interrupted
  session has no way to supply. The sidecar is the boundary intended for clients
  that cannot embed Python or the `mcp` extra, so it was the one surface still
  requiring an external task file and a memorized id, the exact overhead those
  two changes removed for the MCP and CLI paths. `resume` now returns `goal` and
  accepts an absent `run_id`, reporting `mode: "no_active_run"` (matching
  `continuum_resume`) rather than a protocol error when there is nothing to
  resume. Additive: no existing key changed, and the serve-only diagnostics
  (`checkpoint_version`, `validation_reason`, `environment_changes`) are
  untouched. Trust behaviour is unchanged, since returning a self-reported goal
  confirms nothing and a self-certified run still resolves to `request_human`.
  `tests/test_serve.py` gains six regression tests, including one that diffs the
  sidecar's `resume` keys against the live `continuum_resume` payload so the next
  field added on one side and forgotten on the other fails CI instead of being
  found by hand.

- **The cannot-open-storage message escaped backslashes, so a Windows path was
  not copy-pasteable (issue #94).** Both entry points formatted the failing path
  with `!r`, and `repr()` escapes each backslash, so
  `C:\Users\ASUS\no-such-dir\agent.db` came back as
  `'C:\\Users\\ASUS\\no-such-dir\\agent.db'`, not the path the operator passed,
  and useless pasted into a shell or a config file. POSIX paths were unaffected,
  having no backslashes to escape, which is also why the MCP server's
  `test_main_reports_an_unopenable_database_instead_of_a_traceback` was red on a
  clean checkout of `main` on Windows: its `assert str(missing) in err` held only
  on POSIX. The escaping broke the exact guarantee #87 was fixed to provide.
  Both sites now use literal quote delimiters (`at '{path}'`), which still show
  leading or trailing whitespace but do not escape: `src/continuum/cli/main.py`
  and `src/continuum/mcp/server.py`. The regression test at each entry point puts
  a backslash in the *filename*, which is legal on POSIX, so the ubuntu-only CI
  can catch this class of Windows-only breakage rather than shipping it a third
  time (#81 was the first). Reported with a full diagnosis by @abyyxhek.

- **MCP server was not found at cold start because its name did not match the
  configured name (issue #87).** `.mcp.json` registered the server under the key
  `continuum`, and `build_server` advertised `MCPServer(name="continuum")`, while
  the console script, the docs, and `CLAUDE.md` all refer to it as `continuum-mcp`.
  A client that resolves the server by the `continuum-mcp` name (including the
  agent's own instructions) reported `ready: false` with `no MCP server with this
  name is configured: continuum-mcp`, so the first tool call failed until a manual
  `/mcp` reconnect. Both the `.mcp.json` key and the advertised server name are now
  `continuum-mcp`, so the server is discovered and connected on the first attempt
  with no per-session reconnect. The separate leak and clean-diagnostic hardening
  of the cold-start path is tracked under #87 as well.

- **A failed MCP cold start leaked a database handle and reported itself as a
  traceback (issue #87).** `build_server` opened storage on its first line but
  resolved the authorization policy and auth token after it, and both loaders
  reject malformed input with `ValueError`. A bad policy file or a
  `CONTINUUM_MCP_CLIENT_TOKENS` entry without a colon therefore stranded an open
  `SQLiteStorage` with no owner to close it, the same leak as issue #81 and fatal
  on Windows for the same reason, and left an empty database behind for a server
  that never started. Configuration is now resolved before storage is opened, so
  nothing is acquired until it can be used. `main` also called `build_server`
  outside any handler, so an ordinary operator mistake surfaced as a
  `sqlite3.OperationalError` or `ValueError` traceback; over stdio that goes into
  the protocol pipe, where the client reports only that the server never became
  ready. It now prints the CLI's `error: ...` form to stderr and exits 1,
  matching the rationale already documented in `cli/main.py`. Tests in
  `tests/test_mcp_server.py`.

- **A `continuum-mcp` installed without its optional SDK died with a
  `ModuleNotFoundError` traceback (issue #87).** The `mcp` extra is optional, but
  `[project.scripts]` installs the `continuum-mcp` console script
  unconditionally, so a plain `pip install continuum` produces an entry point
  whose dependency is absent, and `mcp/server.py` imported `MCPServer`,
  `Context` and `ToolAnnotations` at module scope. The process therefore died
  during import, before the `initialize` handshake and before any handler in
  `main` could run, so the client reported only that the server never became
  ready while the traceback went to a stderr log nobody was reading. This is the
  same class of failure as the `ValueError`/`sqlite3.Error` cold starts above,
  but it was out of reach of those handlers because it happened at import time.
  The three SDK imports now live inside `build_server` (with a `TYPE_CHECKING`
  import for the return annotation), and `main` prints
  `error: the MCP server needs the optional 'mcp' dependency ... pip install
  'continuum[mcp]'` to stderr and exits 1. The handler is narrowed to the SDK
  itself, so a missing transitive dependency of some other package keeps its
  traceback instead of being misreported as a missing extra. Importing
  `continuum.mcp` no longer requires the extra either. Tests in
  `tests/test_mcp_server.py`.

- **`continuum benchmark` crashed on Windows from unclosed database handles
  (issue #81).** `_run_one` and `run_idempotency_benchmark` constructed
  `SQLiteStorage` without ever closing it, so the enclosing
  `TemporaryDirectory()` still held open `.db` files at cleanup. POSIX allows
  unlinking an open file, so this was an invisible resource leak on Linux and
  macOS; Windows refuses it, and the whole command died on an unhandled
  `PermissionError`. Both call sites now use `with SQLiteStorage(...) as store:`,
  matching every other call site in the codebase. `tests/test_cli.py::_cli` also
  replaced the subprocess environment with a hardcoded POSIX `PATH`, dropping
  `SystemRoot` and leaving spawned interpreters unable to initialise Winsock on
  Windows; it now inherits the parent environment and overrides only
  `PYTHONPATH`. Together these fixed five tests that failed on Windows.

- **Three defects found by an adversarial audit of the MCP surface**, driven over
  the live stdio protocol with every tool result verified against the SQLite store
  rather than taken at its word. Method and per-claim results in `test.md`:
  - *Environment drift was detected but invalidated nothing.* `continuum_checkpoint`
    passed `env` to `capture_state` as an `EnvironmentSnapshot` only, and
    `StateValidator._apply_dependency_status` returns early for a state with no
    `external_dependencies`, so a moved dataset was rendered in
    `environment_changes` while the verdict stayed `safe: true` with the reason
    "all components verified against the current environment". The core validator
    was never wrong: given a declared dependency it already yields `CONFLICTED`
    and `safe_to_resume=False`. The gap was that no MCP client could declare one,
    and the existing test appended `DEPENDENCY_DECLARED` straight to storage.
    Checkpointing now records each pinned resource as a `DEPENDENCY_DECLARED`
    event, so the declaration is durable across projections and restores, covered
    by the hash chain, and carries `EXTERNAL_AGENT` provenance, which does not
    weaken the check, since a dependency's status comes from comparing two
    snapshots rather than from trusting the claim. Only new or re-pinned resources
    are appended, so checkpointing on a schedule does not grow the log. The
    `serve` sidecar shared the defect verbatim and is fixed identically; the two
    surfaces must not disagree about whether drift is safe.
  - *`continuum_list_actions` under-reported an interrupted action.* A claim left
    `STARTED` by a crash reported `side_effect_uncertain: false` while
    `continuum_resume` described the same action as an unknown outcome, the
    aggregate `unresolved` count was right while the row a human reads said the
    opposite. `side_effect_uncertain` is only set on escalation to `UNKNOWN`,
    which has not happened yet for a fresh interruption. Each row now carries
    `outcome_unresolved`, derived from ledger state so it cannot drift from what
    recovery reports. Also fixed in the `serve` sidecar.
  - *WAL "self-healing" could destroy committed transactions.*
    `_open_server_storage` deleted both sidecars on a startup `OperationalError`,
    on the stated grounds that they are reconstructable from the main database.
    That holds for `-shm` and not for `-wal`, which carries transactions committed
    but not yet checkpointed; measured on a real database the main file was 4 KB
    while the WAL held all 16 events, and deleting it lost everything *silently*,
    because an emptied database still verifies as an intact chain. Recovery is now
    staged least-destructive-first: discard the reconstructable `-shm` and retry,
    and only if that fails move the `-wal` aside, never unlink it, restoring it
    if the retry fails anyway, and warning on stderr with the quarantine path when
    it succeeds. Reachable only when the initial open raises, so latent rather
    than observed, but it is exactly the hard-kill path the feature advertises.

- **Six correctness defects found by triaging the open bug backlog (issues #29,
  #30, #33, #36, #42, #43, #45).** Each is covered by a test that fails on the
  previous code:
  - *#33 / #36: the ledger's argument-drift fallback ignored whole classes of
    resource identity.* `_is_strong_token` required a digit, `@`, or `.`, so a
    plain-word identity (`invoice`, `dataset`) was discarded, and purely numeric
    ids were discarded outright; separately, `identity_tokens` only tokenised
    `str`, so an integer id such as `4821` never became a token at all. Both are
    real identities now. Admitting plain words would let one shared adjective
    ("both tickets are `urgent`") collapse two distinct actions into one, silently
    dropping the second side effect, so `ActionLedger._identity_match` no longer
    matches on a single shared token: it requires one token set to *contain* the
    other, compared at the leaf (`leaf_tokens`), so a path counts as its basename
    and an absolute-vs-relative re-rendering still deduplicates while genuinely
    different resources do not.
  - *#45: `claim(on_unknown=...)` did not persist its resolution.* A resolver's
    `ActionOutcome` was returned to the caller but nothing was recorded, so the
    stored action stayed `UNKNOWN`: the next claim re-raised, `pending()` never
    drained, and `RecoveryEngine.assess` asked for a human forever. The
    resolution is now written as an `ACTION_RECONCILED` event.
  - *#29: `reconcile(occurred=False)` left stale evidence behind.* An action
    just decided never to have happened kept the `external_id` and `result` from
    its earlier `COMPLETED` state. Both are cleared.
  - *#42: `strict_unknown` was silently ignored for uncertain side effects.* The
    engine escalates an unknown side effect to `REQUEST_HUMAN`, but `plan_repairs`
    emitted a `reconcile_action` step with `requires_human=False`, so
    `plan.requires_human` was `False` and the contract permitted the agent to
    auto-reconcile against the mode. The step now requires a person in strict
    mode, and its `reason` reports what happened (interrupted) rather than
    mislabelling it "escalated for review".
  - *#43: `continuum history` hid checkpoints.* `put_version` returns the same
    version when the state fingerprint is unchanged, so keying the listing by
    version collapsed two checkpoints into one row. It now lists checkpoints;
    the JSON key is `checkpoints` rather than `versions`.
  - *#30: a deleted tracked file diffed as "changed" instead of "removed".*
    `FileProvider` recorded a missing file as a resource with `version=None`;
    it now omits it, which `diff_environments` reads as `REMOVED`.

- **`StateValidator._check_model` reported model-specific assumptions
  `VALID` when the resume model was unknown (fail-open).** When
  `expected_model` is `None` (e.g. `continuum validate`/`resume` run without
  `--model`) or the state itself doesn't record which model produced it,
  the validator has no way to verify recorded model-specific assumptions,
  but it reported them `VALID` and left `safe_to_resume=True` anyway,
  contradicting the module's own rule that it may say "I cannot tell" but
  must never guess in its own favour. `_check_model` now reports `UNKNOWN`
  in both cases, which `_UNUSABLE` correctly turns into a blocked resume
  under the default `strict_unknown=True`. Reported as issue #49 and
  covered by
  `tests/test_validator.py::test_no_expected_model_with_assumptions_is_unknown_not_valid`
  and `::test_unrecorded_model_with_assumptions_is_unknown_not_valid`.

- **`StateValidator._check_progress` no longer downgrades self-certified
  progress to `UNKNOWN`.** The "no source events" check (`source_sequence == 0
  and completed > 0`) ran as a second `if` after the self-certified branch, so a
  self-reported progress (the shape the OpenAI and LangGraph adapters emit) was
  relabelled `UNKNOWN` and then silently unblocked by `--tolerate-unknown`
  (`strict_unknown=False`). `UNKNOWN` is excepted under `strict_unknown=False`,
  but `REQUIRES_REVIEW` is not, so a self-report must always block a resume. The
  second check is now an `elif`, so it cannot overwrite a `REQUIRES_REVIEW`.
  Fixed in issue #48.
- **OpenAI Agents SDK adapter could not run a real tool call.** Two bugs in
  `OpenAIAgentAdapter.wrap_function_tool` surfaced only when an actual model drove
  the agent (verified against a live OpenRouter model; see STATUS.md). First, the
  generated wrapper typed every parameter as `Any`, so the SDK emitted a tool JSON
  schema with no `type` key, which OpenRouter rejects (`invalid_function_parameters`).
  The wrapper now preserves the original parameter annotations via
  `inspect.formatannotation`. Second, the adapter overrode `__signature__` to drop
  the `ctx` parameter, so `function_schema` never saw a `RunContextWrapper` first
  argument and concluded the tool took no context, feeding the raw tool-input
  string as the first positional instead. The context parameter now stays first in
  the inspectable signature, annotated `RunContextWrapper`, so the SDK passes the
  run context and the adapter can extract the run id and intercept the side effect.
  Regression test: `tests/test_adapters_openai.py::TestWithRealOpenAIAgents::test_wrap_function_tool_keeps_param_types_in_schema`.

- **`continuum_intercept_action` deduplicated on argument formatting, not
  resource identity.** The idempotency key hashes the action type plus the
  caller's raw arguments, so two sessions describing the same operation with
  different argument shapes (relative vs absolute path) computed different keys
  and the resumed session was told `proceed: true` for a side effect the first
  session already completed. Found by the issue #6 end-to-end series: three real
  Claude Code runs all hit it, and correctness survived only because the agents
  cross-checked the outbox and refused the flag. The tool now accepts a stable
  `key` (e.g. `invoice:INV-001`) passed through to `ActionLedger.claim(key=...)`;
  two attempts sharing action type and key are the same action regardless of
  argument formatting, so dedup is immune to path/argument drift. The tool
  description tells callers to derive the key from the resource identity. A
  regression test mirrors the e2e failure: intercept and complete with
  `key="invoice:INV-001"` and relative-path arguments, then intercept again with
  the same key and absolute-path arguments, and assert `proceed: false`.

- **Dedup still failed when the caller supplied no stable key (transcript
  analysis).** Re-reading the three e2e transcripts showed the real drift was
  argument *field names* (`target` vs `outbox_file` vs `outfile` vs `file`) and,
  in one run, the action type itself (`send_invoice` vs `send-invoice-email`),
  with `external_id` shape drift (absolute path vs bare basename). Path
  canonicalization alone cannot bridge field renames, and no stable key helps
  when the agent forgets to pass one. Two defensive layers now cover this:
  `arguments_hash`/`idempotency_key` canonically normalize path-like arguments
  (lexical `normpath` plus `~` expansion, URLs untouched) so equivalent path
  spellings hash identically; and `ActionLedger.claim()` gains a token-based
  identity fallback for the no-explicit-key case, recognizing an already
  recorded action of the same type by shared identity tokens (scalar values,
  path basenames and stems, external ids; weak tokens such as counts and status
  words are dropped). A unique completed match returns `fresh=False` with the
  stored result; a unique interrupted match surfaces as uncertain rather than
  opening a fresh slot; ambiguity and the run id plumbing token never match.
  Regression tests mirror each observed drift shape.

- **MCP server fails to connect after a hard-kill (orphaned WAL sidecars).** A
  server process killed with `SIGKILL` cannot run SQLite's WAL cleanup, so it
  leaves `<db>-wal` and `<db>-shm` sidecars behind. On the next launch, opening
  the database in WAL mode could raise `sqlite3.OperationalError: disk I/O error`
  at `PRAGMA journal_mode=WAL`, crashing the server before it served a single
  request and surfacing to the client as `Failed to connect`. `ContinuumMCP` now
  opens its store through a new `_open_server_storage(database)` helper that, on
  that error, removes the orphaned sidecars and retries the open exactly once;
  when there is nothing to remove it re-raises, so an unrelated disk error still
  surfaces. The recovery is confined to the MCP server startup path: the
  library's `journal_mode=WAL`, `synchronous=FULL`, and IMMEDIATE-transaction
  guarantees in `storage/sqlite.py` are unchanged. Two regression tests in
  `tests/test_mcp_server.py` cover the recovery and the re-raise.

- **`examples/` fail `ruff check`.** The three example scripts carried 13 lint
  violations (E402, F401, F541, E841) that CI never saw because the lint and
  format steps only checked `src/ tests/`. The violations are fixed, the scripts
  are reformatted, and the CI `ruff check`/`ruff format --check` steps now
  include `examples/`. Fixes #8.

- **OpenAI adapter cannot auto-provision a fresh run (issue #21).**
  `OpenAIAgentAdapter._ensure_run_exists` assumed `Storage.get_run` returns
  `None` for a missing run and guarded its `create_run` call with
  `if existing is not None`. `get_run` actually raises `RunNotFound` (it never
  returns `None`), so the create branch was unreachable and the first contact
  with a new run failed with `RunNotFound` instead of provisioning it. The
  method now catches `RunNotFound` and creates the run, so a fresh OpenAI agent
  run is auto-provisioned on `on_agent_start`. Two regression tests in
  `tests/test_adapters_openai.py` cover the create-on-missing path and the
  idempotent existing-run path.

- **Wrong clone URL in CONTRIBUTING.md.** `git clone
  https://github.com/continuum-agent/continuum.git` pointed at a repository
  that does not exist; the correct URL is `git clone
  https://github.com/Cyrax321/CONTINUUM.git`.

- **Stale Roadmap table.** Rows 9 (crash recovery examples) and 11
  (framework adapters) read "Planned" despite the examples existing and
  running to completion and the generic/LangGraph/OpenAI adapters being
  built. Both are now marked Complete, and the "Planned framework adapters"
  note below the table now reads "Built".

- **`continuum events` now honours the not-found exit code (issue #18).** It
  previously printed "No events." and exited 0 for a run that was never created,
  unlike every other run-scoped command which exits 2. `cmd_events` now gates on
  `get_run` (which raises `RunNotFound`, mapped to `NOT_FOUND` by the dispatcher),
  and `events` is added to the missing-run parametrised test so the contract is
  enforced.

- **CI Node 24 migration.** Bumped all GitHub Actions workflow pins to versions
  that run on Node 24, eliminating deprecation warnings and pre-empting the
  hard failure when GitHub ends its Node 20 grace period. `actions/checkout`
  v4→v7.0.1, `actions/setup-python` v5→v7.0.0, `codecov/codecov-action`
  v4→v7.0.0, `actions/upload-artifact` v4→v7.0.1, `actions/download-artifact`
  v4→v8.0.1, `actions/configure-pages` v5→v6.0.0, `actions/deploy-pages`
  v4→v5.0.0, `softprops/action-gh-release` v2→v3.0.2. Applied across `ci.yml`,
  `release.yml`, and `deploy-pages.yml`. `actions/upload-pages-artifact@v3` left at
  v3 and `pypa/gh-action-pypi-publish@release/v1` left unchanged: both run as
  composite actions, not on Node, so they are not affected.

- **Older-schema databases opened silently, then failed with a raw sqlite
  error (issue #17).** A pre-v2 file opened without `SchemaVersionError`
  (only *newer* versions were rejected), `read_events` returned `[]` for a
  populated run, and the first write failed with
  `OperationalError: table events has no column named event_id`, which did
  not name the real cause. `_migrate` in `src/continuum/storage/sqlite.py`
  now raises `SchemaVersionError` when the stored schema version is below
  `SCHEMA_VERSION`, mirroring the existing newer-version guard. There is no
  automatic migration path, so the error tells the operator to reset the
  database or open it with a compatible build. Reproduced from the report's
  v1 fixture; the fix is covered by
  `tests/test_storage.py::test_an_older_schema_is_refused`, which writes a
  v1 `continuum_meta` row and asserts the open is refused with "older
  CONTINUUM". Closed by commit `82b9f1c`.

- **`continuum resume --repair` recorded nothing; the flag was a no-op (issue
  #19).** The help text and `cmd_resume` docstring said `--repair` records the
  repair plan, but it only suppressed the stderr hint and left the database
  unchanged. `cmd_resume` in `src/continuum/cli/main.py` now appends a
  `RECOVERY_STARTED` event carrying the assessment's plan steps (kind, target,
  reason, requires_human) whenever `--repair` is given and a plan exists, and
  confirms the write on stderr. Omitting `--repair` remains strictly read-only.
  Covered by `tests/test_cli.py::test_repair_records_the_plan_and_does_not_fake_a_safe_exit`
  (asserts the `RECOVERY_STARTED` event is written with its mode and plan) and
   `tests/test_cli.py::test_resume_without_repair_is_still_read_only`. Closed by
   commit `f145818`.

 - **`continuum replay` claimed to verify the stored version but never compared
   it (issue #31).** `cmd_replay` re-derived state from events and reported
   success without checking the recomputed version against what is persisted, so
   a corrupted or drifted store passed silently. It now actually verifies the
   stored version and fails when they diverge. Closed by `a5c3307` (PR #50).

 - **`continuum replay --upto N` crashed with `ProjectionError` when the prefix
   excluded `RUN_STARTED` (issue #32).** The projector needs the run's start
   event to seed state, so a prefix that drops it raised instead of reporting a
   clear error. `cmd_replay` now rejects `--upto` values that exclude
   `RUN_STARTED` with a message explaining the constraint. Closed by `fd1bf90`.

 - **`continuum_record_progress` accepted negative `completed`/`failed` when
   `total` was omitted (issue #38).** A missing total let callers poison the log
   with negative counters that no downstream check caught. The progress writer
   now rejects negative `completed`/`failed` even when `total` is absent. Closed
   by `fca1b6e` (PR #51).

 - **`LLMExtractor.extract()` crashed on a malformed LLM proposal (issue #40).**
   A proposal that failed to parse raised out of `extract()` instead of degrading
   to the deterministic state. It now falls back to the deterministic state on a
   malformed proposal rather than propagating the exception. Closed by `8c7cfec`
   (PR #56).

 - **`LLMExtractor._merge` double-added ids repeated within a single proposal
   (issue #41).** Ids that appeared more than once in one LLM proposal were
   merged additively, inflating the projected state. `_merge` now collapses ids
   repeated within a single proposal. Closed by `a1bdef4` (PR #52).

 - **`intercept_action` returned a divergent value on a cache hit when the result
   dict held the reserved key `__return_value__` (issue #44).** A cached result
   whose payload used the envelope key was reshaped differently from a fresh one,
   so callers could see two shapes for the same action. The adapter now keeps a
   result dict holding the envelope key intact on cache hit. Closed by `15e0d67`
   (PR #53).


- **Regression test for the checkpoint environment round-trip.** `tests/test_storage.py`
  exercises the checkpoint/reload path end to end: a checkpoint is written with a
  declared dependency and a captured `EnvironmentSnapshot`, the `SQLiteStorage` handle is
  closed, a *fresh* `SQLiteStorage` is opened on the same file, and the environment is
  asserted to survive the round-trip. The reloaded run is then assessed against an
  unchanged environment and must resume as safe, proving `StateValidator.validate_dependency`
  sees the dependency as unchanged rather than treating a missing baseline as
  *added/breaking*. This path (serialising `StateCheckpoint.environment` through the
  checkpoint `body` column and restoring it) had no coverage; this is added test
  coverage for an untested path, not a fix for a defect.

- **RecoveryLedger gate, escalation and reconcile correctness (#176, #177, #178, #183).** Corrects three ledger findings: approval of one gate no longer clears later gates, escalation survives compaction, and the high-water drift mark is accurate, plus related cleanups. The Phase 5 ledger entry predated these fixes, so no Fixed entry existed until now.

- **Five audit fixes from the 2026-08-22 sweep (#201, #202, #203, #204, #205, #206).** `continuum_confirm` over MCP now requires its own `CONTINUUM_MCP_CONFIRM_TOKEN`, closing the self-certification exploit reopened by #35. `continuum checkpoint` for a missing run now exits 2 with `no such run` instead of a projection error. `continuum_record_progress` validates counters before writing `RUN_STARTED`, so a rejected call writes nothing. `continuum start --goal` gives the CLI a way to create a run at all, fixing the dead-end hint. `STATUS.md` known-issues table is refreshed. Each fix carries regression tests.

- **Windows portability for hooks, test suite and smoke script (#252).** `continuum hooks install` no longer writes silently dead commands on Windows (it previously joined via `shlex.quote`), and `shlex.split` parsing plus the smoke script are now portable. Existing Windows entries covered issues #81, #87 and #94, none matched this set, so no changelog entry existed.

- **Postgres storage ships LangGraph tables (#251).** `PostgresStorage._SCHEMA` now includes the schema-v4 `lg_checkpoints` and `lg_stores` tables, so the Postgres backend matches the SQLite schema. The contract-suite rewrite that proved the gap landed in the same PR and was already covered under the Production server mode entry, but the silent schema gap for Postgres deployments was not stated anywhere.

- **Retry budget no longer defeats idempotency, and diagnostics corrected (#309, #307, #308, #311).** The budget gate now runs after deduplication and is scoped per idempotency key, so an already-completed action returns `proceed: false` with the stored result even at budget, and a workflow with many distinct operations is no longer blocked at the default of three. The inverted diagnostic when `expected_model` is omitted and the `expected_model` silently inert case are also corrected. Each carries regression tests.

- **Security and usability fixes: attest-verify, fork child, dashboard 404 (#348).** `continuum attest-verify` now recomputes the head hash instead of trusting the stored value, so a tampered chain no longer reports SIGNED. `continuum fork` produces a child run that readers can open, and the dashboard no longer answers 200 for a missing run. All three were silent failures with no keyword hit for attest.

- **SQLiteStorage close is now idempotent (#320, #347).** Calling `close()` twice no longer raises or leaves the handle in an ambiguous state, so teardown in tests and server restart paths is safe. The behaviour fix was unlogged and had no #320 token until now.

- **Gate config errors name an absolute path, first half (#333, #340).** `load_gate_config` now resolves the config path to absolute before `GateConfigError` messages, so a relative invocation from a subdirectory shows which file was read. This is the first half of #333, covering two of the gate loader's path-bearing messages.

- **Every registry error names an absolute path, completing #333 (#351).** The remaining two gate-config messages plus the budgets, reconcilers and gateway registry loaders now include the resolved absolute path. Combined with #340, every registry load error meets the #333 bar.

- **Use-after-close now says the database is closed (#320, #347, #352).** The regression from #347 that turned use-after-close into a generic error is restored to `database is closed`, and idempotent close is pinned by regression tests. The fix was unlogged.

- **Authentication failures name token fields and stop echoing secrets (#318, #353).** MCP and serve auth errors now name the exact server and client token fields (`CONTINUUM_SERVE_TOKEN` and `auth_token` or `CONTINUUM_MCP_TOKEN`) and never echo the configured secret. Both auth paths carry regression tests asserting the hint is present.

### Added, Phase 12: CONTINUUM-Bench (minimal harness)

- **`continuum benchmark` now runs a real benchmark instead of exiting 4.** The
  harness (`src/continuum/benchmark/__init__.py`) measures three scenarios that
  break naive recovery (process crash, dataset change while the agent is down,
  interrupted external side effect) across three strategies: `continuum`
  (semantic checkpoint plus environment revalidation plus action ledger),
  `replay` (full transcript replay from scratch), and `naive_checkpoint`
  (resume from the saved progress count, no validation).
- **Numbers are measured, not invented.** Each run drives the actual library
  (`SQLiteStorage`, `CheckpointManager`, `ActionLedger`, `StateValidator`,
  `build_recovery_context`) against an in-process simulated agent; nothing is
  mocked. Reported per run: duplicate work ratio, duplicated external side
  effects, whether the strategy detected the stale environment, and the size of
  the recovery briefing versus the full event log (compression ratio).
- `benchmark` takes `--total N` (documents per run, default 200) and `--json`
  for machine consumption. `tests/test_benchmark.py` asserts the continuum
  strategy shows zero duplicate work, exactly one side effect, detects the
  dataset change while the naive strategy does not, and that replay wastes work.

### Added, Phase 8: command-line interface

- `continuum` CLI covering `init`, `runs`, `inspect`, `history`, `events`, `diff`, `validate`,
  `resume`, `checkpoint`, `verify`, `actions`, `show-contract`, `replay` and `benchmark`.
- **Built on `argparse` from the standard library, not `click`.** The moment you most need to
  inspect a broken run is the worst possible moment to discover your diagnostic tool cannot import
  its dependencies. The `cli` extra was removed from `pyproject.toml`; no extra is required.
- **Exit codes carry the verdict.** `continuum resume "$RUN" && ./start-agent.sh` must never launch
  an agent onto stale state, so only a verified-safe run exits 0. Distinct codes (`10` repair,
  `20` human, `30` unsafe, `2` not found, `3` corrupted, `4` not implemented) let automation react
  proportionately without parsing text. An unclassified mode falls through to `UNSAFE`, never `OK`.
- Read-only commands are genuinely read-only, asserted by a parametrised test that snapshots event
  count and version list around all nine of them.
- `--json` on every command for machine consumption; text and JSON are never mixed on one stream.
- `--env NAME=VERSION` declares the current environment. Omitting it yields `None`, which the
  validator treats as *unverified* rather than *unchanged*, not checking must not resemble
  checking and finding nothing wrong.
- `benchmark` exits `4` and states plainly that no numbers are published because none have been
  measured.
- 48 new tests (473 total), including real-subprocess invocation and a shell-pipeline test proving
  `&&` short-circuits on unsafe state.

### Fixed

- **`verify` and `actions` exited 0 for a run that does not exist.** An absent run has a trivially
  valid (empty) event chain and no recorded actions, so `continuum verify $TYPO && deploy` reported
  a clean bill of health for a name nobody had ever written to, precisely the failure the
  exit-code contract exists to prevent. All eight run-scoped commands now check existence first and
  report `NOT_FOUND` consistently. Found by driving the installed binary by hand; the test suite
  had not covered it.
- `replay` on a missing run reported "the log never recorded RUN_STARTED", diagnosing the wrong
  problem.
- `RunNotFound` and `CheckpointNotFound` inherit from `KeyError`, whose `__str__` applies `repr()`
  to the message, so users saw `error: "no such run: 'ghost'"`, quoted twice.
- CLI output was written to a block-buffered stdout while hints went to stderr, so when piped the
  hint could appear *before* the report it referred to. Output is now flushed at each emit.
- `render_diff` duplicated the field name for progress counters (`completed: completed: 1 → 50`).
- A weak test: `test_every_recovery_mode_maps_to_a_code` iterated only *known* modes, so it never
  reached the unmapped-mode fallback it claimed to protect. Mutation testing caught that defaulting
  the fallback to `OK` went undetected; the replacement exercises an unclassified mode directly.

### Added, Phase 7: recovery engine

- `RecoveryEngine` (`continuum.recovery.engine`) reducing three independent signals, validation
  statuses, action-ledger state and checkpoint integrity, to one `RecoveryMode`.
- **The most cautious applicable signal wins.** Each signal proposes a mode and the engine takes the
  maximum on an explicit severity ordering (`RESUME < REPAIR_AND_RESUME < REPLAN < WAIT <
  REQUEST_HUMAN < ROLLBACK < ABORT`). These signals genuinely co-occur, a run can have a stale
  dataset *and* an uncertain side effect, and returning whichever was noticed first would let the
  unsafe answer win roughly half the time.
- `plan_repairs` (`continuum.recovery.planner`) producing an ordered, deduplicated, deterministic
  repair plan. Reconciling an uncertain side effect always sorts first: nothing else is safe while
  the world may or may not have been modified. Dependencies are re-pinned before the evidence and
  findings derived from them, since repairing in the wrong order produces work that is stale on
  arrival.
- Components with no mapped repair escalate to human review rather than passing silently, so an
  unhandled case cannot be mistaken for a clean one.
- `RecoveryContract` (`continuum.recovery.contract`) naming exactly **one** next permitted action.
  Listing everything currently allowed would let an agent pick the convenient step and skip the
  reconciliation it was supposed to do first. Contracts are deterministic and sealed with an
  integrity hash, a contract editable between issue and enforcement would gate nothing.
- The engine is read-only: it computes and explains a decision without mutating the run, which is
  what makes assessment safe to perform against a live database.
- 49 new tests (424 total), including a precedence matrix and five mutation checks confirming the
  decision logic resists sabotage. 100% line coverage.

### Fixed

- `strict_unknown=False` was honoured by the validator but ignored by the planner, so unverifiable
  resources still demanded human review and the setting had no observable effect.
- Removed a dead `now` parameter from `StateValidator` that was accepted, typed as `object`, and
  never used.

### Removed

- Two unreachable branches in the engine's decision rule (`ABORT` on an empty run, and an
  empty-proposal fallback). `restore()` raises before the first can be reached and the second cannot
  fire; both were verified dead rather than left as untestable code.

### Added, Phase 6: action ledger and idempotency

- Idempotency keys (`continuum.actions.idempotency`) derived from action type plus canonically
  hashed arguments, so argument order never matters but a changed value always does. `scope`
  separates runs; `volatile` excludes fields like retry counters that would otherwise make every
  retry look like a new action. Nothing is excluded by default, collapsing two genuinely different
  operations into one would silently skip real work.
- `ActionLedger` (`continuum.actions.ledger`) implementing claim -> perform -> complete, stored as
  events so it inherits the log's ordering, durability and tamper-evidence. A repeat claim for a
  completed action returns the stored result and external id instead of performing it again.
- **`UnknownSideEffect` instead of a guess.** When a crash lands between the effect and its record,
  the ledger cannot tell whether it happened, and neither retrying nor skipping is safe by default.
  It raises and requires reconciliation. Every crash interleaving is enumerated in the module
  docstring.
- A timeout is treated as uncertainty, not absence: `fail(..., certain=False)` records `UNKNOWN`
  rather than `FAILED`, because a request that timed out may still have been processed.
- Reconciliation strategies (`continuum.actions.reconciliation`): `ProbeReconciler` (ask the
  external system, the only strategy producing evidence), `AssumeNotOccurredReconciler` (requires
  explicitly asserting `idempotent=True`), and `ManualReconciler` (escalates). A probe that raises
  is treated as "could not determine", never as evidence of absence. There is deliberately no
  `AssumeOccurred` strategy: assuming success without evidence silently drops work, and a dropped
  side effect is invisible.
- Per-action-type reconciler mapping, so a file upload can be retried while a payment escalates.
- 46 new tests (375 total), including three real-subprocess tests that crash after performing a
  side effect and assert the external system ends with exactly one record. 100% line coverage.

### Fixed

- `SQLiteStorage` now closes its connection on finalisation, so a dropped handle does not leak a
  file descriptor. Documented as a safety net, not a substitute for `close()`.

### Added, Phase 5: state validation

- Environment capture (`continuum.environment.snapshot`): pluggable `EnvironmentProvider` with
  `StaticProvider`, `FileProvider` (content hashes, so touching a file does not invalidate work),
  `ValueProvider` and `CallableProvider`. Providers never raise, a resource that cannot be
  inspected is recorded as `UNKNOWN_VERSION`, because an environment check that fails open defeats
  the purpose of checking.
- Environment diffing (`continuum.environment.diff`) distinguishing `UNCHANGED`, `CHANGED`, `ADDED`,
  `REMOVED` and `UNKNOWN`. `UNKNOWN` is not a softer `UNCHANGED`: an unverifiable resource is
  treated as breaking, so uncertainty degrades rather than resolves in the system's favour. Adding a
  resource is explicitly non-breaking; checksums outrank version labels as identity.
- `StateValidator` (`continuum.state.validator`) checking every component against the environment as
  it is *now*, and returning a `ValidationOutcome` whose `state` already carries the revised
  statuses so callers need not re-derive them.
- **Staleness propagation** along `dependency -> evidence -> finding -> decision`. A dataset moving
  v3 to v4 does not only invalidate the dependency; it invalidates the reasoning built on it.
  Marking only the dependency would leave an agent reasoning from conclusions it can no longer
  justify. State that did not depend on the change is left untouched.
- Approval expiry (by status and by timestamp), model-switch detection that never assumes switching
  is safe, and detection of state citing support it cannot produce.
- `strict_unknown` (default on) decides whether unverifiable resources block a clean resume.
- 52 new tests (329 total), 100% line coverage maintained.

### Fixed

- `SemanticState.dangling_evidence()` reported a false alarm for any decision citing a *finding*
  rather than raw evidence, which is legitimate provenance and occurs in every well-formed
  reasoning chain. Findings now count as citable support. False alarms are how real ones get
  ignored.

### Removed

- A dead branch in progress validation that re-checked a counter invariant the `Progress` model
  already enforces on construction and deserialization. Verified unreachable rather than left as
  untestable code; the invariant is tested at the model level.

### Added, Phase 4: checkpoint creation

- Checkpoint policies (`continuum.checkpoint.policy`): `ManualPolicy`, `IntervalPolicy`,
  `EventPolicy`, `SemanticPolicy`, `ContextPressurePolicy` and `HybridPolicy`, plus a
  `default_policy()` that checks explicit requests, side effects and meaning before falling back to
  time, so a checkpoint reports the real reason it was taken rather than "the timer went off".
  Policies are pure functions of an explicit `PolicyContext`, including the clock, which makes
  checkpoint timing testable instead of flaky.
- `SemanticPolicy` fires on meaning, not volume: structural changes (a decision recorded or
  invalidated, a dependency version change, an approval, a model switch) always checkpoint, while
  incremental progress only checkpoints on crossing a configurable stride.
- `CheckpointManager` (`continuum.checkpoint.manager`): evaluates policy, projects state, writes
  version then checkpoint then annotation, and restores. The write ordering is documented against
  each crash interleaving; no ordering can produce a checkpoint that claims to cover events it does
  not.
- `restore()` replays events recorded after the checkpoint onto it, so a crash *between* checkpoints
  does not discard the work in between. `replay=False` returns the checkpoint on its own terms for
  validators that must judge it before trusting anything newer.
- Bounded recovery context (`continuum.checkpoint.context`): renders the minimum sufficient briefing
 , goal, verified progress, stale state, items requiring review, valid decisions, pending work,
  findings ranked by confidence, dependencies. Sections drop from the least important end under a
  token budget, but goal, progress and stale state are never dropped: an agent that resumes without
  knowing what to distrust is worse than one that does not resume.
- Token counts are explicitly labelled heuristic estimates (character-based). CONTINUUM takes no
  tokenizer dependency, and no compression ratio is claimed until the benchmark measures one.
- 71 new tests (277 total), 100% line coverage maintained.

### Fixed

- A checkpoint's own `STATE_CHECKPOINTED` annotation was counted as unreplayed work, so every
  freshly-checkpointed run looked stale and restore replayed a no-op event each time. The manager
  now advances the cursor past its own annotation, with a fallback for the crash interleaving where
  the annotation was never written.

### Added, Phase 3: SQLite persistence

- `Storage` interface (`continuum.storage.base`) covering runs, events, state versions and
  checkpoints, with its guarantees and non-guarantees documented in the module itself: append-only
  events, atomic sequence allocation and durability on commit are promised; exactly-once,
  distribution and encryption at rest explicitly are not.
- `SQLiteStorage` (`continuum.storage.sqlite`): WAL journaling so readers never block the writer,
  `synchronous=FULL` so committed work survives power loss, enforced foreign keys, `IMMEDIATE`
  write transactions, and a `UNIQUE(run_id, sequence)` backstop that turns a write race into a
  `ConcurrentWriteError` instead of a silently forked chain.
- Optimistic concurrency via `expected_sequence`, letting a caller detect that a run moved on
  beneath it rather than blindly appending.
- `verify_events` re-audits a persisted chain directly from SQL, reporting `trusted_through` and
  flagging unreadable rows without raising.
- Integrity on read: corrupted runs, versions and checkpoints raise `CorruptedRecord` rather than
  returning untrustworthy state. Checkpoints are sealed with an integrity hash on write.
- `Run` model and sealed `StateCheckpoint` (`content`/`digest`/`sealed`/`verify`).
- `open_storage()` URL handling for `sqlite:///path`, bare paths and `:memory:`; PostgreSQL fails
  with a clear `NotImplementedError` instead of silently falling back to a local file.
- 65 new tests (206 total), including two OS processes racing on one database file and a hard
  `os._exit` mid-run, verified to resume with zero duplicated work.

### Fixed

- Event payloads are now validated as JSON-native at construction. A `datetime` in a payload hashed
  one way in memory and another way after being read back, which would have made a valid event fail
  reload, phantom corruption caused by storage, not by tampering.
- `sqlite://` URL parsing no longer strips the leading slash of an absolute path, which had caused
  the database to be created in the working directory instead of the requested location.

### Added, Phase 2: semantic state representation

- Deterministic projection (`continuum.state.semantic`): folds an event prefix into `SemanticState`.
  Guarantees reproducibility (no wall-clock dependence) and prefix-closure, so a run can be recovered
  up to the log's `trusted_through` boundary. Unknown event types are counted and reported rather
  than raising, keeping forward-written logs recoverable.
- `Provenance` and `Origin` on every state component: each item traces back to the event that
  produced it, and `reproducible` distinguishes re-derivable state from asserted or inferred state.
- Pluggable extraction (`continuum.state.extractor`): `StateExtractor` protocol,
  `DeterministicExtractor` (no model, no network), optional `LLMExtractor` that may only add
  components, never modify or delete recorded facts, tagging everything `Origin.LLM` and
  `REQUIRES_REVIEW`, and degrading to the deterministic result if the callable raises.
  `CompositeExtractor` chains extractors without double-applying events.
- Content-addressed version chain (`continuum.state.versioning`): linked, verifiable history that
  refuses to record semantically unchanged states.
- Semantic diff (`continuum.state.diff`): ID-based comparison that ignores reordering, separates
  `INVALIDATED` from `CHANGED`, produces deterministic output, and renders for the CLI.
- 11 new event types: findings, work, dependencies, approvals and model identity.
- `SemanticState` accessors used by validation and recovery, including `dangling_evidence()` for
  detecting state that cites support it cannot produce.
- 84 additional tests (141 total), 100% line coverage of `src/continuum`.

### Added, Phase 1: data models and event system

- Durable data model (`continuum.models`): semantic state tree (goal, plan, progress, decisions,
  findings, evidence, pending work, approvals, external dependencies, model state), action ledger
  records, environment snapshots, validation reports, recovery contracts, checkpoints and diffs.
- Status vocabularies as `StrEnum`: `StateStatus`, `ActionStatus`, `RunStatus`, `ApprovalStatus`,
  `RecoveryMode`, `RecoverySafety`, `Component`, `DiffKind`, `PlanStepStatus`.
- Append-only, hash-chained event log (`continuum.events`) with per-run sequencing, sealed events,
  chain reload validation and an integrity audit reporting `trusted_through` per run.
- Deterministic canonical hashing (`continuum.security.hashing`) with sorted keys, UTC-normalised
  timestamps, enum-by-value serialization, and explicit rejection of non-finite floats, sets and
  ambiguous mapping keys.
- Test suite: 57 tests covering model invariants, immutability, serialization determinism, chain
  linkage, tamper/deletion/fork detection and property-based version monotonicity.

### Notes

- No runtime, storage engine, validator, ledger logic, recovery engine or CLI yet.
- No benchmark results are claimed; the harness does not exist.
