"""Run the four quality checks and write ``quality-report.json``.

Usage: ``python -m quality [--base REF] [--coverage-xml PATH] [--output PATH]`` from the
repository root. It reads the Cobertura XML an earlier pytest run wrote and never starts tests.
Exit status is 0 when all four checks pass and 1 when any check fails; the report is written
first, and every internal failure becomes a failing check record.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from quality import architecture, complexity, coverage, suppressions
from quality.baseline import BaselineError, fetch_baseline

LIMITS = Path(__file__).resolve().parent / "limits.json"
REPORT_VERSION = 1
COMPLEXITY_TITLE = "Complexity of changed functions"
FAILURE_FILE = ".git"  # reported for failures that belong to no source file


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def _relative(path: str) -> str:
    """Repository-relative, forward-slash form of a path as given on the command line."""
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            candidate = candidate.relative_to(Path.cwd())
        except ValueError:
            candidate = Path(candidate.name)
    return candidate.as_posix()


def _failure(check_id: str, title: str, file: str, message: str) -> dict[str, Any]:
    return {
        "id": check_id,
        "title": title,
        "status": "fail",
        "summary": message,
        "violations": [{"file": file, "message": message}],
    }


def _normalise(record: dict[str, Any]) -> dict[str, Any]:
    """Keep only the report keys; omit a missing (None) line."""
    violations = []
    for v in record["violations"]:
        item: dict[str, Any] = {"file": v["file"]}
        if v.get("line") is not None:
            item["line"] = v["line"]
        item["message"] = v["message"]
        violations.append(item)
    return {
        "id": record["id"],
        "title": record["title"],
        "status": record["status"],
        "summary": record["summary"],
        "violations": violations,
    }


def _guard(check_id: str, title: str, file: str, run: Callable[[], dict[str, Any]]):
    try:
        return run()
    except Exception as exc:
        return _failure(check_id, title, file, f"{check_id} check could not run: {exc}")


def _coverage_check(base: str, xml: str) -> dict[str, Any]:
    file = _relative(xml)
    try:
        diff = _git("diff", "--no-color", "--no-ext-diff", "-U0", f"{base}...HEAD")
    except RuntimeError as exc:
        return _failure(coverage.CHECK_ID, coverage.TITLE, FAILURE_FILE, str(exc))
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    with tempfile.TemporaryDirectory() as tmp:
        diff_path = Path(tmp) / "change.diff"
        diff_path.write_text(diff, encoding="utf-8")
        baseline = None
        if token and repo:
            try:
                baseline = fetch_baseline(repo, token, Path(tmp) / "baseline")
            except BaselineError as exc:
                message = f"coverage baseline could not be retrieved: {exc}"
                return _failure(coverage.CHECK_ID, coverage.TITLE, file, message)
        try:
            return coverage.check_coverage(xml, diff_path, LIMITS, baseline, head_report_path=file)
        except ValueError as exc:
            message = f"coverage report missing or unreadable: {exc}"
            return _failure(coverage.CHECK_ID, coverage.TITLE, file, message)


def run_checks(base: str, xml: str) -> list[dict[str, Any]]:
    root = Path.cwd()
    try:
        _git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
        base_error = None
    except RuntimeError:
        base_error = f"base revision {base!r} could not be resolved (fetch it first)"

    def needing_base(
        check_id: str, title: str, run: Callable[[], dict[str, Any]]
    ) -> dict[str, Any]:
        if base_error is not None:
            return _failure(check_id, title, FAILURE_FILE, base_error)
        return _guard(check_id, title, FAILURE_FILE, run)

    records = [
        needing_base("complexity", COMPLEXITY_TITLE, lambda: complexity.check(root, base)),
        needing_base(coverage.CHECK_ID, coverage.TITLE, lambda: _coverage_check(base, xml)),
        _guard(
            architecture.CHECK_ID,
            architecture.TITLE,
            "src/placescout",
            lambda: architecture.check(root),
        ),
        needing_base(
            suppressions.CHECK_ID, suppressions.TITLE, lambda: suppressions.check(root, base)
        ),
    ]
    return [_normalise(r) for r in records]


def write_report(path: Path, checks: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".quality-report-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"version": REPORT_VERSION, "checks": checks}, out, indent=2)
            out.write("\n")
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m quality", description=__doc__)
    parser.add_argument("--base", default="origin/main", help="base revision to compare with")
    parser.add_argument("--coverage-xml", default="coverage.xml", help="Cobertura XML to read")
    parser.add_argument("--output", default="quality-report.json", help="report path")
    args = parser.parse_args(argv)
    checks = run_checks(args.base, args.coverage_xml)
    write_report(Path(args.output), checks)
    failed = [c for c in checks if c["status"] != "pass"]
    for check in checks:
        stream = sys.stderr if check["status"] != "pass" else sys.stdout
        print(f"{check['status']}: {check['id']} - {check['summary']}", file=stream)
    if failed:
        print("quality failed: " + ", ".join(c["id"] for c in failed), file=sys.stderr)
        return 1
    print("quality passed: all 4 checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
