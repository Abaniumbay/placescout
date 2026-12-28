"""The quality entry point: `python -m quality` writes quality-report.json."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import respx
from test_quality_baseline import ACTIONS, REPO, artifact, make_zip, runs_route
from test_quality_config import documented_command, report_uploads

from quality.__main__ import main

ROOT = Path(__file__).resolve().parent.parent
IDS = ["complexity", "coverage", "architecture", "suppressions"]
BASE_FILES = {
    "src/placescout/__init__.py": "",
    "src/placescout/app.py": "from fastapi import FastAPI\n\napp = FastAPI()\n",
    "src/placescout/mod.py": "def f():\n    return 1\n",
}
NEW = "src/placescout/new.py"
CLEAN = {NEW: "a = 1\nb = 2\nc = 3\n"}


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def cobertura(repo: Path, hits: dict[int, int], total=(80, 100), path="coverage.xml") -> Path:
    lines = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in hits.items())
    covered, valid = total
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f'<?xml version="1.0" ?><coverage line-rate="{covered / valid}" '
        f'lines-covered="{covered}" lines-valid="{valid}" version="7">'
        f"<sources><source>{repo}/src</source></sources><packages>"
        f'<package name="placescout"><classes><class name="new.py" '
        f'filename="placescout/new.py"><lines>{lines}</lines></class></classes>'
        "</package></packages></coverage>"
    )
    return target


def build_repo(
    tmp_path: Path,
    branch: dict[str, str] | None,
    hits: dict[int, int] | None = None,
    origin: bool = True,
    name: str = "repo",
) -> Path:
    """A real git repo: base commit, origin/main at it, then one branch commit."""
    repo = tmp_path.resolve() / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "T")

    def commit(files: dict[str, str], message: str) -> None:
        for rel, text in files.items():
            file = repo / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        git(repo, "add", *files)
        git(repo, "commit", "-q", "-m", message)

    commit(BASE_FILES, "base")
    if origin:
        git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    if branch:
        commit(branch, "change")
    if hits is None:
        text = (branch or {}).get(NEW, "x\n")
        hits = dict.fromkeys(range(1, text.count("\n") + 1), 1)
    cobertura(repo, hits)
    return repo


def run_cli(repo: Path, *args: str, module: str = "quality", env: dict | None = None):
    environ = {k: v for k, v in os.environ.items() if k not in ("GITHUB_TOKEN", "PYTHONPATH")}
    environ["PYTHONPATH"] = str(ROOT)
    environ.update(env or {})
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=repo,
        env=environ,
        capture_output=True,
        text=True,
    )


def load(repo: Path, path: str = "quality-report.json") -> dict:
    report = json.loads((repo / path).read_text())
    assert_schema(report)
    return report


def check_of(report: dict, check_id: str) -> dict:
    return next(c for c in report["checks"] if c["id"] == check_id)


def assert_schema(report: dict) -> None:
    assert set(report) == {"version", "checks"}
    assert type(report["version"]) is int
    assert report["version"] == 1
    assert [c["id"] for c in report["checks"]] == IDS
    for check in report["checks"]:
        assert set(check) == {"id", "title", "status", "summary", "violations"}
        assert isinstance(check["title"], str) and check["title"]
        assert isinstance(check["summary"], str) and check["summary"]
        assert check["status"] in ("pass", "fail")
        assert (check["status"] == "fail") == bool(check["violations"])
        for v in check["violations"]:
            assert {"file", "message"} <= set(v) <= {"file", "line", "message"}
            assert isinstance(v["file"], str) and v["file"]
            assert not v["file"].startswith("/")
            assert "\\" not in v["file"] and ".." not in Path(v["file"]).parts
            assert isinstance(v["message"], str) and v["message"]
            if "line" in v:
                assert type(v["line"]) is int and v["line"] >= 1


COMPLEX16 = "def g(x):\n" + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(15))
ALL_BAD = {
    "src/placescout/mod.py": "def f():\n    return 1\n\n\n"
    + COMPLEX16
    + "\nx = 1  # noqa: E501\ny = 2  # type: ignore\n",
    NEW: "".join(f"v{i} = {i}\n" for i in range(1, 11)),
    "src/placescout/fetch.py": "from fastapi import HTTPException\n",
}
ALL_BAD_HITS = {i: 1 if i <= 5 else 0 for i in range(1, 11)}


def failing_repo(tmp_path):
    return build_repo(tmp_path, ALL_BAD, ALL_BAD_HITS)


def test_clean_run_writes_schema_conforming_report(tmp_path):
    repo = build_repo(tmp_path, CLEAN)
    done = run_cli(repo)
    assert done.returncode == 0, done.stderr
    report = load(repo)
    assert all(c["status"] == "pass" and c["violations"] == [] for c in report["checks"])


def test_violations_have_the_exact_shape(tmp_path):
    repo = failing_repo(tmp_path)
    assert run_cli(repo).returncode != 0
    report = load(repo)
    for check in report["checks"]:
        assert check["status"] == "fail" and check["violations"], check["id"]
    (cx,) = check_of(report, "complexity")["violations"]
    assert cx["file"] == "src/placescout/mod.py" and cx["line"] == 5
    assert "16" in cx["message"] and "limit 15" in cx["message"]
    cov = check_of(report, "coverage")["violations"]
    assert len(cov) == 5
    assert all("50.00%" in v["message"] and "80.00%" in v["message"] for v in cov)
    arch = check_of(report, "architecture")["violations"]
    assert [v["file"] for v in arch] == ["src/placescout/fetch.py"]
    assert "fastapi" in arch[0]["message"] and "only placescout.app" in arch[0]["message"]
    sup = " ".join(v["message"] for v in check_of(report, "suppressions")["violations"])
    assert "# noqa" in sup and "# type: ignore" in sup
    assert not any("rule" in v for c in report["checks"] for v in c["violations"])


def test_failing_run_replaces_stale_report_and_honours_output(tmp_path):
    repo = failing_repo(tmp_path)
    (repo / "quality-report.json").write_text('{"version": 0, "checks": []}')
    done = run_cli(repo)
    assert done.returncode != 0
    report = load(repo)
    assert any(c["status"] == "fail" for c in report["checks"])
    (repo / "quality-report.json").unlink()
    done = run_cli(repo, "--output", "out/custom.json")
    assert done.returncode != 0
    load(repo, "out/custom.json")
    assert not (repo / "quality-report.json").exists()
    done = run_cli(repo, "--output", "out/custom.json")
    assert done.returncode != 0


@pytest.mark.parametrize("content", [None, "not xml"])
def test_missing_or_unreadable_coverage_fails_with_a_report(tmp_path, content):
    repo = build_repo(tmp_path, CLEAN)
    (repo / "coverage.xml").unlink()
    if content is not None:
        (repo / "coverage.xml").write_text(content)
    done = run_cli(repo)
    assert done.returncode != 0
    assert "Traceback" not in done.stderr
    assert "coverage" in done.stderr
    report = load(repo)
    cov = check_of(report, "coverage")
    assert cov["status"] == "fail"
    assert [v["file"] for v in cov["violations"]] == ["coverage.xml"]
    assert "missing or unreadable" in cov["violations"][0]["message"]
    others = [c["status"] for c in report["checks"] if c["id"] != "coverage"]
    assert others == ["pass"] * 3


@pytest.mark.parametrize("args", [[], ["--base", "nope"]])
def test_unresolvable_base_fails_the_checks_that_need_it(tmp_path, args):
    repo = build_repo(tmp_path, CLEAN, origin=False)
    done = run_cli(repo, *args)
    assert done.returncode != 0
    report = load(repo)
    ref = args[1] if args else "origin/main"
    for check_id in ("complexity", "coverage", "suppressions"):
        check = check_of(report, check_id)
        assert check["status"] == "fail"
        assert all(ref in v["message"] for v in check["violations"])


def baseline_api(api, total_covered: int):
    runs_route(api, [{"id": 300}])
    api.get(f"{ACTIONS}/runs/300/artifacts").respond(json={"artifacts": [artifact(id=7)]})
    xml = (
        f'<?xml version="1.0" ?><coverage line-rate="{total_covered / 100}" '
        f'lines-covered="{total_covered}" lines-valid="100" version="7"><packages/></coverage>'
    )
    return api.get(f"{ACTIONS}/artifacts/7/zip").respond(content=make_zip({"coverage.xml": xml}))


@pytest.fixture
def api():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


@pytest.fixture
def in_repo(tmp_path, monkeypatch):
    repo = build_repo(tmp_path, CLEAN)
    monkeypatch.chdir(repo)
    for key in ("GITHUB_TOKEN", "GITHUB_REPOSITORY"):
        monkeypatch.delenv(key, raising=False)
    return repo


def test_baseline_drop_is_reported_with_base_value(api, in_repo, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    # Below the 80% minimum, where a drop still fails.
    cobertura(in_repo, {1: 1, 2: 1, 3: 1}, total=(79, 100))
    download = baseline_api(api, 90)
    assert main([]) == 1
    cov = check_of(load(in_repo), "coverage")
    assert cov["status"] == "fail"
    assert [v["file"] for v in cov["violations"]] == ["coverage.xml"]
    assert "79.00%" in cov["violations"][0]["message"]
    assert "90.00%" in cov["violations"][0]["message"]
    assert api.calls[0].request.headers["authorization"] == "Bearer tok"
    assert download.called
    api.clear()
    baseline_api(api, 79)
    assert main([]) == 0


def test_no_token_skips_the_baseline_without_any_request(api, in_repo):
    assert main([]) == 0
    assert not api.calls
    assert "no baseline" in check_of(load(in_repo), "coverage")["summary"]


def test_baseline_retrieval_error_fails_but_no_run_does_not(api, in_repo, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "tok")
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    api.get(f"{ACTIONS}/workflows/ci.yml/runs").respond(status_code=500)
    assert main([]) == 1
    cov = check_of(load(in_repo), "coverage")
    assert len(cov["violations"]) == 1
    assert cov["violations"][0]["file"] == "coverage.xml"
    assert "could not be retrieved" in cov["violations"][0]["message"]
    assert "HTTP 500" in cov["violations"][0]["message"]
    api.clear()
    runs_route(api, [])
    assert main([]) == 0
    assert "skipped" in check_of(load(in_repo), "coverage")["summary"]


def test_command_never_starts_a_test_run(tmp_path):
    repo = build_repo(tmp_path, CLEAN)
    marker = tmp_path / "marker"
    shims = tmp_path / "shims"
    shims.mkdir()
    for name in ("pytest", "coverage", "uv", "py.test"):
        shim = shims / name
        shim.write_text(f"#!/bin/sh\necho {name} >> {marker}\nexit 0\n")
        shim.chmod(0o755)
    poison = tmp_path / "poison"
    poison.mkdir()
    for name in ("pytest", "coverage"):
        (poison / f"{name}.py").write_text(f"open({str(marker)!r}, 'a').write('{name}')\n")
    xml = repo / "coverage.xml"
    before = (xml.read_bytes(), xml.stat().st_mtime_ns)
    environ = {"PATH": f"{shims}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        [sys.executable, "-m", "quality"],
        cwd=repo,
        capture_output=True,
        text=True,
        env={**os.environ, **environ, "PYTHONPATH": f"{poison}{os.pathsep}{ROOT}"},
    )
    assert done.returncode == 0, done.stderr
    assert (repo / "quality-report.json").exists()
    assert not marker.exists() or marker.read_text() == ""
    assert not (repo / ".coverage").exists()
    assert not (repo / ".pytest_cache").exists()
    assert (xml.read_bytes(), xml.stat().st_mtime_ns) == before


def test_verdict_comes_from_the_supplied_coverage_xml(tmp_path):
    new = "".join(f"v{i} = {i}\n" for i in range(1, 11))
    repo = build_repo(tmp_path, {NEW: new})
    cobertura(repo, {i: 1 if i <= 5 else 0 for i in range(1, 11)}, path="cov/other.xml")
    done = run_cli(repo, "--coverage-xml", "coverage.xml")
    assert done.returncode == 0
    assert "100.00%" in check_of(load(repo), "coverage")["summary"]
    done = run_cli(repo, "--coverage-xml", "cov/other.xml")
    assert done.returncode != 0
    cov = check_of(load(repo), "coverage")
    assert cov["status"] == "fail" and "50.00%" in cov["summary"]
    assert [(v["file"], v["line"]) for v in cov["violations"]] == [(NEW, n) for n in range(6, 11)]


def test_documented_command_runs_in_a_fixture_repo(tmp_path):
    args = documented_command().removeprefix("uv run ").split()
    assert args[0] == "python" and args[1] == "-m"
    repo = build_repo(tmp_path, CLEAN)
    done = run_cli(repo, *args[3:], module=args[2])
    assert done.returncode == 0, done.stderr
    assert len(json.loads((repo / "quality-report.json").read_text())["checks"]) == 4


def test_ci_upload_path_is_where_the_command_writes(tmp_path):
    path = report_uploads()[0]["with"]["path"]
    (tmp_path / "x").mkdir()
    for repo in (build_repo(tmp_path, CLEAN, name="ok"), failing_repo(tmp_path / "x")):
        run_cli(repo)
        assert (repo / path).is_file()


CASES = {
    "complexity": ({"src/placescout/mod.py": "def f():\n    return 1\n\n\n" + COMPLEX16}, None),
    "coverage": (
        {NEW: "".join(f"v{i} = {i}\n" for i in range(1, 6))},
        dict.fromkeys(range(1, 6), 0),
    ),
    "architecture": ({"src/placescout/fetch.py": "import fastapi\n"}, None),
    "suppressions": ({NEW: "a = 1  # noqa: E501\n"}, {1: 1}),
}


@pytest.mark.parametrize("check_id", IDS)
def test_each_check_failing_alone_fails_the_command(tmp_path, check_id):
    files, hits = CASES[check_id]
    repo = build_repo(tmp_path, files, hits)
    done = run_cli(repo)
    assert done.returncode == 1
    statuses = {c["id"]: c["status"] for c in load(repo)["checks"]}
    assert statuses == {i: "fail" if i == check_id else "pass" for i in IDS}
    assert check_id in done.stderr


def exact_limits_function() -> str:
    body = "".join(f"    if a == {i}:\n        return {i}\n" for i in range(14))
    padding = "    y = 0\n" * 49
    return "def h(a, b, c, d, e, f):\n" + body + padding + "    return 0\n"


def test_values_exactly_at_the_limits_pass(tmp_path):
    new = "".join(f"v{i} = {i}\n" for i in range(1, 11))
    files = {"src/placescout/mod.py": "def f():\n    return 1\n\n\n" + exact_limits_function()}
    files[NEW] = new
    repo = build_repo(tmp_path, files, {i: 1 if i <= 8 else 0 for i in range(1, 11)})
    done = run_cli(repo)
    assert done.returncode == 0, done.stderr
    report = load(repo)
    assert [c["status"] for c in report["checks"]] == ["pass"] * 4
    assert "80.00%" in check_of(report, "coverage")["summary"]
    assert "4 checks pass" in done.stdout


def test_push_to_main_with_no_changes_passes(tmp_path):
    repo = build_repo(tmp_path, None, {1: 1})
    done = run_cli(repo)
    assert done.returncode == 0, done.stderr
    report = load(repo)
    assert [c["status"] for c in report["checks"]] == ["pass"] * 4
    assert "No changed executable lines" in check_of(report, "coverage")["summary"]
