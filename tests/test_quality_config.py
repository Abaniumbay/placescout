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
from packaging.specifiers import SpecifierSet
from packaging.version import Version

ROOT = Path(__file__).resolve().parent.parent
BASELINE = "quality-coverage-baseline"
MAIN_ONLY = ("github.ref == 'refs/heads/main'",)
TOOLS = ("pytest-cov", "diff-cover", "lizard", "import-linter")
PYTHON = "3.15.3"
UV = "0.14.0"
CHECKOUT_MAJOR = 7
SETUP_UV_TAG = "v10.4.2"
# First major of each action that is newer than the ones this repo used before the upgrade.
MIN_MAJORS = {
    "actions/checkout": 5,
    "astral-sh/setup-uv": 7,
    "actions/upload-artifact": 5,
    "docker/setup-qemu-action": 4,
    "docker/setup-buildx-action": 4,
    "docker/login-action": 4,
    "docker/metadata-action": 6,
    "docker/build-push-action": 7,
}

nested = pytest.mark.skipif(
    bool(os.environ.get("PLACESCOUT_NESTED_COVERAGE")), reason="nested coverage run"
)


# The full CI: every run except a push to a Conveyor branch, which gets the quick checks
# until the run-ci label is added.
FULL_CI = (
    "github.event_name != 'pull_request' || github.event.label.name == 'run-ci' || "
    "(github.event.action != 'labeled' && !startsWith(github.head_ref, 'conveyor/'))"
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


def all_uploads() -> list[tuple[str, dict]]:
    return [
        (name, s)
        for name, job in workflow()["jobs"].items()
        for s in job["steps"]
        if "upload-artifact" in s.get("uses", "") or "quality-coverage-baseline" in str(s)
    ]


def upload_steps() -> list[tuple[str, dict]]:
    """The baseline coverage upload (the quality-report upload is checked separately)."""
    return [(n, s) for n, s in all_uploads() if s.get("with", {}).get("name") == BASELINE]


def agents_section() -> str:
    """The AGENTS.md section that mentions pre-push."""
    text = (ROOT / "AGENTS.md").read_text()
    sections = re.split(r"^#+ .*$", text, flags=re.MULTILINE)
    found = [sec for sec in sections if "pre-push" in sec.lower()]
    assert len(found) == 1
    return found[0]


def documented_command() -> str:
    block = re.search(r"```\w*\n(.*?)```", agents_section(), flags=re.DOTALL)
    assert block
    lines = [ln for ln in block.group(1).splitlines() if ln.startswith("uv run python -m quality")]
    assert len(lines) == 1
    return lines[0]


def quality_steps() -> list[dict]:
    return [s for s in steps() if s.get("run") == documented_command()]


def report_uploads() -> list[dict]:
    return [s for s in steps() if s.get("with", {}).get("name") == "quality-report"]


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
    assert workflow()["jobs"]["test"]["if"] == FULL_CI


def test_every_upload_is_main_only_and_docker_has_none():
    found = upload_steps()
    assert found
    for name, step in found:
        assert name == "test"
        assert "github.ref == 'refs/heads/main'" in step.get("if", "")
    assert [n for n, _ in all_uploads() if n != "test"] == []


def test_quality_tools_pinned_in_dev_group_only():
    config = pyproject()
    dev = config["dependency-groups"]["dev"]
    names = [re.split(r"[=<>~!\[ ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in dev]
    for tool in TOOLS:
        assert names.count(tool) == 1
        assert any(re.fullmatch(rf"{tool}==\d+(\.\d+)*", d) for d in dev)
        assert not any(tool in d.lower() for d in config["project"]["dependencies"])
    for existing in ("pytest", "pytest-asyncio", "respx", "ruff"):
        assert names.count(existing) == 1
        assert any(re.fullmatch(rf"{existing}>=\d+(\.\d+)*", d) for d in dev)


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
    exempt = ("actions/checkout", "astral-sh/setup-uv")
    refs = action_refs("ci.yml")
    assert refs
    for repo, ref, comment in refs:
        if repo not in exempt:
            assert re.fullmatch(r"[0-9a-f]{40}", ref), (repo, ref)
            assert re.fullmatch(r"v\d+\.\d+\.\d+", comment or ""), (repo, comment)
    for repo, ref, _ in refs:
        if repo == "actions/checkout":
            assert ref == f"v{CHECKOUT_MAJOR}"
        if repo == "astral-sh/setup-uv":
            assert ref == SETUP_UV_TAG
    setup = [s for s in steps() if s.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert len(setup) == 1
    assert setup[0]["uses"] == f"astral-sh/setup-uv@{SETUP_UV_TAG}"
    assert setup[0]["with"]["version"] == UV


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


def test_agents_md_documents_the_command_as_pre_push_check():
    section = agents_section()
    assert "before pushing" in section.lower()
    assert "coverage.xml" in section
    assert "origin/main" in section
    block = re.search(r"```\w*\n(.*?)```", section, flags=re.DOTALL).group(1)
    lines = block.splitlines()
    assert lines.index(pytest_steps()[0]["run"]) < lines.index("uv run python -m quality")


def test_quality_step_runs_the_documented_command_after_pytest():
    found = quality_steps()
    assert len(found) == 1
    run = steps()
    command = found[0]["run"]
    assert not re.search(r"\|\||;|&&|\||set \+e", command)
    assert run.index(found[0]) > run.index(pytest_steps()[0])
    assert run.index(found[0]) > next(
        i for i, s in enumerate(run) if s.get("run") == "uv sync --locked"
    )
    assert [s for s in steps("docker") if s.get("run") == command] == []
    assert set(workflow()["jobs"]) == {"test", "docker", "quick", "gate"}
    assert workflow()["jobs"]["gate"]["needs"] == ["test", "docker"]
    assert workflow()["name"] == "CI"
    assert sorted(p.name for p in (ROOT / ".github/workflows").iterdir()) == [
        "ci.yml",
        "publish.yml",
    ]
    triggers = workflow()[True]
    assert set(triggers) == {"pull_request", "push"}
    assert triggers["push"]["branches"] == ["main"]


def test_quality_step_reads_the_pytest_xml_without_a_test_run():
    command = quality_steps()[0]["run"]
    for word in ("pytest", "coverage run", "coverage xml"):
        assert word not in command
    match = re.search(r"--coverage-xml\s+(\S+)", command)
    assert (match.group(1) if match else "coverage.xml") == xml_path()
    assert len([s for s in steps() if "pytest" in s.get("run", "")]) == 1
    assert (
        pytest_steps()[0]["run"]
        == "uv run pytest -q --cov=placescout --cov-report=xml:coverage.xml"
    )


def test_ci_supplies_read_access_token_and_base_revision():
    job = workflow()["jobs"]["test"]
    permissions = job.get("permissions", workflow().get("permissions"))
    assert permissions["actions"] == "read"
    assert permissions["contents"] == "read"
    assert "write" not in permissions.values()
    checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout"))
    assert checkout["uses"] == f"actions/checkout@v{CHECKOUT_MAJOR}"
    assert checkout["with"]["fetch-depth"] == 0
    env = quality_steps()[0]["env"]
    assert env["GITHUB_TOKEN"] == "${{ secrets.GITHUB_TOKEN }}"
    assert "GITHUB_REPOSITORY" not in env


def test_quality_step_cannot_be_skipped_or_ignored():
    step = quality_steps()[0]
    assert "if" not in step
    assert "continue-on-error" not in step
    job = workflow()["jobs"]["test"]
    assert "continue-on-error" not in job
    assert job["if"] == FULL_CI
    assert pytest_steps()[0].get("continue-on-error") is not True
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    assert "curl" not in text


def test_report_upload_always_runs_and_cannot_mask_the_gate():
    found = report_uploads()
    assert len(found) == 1
    upload = found[0]
    assert [s for s in steps("docker") if "quality-report" in str(s)] == []
    assert steps().index(upload) > steps().index(quality_steps()[0])
    assert upload["if"].replace("${{", "").replace("}}", "").strip() == "always()"
    assert "github.ref" not in upload["if"]
    assert re.fullmatch(r"actions/upload-artifact@[0-9a-f]{40}", upload["uses"])
    assert upload["with"]["path"] == "quality-report.json"
    assert "--output" not in quality_steps()[0]["run"]
    assert upload.get("continue-on-error") is not True


def test_gating_job_keeps_its_identity():
    assert workflow()["name"] == "CI"
    job = workflow()["jobs"]["test"]
    assert "name" not in job
    assert quality_steps()[0] in job["steps"]


def read(name: str) -> str:
    return (ROOT / name).read_text()


def lock() -> dict:
    return tomllib.loads(read("uv.lock"))


def locked_versions() -> dict[str, str]:
    return {p["name"]: p["version"] for p in lock()["package"]}


def requirement(entry: str) -> tuple[str, str, Version]:
    match = re.fullmatch(r"([A-Za-z0-9._-]+)(?:\[[^\]]*\])?(>=|==)([0-9][^,;\s]*)", entry)
    assert match, entry
    return match.group(1).lower().replace("_", "-"), match.group(2), Version(match.group(3))


def action_refs(name: str) -> list[tuple[str, str, str | None]]:
    """Every `uses:` of a workflow, in order: (action, ref, `# vX.Y.Z` comment on the same line)."""
    text = read(f".github/workflows/{name}")
    parsed = [
        s["uses"]
        for job in yaml.safe_load(text)["jobs"].values()
        for s in job["steps"]
        if "uses" in s
    ]
    lines = re.findall(r"uses:\s*([\w./-]+)@(\S+)(?:[ \t]+#[ \t]*(\S+))?[ \t]*$", text, re.M)
    assert [f"{r}@{v}" for r, v, _ in lines] == parsed
    return [(r, v, c or None) for r, v, c in lines]


def docker_instructions(word: str) -> list[str]:
    return re.findall(rf"^[ \t]*{word}\b.*$", read("Dockerfile"), re.I | re.M)


def test_python_version_file_pins_the_patch_release():
    assert read(".python-version").strip() == PYTHON


def test_python_pin_agrees_with_constraint_lock_ci_and_dockerfile():
    assert pyproject()["project"]["requires-python"] == ">=3.15"
    assert lock()["requires-python"] == ">=3.15"
    assert Version(PYTHON) in SpecifierSet(">=3.15")
    override = r"(?i)(?:UV_PYTHON|python[-_]version|--python)[\s=:\"']+v?(\S+)"
    for name in ("Dockerfile", ".github/workflows/ci.yml", ".github/workflows/publish.yml"):
        assert all(v.strip("\"'") == PYTHON for v in re.findall(override, read(name))), name
    images = re.findall(r"(?i)\bpython:(\S+)", read("Dockerfile"))
    assert images == [f"{PYTHON}-slim"]


def test_dockerfile_base_image_and_uv_binary():
    assert docker_instructions("FROM") == [f"FROM python:{PYTHON}-slim"]
    copies = [ln for ln in docker_instructions("COPY") if "--from" in ln.lower()]
    assert copies == [f"COPY --from=ghcr.io/astral-sh/uv:{UV} /uv /bin/uv"]
    assert read("Dockerfile").lower().count("astral-sh/uv:") == 1


def test_uv_version_agrees_everywhere():
    copy = docker_instructions("COPY")[0]
    docker_tag = re.search(r"astral-sh/uv:(\S+)", copy).group(1)
    setup = [s for s in steps() if s.get("uses", "").startswith("astral-sh/setup-uv@")]
    assert len(setup) == 1
    assert docker_tag == setup[0]["with"]["version"] == UV
    assert pyproject()["build-system"] == {
        "requires": ["uv_build>=0.14.0,<0.15.0"],
        "build-backend": "uv_build",
    }
    stale = "0.13." + "8"
    skip = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
    for path in ROOT.rglob("*"):
        if skip & set(path.relative_to(ROOT).parts) or not path.is_file():
            continue
        if path.name in {"uv.lock", ".coverage", "coverage.xml", "quality-report.json"}:
            continue
        assert stale not in path.read_text(errors="ignore"), path


def test_lizard_stays_pinned_to_the_shared_image_version():
    assert "lizard==1.26.2" in pyproject()["dependency-groups"]["dev"]
    assert locked_versions()["lizard"] == "1.26.2"
    own = next(p for p in lock()["package"] if p["name"] == "placescout")
    specs = {d["name"]: d.get("specifier") for d in own["metadata"]["requires-dev"]["dev"]}
    assert specs["lizard"] == "==1.26.2"


def test_lower_bounds_equal_the_locked_versions():
    versions = {k: Version(v) for k, v in locked_versions().items()}
    config = pyproject()
    entries = config["project"]["dependencies"] + [
        d for d in config["dependency-groups"]["dev"] if ">=" in d
    ]
    assert sorted(requirement(e)[0] for e in entries) == [
        "extruct",
        "fastapi",
        "httpx",
        "protego",
        "pytest",
        "pytest-asyncio",
        "respx",
        "ruff",
        "trafilatura",
        "uvicorn",
    ]
    for entry in entries:
        name, op, version = requirement(entry)
        assert op == ">=", entry
        assert versions[name] == version, entry
    assert all(requirement(d)[1] == ">=" for d in config["project"]["dependencies"])


def test_every_action_is_on_a_major_newer_than_before_the_upgrade():
    seen = set()
    for name in ("ci.yml", "publish.yml"):
        for repo, ref, comment in action_refs(name):
            version = comment if re.fullmatch(r"[0-9a-f]{40}", ref) else ref
            assert version and version.startswith("v"), (name, repo, ref)
            assert int(version[1:].split(".")[0]) >= MIN_MAJORS[repo], (name, repo, version)
            seen.add(repo)
    assert seen == set(MIN_MAJORS)


def test_publish_workflow_keeps_its_steps_and_inputs():
    config = yaml.safe_load(read(".github/workflows/publish.yml"))
    assert config["permissions"] == {"contents": "read", "packages": "write"}
    run = config["jobs"]["image"]["steps"]
    assert [s["uses"].split("@")[0] for s in run] == [
        "actions/checkout",
        "docker/setup-qemu-action",
        "docker/setup-buildx-action",
        "docker/login-action",
        "docker/metadata-action",
        "docker/build-push-action",
    ]
    assert run[3]["with"] == {
        "registry": "ghcr.io",
        "username": "${{ github.actor }}",
        "password": "${{ secrets.GITHUB_TOKEN }}",
    }
    assert run[4]["id"] == "meta"
    assert run[4]["with"]["images"] == "ghcr.io/abaniumbay/placescout"
    assert run[4]["with"]["tags"].split() == [
        "type=ref,event=branch",
        "type=semver,pattern={{version}}",
        "type=sha",
    ]
    push = run[5]["with"]
    assert push["push"] is True
    assert push["platforms"] == "linux/amd64,linux/arm64"
    assert push["cache-from"] == "type=gha"
    assert push["cache-to"] == "type=gha,mode=max"
    assert push["tags"] == "${{ steps.meta.outputs.tags }}"
    assert push["labels"] == "${{ steps.meta.outputs.labels }}"


def test_docker_job_only_checks_out_and_builds():
    assert steps("docker") == [
        {"uses": f"actions/checkout@v{CHECKOUT_MAJOR}"},
        {"run": "docker build -t placescout ."},
    ]


def uv(*args: str) -> subprocess.CompletedProcess:
    if shutil.which("uv") is None:
        pytest.skip("uv is not installed")
    done = subprocess.run(["uv", *args], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return done


def test_project_builds_a_wheel_with_the_pinned_backend(tmp_path):
    uv("build", "--wheel", "--out-dir", str(tmp_path))
    assert len(list(tmp_path.glob("placescout-0.2.0-*.whl"))) == 1


def test_lizard_runs_at_the_shared_image_version():
    assert uv("run", "--locked", "lizard", "--version").stdout.strip() == "1.26.2"


def test_lock_is_consistent_with_pyproject_and_installable():
    uv("lock", "--check", "--offline")
    uv("sync", "--locked", "--offline")


def test_ruff_lint_and_format_pass_on_the_upgraded_tools():
    uv("run", "--locked", "ruff", "check", ".")
    uv("run", "--locked", "ruff", "format", "--check", ".")
