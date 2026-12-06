"""Token/storage cost table aggregation (issue #297).

The four-strategy harness already records byte counts, revalidation calls,
and resume/replay token estimates per (scenario, method). These tests pin
the publication layer in benchmarks/run.py: the aggregated table lists the
four strategies in fixed order with the measured fields, aggregation is a
plain mean across scenarios, and the composed lines are deterministic.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from continuum.benchmark import FOUR_STRATEGIES, MethodResult, run_four_strategies_benchmark

_RUN_PY = Path(__file__).resolve().parent.parent / "benchmarks" / "run.py"
_spec = importlib.util.spec_from_file_location("bench_run_token_cost", _RUN_PY)
assert _spec is not None and _spec.loader is not None
bench_run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench_run)


def _result(method: str, scenario: str, **overrides: object) -> MethodResult:
    fields: dict[str, object] = {
        "method": method,
        "scenario": scenario,
        "documents_total": 50,
        "documents_processed_unique": 50,
        "duplicate_work_ratio": 0.0,
        "side_effects_created": 1,
        "duplicate_side_effects": 0,
        "detected_stale": False,
        "context_tokens": 100,
        "full_log_tokens": 1000,
        "compression_ratio": 10.0,
        "elapsed_seconds": 0.1,
        "checkpoint_bytes_written": 200,
        "bytes_read_at_resume": 300,
        "revalidation_calls": 1,
        "resume_tokens": 150,
        "replay_tokens_to_productive": 150,
    }
    fields.update(overrides)
    return MethodResult(**fields)  # type: ignore[arg-type]


def test_token_cost_table_lists_four_strategies_in_order() -> None:
    results = [_result(method, "process_crash") for method in FOUR_STRATEGIES]
    lines = bench_run._token_cost_table_lines(results, total=50)
    header = next(line for line in lines if line.startswith("| Strategy"))
    for field in (
        "checkpoint_bytes_written",
        "bytes_read_at_resume",
        "revalidation_calls",
        "resume_tokens",
        "replay_tokens_to_productive",
        "duplicate_side_effects",
    ):
        assert field in header
    rows = [line for line in lines if line.startswith("| ") and "---" not in line]
    assert [row.split("|")[1].strip() for row in rows[1:]] == list(FOUR_STRATEGIES)


def test_token_cost_table_aggregates_means_across_scenarios() -> None:
    results = [
        _result("raw_conversation_dump", "process_crash", resume_tokens=100),
        _result("raw_conversation_dump", "early_crash", resume_tokens=300),
    ]
    lines = bench_run._token_cost_table_lines(results, total=50)
    raw_row = next(line for line in lines if line.startswith("| raw_conversation_dump"))
    cells = [cell.strip() for cell in raw_row.split("|")[1:-1]]
    # strategy, written, read, revalidation, resume, replay, dup side effects
    assert cells[4] == "200"
    # Strategies with no results render zeroes rather than vanishing.
    langgraph_row = next(
        line for line in lines if line.startswith("| langgraph_full_state_snapshot")
    )
    assert "| 0 |" in langgraph_row


def test_four_strategies_cost_relationships_hold_on_identical_scenarios() -> None:
    results = run_four_strategies_benchmark(total=30)
    by_method: dict[str, list[MethodResult]] = {}
    for result in results:
        by_method.setdefault(result.method, []).append(result)
    assert set(by_method) == set(FOUR_STRATEGIES)

    def mean(method: str, field: str) -> float:
        values = [getattr(r, field) for r in by_method[method]]
        return sum(values) / len(values)

    # Raw replay pays to re-read the whole run; semantic resume does not.
    assert mean("continuum_semantic_checkpoint", "resume_tokens") < mean(
        "raw_conversation_dump", "resume_tokens"
    )
    # Only the semantic strategies revalidate at resume.
    assert mean("continuum_semantic_checkpoint", "revalidation_calls") >= 1.0
    assert mean("langgraph_full_state_snapshot", "revalidation_calls") == 0.0
    # Semantic strategies duplicate no side effects; raw replay repeats work.
    assert mean("continuum_semantic_checkpoint", "duplicate_side_effects") == 0.0
    assert mean("raw_conversation_dump", "duplicate_side_effects") >= 1.0
    # Every strategy that writes an artifact reports a positive size for it.
    assert mean("continuum_semantic_checkpoint", "checkpoint_bytes_written") > 0
    assert mean("langgraph_full_state_snapshot", "checkpoint_bytes_written") > 0
