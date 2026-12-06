"""Run the Phase 6 recovery-correctness scenario suite and emit a report.

Usage:
    uv run python benchmarks/run.py [--list] [--publish]

Writes ``benchmarks/out/report.json`` and ``benchmarks/out/report.md``. The run
is reproducible: scenarios build their own in-memory state, so the output can be
diffed across commits to watch recovery guarantees hold.

Also runs the fault-injection chaos suite (#397) and emits its report
via the shared emitter schema coordinated with #398 (horizon).

Continuum bench byte counts (issue #568, #293a):
- This runner now also drives ``continuum.benchmark`` (the crash-recovery
  harness) and records per scenario per strategy:
  checkpoint_bytes_written, bytes_read_at_resume, revalidation_calls,
  resume_tokens, replay_tokens_to_productive.
- Token counts are deterministic via ``continuum.checkpoint.context.estimate_tokens``
  (len // 4), no vendor tokenizer, zero new deps. The numbers in
  ``benchmarks/out/report.json`` are from real runs, not estimates, and the
  report contains a ``continuum_benchmark`` key alongside the existing
  ``benchmark, generated_at, summary, results`` envelope so parallel tracks do
  not collide on the emitter schema.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Ensure benchmarks is importable when run as `python benchmarks/run.py`
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from typing import Any

from continuum.benchmark import run_benchmark as run_continuum_benchmark
from continuum.benchmark.phase6 import run_benchmark, scenarios, write_report


def _mean_rate(results: Any, key: str) -> Any:
    """Mean of a suite-level rate over the results that actually report it.

    The fault-injection suite copies its suite-level rates onto every fault
    scenario's metrics, but the clean control scenario carries only its own
    false-positive rate, so dividing by ``len(results)`` would average the
    suite against a scenario that never measured it. Results without the key
    are skipped rather than counted as zero, which is what keeps the control
    out of the detection average. ``summary()`` does not carry these keys at
    all (#1060): the shared envelope counts outcomes only, so the rates have
    to be read off the results the way the horizon columns above are.
    """
    values = [r.metrics[key] for r in results if key in r.metrics]
    if not values:
        return 0
    return round(sum(values) / len(values), 3)


def _token_cost_table_lines(results: Any, total: int = 100) -> list[str]:
    """Aggregate four-strategy cost results into a markdown table (issue #297).

    Means are taken across the scenarios each strategy ran on, in the fixed
    ``FOUR_STRATEGIES`` order, so the published table is deterministic for a
    given ``total``: every field comes from the harness measurements (bytes
    persisted and read, revalidation calls, resume and replay token
    estimates), never from constants here.
    """
    from continuum.benchmark import FOUR_STRATEGIES

    by_method: dict[str, list[Any]] = {}
    for result in results:
        by_method.setdefault(result.method, []).append(result)

    def mean(method: str, field: str) -> float:
        values = [getattr(r, field) for r in by_method.get(method, [])]
        return round(sum(values) / len(values), 1) if values else 0.0

    lines = [
        f"Token/storage cost by strategy (issue #297, total={total} documents, mean across scenarios):",
        "",
        "| Strategy | checkpoint_bytes_written | bytes_read_at_resume | "
        "revalidation_calls | resume_tokens | replay_tokens_to_productive | "
        "duplicate_side_effects |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for method in FOUR_STRATEGIES:
        lines.append(
            f"| {method} | {mean(method, 'checkpoint_bytes_written'):.0f} "
            f"| {mean(method, 'bytes_read_at_resume'):.0f} "
            f"| {mean(method, 'revalidation_calls'):.1f} "
            f"| {mean(method, 'resume_tokens'):.0f} "
            f"| {mean(method, 'replay_tokens_to_productive'):.0f} "
            f"| {mean(method, 'duplicate_side_effects'):.1f} |"
        )
    return lines


def _bench_table_lines(
    horizon_report: Any,
    fault_report: Any | None = None,
    token_cost_lines: list[str] | None = None,
) -> list[str]:
    """Build the bench table body from real runner numbers (no invented numbers)."""
    # Build table from real numbers
    h_summary = horizon_report.summary()
    lines: list[str] = []
    lines.append(
        f"Generated: {horizon_report.generated_at.isoformat()}  "
        f"Horizon scenarios: {h_summary.get('total', 0)}  "
        f"Passed: {h_summary.get('passed', 0)}  Failed: {h_summary.get('failed', 0)}"
    )
    lines.append("")
    # Six metrics from horizon
    acc = 0.0
    unnec = 0.0
    prec = 0.0
    dup_side = 0
    dup_work = 0.0
    comp = 0.0
    if horizon_report.results:
        acc = round(
            sum(r.metrics.get("accuracy", 0) for r in horizon_report.results)
            / len(horizon_report.results),
            3,
        )
        unnec = round(
            sum(
                r.metrics.get("unnecessary_human_escalation_rate", 0)
                for r in horizon_report.results
            )
            / len(horizon_report.results),
            3,
        )
        prec = round(
            sum(r.metrics.get("repair_precision", 0) for r in horizon_report.results)
            / len(horizon_report.results),
            3,
        )
        dup_side = sum(r.metrics.get("duplicate_side_effects", 0) for r in horizon_report.results)
        dup_work = round(
            sum(r.metrics.get("duplicate_work", 0) for r in horizon_report.results)
            / len(horizon_report.results),
            3,
        )
        comp = round(
            sum(r.metrics.get("compression_ratio", 0) for r in horizon_report.results)
            / len(horizon_report.results),
            3,
        )
    lines.append(
        f"Accuracy: {acc}  Unnecessary escalation: {unnec}  Repair precision: {prec}  Duplicate side effects: {dup_side}  Duplicate work: {dup_work}  Compression: {comp}"
    )
    # The duplicate counts are only meaningful as measurements when the probe
    # that produces them is visible: ``avoided`` is how many post-reconstruction
    # re-attempts the ledger refused, and it is positive in every healthy run.
    # Publishing it next to the zeros is what separates a measurement from a
    # hardcoded constant (#1572).
    avoided = sum(r.metrics.get("duplicate_work_avoided", 0) for r in horizon_report.results)
    performed = sum(r.metrics.get("side_effects_performed", 0) for r in horizon_report.results)
    lines.append("")
    lines.append(
        f"Side effects performed: {performed}  Duplicate re-attempts refused by the ledger: {avoided}"
    )
    lines.append("")
    lines.append("| Scenario | Cycles | Years | Correct | Actual | Accuracy |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for r in horizon_report.results:
        cycles = r.metrics.get("reconstruction_cycles", "")
        years = r.metrics.get("years_elapsed", "")
        correct = r.metrics.get("correct_mode", "")
        actual = r.metrics.get("actual_mode", "")
        a = r.metrics.get("accuracy", "")
        lines.append(f"| {r.scenario} | {cycles} | {years} | {correct} | {actual} | {a} |")
    if fault_report is not None:
        lines.append("")
        lines.append(
            f"Fault-injection: {len(fault_report.results)} scenarios, "
            f"detection {_mean_rate(fault_report.results, 'detection_rate')}, "
            f"unsafe {_mean_rate(fault_report.results, 'unsafe_resume_rate')}"
        )
    if token_cost_lines:
        lines.append("")
        lines.extend(token_cost_lines)
    return lines


def _swap_bench_section(path: Path, heading: str, body: list[str]) -> bool:
    """Swap the marked bench block in path, appending it when markers are absent."""
    lines = ["<!-- BENCH:START -->", heading, "", *body, "<!-- BENCH:END -->"]
    table = "\n".join(lines)
    text = path.read_text(encoding="utf-8")
    if "<!-- BENCH:START -->" in text and "<!-- BENCH:END -->" in text:
        import re

        new_text = re.sub(r"<!-- BENCH:START -->.*<!-- BENCH:END -->", table, text, flags=re.DOTALL)
        path.write_text(new_text, encoding="utf-8")
        return True
    path.write_text(text.rstrip("\n") + "\n\n" + table + "\n", encoding="utf-8")
    return True


def _regenerate_readme_bench(
    horizon_report: Any,
    fault_report: Any | None = None,
    token_cost_lines: list[str] | None = None,
) -> None:
    """Regenerate README bench section from real runner numbers (no invented numbers).

    Looks for markers <!-- BENCH:START --> and <!-- BENCH:END --> in README.md
    and replaces the content between them with a table derived from the
    horizon and fault-injection reports. If markers are missing, skips update
    to avoid duplicate table appends (issue #776).
    """
    readme = Path(__file__).resolve().parent.parent / "README.md"
    if not readme.exists():
        return
    text = readme.read_text(encoding="utf-8")
    if "<!-- BENCH:START -->" not in text or "<!-- BENCH:END -->" not in text:
        # Require markers in README.md instead of appending duplicate sections (issue #776)
        return
    body = _bench_table_lines(horizon_report, fault_report, token_cost_lines)
    _swap_bench_section(
        readme, "### Horizon-scale benchmark (real runs, no invented numbers)", body
    )


def _regenerate_bench_md(
    horizon_report: Any,
    fault_report: Any | None = None,
    token_cost_lines: list[str] | None = None,
) -> None:
    """Refresh the latest-results block in references/bench.md (nightly publish)."""
    bench_md = Path(__file__).resolve().parent.parent / "references" / "bench.md"
    if not bench_md.exists():
        return
    body = _bench_table_lines(horizon_report, fault_report, token_cost_lines)
    _swap_bench_section(
        bench_md, "### Latest nightly results (real runs, no invented numbers)", body
    )


def _append_continuum_bench(out_dir: str | Path) -> None:
    """Run CONTINUUM-Bench and merge its byte counts into report.json.

    The harness records per scenario per strategy: checkpoint_bytes_written,
    bytes_read_at_resume, revalidation_calls, resume_tokens,
    replay_tokens_to_productive. All counts are from real storage and
    deterministic tokenizer runs, not estimates. The merged report keeps the
    existing envelope (benchmark, generated_at, summary, results) and adds a
    sibling key ``continuum_benchmark`` so the shared emitter schema stays
    compatible with parallel tracks (#397/#398).
    """
    import json

    try:
        results = run_continuum_benchmark(total=100)
    except Exception as exc:  # noqa: BLE001 - bench must not break the suite
        print(f"continuum bench failed: {exc}")
        return
    bench_payload = [r.as_dict() for r in results]
    report_path = Path(out_dir) / "report.json"
    if not report_path.exists():
        # No phase6 report yet, write a minimal envelope
        envelope: dict[str, object] = {
            "benchmark": "continuum-bench",
            "generated_at": results[0].__dict__.get("generated_at", "") if results else "",
            "summary": {"total": len(results)},
            "results": bench_payload,
            "continuum_benchmark": bench_payload,
        }
        report_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        print(f"continuum bench: {len(results)} results written to {report_path}")
        return
    try:
        data = json.loads(report_path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    # Preserve existing envelope, add continuum_benchmark
    if isinstance(data, dict):
        # report.json from phase6 is {generated_at, results} without benchmark key
        # Wrap it into the shared envelope if needed
        if "benchmark" not in data and "generated_at" in data:
            data = {
                "benchmark": "phase6",
                "generated_at": data.get("generated_at"),
                "summary": {
                    "total": len(data.get("results", [])),
                    "passed": sum(1 for r in data.get("results", []) if r.get("passed")),
                    "failed": sum(1 for r in data.get("results", []) if not r.get("passed")),
                },
                "results": data.get("results", []),
                **{k: v for k, v in data.items() if k not in ("generated_at", "results")},
            }
        data["continuum_benchmark"] = bench_payload
        # Also surface a small summary for quick inspection
        data["continuum_summary"] = {
            "total": len(bench_payload),
            "strategies": sorted({r["method"] for r in bench_payload}),
            "scenarios": sorted({r["scenario"] for r in bench_payload}),
        }
        report_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"continuum bench: {len(results)} results merged into {report_path}")
    else:
        print("continuum bench: unexpected report shape, skipping merge")


_SUITES: dict[str, str] = {
    "phase6": "recovery-correctness scenarios -> benchmarks/out/report.{json,md}",
    "continuum-bench": "crash-recovery byte counts -> merged into benchmarks/out/report.json",
    "latency-matrix": (
        "recovery latency SLO grid (#766) -> benchmarks/out/latency_matrix_report.{json,md}; "
        "compares medians against benchmarks/latency_matrix/baseline.json"
    ),
    "fault-injection": "chaos suite (#397) -> benchmarks/out/fault_injection_report.{json,md}",
    "horizon": (
        "horizon-scale suite (#398) -> benchmarks/out/horizon_report.{json,md}; "
        "also regenerates the README bench table"
    ),
}


def build_parser() -> argparse.ArgumentParser:
    """Build the ``benchmarks/run.py`` argument parser.

    Only ``--help`` and ``--list`` are recognised; anything else fails with
    exit code 2 (argparse convention, matching ``src/continuum/cli/main.py``)
    instead of silently launching the full multi-minute suite (issue #682).
    """
    parser = argparse.ArgumentParser(
        prog="python benchmarks/run.py",
        description=(
            "Run the full benchmark suite: Phase 6 recovery-correctness scenarios, "
            "the CONTINUUM crash-recovery byte-count bench, the fault-injection "
            "chaos suite, and the horizon-scale suite. Takes minutes and writes "
            "reports under benchmarks/out/."
        ),
        epilog="With no arguments, runs every suite in order and writes all reports.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="print the suites this runner executes and where each report lands, then exit.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help=(
            "also refresh the latest-results block in references/bench.md "
            "(used by the nightly publish CI; local runs leave it alone)."
        ),
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.list:
        for name, what in _SUITES.items():
            print(f"{name}: {what}")
        return

    report = run_benchmark(scenarios.ALL_SCENARIOS)
    out_dir = os.path.join(os.path.dirname(__file__), "out")
    os.makedirs(out_dir, exist_ok=True)
    json_path, md_path = write_report(report, os.path.join(out_dir, "report"))
    summary = report.summary()
    print(
        f"scenarios: {summary['total']}  passed: {summary['passed']}  failed: {summary['failed']}"
    )
    print(f"json: {json_path}")
    print(f"md:   {md_path}")
    # Append continuum byte-count bench (issue #568) without breaking the suite
    _append_continuum_bench(out_dir)

    # Recovery latency-regression matrix (#766): assess latency across a
    # deterministic grid, compared against the committed baseline. Guarded like
    # the suites below so an observational measurement can never break the run.
    try:
        from benchmarks.latency_matrix import emitter as latency_emitter
        from benchmarks.latency_matrix import runner as latency_runner

        latency_report = latency_runner.run_matrix()
        latency_json, latency_md = latency_emitter.emit_report(
            latency_report, os.path.join(out_dir, "latency_matrix_report")
        )
        latency_emitter.print_summary(latency_report)
        print(f"latency json: {latency_json}")
        print(f"latency md:   {latency_md}")
        if latency_report.regressions:
            print(
                f"latency-matrix: {len(latency_report.regressions)} regression(s) "
                "against the committed baseline"
            )
    except Exception as exc:  # noqa: BLE001 - don't let the matrix break the suite
        print(f"latency-matrix benchmark failed: {exc}")

    # Fault-injection chaos suite (#397), shares the emitter schema with #398
    try:
        from benchmarks.fault_injection.emitter import emit_fault_injection_report
        from benchmarks.fault_injection.runner import run_benchmark_suite

        fault_report = run_benchmark_suite()
        fault_json, fault_md = emit_fault_injection_report(
            fault_report, os.path.join(out_dir, "fault_injection_report")
        )
        fault_summary = fault_report.summary()
        print(
            f"fault-injection: {fault_summary['total']} passed={fault_summary['passed']} failed={fault_summary['failed']}"
        )
        print(f"fault json: {fault_json}")
        print(f"fault md:   {fault_md}")
    except Exception as exc:  # noqa: BLE001 - don't let fault suite break phase6
        print(f"fault-injection benchmark failed: {exc}")
        fault_report = None

    # Horizon-scale suite (#398), years of simulated time, judge-scored
    try:
        from benchmarks.horizon.emitter import emit_horizon_report
        from benchmarks.horizon.runner import run_horizon_suite

        horizon_report = run_horizon_suite()
        horizon_json, horizon_md = emit_horizon_report(
            horizon_report, os.path.join(out_dir, "horizon_report")
        )
        horizon_summary = horizon_report.summary()
        print(
            f"horizon: {horizon_summary['total']} passed={horizon_summary['passed']} failed={horizon_summary['failed']}"
        )
        print(f"horizon json: {horizon_json}")
        print(f"horizon md:   {horizon_md}")
        # Token/storage cost table (issue #297): measured with the same
        # harness and total as the continuum byte-count bench above. Guarded
        # like the other suites so a cost-table failure never blocks publish.
        token_cost_lines: list[str] | None = None
        try:
            from continuum.benchmark import run_four_strategies_benchmark

            token_results = run_four_strategies_benchmark(total=100)
            token_cost_lines = _token_cost_table_lines(token_results, total=100)
            print("token-cost: four-strategy cost table measured")
        except Exception as exc:  # noqa: BLE001 - don't let cost table break publish
            print(f"token-cost table failed: {exc}")
        # Regenerate README bench section from real numbers (no invented numbers)
        _regenerate_readme_bench(
            horizon_report,
            fault_report if "fault_report" in locals() else None,
            token_cost_lines,
        )
        if args.publish:
            _regenerate_bench_md(
                horizon_report,
                fault_report if "fault_report" in locals() else None,
                token_cost_lines,
            )
    except Exception as exc:  # noqa: BLE001 - don't let horizon break phase6
        print(f"horizon benchmark failed: {exc}")
        import traceback

        traceback.print_exc()


if __name__ == "__main__":
    main()
