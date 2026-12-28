"""Report changed-line and total line coverage regressions.

Entry point: ``check_coverage(head_xml, diff, limits, baseline_xml=None, head_report_path=...)``
returns a quality check record::

    {"id", "title", "status": "pass" | "fail", "summary", "violations": [...]}

A violation has ``file`` (repository-relative), ``line`` (only when one exists) and ``message``.
The check never runs tests: it reads the head Cobertura XML, a unified diff and, when one was
resolved, the baseline Cobertura XML. Changed-line coverage comes from the pinned diff-cover.
"""

from __future__ import annotations

import json
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from diff_cover.diff_cover_tool import generate_coverage_report
from diff_cover.git_diff import GitDiffFileTool
from diff_cover.git_path import GitPathTool

CHECK_ID = "coverage"
TITLE = "Changed-line and total line coverage"
DEFAULT_HEAD_REPORT_PATH = "coverage.xml"


MINIMUM_TOTAL_PERCENT = 80

def total_percent(xml_path: str | Path) -> Fraction:
    """Total line coverage percent of a Cobertura report; raises ValueError if unreadable."""
    try:
        root = ElementTree.parse(xml_path).getroot()
    except (OSError, ElementTree.ParseError) as exc:
        raise ValueError(f"cannot read coverage report {xml_path}: {exc}") from exc
    if root.tag != "coverage":
        raise ValueError(f"{xml_path} is not a Cobertura coverage report")
    try:
        valid = root.get("lines-valid")
        covered = root.get("lines-covered")
        if valid is not None and covered is not None and int(valid) > 0:
            return Fraction(int(covered) * 100, int(valid))
        return Fraction(root.attrib["line-rate"]) * 100
    except (KeyError, ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"{xml_path} has no usable line coverage totals") from exc


def _pct(value: Fraction) -> str:
    return f"{float(value):.2f}%"


def _floor(limits: str | Path) -> Fraction:
    data = json.loads(Path(limits).read_text(encoding="utf-8"))
    return Fraction(str(data["coverage"]["changed_line_floor_percent"]))


def _changed_lines(head_xml: Path, diff: Path) -> tuple[int, list[tuple[str, int]]]:
    """Return (changed executable line count, uncovered (file, line) pairs).

    diff-cover resolves the report's source paths against the git checkout containing the
    current directory, so run the check from inside the repository the diff was made in.
    """
    GitPathTool.set_cwd(None)
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "diff-cover.json"
        generate_coverage_report(
            [str(head_xml)],
            "origin/main",
            GitDiffFileTool(str(diff)),
            report_formats={"json": str(report)},
            quiet=True,
        )
        stats = json.loads(report.read_text(encoding="utf-8"))["src_stats"]
    total = 0
    uncovered: list[tuple[str, int]] = []
    for path, stat in stats.items():
        total += len(stat["covered_lines"]) + len(stat["violation_lines"])
        uncovered.extend((path, n) for n in stat["violation_lines"])
    return total, sorted(uncovered)


def check_coverage(
    head_xml: str | Path,
    diff: str | Path,
    limits: str | Path,
    baseline_xml: str | Path | None = None,
    head_report_path: str = DEFAULT_HEAD_REPORT_PATH,
) -> dict[str, Any]:
    head_total = total_percent(head_xml)
    floor = _floor(limits)
    changed, uncovered = _changed_lines(Path(head_xml), Path(diff))
    violations: list[dict[str, Any]] = []

    if changed == 0:
        parts = ["No changed executable lines"]
    else:
        measured = Fraction((changed - len(uncovered)) * 100, changed)
        parts = [f"Changed-line coverage {_pct(measured)} (floor {_pct(floor)})"]
        if measured < floor:
            violations = [
                {
                    "file": path,
                    "line": line,
                    "message": (
                        f"Changed executable line is uncovered: changed-line coverage "
                        f"{_pct(measured)} is below the floor of {_pct(floor)}"
                    ),
                }
                for path, line in uncovered
            ]

    if baseline_xml is None:
        parts.append("total comparison skipped: no baseline available")
    else:
        base_total = total_percent(baseline_xml)
        parts.append(f"total coverage {_pct(head_total)} (base {_pct(base_total)})")
        # At or above the minimum the total may move freely; below it, it may not drop under the base.
        if head_total < min(base_total, MINIMUM_TOTAL_PERCENT):
            violations.append(
                {
                    "file": head_report_path,
                    "message": (
                        f"Total line coverage {_pct(head_total)} is below the base value "
                        f"{_pct(base_total)} (limit {_pct(base_total)})"
                    ),
                }
            )

    return {
        "id": CHECK_ID,
        "title": TITLE,
        "status": "fail" if violations else "pass",
        "summary": "; ".join(parts) + ".",
        "violations": violations,
    }
