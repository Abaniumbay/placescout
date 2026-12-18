"""Coverage of a change: its changed executable lines (diff-cover) and the total against main's."""

import json
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass
from pathlib import Path

from quality.report import Check, Violation

TITLE = "Coverage"


@dataclass(frozen=True)
class Counts:
    covered: int
    executable: int

    def describe(self) -> str:
        return f"{percent(self.covered, self.executable, 2)} ({self.covered} of {self.executable})"


@dataclass(frozen=True)
class ChangedFile:
    covered: list[int]
    uncovered: list[int]


def percent(part: int, whole: int, digits: int) -> str:
    return f"{100 * part / whole:.{digits}f}%" if whole else "100%"


def totals(cobertura: Path) -> Counts:
    """The line totals of a Cobertura report."""
    root = ElementTree.parse(cobertura).getroot()
    return Counts(int(root.attrib["lines-covered"]), int(root.attrib["lines-valid"]))


def changed_lines(root: Path, cobertura: Path, base_commit: str) -> dict[str, ChangedFile]:
    """diff-cover's verdict on each changed file the report measures, for committed changes only."""
    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory) / "diff-cover.json"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "diff_cover.diff_cover_tool",
                str(cobertura.resolve()),
                f"--compare-branch={base_commit}",
                "--ignore-staged",
                "--ignore-unstaged",
                "--quiet",
                f"--format=json:{out}",
            ],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise RuntimeError(f"diff-cover failed: {(result.stderr or result.stdout).strip()}")
        stats = json.loads(out.read_text())["src_stats"]
    return {
        file: ChangedFile(sorted(stat["covered_lines"]), sorted(stat["violation_lines"]))
        for file, stat in stats.items()
    }


def ranges(lines: list[int]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for line in lines:
        if spans and spans[-1][1] == line - 1:
            spans[-1] = (spans[-1][0], line)
        else:
            spans.append((line, line))
    return spans


def evaluate_coverage(
    changed: dict[str, ChangedFile],
    head: Counts,
    baseline: Counts | None,
    floor_percent: int,
    coverage_file: str,
) -> Check:
    """Fails below the changed-line floor, or when total coverage drops below the baseline's."""
    covered = sum(len(f.covered) for f in changed.values())
    executable = covered + sum(len(f.uncovered) for f in changed.values())
    changed_ok = covered * 100 >= floor_percent * executable
    violations: list[Violation] = []
    if executable == 0:
        summary = "No changed executable lines"
    else:
        summary = (
            f"Changed lines {percent(covered, executable, 1)} covered "
            f"({covered} of {executable}, limit {floor_percent}%)"
        )
    if not changed_ok:
        for file, stats in sorted(changed.items()):
            for start, end in ranges(stats.uncovered):
                lines = f"line {start}" if start == end else f"lines {start}-{end}"
                violations.append(
                    Violation(file, f"Changed {lines} not covered by any test", line=start)
                )
    if baseline is None:
        summary += "; no coverage baseline from main, so the total comparison was skipped"
    else:
        summary += f"; total {head.describe()}, main {baseline.describe()}"
        if head.covered * baseline.executable < baseline.covered * head.executable:
            violations.append(
                Violation(
                    coverage_file,
                    f"Total line coverage {head.describe()} is below main's {baseline.describe()}",
                )
            )
    return Check("coverage", TITLE, summary, violations)


def missing_report(coverage_file: str) -> Check:
    return Check(
        "coverage",
        TITLE,
        f"No coverage report at {coverage_file}: run pytest with --cov=placescout "
        f"--cov-report=xml:{coverage_file} first",
        failed=True,
    )
