"""Checks on the CI workflow, the dev tool pins and the shared quality limits."""

import json
import os
import re
import shutil
import subprocess
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
MAIN_ONLY = ("github.ref == 'refs/heads/main'",)
TOOLS = ("pytest-cov", "diff-cover", "lizard", "import-linter")

nested = pytest.mark.skipif(
    bool(os.environ.get("PLACESCOUT_NESTED_COVERAGE")), reason="nested coverage run"
)


def workflow() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())


def pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def limits() -> dict:
    return json.loads((ROOT / "quality/limits.json").read_text())


def steps(job: str = "test") -> list[dict]:
    return workflow()["jobs"][job]["steps"]


def pytest_steps(job: str = "test") -> list[dict]:
    return [s for s in steps(job) if "pytest" in s.get("run", "")]


def upload_steps() -> list[tuple[str, dict]]:
    return [
        (name, s)
        for name, job in workflow()["jobs"].items()
        for s in job["steps"]
        if "upload-artifact" in s.get("uses", "") or "quality-coverage-baseline" in str(s)
    ]


def pytest_options() -> str:
    addopts = pyproject()["tool"]["pytest"]["ini_options"].get("addopts", "")
    if isinstance(addopts, list):
        addopts = " ".join(addopts)
    return pytest_steps()[0]["run"] + " " + addopts


def xml_path() -> str:
    match = re.search(r"--cov-report=xml(?::(\S+))?", pytest_options())
    assert match, "no --cov-report=xml"
    return match.group(1) or "coverage.xml"


def condition_holds(expr: str, event: str, ref: str) -> bool:
    env = {"github.event_name": event, "github.ref": ref}
    for clause in expr.replace("${{", "").replace("}}", "").split("&&"):
        left, op, right = clause.strip().partition("==")
        assert op, f"unsupported condition: {expr}"
        if env.get(left.strip()) != right.strip().strip("'"):
            return False
    return True


def test_single_pytest_step_measures_placescout_xml():
    assert len(pytest_steps("test")) == 1
    assert pytest_steps("docker") == []
    run = steps()
    command = pytest_steps()[0]["run"]
    assert command.startswith("uv run ")
    sync = next(i for i, s in enumerate(run) if s.get("run") == "uv sync --locked")
    assert sync < run.index(pytest_steps()[0])
    options = pytest_options()
    assert re.search(r"--cov=placescout(\s|$)", options)
    assert "--cov=src" not in options
    assert "--cov=." not in options
    assert "--cov-report=xml" in options


