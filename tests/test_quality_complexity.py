"""The `complexity` quality check, run against real temporary git repositories."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from quality.complexity import check  # noqa: E402

LIMITS = json.loads((ROOT / "quality/limits.json").read_text())["complexity"]
CYC, NLOC, PARAMS = (LIMITS[k] for k in ("max_cyclomatic", "max_lines_of_code", "max_parameters"))
METRICS = {
    "cyclomatic": ("cyclomatic complexity", CYC),
    "nloc": ("lines of code", NLOC),
    "params": ("parameters", PARAMS),
}


def func(name, cyc=1, nloc=None, params=1, indent="", comment=False, literal="0"):
    """Source of a function with exactly the requested Lizard metrics."""
    args = ", ".join(f"p{i}" for i in range(params))
    body = [f"    if p0 == {i}:\n        pass" for i in range(cyc - 1)]
    used = 1 + 2 * (cyc - 1) + 1  # def line, branches, return
    pad = max(0, (nloc or used) - used)
    lines = [f"def {name}({args}):"]
    lines += [ln for b in body for ln in b.split("\n")]
    lines += ["    q = 1"] * pad
    if comment:
        lines.append("    # a comment")
    lines.append(f"    return {literal}")
    return "\n".join(indent + ln for ln in lines) + "\n"


def values(metric, value):
    return {"cyclomatic": {"cyc": value}, "nloc": {"nloc": value}, "params": {"params": value}}[
        metric
    ]


class Repo:
    def __init__(self, path):
        self.path = path
        self.git("init", "-q", "-b", "main")

    def git(self, *args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def commit(self, files=None, delete=()):
        for rel, text in (files or {}).items():
            p = self.path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        for rel in delete:
            (self.path / rel).unlink()
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "c")

    def feature(self):
        self.git("checkout", "-q", "-b", "feature")

    def check(self, **kw):
        return check(self.path, "main", **kw)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


SMALL = func("small")


def two_commits(repo, base, new, path="src/mod.py"):
    repo.commit({path: base})
    repo.feature()
    repo.commit({path: new})
    return repo.check()


def assert_pass(record):
    assert record["status"] == "pass"
    assert record["violations"] == []
    assert record["summary"]


@pytest.mark.parametrize("metric", METRICS)
def test_new_function_above_limit_fails(repo, metric):  # AC-1.1
    label, limit = METRICS[metric]
    repo.commit({"src/mod.py": SMALL})
    repo.feature()
    repo.commit({"src/mod.py": SMALL + "\n\n" + func("new_fn", **values(metric, limit + 1))})
    record = repo.check()
    assert record["id"] == "complexity"
    assert record["status"] == "fail"
    assert record["title"] and record["summary"]
    (v,) = record["violations"]
    assert v["file"] == "src/mod.py"
    assert v["line"] == SMALL.count("\n") + 3
    assert "new_fn" in v["message"] and label in v["message"]
    assert str(limit + 1) in v["message"] and str(limit) in v["message"]
    assert "base" not in v["message"]


def test_limits_come_from_limits_file(repo, tmp_path):  # AC-1.2
    custom = tmp_path / "custom-limits.json"
    custom.write_text(
        json.dumps(
            {
                "version": 1,
                "complexity": {"max_cyclomatic": 3, "max_lines_of_code": 80, "max_parameters": 2},
            }
        )
    )
    repo.commit({"README.md": "hi\n"})
    repo.feature()
    repo.commit({"pkg/new_mod.py": "def f(a, b, c):\n    return a\n"})
    record = repo.check(limits_path=custom)
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert v["file"] == "pkg/new_mod.py"
    assert "f:" in v["message"] and "3" in v["message"] and "2" in v["message"]
    assert_pass(repo.check())


def test_each_failing_metric_reported_separately(repo):  # AC-1.3
    record = two_commits(repo, SMALL, SMALL + "\n" + func("many", cyc=CYC + 1, params=PARAMS + 1))
    assert record["status"] == "fail"
    messages = [v["message"] for v in record["violations"]]
    assert len(messages) == 2
    assert all("many" in m for m in messages)
    assert any("cyclomatic" in m and str(CYC + 1) in m and str(CYC) in m for m in messages)
    assert any("parameters" in m and str(PARAMS + 1) in m and str(PARAMS) in m for m in messages)
    assert not any("lines of code" in m for m in messages)


@pytest.mark.parametrize(
    ("metric", "base"), [("cyclomatic", CYC), ("nloc", NLOC), ("params", PARAMS), ("cyclomatic", 5)]
)
def test_modified_function_crossing_limit_fails(repo, metric, base):  # AC-2.1
    label, limit = METRICS[metric]
    record = two_commits(
        repo,
        func("grow", **values(metric, base)),
        func("grow", **values(metric, limit + 1)),
    )
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert v["file"] == "src/mod.py" and v["line"] == 1
    for text in ("grow", label, str(limit + 1), str(limit), f"base {base}"):
        assert text in v["message"]


def test_crossing_metric_reported_when_other_is_unchanged_over(repo):  # AC-2.2
    record = two_commits(
        repo,
        func("mix", cyc=CYC, params=PARAMS + 2),
        func("mix", cyc=CYC + 1, params=PARAMS + 2),
    )
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert "cyclomatic" in v["message"] and f"base {CYC}" in v["message"]
    assert str(CYC + 1) in v["message"]


@pytest.mark.parametrize("metric", METRICS)
def test_over_limit_metric_increasing_fails(repo, metric):  # AC-3.1
    label, limit = METRICS[metric]
    record = two_commits(
        repo,
        func("big", **values(metric, limit + 1)),
        func("big", **values(metric, limit + 2)),
    )
    assert record["status"] == "fail"
    (v,) = record["violations"]
    for text in ("big", label, str(limit + 2), str(limit), f"base {limit + 1}"):
        assert text in v["message"]


def test_increase_fails_even_if_other_metric_decreases(repo):  # AC-3.2
    record = two_commits(
        repo,
        func("mix2", cyc=CYC + 5, params=PARAMS + 3),
        func("mix2", cyc=CYC + 6, params=PARAMS + 2),
    )
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert "cyclomatic" in v["message"]
    assert str(CYC + 6) in v["message"] and f"base {CYC + 5}" in v["message"]


@pytest.mark.parametrize("metric", METRICS)
def test_unchanged_over_limit_metric_passes(repo, metric):  # AC-4.1
    _, limit = METRICS[metric]
    over = values(metric, limit + 3)
    assert_pass(
        two_commits(
            repo,
            func("legacy", literal="'a'", **over),
            func("legacy", literal="'b'", **over),
        )
    )


def test_comment_edit_and_new_helper_pass(repo):  # AC-4.2
    base = func("legacy", params=PARAMS + 2)
    assert_pass(
        two_commits(
            repo, base, func("legacy", params=PARAMS + 2, comment=True) + "\n" + func("helper")
        )
    )


@pytest.mark.parametrize("metric", METRICS)
def test_over_limit_metric_decreasing_passes(repo, metric):  # AC-5.1
    _, limit = METRICS[metric]
    assert_pass(
        two_commits(
            repo,
            func("shrinking", **values(metric, limit + 3)),
            func("shrinking", **values(metric, limit + 1)),
        )
    )


def test_decrease_with_unrelated_increase_within_limit_passes(repo):  # AC-5.2
    assert_pass(
        two_commits(repo, func("f", cyc=CYC + 3, params=2), func("f", cyc=CYC + 1, params=5))
    )


def test_metrics_exactly_at_limit_pass(repo):  # AC-6.1
    repo.commit({"src/mod.py": func("at_limit_mod")})
    repo.feature()
    new = "\n".join(
        [
            func("at_limit_new", cyc=CYC, nloc=NLOC, params=PARAMS),
            func("only_cyc", cyc=CYC),
            func("only_nloc", nloc=NLOC),
            func("only_params", params=PARAMS),
            func("at_limit_mod", cyc=CYC, nloc=NLOC, params=PARAMS),
        ]
    )
    repo.commit({"src/mod.py": new})
    record = repo.check()
    assert_pass(record)
    assert record["id"] == "complexity"
    assert set(record) == {"id", "title", "status", "summary", "violations"}


def test_functions_shrinking_below_limit_pass(repo):  # AC-6.2
    assert_pass(
        two_commits(repo, func("shrink", cyc=18), func("shrink", cyc=3) + "\n" + func("tiny"))
    )


def test_changes_without_evaluable_functions_pass(repo):  # AC-6.3
    repo.commit(
        {
            "README.md": "a\n",
            "src/mod.py": func("big", cyc=CYC + 5) + "\n" + SMALL,
            "src/gone.py": func("gone", cyc=CYC + 5),
        }
    )
    repo.feature()
    repo.commit(
        {"README.md": "b\n", "notes.txt": func("txt", cyc=CYC + 5), "src/mod.py": SMALL},
        delete=["src/gone.py"],
    )
    assert_pass(repo.check())


def test_unchanged_over_limit_functions_add_nothing(repo):  # AC-7.1
    big = func("old_big", cyc=CYC + 5, nloc=NLOC + 20, params=PARAMS + 3)
    repo.commit(
        {
            "src/old.py": big,
            "src/mod.py": func("old_big2", cyc=CYC + 1) + "\n" + func("small"),
        }
    )
    repo.feature()
    repo.commit(
        {
            "src/mod.py": func("old_big2", cyc=CYC + 1)
            + "\n"
            + func("small", literal="1")
            + "\n"
            + func("extra")
        }
    )
    assert_pass(repo.check())


def test_moved_unchanged_function_is_not_reported(repo):  # AC-7.2
    shifted = func("shifted", cyc=CYC + 1)
    record = two_commits(repo, shifted, func("fresh", cyc=CYC + 1) + "\n\n" + shifted)
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert "fresh" in v["message"] and "shifted" not in v["message"]


def test_base_comes_from_main_not_previous_commit(repo):  # AC-8.1
    repo.commit({"src/mod.py": func("grow", cyc=CYC)})
    repo.feature()
    repo.commit({"src/mod.py": func("grow", cyc=CYC + 2)})
    repo.commit({"src/mod.py": func("grow", cyc=CYC + 1)})
    record = repo.check()
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert f"{CYC + 1} exceeds limit {CYC} (base {CYC})" in v["message"]


def test_same_named_methods_use_their_own_base(repo):  # AC-8.2
    def classes(a_literal, b_cyc):
        a = func("run", cyc=CYC + 5, indent="    ", literal=a_literal)
        b = func("run", cyc=b_cyc, indent="    ")
        return f"class A:\n{a}\n\nclass B:\n{b}"

    b_py = func("run", cyc=3)
    repo.commit({"src/a.py": classes("0", 3), "src/b.py": b_py})
    repo.feature()
    repo.commit({"src/a.py": classes("1", CYC + 1), "src/b.py": b_py})
    record = repo.check()
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert v["file"] == "src/a.py"
    assert v["message"].startswith("B.run:")
    assert f"{CYC + 1} exceeds limit {CYC} (base 3)" in v["message"]


def test_function_new_in_another_file_has_no_base(repo):  # AC-8.3
    repo.commit({"src/a.py": func("helper", cyc=CYC + 5)})
    repo.feature()
    repo.commit({"src/c.py": func("helper", cyc=CYC + 5)})
    record = repo.check()
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert v["file"] == "src/c.py"
    assert "base" not in v["message"]


def test_unknown_base_ref_is_an_error(repo):  # AC-8.4
    repo.git("checkout", "-q", "-b", "feature")
    repo.commit({"src/mod.py": SMALL})
    with pytest.raises(RuntimeError):
        repo.check()


def test_same_named_functions_are_all_evaluated(repo):  # AC-1, AC-2, AC-3 (review finding)
    getter = func("x", cyc=CYC + 1, indent="    ").replace(
        "def x(p0)", "@property\n    def x(p0)", 1
    )
    setter = "    @x.setter\n" + func("x", indent="    ")
    repo.commit({"src/mod.py": SMALL})
    repo.feature()
    repo.commit({"src/mod.py": SMALL + f"\nclass A:\n{getter}\n{setter}"})
    record = repo.check()
    assert record["status"] == "fail"
    (v,) = record["violations"]
    assert v["message"].startswith("A.x:")
    assert f"{CYC + 1} exceeds limit {CYC}" in v["message"]
