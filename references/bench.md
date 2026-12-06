## CONTINUUM-Bench

A recovery benchmark for long-running agents under controlled failures. The
minimal harness now ships: `continuum benchmark` runs real scenarios against the
actual library (storage, checkpointing, validation, action ledger, recovery)
with an in-process simulated agent. Nothing is mocked and no result is invented.

### Status

Implemented (minimal harness):

- Module: `src/continuum/benchmark/__init__.py`
- Command: `continuum benchmark [--total N] [--json]` (default total 200)
- Tests: `tests/test_benchmark.py` asserts that continuum resumes with 0
  duplicate work, detects the dataset change, and that full replay wastes work

Remaining Phase 12 goals (see STATUS.md):

- Expand from the 5 shipped scenarios to the full scenario suite below.
- Publish baselines from real agent runs, not just the simulated harness.
- Add a dashboard view of results.

### Implemented scenarios

| Scenario             | What breaks                                       |
|:---------------------|:--------------------------------------------------|
| process_crash        | The agent dies mid-run; measures duplicate work   |
| dataset_change       | The environment version changes while the agent is down |
| unknown_side_effect  | An external side effect is interrupted mid-flight |
| partial_completion   | Task mostly finished before the crash (late crash) |
| early_crash          | Agent crashes almost immediately; full replay wastes the most work |

### Implemented methods (baselines)

- `continuum`        - semantic checkpoint + environment revalidation + ledger
- `replay`           - full transcript replay from scratch (the waste case)
- `naive_checkpoint` - resume from the saved progress count, no validation

