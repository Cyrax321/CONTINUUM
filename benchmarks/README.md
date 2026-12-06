# Unscripted autonomous agent test (issue #6)

This directory holds a reproducible harness for issue #6: an *unscripted* run of
an independent LLM agent (Claude Code, the same CLI already wired to this project
via `.mcp.json`) against the `continuum-mcp` server, with no step-by-step
instructions. We record the tool-call sequence so we can verify the agent
autonomously checkpoints, validates, and resumes.

## Run it

```bash
export ANTHROPIC_API_KEY=sk-...      # required; the agent needs a real LLM
bash benchmarks/unscripted_resume.sh
```

The script:

1. Creates a fresh `continuum.db` and an MCP-connected Claude Code session.
2. Phase 1: hands the agent `task.md` (a goal, not a script) and lets it drive
   the `continuum_*` MCP tools however it sees fit.
3. Phase 2: opens a *fresh* session on the same `RUN_ID` and asks it to resume,
   checking whether it calls `continuum_resume` before acting.
4. Records both the agent's tool calls (`run1.stream.jsonl`, `run2.stream.jsonl`)
   and CONTINUUM's own view of what happened (`agent_trail.txt`, captured from
   the event log, which is the ground-truth record).

The deliverable for #6 is the captured sequence plus the deviations noted in the
issue, not a passing unit test.

## Hook-path speedup micro-benchmark

`speedup_demo.py` measures checkpoint/ledger machinery cost with no LLM: five
per-section sync checkpoints versus one async checkpoint at the end, then prints
the wall-clock ratio.

```bash
PYTHONPATH=src python benchmarks/speedup_demo.py
```

## Scripted suites via `run.py`

The phase-6, byte-count, fault-injection, and horizon suites run scripted
(no LLM, no API key) through one runner. With no arguments it executes every
suite in order and writes all reports under `benchmarks/out/`; `--list`
prints the suites and their report paths without running anything:

```bash
PYTHONPATH=src python benchmarks/run.py --list
PYTHONPATH=src python benchmarks/run.py
```

| Suite | What it runs | Report lands in |
|:--|:--|:--|
| `phase6` | Recovery-correctness scenarios | `benchmarks/out/report.{json,md}` |
| `continuum-bench` | Crash-recovery byte counts | Merged into `benchmarks/out/report.json` |
| `fault-injection` | Chaos suite (#397) | `benchmarks/out/fault_injection_report.{json,md}` |
| `horizon` | Horizon-scale suite (#398) | `benchmarks/out/horizon_report.{json,md}`; also regenerates the README bench table |

The full run takes minutes. The horizon suite's numbers feed the bench
table in the top-level README (marked `BENCH:START`/`BENCH:END` there).
Pass `--publish` to also refresh the latest-results block in
`references/bench.md`; plain runs leave that file alone. The nightly publish
CI (`.github/workflows/bench-nightly.yml`) runs with `--publish` and commits
both files when the numbers move.

## Recovery-correctness grader: scenario format and scorecard (issue #293)

The fault-injection and horizon suites form one grader with a single shared
report envelope. This section is the format contract for anyone scoring a
framework with it.

### Scenario format (schema_version 1)

A scenario is a named, deterministic fault schedule plus a ground-truth
expectation. The five shipped crash scenarios are `ScenarioSpec` entries in
`continuum.benchmark.SCENARIOS` (`name`, `crash_frac`, `side_frac`,
`interrupted`, `env_change`): process crash, dataset change mid-run,
unknown side effect, partial completion, and early crash. The
fault-injection suite adds its fault scenarios under
`benchmarks/fault_injection/` and the horizon suite its years-scale
scenarios under `benchmarks/horizon/`, each labeling the correct recovery
mode at construction time (see `benchmarks/horizon/judge.py`).

Every run emits the shared envelope (module docstrings in
`benchmarks/fault_injection/emitter.py` and `benchmarks/horizon/emitter.py`
define it):

```json
{
  "benchmark": "fault-injection | horizon",
  "schema_version": 1,
  "generated_at": "ISO-8601",
  "summary": { "total": 0, "passed": 0, "failed": 0 },
  "results": [
    { "scenario": "...", "outcome": "pass|fail|escalated|degraded",
      "passed": true, "attempts": 0, "elapsed_ms": 0.0,
      "notes": [], "metrics": {} }
  ]
}
```

`schema_version` bumps only when envelope keys are removed or change
meaning; additive summary metrics do not bump it. The same envelope is
rendered to Markdown by both emitters, so the JSON and Markdown scorecards
always describe the same run.

### Scorecard metrics and formulas

Summary metrics are computed by the emitters from per-scenario results
(computed by the runners from storage and ledger state, never invented):

| Metric | Formula |
|:--|:--|
| accuracy | mean over scenarios of `1.0` when the actual mode equals the labeled correct mode, else `0.0` |
| unnecessary_escalation_rate | mean of the judge flag: actual mode is `request_human`/`abort` while the correct mode is `resume`/`repair` |
| repair_precision | mean of the judge repair flag: for repair scenarios, whether the actual mode demanded repair |
| duplicate_side_effects | sum over scenarios of side effects recorded in the out-of-band effects log or ledger after recovery |
| duplicate_work | mean over scenarios of previously completed work repeated after recovery, as a ratio |
| compression_ratio | full log tokens divided by resume briefing tokens (`estimate_tokens`, `len // 4`) |
| detection_rate / unsafe_resume_rate | mean over the scenarios that reported the rate (fault-injection suite) |

### Scoring your framework

1. Implement the driver protocol in `continuum.benchmark.baselines`
   (`Baseline`: a `name` plus `run(storage, run_id) -> dict[str, str]`).
   CONTINUUM itself and the naive baselines (raw conversation dump, naive
   retry) are the reference drivers.
2. Verification is out of band: the grader reads side effects from the
   effects log and the ledger, and verdicts from the sealed recovery
   contract. Agent self-report is never trusted as a metric source.
3. Run the suite through `benchmarks/run.py` (or call the suite runner and
   its emitter directly) and submit the emitted JSON and Markdown reports
   with your driver in a pull request. The nightly CI regenerates the
   published tables from the committed suites.
