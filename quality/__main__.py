"""python -m quality: runs the four checks of the committed change and writes quality-report.json.

It reads the coverage of an earlier pytest run instead of running the tests. The exit status is
nonzero when any check fails, after the report is written.
"""

import argparse
import json
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

from quality.architecture import architecture_check
from quality.complexity import evaluate_complexity
from quality.coverage import Counts, changed_lines, evaluate_coverage, missing_report, totals
from quality.diff import FileChange, changed_files, file_at, merge_base
from quality.report import Check, report
from quality.suppressions import evaluate_suppressions

LIMITS = Path(__file__).with_name("limits.json")
TITLES = {
    "complexity": "Complexity of changed functions",
    "coverage": "Coverage",
    "architecture": "Import boundaries",
    "suppressions": "Suppressions and exclusions",
}


def safely(id: str, run: Callable[[], Check]) -> Check:
    """A check that cannot run fails with the reason, so the report still has its record."""
    try:
        return run()
    except Exception as error:  # A failure of one tool must not hide the other checks' results.
        return Check(id, TITLES[id], f"Could not run: {error}", failed=True)


def coverage(
    root: Path, changes_base: str, coverage_file: str, baseline: str | None, floor: int
) -> Check:
    head = root / coverage_file
    if not head.is_file():
        return missing_report(coverage_file)
    base_counts: Counts | None = totals(Path(baseline)) if baseline else None
    changed = changed_lines(root, head, changes_base)
    return evaluate_coverage(changed, totals(head), base_counts, floor, coverage_file)


def run_quality(
    root: Path, base: str, coverage_file: str, baseline: str | None, out: Path
) -> list[Check]:
    limits = json.loads(LIMITS.read_text())
    base_commit = merge_base(root, base)
    changes: list[FileChange] = changed_files(root, base_commit)
    read_head = partial(file_at, root, "HEAD")
    read_base = partial(file_at, root, base_commit)
    checks = [
        safely(
            "complexity",
            lambda: evaluate_complexity(changes, read_head, read_base, limits["complexity"]),
        ),
        safely(
            "coverage",
            lambda: coverage(
                root,
                base_commit,
                coverage_file,
                baseline,
                limits["coverage"]["changed_lines_percent"],
            ),
        ),
        safely("architecture", lambda: architecture_check(root)),
        safely("suppressions", lambda: evaluate_suppressions(changes, read_head, read_base)),
    ]
    out.write_text(json.dumps(report(checks), indent=2) + "\n")
    return checks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main", help="revision to compare against")
    parser.add_argument("--coverage", default="coverage.xml", help="Cobertura XML of the tests")
    parser.add_argument("--baseline", help="main's Cobertura XML, when there is one")
    parser.add_argument("--out", default="quality-report.json")
    args = parser.parse_args()
    root = Path.cwd()
    checks = run_quality(root, args.base, args.coverage, args.baseline, root / args.out)
    for check in checks:
        print(f"{'pass' if check.status == 'pass' else 'FAIL'}  {check.title}: {check.summary}")
        for violation in check.violations:
            where = f"{violation.file}:{violation.line}" if violation.line else violation.file
            print(f"      {where} {violation.message}")
    print(f"Wrote {args.out}")
    return 0 if all(check.status == "pass" for check in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