The four-strategy durability-cost comparison (issue #297) runs the same five
scenarios through `raw_conversation_dump`, `langgraph_full_state_snapshot`,
`continuum_semantic_checkpoint`, and `semantic_plus_compaction` (see
"Token and storage cost of durability" below).

### Metrics

| Metric                       | Definition                                     |
|:-----------------------------|:-----------------------------------------------|
| duplicate_work_ratio         | Previously completed work repeated after recovery |
| duplicate_side_effects       | External actions accidentally repeated          |
| detected_stale               | Whether the method noticed the environment changed |
| context_tokens               | Size of the briefing the agent needs to resume |
| compression_ratio            | full log tokens / resume briefing tokens       |
| elapsed_seconds              | Time to run the (scenario, method) measurement |
| checkpoint_bytes_written     | Bytes persisted for the checkpoint or snapshot |
| bytes_read_at_resume         | Bytes read back at recovery time               |
| revalidation_calls           | Environment revalidation calls made at resume  |
| resume_tokens                | Estimated tokens the resumed agent needs first |
| replay_tokens_to_productive  | Estimated tokens replayed before productive work |

The core `continuum benchmark` harness emits the first six metrics. The
four-strategy harness additionally emits the byte and token cost fields
(issue #297). The original Phase 12 issue (#9) asked for a broader measurement
contract; coverage is still partial. Remaining measurements such as recovery
latency and validation accuracy are tracked under the remaining Phase 12
goals and are not yet emitted by either harness as published series.

### Target scenario suite (remaining not yet implemented)

The original spec called for ten controlled-failure scenarios. Five are now
shipped (see Implemented scenarios above: `process_crash`, `dataset_change`,
`unknown_side_effect`, `partial_completion`, `early_crash`). The remaining
seven are:

| Scenario             | Description                           |
|:---------------------|:--------------------------------------|
| Context compaction   | Context window overflow               |
| Tool failure         | External tool becomes unavailable     |
| API timeout          | Session expires mid-task              |
| File modification    | Working files modified externally     |
| Permission change    | Access revoked during execution       |
| Model switch         | LLM provider changes mid-task        |
| Stale decision       | Previously valid decision invalidated |

### Sample results

From `continuum benchmark --total 30` (illustrative, not the published baseline):

    scenario           method              dup_work  dup_side  stale  ctx_tok  compress
    process_crash      continuum              0.000         0  False       57     14.16
    process_crash      replay                 0.500         1  False      778       1.0
    process_crash      naive_checkpoint       0.000         0  False        4      None
    dataset_change     continuum              0.000         0   True       57     14.16
    dataset_change     replay                 0.500         1  False      778       1.0
    dataset_change     naive_checkpoint       0.000         0  False        4      None
    unknown_side_effect continuum              0.000         0  False       57     13.86
    unknown_side_effect replay                 0.233         1  False      516       1.0
    unknown_side_effect naive_checkpoint       0.000         0  False        3      None
    partial_completion continuum              0.000         0  False       57     14.16
    partial_completion replay                 0.800         1  False      778       1.0
    partial_completion naive_checkpoint       0.000         0  False        4      None
    early_crash       continuum              0.000         0  False       57     14.16
    early_crash       replay                 0.200         1  False      778       1.0
    early_crash       naive_checkpoint       0.000         0  False        4      None

Reading: continuum resumes with no duplicate work and exactly one side effect,
and is the only method that detects the dataset change. Full replay reprocesses
everything (wasteful but ends correct). Naive checkpoint is efficient but blind.
Full-replay waste also scales with crash timing: `early_crash` replays the least
and `partial_completion` the most, while continuum stays at zero duplicate work
in every scenario.

### Token and storage cost of durability (issue #297)

Methodology: `run_four_strategies_benchmark(total=N)` runs the same five
scenarios (process crash, dataset change, unknown side effect, partial
completion, early crash) through four strategies on identical inputs, then
averages each cost field across scenarios. Byte counts are real persisted
artifact sizes (canonical checkpoint JSON, snapshot JSON, or summed event
payload bytes). Token counts are estimates from the deterministic
`estimate_tokens` heuristic (`len(text) // 4`, no vendor tokenizer), the same
heuristic the context budget uses, so the numbers are stable across runs and
machines. `revalidation_calls` counts environment revalidation passes made
during resume. Duplicate side effects are counted from the effects log the
harness writes outside the agent. Reproduce with
`python -c "from continuum.benchmark import run_four_strategies_benchmark; print(run_four_strategies_benchmark(total=100))"`.
The nightly publish (`benchmarks/run.py --publish`, bench-nightly workflow)
regenerates this table inside the "Latest nightly results" block below;
the snapshot committed here was measured at total=100 on 2026-12-05.

| Strategy | checkpoint_bytes_written | bytes_read_at_resume | revalidation_calls | resume_tokens | replay_tokens_to_productive | duplicate_side_effects |
| --- | --- | --- | --- | --- | --- | --- |
| raw_conversation_dump | 0 | 2521 | 0.0 | 1544 | 1544 | 1.0 |
| langgraph_full_state_snapshot | 1088 | 1088 | 0.0 | 637 | 637 | 0.2 |
| continuum_semantic_checkpoint | 2244 | 2466 | 1.0 | 148 | 148 | 0.0 |
| semantic_plus_compaction | 2244 | 2525 | 1.0 | 148 | 148 | 0.0 |

Reading the crossover (same harness at total=50 and total=200): the semantic
checkpoint stays flat at about 2.25 KB written while the run grows fourfold,
because the checkpoint body records validated state and progress, not the
event stream. Raw dump resume tokens grow with the run (1,035 at total=50,
1,544 at total=100, 2,587 at total=200) and it repeats the interrupted side
effect in every scenario (mean 1.0). The full-state snapshot writes the
fewest bytes at small totals (703 bytes at total=50) but its resume tokens
grow with the run (382, 637, then 1,149) and it never revalidates, so it
misses the dataset change and duplicates the interrupted side effect in the
unknown-side-effect scenario (mean 0.2). The semantic strategies pay one
revalidation call and the largest single write, then resume on a flat
~148 estimated tokens with zero duplicate side effects at every total.
Compaction does not change resume tokens; it shrinks the live log the next
snapshot or replay must read (full-log tokens 1,063 down to 324 at total=50,
2,138 down to 923 at total=200). Writing cost and resume cost therefore
cross over in opposite directions: snapshot-cheap strategies are expensive
to resume from and blind to staleness, while the semantic checkpoint is
expensive to write once and cheap and safe to resume from repeatedly.
Caveat: harness payloads are small synthetic documents. The crossover shape
(flat semantic resume cost, linear replay cost) is the claim; absolute byte
counts scale with real payload sizes and should be re-measured per workload.

<!-- BENCH:START -->
### Latest nightly results (real runs, no invented numbers)

Generated: 2026-10-08T18:27:24.485759  Horizon scenarios: 5  Passed: 4  Failed: 1

Accuracy: 0.8  Unnecessary escalation: 0.2  Repair precision: 0.8  Duplicate side effects: 0  Duplicate work: 0.0  Compression: 0.26

Side effects performed: 630  Duplicate re-attempts refused by the ledger: 79

| Scenario | Cycles | Years | Correct | Actual | Accuracy |
| --- | --- | --- | --- | --- | --- |
| horizon_steady_progress_year | 141 | 2.3 | resume | resume | 1.0 |
| horizon_quarterly_drift_year | 141 | 2.3 | repair | request_human | 0.0 |
| horizon_budget_exhaustion_year | 141 | 2.3 | request_human | request_human | 1.0 |
| horizon_compaction_stress_year | 177 | 2.87 | resume | resume | 1.0 |
| horizon_abort_condition_year | 141 | 2.3 | abort | abort | 1.0 |

Fault-injection: 7 scenarios, detection 1.0, unsafe 0.0
<!-- BENCH:END -->
