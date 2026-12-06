"""Generate good-first-issue drafts from a coverage report (contributor funnel).

Accumulative pipeline, not spam: this reads a coverage.py JSON report,
groups missing lines by enclosing function, and drafts small tests-only
issues in the house format (exact file, named surfaces, named test
command). A maintainer reviews the drafts, then re-runs with --create.

Usage (dry run, the default):

    python -m pytest --cov=src/continuum --cov-report=json:coverage.json
    python scripts/gen_good_first_issues.py \
        --coverage coverage.json --repo Under-Research-Labs/CONTINUUM \
        --limit 15 --out drafts.md

With --create, each draft is filed with gh using the standing labels
(good first issue, help wanted, hacktoberfest, hacktoberfest-accepted,
tests). Existing open issue titles are fetched with gh when --repo is
given, and any candidate whose title or module is already tracked is
skipped, so re-running weekly never duplicates.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

LABELS = ["good first issue", "help wanted", "hacktoberfest", "hacktoberfest-accepted", "tests"]


def _enclosing_functions(path: Path) -> list[tuple[int, int, str]]:
    """(start_line, end_line, qualified_name) for every function in a file."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    found: list[tuple[int, int, str]] = []

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}.{child.name}" if prefix else child.name
                found.append((child.lineno, child.end_lineno or child.lineno, name))
                walk(child, name)
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}.{child.name}" if prefix else child.name)
            else:
                walk(child, prefix)

    walk(tree, "")
    return found


def candidates_from_coverage(
    coverage: dict,
    src_root: Path,
    *,
    min_missing: int = 5,
    per_file: int = 3,
    exclude: tuple[str, ...] = ("postgres",),
) -> list[dict]:
    """Group missing lines by function; return ranked issue candidates.

    Paths containing any ``exclude`` substring are skipped: the Postgres
    backend reads near-uncovered locally because its tests need a live
    service (CI runs them), so its local gaps are not beginner tasks.
    """
    files = coverage.get("files", {})
    ranked: list[dict] = []
    for rel_path, data in files.items():
        if any(part in rel_path for part in exclude):
            continue
        missing = sorted(set(data.get("missing_lines") or []))
        if len(missing) < min_missing:
            continue
        path = src_root / rel_path if not Path(rel_path).is_absolute() else Path(rel_path)
        if not path.exists():
            # coverage keys may already include the src/ prefix.
            alt = Path(rel_path)
            path = alt if alt.exists() else src_root.parent / rel_path
        functions = _enclosing_functions(path)
        if not functions:
            continue
        by_function: dict[str, list[int]] = {}
        for line in missing:
            owner = "<module>"
            for start, end, name in functions:
                if start <= line <= end:
                    owner = name
            by_function.setdefault(owner, []).append(line)
        module = Path(rel_path).stem
        taken = 0
        for name, lines in sorted(by_function.items(), key=lambda kv: -len(kv[1])):
            if name == "<module>" or len(lines) < 3 or taken >= per_file:
                continue
            taken += 1
            short = name.split(".")[-1]
            ranked.append(
                {
                    "path": rel_path,
                    "module": module,
                    "function": name,
                    "short_name": short,
                    "missing_lines": lines,
                    "missing_count": len(lines),
                    "percent": (data.get("summary") or {}).get("percent_covered", 0),
                }
            )
    ranked.sort(key=lambda c: -c["missing_count"])
    return ranked


def _compress_lines(lines: list[int]) -> str:
    """Render [3, 4, 5, 9] as '3-5, 9' for issue bodies."""
    parts: list[str] = []
    start = prev = lines[0]
    for line in lines[1:]:
        if line == prev + 1:
            prev = line
            continue
        parts.append(f"{start}-{prev}" if prev > start else str(start))
        start = prev = line
    parts.append(f"{start}-{prev}" if prev > start else str(start))
    return ", ".join(parts)


def draft_title(candidate: dict) -> str:
    return (
        f"[good first issue] tests: cover {candidate['short_name']} arms "
        f"in {Path(candidate['path']).name}"
    )


