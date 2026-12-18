import re
import subprocess
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
STEPS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["test"]["steps"]
QUALITY_TOOLS = ("pytest-cov", "diff-cover", "lizard", "import-linter")


def find(predicate):
    return next(i for i, step in enumerate(STEPS) if predicate(step))


PYTEST = find(lambda step: "pytest" in step.get("run", ""))
QUALITY = find(lambda step: step.get("name") == "Quality")
REPORT = find(lambda step: step.get("with", {}).get("name") == "quality-report")
BASELINE = find(lambda step: step.get("with", {}).get("name") == "quality-coverage-baseline")


def quality_arguments(tmp_path: Path, with_baseline: bool) -> list[str]:
    """Runs the Quality step's script with a stand-in uv and returns what it passed on."""
    (tmp_path / "uv").write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$RECORD"\n')
    (tmp_path / "uv").chmod(0o755)
    if with_baseline:
        (tmp_path / "coverage-baseline").mkdir()
        (tmp_path / "coverage-baseline" / "coverage.xml").write_text("<coverage/>")
    subprocess.run(
        ["bash", "-e", "-c", STEPS[QUALITY]["run"]],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "RECORD": str(tmp_path / "args"), "BASE": "SHA"},
        check=True,
    )
    return (tmp_path / "args").read_text().split()


def test_the_single_pytest_run_writes_cobertura_for_the_package():
    runs = [step["run"] for step in STEPS if "pytest" in step.get("run", "")]

    assert runs == ["uv run pytest -q --cov=placescout --cov-report=xml:coverage.xml"]


def test_main_uploads_that_cobertura_as_the_coverage_baseline():
    assert (STEPS[BASELINE]["with"]["path"], BASELINE > QUALITY > PYTEST) == ("coverage.xml", True)


def test_the_baseline_upload_runs_only_on_main():
    assert STEPS[BASELINE]["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"


def test_every_introduced_action_is_pinned_to_a_revision():
    uses = [STEPS[REPORT]["uses"], STEPS[BASELINE]["uses"]]

    assert all(re.fullmatch(r"[\w-]+/[\w-]+@[0-9a-f]{40}", use) for use in uses)


def test_every_quality_tool_is_pinned_to_an_exact_version():
    dev = tomllib.loads((ROOT / "pyproject.toml").read_text())["dependency-groups"]["dev"]
    pins = {re.split(r"[=<>~!]", entry, maxsplit=1)[0]: entry for entry in dev}

    assert all(re.fullmatch(rf"{tool}==[\d.]+", pins[tool]) for tool in QUALITY_TOOLS)


def test_the_quality_command_runs_after_pytest_with_its_cobertura(tmp_path):
    args = quality_arguments(tmp_path, with_baseline=False)

    assert (QUALITY > PYTEST, args[:6]) == (
        True,
        ["run", "python", "-m", "quality", "--base", "SHA"],
    ) and args[6:8] == ["--coverage", "coverage.xml"]


def test_the_quality_command_gets_main_s_baseline_when_one_was_fetched(tmp_path):
    fetch = find(lambda step: "quality.baseline" in step.get("run", ""))

    assert (fetch < QUALITY, quality_arguments(tmp_path, with_baseline=True)[-2:]) == (
        True,
        ["--baseline", "coverage-baseline/coverage.xml"],
    )


def test_the_report_upload_always_runs():
    assert (STEPS[REPORT]["if"], STEPS[REPORT]["with"]["path"]) == (
        "always()",
        "quality-report.json",
    )


def test_a_failing_quality_check_fails_the_job():
    assert "continue-on-error" not in STEPS[QUALITY]
