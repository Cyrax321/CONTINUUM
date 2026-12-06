"""Tests for the good-first-issue generator (contributor funnel)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "gen_good_first_issues.py"
_spec = importlib.util.spec_from_file_location("gen_good_first_issues", _SCRIPT)
assert _spec is not None and _spec.loader is not None
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

_SOURCE = """
def alpha(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    return "pos"


def beta(items):
    total = 0
    for item in items:
        if item:
            total += item
    return total
"""


def _write_source(tmp_path: Path) -> Path:
    src = tmp_path / "src" / "demo.py"
    src.parent.mkdir(parents=True)
    src.write_text(_SOURCE.lstrip(), encoding="utf-8")
    return src


def _coverage(missing: list[int]) -> dict:
    return {
        "files": {
            "src/demo.py": {
                "missing_lines": missing,
                "summary": {"percent_covered": 42.0},
            }
        }
    }


def test_candidates_group_missing_lines_by_function(tmp_path: Path) -> None:
    _write_source(tmp_path)
    # alpha spans lines 1-6 in the dedented source, beta lines 9-14.
    candidates = gen.candidates_from_coverage(_coverage([2, 3, 5, 6, 11, 12, 13]), tmp_path)
    by_name = {c["function"]: c for c in candidates}
    assert by_name["alpha"]["missing_count"] == 4
    assert by_name["beta"]["missing_count"] == 3


def test_candidates_skip_files_below_min_missing(tmp_path: Path) -> None:
    _write_source(tmp_path)
    assert gen.candidates_from_coverage(_coverage([3]), tmp_path, min_missing=5) == []


def test_draft_title_and_body_name_file_function_and_command() -> None:
    candidate = {
        "path": "src/continuum/recovery/engine.py",
        "module": "engine",
        "function": "RecoveryEngine.assess",
        "short_name": "assess",
        "missing_lines": [10, 11, 12, 20],
        "missing_count": 4,
        "percent": 91.1,
    }
    title = gen.draft_title(candidate)
    assert title.startswith("[good first issue] tests: cover assess arms in engine.py")
    body = gen.draft_body(candidate, test_target="tests/test_recovery_engine.py")
    assert "10-12, 20" in body
    assert "python -m pytest tests/test_recovery_engine.py" in body
    assert "Tests only" in body


def test_is_duplicate_matches_existing_title_by_file_and_function() -> None:
    candidate = {
        "path": "src/continuum/recovery/engine.py",
        "module": "engine",
        "function": "RecoveryEngine.assess",
        "short_name": "assess",
        "missing_lines": [1, 2, 3],
        "missing_count": 3,
        "percent": 50.0,
    }
    assert gen.is_duplicate(candidate, ["tests: cover assess arms in engine.py"]) is True
    assert gen.is_duplicate(candidate, ["unrelated issue about docs"]) is False


def test_main_dry_run_writes_drafts_and_creates_nothing(tmp_path: Path) -> None:
    _write_source(tmp_path)
    cov = tmp_path / "coverage.json"
    cov.write_text(json.dumps(_coverage([2, 3, 4, 5, 6, 11, 12, 13, 14])), encoding="utf-8")
    out = tmp_path / "drafts.md"
    rc = gen.main(
        [
            "--coverage",
            str(cov),
            "--src-root",
            str(tmp_path),
            "--out",
            str(out),
            "--limit",
            "2",
        ]
    )
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    assert "[good first issue] tests: cover" in text
    assert "hacktoberfest-accepted" in text


def test_candidates_skip_postgres_paths(tmp_path: Path) -> None:
    _write_source(tmp_path)
    coverage = _coverage([2, 3, 4, 5, 6, 11, 12, 13])
    coverage["files"]["src/storage/postgres.py"] = coverage["files"].pop("src/demo.py")
    # src/demo.py no longer in coverage; the postgres entry resolves its
    # missing lines against a nonexistent file, and exclusion wins first.
    assert gen.candidates_from_coverage(coverage, tmp_path) == []


def test_is_duplicate_matches_module_stem_title() -> None:
    candidate = {
        "path": "src/continuum/recovery/engine.py",
        "module": "engine",
        "function": "RecoveryEngine.assess",
        "short_name": "assess",
        "missing_lines": [1, 2, 3],
        "missing_count": 3,
        "percent": 50.0,
    }
    title = "tests: cover RecoveryEngine.assess confirmation skip and scope defaults"
    assert gen.is_duplicate(candidate, [title]) is True