def draft_body(candidate: dict, *, test_target: str) -> str:
    return (
        "## What is untested\n\n"
        f"`{candidate['path']}` is at {candidate['percent']:.1f}% coverage. "
        f"`{candidate['function']}` has {candidate['missing_count']} untested "
        f"lines ({_compress_lines(candidate['missing_lines'])}). Cover the "
        "branches on those lines: success path, refusal/fallback paths, and "
        "boundary inputs, following the nearest existing test file.\n\n"
        "## Where\n\n"
        f"- Code: `{candidate['path']}`, function `{candidate['function']}`\n"
        f"- Tests: `{test_target}` (add cases there; create the file if it does not exist yet)\n\n"
        "## Acceptance criteria\n\n"
        "- [ ] New tests pass: "
        f"`python -m pytest {test_target} -p no:cacheprovider -q`\n"
        "- [ ] `ruff check` and `ruff format --check` clean on changed files\n"
        "- [ ] Tests only: no `src/` behaviour change. If a case exposes a bug, "
        "pin current behaviour and flag it in the PR body instead of fixing.\n"
        "- [ ] One issue per PR, title ending with the issue number\n"
    )


def _nearest_test_file(src_path: str, repo_root: Path) -> str:
    stem = Path(src_path).stem
    candidate = repo_root / "tests" / f"test_{stem}.py"
    if candidate.exists():
        return str(candidate.relative_to(repo_root))
    return f"tests/test_{stem}_coverage.py"


def open_issue_titles(repo: str) -> list[str]:
    """Best-effort fetch of open issue titles via gh; empty on any failure."""
    try:
        out = subprocess.run(
            [
                "gh",
                "issue",
                "list",
                "--repo",
                repo,
                "--state",
                "open",
                "--limit",
                "500",
                "--json",
                "title",
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return [row["title"] for row in json.loads(out.stdout)]
    except Exception:
        return []


def is_duplicate(candidate: dict, titles: list[str]) -> bool:
    """Skip candidates already tracked by an open issue title."""
    title = draft_title(candidate).lower()
    needles = (title, candidate["function"].lower(), Path(candidate["path"]).name.lower())
    short_name = needles[1].split(".")[-1]
    module_stem = Path(candidate["path"]).stem.lower()
    for existing in titles:
        lowered = existing.lower()
        if lowered == title:
            return True
        # An existing issue naming the same function and module wins,
        # whether it spells the file (engine.py) or the qualified owner
        # (RecoveryEngine.assess). Matches are reviewed by a maintainer
        # before filing, so a rare false skip costs nothing.
        if short_name in lowered and (needles[2] in lowered or module_stem in lowered):
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--coverage", default="coverage.json", help="coverage.py JSON report")
    parser.add_argument("--src-root", default=".", help="root the coverage paths resolve against")
    parser.add_argument("--repo", default="", help="owner/repo for dedupe titles and --create")
    parser.add_argument("--limit", type=int, default=5, help="max drafts to emit")
    parser.add_argument("--min-missing", type=int, default=5, help="min missing lines per file")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="extra path substrings to skip (repeatable); postgres is always skipped",
    )
    parser.add_argument("--out", default="good_first_issue_drafts.md", help="draft output path")
    parser.add_argument("--create", action="store_true", help="file the drafts as GitHub issues")
    args = parser.parse_args(argv)

    repo_root = Path(args.src_root).resolve()
    coverage = json.loads(Path(args.coverage).read_text(encoding="utf-8"))
    candidates = candidates_from_coverage(
        coverage,
        repo_root,
        min_missing=args.min_missing,
        exclude=("postgres", *args.exclude),
    )
    titles = open_issue_titles(args.repo) if args.repo else []
    fresh = [c for c in candidates if not is_duplicate(c, titles)][: args.limit]

    chunks: list[str] = []
    for candidate in fresh:
        target = _nearest_test_file(candidate["path"], repo_root)
        chunks.append(
            f"# {draft_title(candidate)}\n\nLabels: {', '.join(LABELS)}\n\n"
            f"{draft_body(candidate, test_target=target)}\n---\n"
        )
    Path(args.out).write_text(
        "\n".join(chunks) if chunks else "# No fresh candidates\n", encoding="utf-8"
    )
    print(f"wrote {len(fresh)} draft(s) to {args.out} ({len(candidates)} raw candidates)")

    if args.create:
        if not args.repo:
            print("--create requires --repo", file=sys.stderr)
            return 2
        for candidate in fresh:
            target = _nearest_test_file(candidate["path"], repo_root)
            proc = subprocess.run(
                [
                    "gh",
                    "issue",
                    "create",
                    "--repo",
                    args.repo,
                    "--title",
                    draft_title(candidate),
                    "--body",
                    draft_body(candidate, test_target=target),
                    "--label",
                    ",".join(LABELS),
                ],
                capture_output=True,
                text=True,
            )
            print(proc.stdout.strip() or proc.stderr.strip()[:200])
            if proc.returncode != 0:
                return proc.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
