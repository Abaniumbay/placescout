"""What this repository owns of the shared quality gate: its config, workflow wiring and removed files."""

import configparser
import fnmatch
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FULL_CI = (
    "github.event_name != 'pull_request' || github.event.label.name == 'run-ci' || "
    "(github.event.action != 'labeled' && !startsWith(github.head_ref, 'conveyor/'))"
)
QUICK_IF = (
    "github.event_name == 'pull_request' && github.event.action != 'labeled' && "
    "startsWith(github.head_ref, 'conveyor/')"
)
ACTION = "Abaniumbay/quality-gate@latest"
PYTEST = "uv run pytest -q --cov=placescout --cov-report=xml:coverage.xml"


def workflow() -> dict:
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())


def steps(job: str) -> list[dict]:
    return workflow()["jobs"][job]["steps"]


def config() -> dict:
    return tomllib.loads((ROOT / "quality/config.toml").read_text())


def pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def action_steps(job: str) -> list[int]:
    return [i for i, s in enumerate(steps(job)) if str(s.get("uses", "")).startswith("Abaniumbay/")]


def test_action_runs_once_after_pytest_in_test_job():  # AC-1.1
    test_steps = steps("test")
    idx = action_steps("test")
    assert [test_steps[i]["uses"] for i in idx] == [ACTION]
    pytest_idx = [i for i, s in enumerate(test_steps) if s.get("run") == PYTEST]
    assert len(pytest_idx) == 1 and idx[0] > pytest_idx[0]
    for job in ("quick", "docker", "gate"):
        assert action_steps(job) == []
    lines = (ROOT / ".github/workflows/ci.yml").read_text().splitlines()
    at = next(i for i, ln in enumerate(lines) if f"uses: {ACTION}" in ln)  # AC-2.1
    comment = [lines[at].partition("#")[2]]
    i = at - 1
    while i >= 0 and lines[i].strip().startswith("#"):
        comment.append(lines[i])
        i -= 1
    text = " ".join(comment).lower()
    assert "@v2.0.1" in text and ("newest" in text or "latest" in text)


def test_action_step_is_plain_and_not_skipped():  # AC-1.2, AC-6.1
    wf = workflow()
    step = steps("test")[action_steps("test")[0]]
    assert set(step) == {"uses"}
    assert wf["jobs"]["test"]["if"] == FULL_CI
    assert "continue-on-error" not in wf["jobs"]["test"]
    assert wf["jobs"]["gate"]["needs"] == ["test", "docker"]
    assert '[ "$result" = success ] || exit 1' in wf["jobs"]["gate"]["steps"][0]["run"]


