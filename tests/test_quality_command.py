import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import make_repository

CODE = "src/placescout/geo.py"
ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = (ROOT / "pyproject.toml").read_text()
APP = "from fastapi import FastAPI\n"
README = (ROOT / "README.md").read_text()


def cobertura(root: Path, hits: dict[int, int]) -> None:
    lines = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in hits.items())
    covered = sum(1 for h in hits.values() if h)
    (root / "coverage.xml").write_text(
        f'<?xml version="1.0" ?><coverage lines-valid="{len(hits)}" lines-covered="{covered}">'
        f'<sources><source>{root}</source></sources><packages><package name="src.placescout">'
        f'<classes><class name="geo.py" filename="{CODE}"><lines>{lines}</lines></class>'
        "</classes></package></packages></coverage>"
    )


def project(repository, change: str, hits: dict[int, int] | None, extra: dict | None = None):
    base = {
        "pyproject.toml": PYPROJECT,
        "src/placescout/__init__.py": "",
        "src/placescout/app.py": APP,
        CODE: "def one():\n    return 1\n",
    }
    root = repository(base, {CODE: change, **(extra or {})})
    if hits is not None:
        cobertura(root, hits)
    return root


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """One run of the command for each fixture several tests read, as each run takes a while."""
    cache = {}

    def get(name: str, change: str, hits: dict[int, int]):
        if name not in cache:
            root = tmp_path_factory.mktemp(name)
            cache[name] = run(project(lambda b, c: make_repository(root / "r", b, c), change, hits))
        return cache[name]

    return get


def passing(runs):
    return runs("passing", "def one():\n    return 1\n\n\ndef two():\n    return 2\n", {5: 1, 6: 1})


def suppressed(runs):
    return runs("suppressed", "def one():\n    return 1  # noqa\n", {1: 1, 2: 1})


def run(root: Path):
    result = subprocess.run(
        [sys.executable, "-m", "quality", "--base", "main"],
        cwd=root,
        env={"PYTHONPATH": str(ROOT), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )
    report_file = root / "quality-report.json"
    report = json.loads(report_file.read_text()) if report_file.exists() else None
    return result.returncode, report


def test_writes_a_version_1_report_with_one_record_per_check(runs):
    _, report = passing(runs)

    assert (report["version"], [c["id"] for c in report["checks"]]) == (
        1,
        ["complexity", "coverage", "architecture", "suppressions"],
    )


def test_every_record_and_violation_has_the_report_fields(runs):
    _, report = suppressed(runs)

    assert all(
        set(check) == {"id", "title", "status", "summary", "violations"}
        and check["status"] in ("pass", "fail")
        and all(
            {"file", "message"} <= set(v) <= {"file", "line", "message"}
            for v in check["violations"]
        )
        for check in report["checks"]
    )


def test_consumes_the_existing_cobertura_without_running_the_tests(repository, tmp_path):
    marker = tmp_path / "tests-ran"
    test_file = f"open({str(marker)!r}, 'w').write('ran')\n"
    root = project(
        repository,
        "def one():\n    return 1\n\n\ndef two():\n    return 2\n",
        {5: 1, 6: 0},
        {"tests/test_marker.py": test_file},
    )

    _, report = run(root)

    assert (marker.exists(), report["checks"][1]["summary"].split(";")[0]) == (
        False,
        "Changed lines 50.0% covered (1 of 2, limit 80%)",
    )


def test_a_failed_check_fails_the_command_after_writing_the_report(runs):
    code, report = suppressed(runs)

    assert (code, [c["status"] for c in report["checks"]]) == (1, ["pass", "pass", "pass", "fail"])


def test_the_command_succeeds_when_all_four_checks_pass(runs):
    code, report = passing(runs)

    assert (code, [c["status"] for c in report["checks"]]) == (0, ["pass"] * 4)


def test_a_missing_coverage_report_fails_the_coverage_check(repository):
    _, report = run(project(repository, "def one():\n    return 2\n", None))

    assert report["checks"][1]["status"] == "fail"


def test_agents_md_documents_the_gate_as_a_pre_push_check():
    agents = (ROOT / "AGENTS.md").read_text()
    before_push = agents.split("## Before you push", 1)[1].split("\n## ", 1)[0]

    assert "uv run python -m quality" in agents and "quality gate" in before_push