@nested
def test_ci_pytest_command_writes_cobertura_for_placescout():
    if shutil.which("uv") is None:
        pytest.skip("uv is not installed")
    target = ROOT / xml_path()
    target.unlink(missing_ok=True)
    command = pytest_steps()[0]["run"] + " tests/test_website_parsing.py"
    env = {**os.environ, "PLACESCOUT_NESTED_COVERAGE": "1"}
    done = subprocess.run(command, shell=True, cwd=ROOT, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    root = ET.parse(target).getroot()
    assert root.tag == "coverage"
    names = [c.get("filename", "") for c in root.iter("class")]
    assert names
    assert all(n.split("/")[0] in ("placescout", "src") for n in names)
    assert any("placescout/" in n for n in names)
    assert not any(n.startswith("tests/") for n in names)


def test_no_second_coverage_run_and_ruff_steps_kept():
    for job in workflow()["jobs"].values():
        for step in job["steps"]:
            run = step.get("run", "")
            assert "coverage run" not in run
            assert "coverage xml" not in run
    runs = [s.get("run") for s in steps()]
    assert "uv run ruff check ." in runs
    assert "uv run ruff format --check ." in runs


def test_upload_step_publishes_named_xml_after_pytest():
    found = [s for name, s in upload_steps() if name == "test"]
    assert len(found) == 1
    upload = found[0]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert steps().index(upload) > steps().index(pytest_steps()[0])
    assert upload["with"]["name"] == "quality-coverage-baseline"
    assert upload["with"]["path"] == xml_path()
    assert upload["with"]["if-no-files-found"] == "error"


def test_upload_cannot_run_after_failure():
    upload = upload_steps()[0][1]
    for word in ("always()", "failure()", "cancelled()"):
        assert word not in upload.get("if", "")
    assert upload.get("continue-on-error") is not True
    assert pytest_steps()[0].get("continue-on-error") is not True


def test_upload_is_conditional_on_main():
    assert any(m in upload_steps()[0][1].get("if", "") for m in MAIN_ONLY)


def test_pull_requests_run_tests_but_do_not_upload():
    triggers = workflow()[True]  # YAML reads the bare key `on` as True
    assert "pull_request" in triggers
    assert triggers["push"]["branches"] == ["main"]
    condition = upload_steps()[0][1]["if"]
    assert not condition_holds(condition, "pull_request", "refs/pull/8/merge")
    assert condition_holds(condition, "push", "refs/heads/main")
    for step in steps():
        if step.get("run", "").startswith(("uv sync", "uv run")):
            assert "if" not in step
    assert "if" not in workflow()["jobs"]["test"]


def test_every_upload_is_main_only_and_docker_has_none():
    found = upload_steps()
    assert found
    for name, step in found:
        assert name == "test"
        assert "github.ref == 'refs/heads/main'" in step.get("if", "")


def test_quality_tools_pinned_in_dev_group_only():
    config = pyproject()
    dev = config["dependency-groups"]["dev"]
    names = [re.split(r"[=<>~!\[ ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in dev]
    for tool in TOOLS:
        assert names.count(tool) == 1
        assert any(re.fullmatch(rf"{tool}==\d+(\.\d+)*", d) for d in dev)
        assert not any(tool in d.lower() for d in config["project"]["dependencies"])
    for existing in ("pytest>=9.2.0", "pytest-asyncio>=1.5.0", "respx>=0.23.1", "ruff>=0.17.5"):
        assert existing in dev


def test_lockfile_matches_the_pins():
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    versions = {p["name"]: p["version"] for p in lock["package"]}
    own = next(p for p in lock["package"] if p["name"] == "placescout")
    pins = {}
    for entry in pyproject()["dependency-groups"]["dev"]:
        name, _, version = entry.partition("==")
        if version:
            pins[name] = version
    assert set(pins) == set(TOOLS)
    specs = {d["name"]: d.get("specifier") for d in own["metadata"]["requires-dev"]["dev"]}
    locked = {d["name"] for d in own["dev-dependencies"]["dev"]}
    for tool, version in pins.items():
        assert versions[tool] == version
        assert specs[tool] == f"=={version}"
        assert tool in locked


def test_new_actions_are_pinned_to_a_commit():
    existing = ("actions/checkout", "astral-sh/setup-uv")
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    for job in workflow()["jobs"].values():
        for step in job["steps"]:
            uses = step.get("uses")
            if uses and not uses.startswith(existing):
                assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", uses)
                assert re.search(re.escape(uses) + r"\s+# v\d", text)
    assert "actions/checkout@v4" in text
    assert "astral-sh/setup-uv@v6" in text
    assert 'version: "0.13.8"' in text


def test_limits_complexity_values():
    data = limits()
    assert data["version"] == 1
    assert data["complexity"]["max_cyclomatic"] == 15
    assert type(data["complexity"]["max_cyclomatic"]) is int
    assert data["complexity"]["max_lines_of_code"] == 80
    assert type(data["complexity"]["max_lines_of_code"]) is int
    assert data["complexity"]["max_parameters"] == 6
    assert type(data["complexity"]["max_parameters"]) is int


def test_limits_coverage_floor_is_percent():
    floor = limits()["coverage"]["changed_line_floor_percent"]
    assert floor == 80
    assert type(floor) is int


def test_limits_file_has_only_agreed_keys_and_no_copy_in_ci():
    def leaves(node, prefix=""):
        if isinstance(node, dict):
            for key, value in node.items():
                yield from leaves(value, f"{prefix}{key}.")
        else:
            yield prefix.rstrip(".")

    assert set(leaves(limits())) == {
        "version",
        "complexity.max_cyclomatic",
        "complexity.max_lines_of_code",
        "complexity.max_parameters",
        "coverage.changed_line_floor_percent",
    }
    assert (ROOT / "quality/limits.json").read_text().endswith("\n")
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "--fail-under" not in text
    assert "--max-complexity" not in text