def test_checkout_fetches_history_and_actions_read():  # AC-2.1
    checkout = steps("test")[0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["fetch-depth"] == 0
    wf = workflow()
    perms = wf["jobs"]["test"].get("permissions", wf.get("permissions"))
    assert perms["actions"] == "read"
    assert "write" not in perms.values()


def test_report_is_uploaded_by_the_action_only():  # AC-3.1, AC-5.1
    # The action uploads quality-report.json as artifact quality-report itself, always.
    for job in workflow()["jobs"].values():
        for s in job["steps"]:
            assert s.get("with", {}).get("name") != "quality-report"
            assert "report-artifact" not in s.get("with", {})


def test_old_quality_step_and_baseline_upload_are_gone():  # AC-8.1
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    for old in ("python -m " + "quality", "quality-coverage-" + "baseline"):
        assert old not in text
    for s in steps("test"):
        assert "coverage.xml" not in str(s.get("with", {}))


def test_job_wiring_and_triggers_unchanged():  # AC-9.1
    wf = workflow()
    jobs = wf["jobs"]
    assert set(jobs) == {"test", "docker", "quick", "gate"}
    assert jobs["test"]["if"] == FULL_CI
    assert jobs["docker"]["if"] == FULL_CI
    assert jobs["quick"]["if"] == QUICK_IF
    assert jobs["gate"]["if"] == "always()"
    assert (
        jobs["gate"]["name"] == f"${{{{ ({FULL_CI}) && 'CI gate' || 'CI gate (not requested)' }}}}"
    )
    assert jobs["gate"]["needs"] == ["test", "docker"]
    on = wf[True] if True in wf else wf["on"]
    assert on["pull_request"]["types"] == ["opened", "synchronize", "reopened", "labeled"]
    assert on["push"]["branches"] == ["main"]


def test_test_job_step_order():  # AC-28.1
    runs = [s["run"] for s in steps("test") if "run" in s]
    assert runs == [
        "uv sync --locked",
        "uv run ruff check .",
        "uv run ruff format --check .",
        PYTEST,
    ]
    assert all("continue-on-error" not in s for s in steps("test"))
    quick = [s["run"] for s in steps("quick") if "run" in s]
    assert quick[-2:] == ["uv run ruff check .", "uv run ruff format --check ."]


def test_config_schema_and_limits():  # AC-10.1, AC-11.1 to AC-15.1, AC-18.1
    cfg = config()
    assert set(cfg) == {"version", "base", "limits", "coverage", "architecture"}
    assert cfg["version"] == 1
    assert cfg["limits"] == {
        "cyclomatic-complexity": 15,
        "function-lines": 80,
        "parameters": 6,
        "changed-line-coverage": 80,
        "total-coverage": 80,
    }
    assert all(type(v) is int for v in cfg["limits"].values())


def leaf_keys(node, out=None):
    out = [] if out is None else out
    if isinstance(node, dict):
        for k, v in node.items():
            out.append(k)
            leaf_keys(v, out)
    elif isinstance(node, list):
        for v in node:
            leaf_keys(v, out)
    return out


def test_config_has_no_exclusion_or_allowance():  # AC-4.2, AC-18.1
    cfg = config()
    for key in leaf_keys(cfg):
        assert not re.search(r"exclude|ignore|allow|skip|unreported|drop", key)
    assert "suppressions" not in cfg and "complexity" not in cfg


def test_single_cobertura_suite_matches_production_files():  # AC-16.1, AC-17.1
    suites = config()["coverage"]
    assert len(suites) == 1
    suite = suites[0]
    assert suite["report"] == "coverage.xml"
    assert suite["format"] == "cobertura"
    assert "prefix" not in suite
    assert f"--cov-report=xml:{suite['report']}" in PYTEST
    (pattern,) = suite["include"]
    tracked = subprocess.run(
        ["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    production = [p for p in tracked if p.startswith("src/placescout/")]
    assert any(p.endswith("__init__.py") for p in production)
    # fnmatch's `*` also crosses `/`; the gate's `**` matches any depth, so this is the same here.
    matcher = pattern.replace("**/", "*")
    for p in production:
        assert fnmatch.fnmatchcase(p, matcher), p
    for p in tracked:
        if not p.startswith("src/placescout/"):
            assert not fnmatch.fnmatchcase(p, matcher), p


def test_architecture_entry_runs_lint_imports_with_contract():  # AC-19.1
    (arch,) = config()["architecture"]
    assert arch["command"] == ["uv", "run", "lint-imports", "--config", "quality/importlinter.ini"]
    assert arch["format"] == "import-linter"
    assert (ROOT / "quality/importlinter.ini").is_file()


def test_contract_file_keeps_both_contracts():  # AC-20.1
    cp = configparser.ConfigParser()
    cp.read(ROOT / "quality/importlinter.ini")
    root = cp["importlinter"]
    assert root["root_package"] == "placescout"
    assert root.getboolean("include_external_packages") is True
    assert sorted(s for s in cp.sections() if s != "importlinter") == [
        "importlinter:contract:app-not-imported",
        "importlinter:contract:fastapi-only-in-app",
    ]
    c1 = cp["importlinter:contract:fastapi-only-in-app"]
    assert c1["type"] == "forbidden"
    assert c1["source_modules"].split() == ["placescout"]
    assert c1["forbidden_modules"].split() == ["fastapi"]
    assert c1.getboolean("allow_indirect_imports") is True
    assert c1["allowed_imports"].strip() == "placescout.app -> fastapi"
    c2 = cp["importlinter:contract:app-not-imported"]
    assert c2["type"] == "forbidden"
    assert c2["source_modules"].split() == ["placescout"]
    assert c2["forbidden_modules"].split() == ["placescout.app"]
    assert c2.getboolean("allow_indirect_imports") is True


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv missing")
def test_contracts_forbid_fastapi_outside_app(tmp_path):  # AC-20.2
    pkg = tmp_path / "src" / "placescout"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "app.py").write_text("import fastapi\n")
    (pkg / "fetch.py").write_text("")
    contract = ROOT / "quality/importlinter.ini"
    env = {"PYTHONPATH": str(tmp_path / "src")}

    def run():
        return subprocess.run(
            ["uv", "run", "--project", str(ROOT), "lint-imports", "--config", str(contract)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env={**os.environ, **env},
        )

    clean = run()
    assert clean.returncode == 0, clean.stdout + clean.stderr
    (pkg / "fetch.py").write_text("import fastapi\n")
    broken = run()
    assert broken.returncode != 0
    assert "Only placescout.app may import fastapi" in broken.stdout


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv missing")
def test_contracts_pass_on_the_real_code():  # AC-21.1
    result = subprocess.run(
        ["uv", "run", "lint-imports", "--config", "quality/importlinter.ini"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_quality_folder_holds_only_config_and_contract():  # AC-22.1
    files = {
        p.name
        for p in (ROOT / "quality").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }
    assert files == {"config.toml", "importlinter.ini"}


def test_old_tests_and_conftest_are_gone():  # AC-23.1, AC-24.1
    tests = ROOT / "tests"
    assert not list(tests.glob("test_quality_*.py"))
    assert not (tests / "test_architecture.py").exists()
    assert not (tests / "test_suppressions.py").exists()
    assert not (ROOT / "conftest.py").exists()


def test_no_tracked_file_mentions_removed_tooling():  # AC-25.1
    listing = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    banned = [
        "import " + "quality",
        "from " + "quality",
        "python -m " + "quality",
        "limits" + ".json",
        "quality-coverage-" + "baseline",
        "quality-gate@" + "v1.1.0",
    ]
    tooling = ["diff" + "_cover", "diff" + "-cover", "liz" + "ard"]
    for name in listing:
        if name in {"tests/test_ci_gate_config.py", "uv.lock"} or not (ROOT / name).exists():
            continue
        try:
            text = (ROOT / name).read_text()
        except UnicodeDecodeError:
            continue
        for s in banned + tooling:
            assert s not in text, f"{s!r} in {name}"


def test_dev_group_dependencies():  # AC-26.1, AC-27.1
    dev = pyproject()["dependency-groups"]["dev"]
    names = [re.split(r"[=<>\[]", d)[0] for d in dev]
    assert "diff-cover" not in names and "lizard" not in names
    assert names.count("import-linter") == 1 and "import-linter==2.18" in dev
    assert names.count("pytest-cov") == 1 and "pytest-cov==7.1.0" in dev
    for dep in pyproject()["project"]["dependencies"]:
        assert not dep.startswith(("import-linter", "pytest-cov"))
    packages = {p["name"] for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
    assert not packages & {"diff-cover", "lizard"}


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv missing")
def test_lockfile_is_current():  # AC-26.1
    result = subprocess.run(["uv", "lock", "--check"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_agents_guide_points_to_the_shared_gate():  # AC-29.1
    text = (ROOT / "AGENTS.md").read_text()
    assert "Abaniumbay/quality-gate" in text and "quality/config.toml" in text
    assert "git fetch origin main" not in text


def test_readme_import_boundary_names_the_gate():  # AC-30.1
    readme = (ROOT / "README.md").read_text()
    section = readme.split("### Import boundary", 1)[1].split("\n#", 1)[0]
    assert "quality gate" in section and "`architecture`" in section
    assert "quality/importlinter.ini" in section
    assert (ROOT / "quality/importlinter.ini").is_file()
    assert "placescout.app" in section and "FastAPI" in section
