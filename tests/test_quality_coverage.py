import json
import subprocess
from pathlib import Path

import pytest

from quality.coverage import check_coverage

ROOT = Path(__file__).resolve().parent.parent
SRC = "src/placescout/example.py"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A real (empty) git checkout: diff-cover resolves report paths against the cwd's repo."""
    work = tmp_path.resolve() / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    monkeypatch.chdir(work)
    return work


@pytest.fixture
def limits(tmp_path):
    def make(floor: float | None = None) -> Path:
        data = json.loads((ROOT / "quality/limits.json").read_text())
        if floor is not None:
            data["coverage"]["changed_line_floor_percent"] = floor
        path = tmp_path / f"limits-{floor}.json"
        path.write_text(json.dumps(data))
        return path

    return make


def cobertura(repo: Path, name: str, hits: dict[int, int], total: tuple[int, int]) -> Path:
    """Cobertura XML shaped like pytest-cov's for ``--cov=placescout`` in a src layout."""
    lines = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in hits.items())
    covered, valid = total
    path = repo.parent / name
    path.write_text(
        f'<?xml version="1.0" ?><coverage line-rate="{covered / valid}" '
        f'lines-covered="{covered}" lines-valid="{valid}" version="7">'
        f"<sources><source>{repo}/src</source></sources><packages>"
        f'<package name="placescout"><classes><class name="example.py" '
        f'filename="placescout/example.py"><lines>{lines}</lines></class></classes>'
        "</package></packages></coverage>"
    )
    return path


def diff_adding(repo: Path, count: int, name: str = "change.diff", path: str = SRC) -> Path:
    body = "".join(f"+line {i}\n" for i in range(1, count + 1))
    diff = repo.parent / name
    diff.write_text(
        f"diff --git a/{path} b/{path}\nnew file mode 100644\nindex 0000000..1111111\n"
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{count} @@\n{body}"
    )
    return diff


def scenario(repo, covered: int, missed: list[int], total=(80, 100), extra=0):
    """Changed lines 1..N; executable lines are the first covered+missed plus extra gaps."""
    changed = covered + len(missed) + extra
    hits = {n: 1 for n in range(1, covered + len(missed) + 1) if n not in missed}
    hits.update({n: 0 for n in missed})
    return cobertura(repo, "head.xml", hits, total), diff_adding(repo, changed)


def simple(repo, total=(80, 100)):
    """AC-1.1 fixture: 4 changed lines (1..4), line 3 missed -> 75%."""
    return scenario(repo, 3, [3], total)


def base(repo, total):
    return cobertura(repo, "base.xml", {1: 1}, total)


def run(head, diff, limits_path, baseline=None):
    return check_coverage(head, diff, limits_path, baseline, head_report_path="coverage.xml")


def test_below_floor_fails_with_one_violation_per_uncovered_line(repo, limits):
    head, diff = simple(repo)
    record = run(head, diff, limits())
    assert record["id"] == "coverage"
    assert record["title"]
    assert record["status"] == "fail"
    assert record["summary"]
    [violation] = record["violations"]
    assert violation["file"] == SRC
    assert violation["line"] == 3
    assert "75" in violation["message"]
    assert "80" in violation["message"]
    assert "uncovered" in violation["message"]


def test_only_executable_changed_lines_count(repo, limits):
    # lines 1-5 covered, 6-7 missed, 8-10 are comments/blanks absent from the XML
    hits = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 0, 7: 0}
    head = cobertura(repo, "head.xml", hits, (80, 100))
    record = run(head, diff_adding(repo, 10), limits())
    assert record["status"] == "fail"
    assert [v["line"] for v in record["violations"]] == [6, 7]
    assert "71.4" in record["violations"][0]["message"]
    assert set(record) == {"id", "title", "status", "summary", "violations"}
    assert all(set(v) == {"file", "line", "message"} for v in record["violations"])


def test_just_below_floor_fails(repo, limits):
    missed = list(range(80, 101))[:21]
    head, diff = scenario(repo, 79, missed)
    record = run(head, diff, limits())
    assert record["status"] == "fail"
    assert len(record["violations"]) == 21
    assert all(v["file"] == SRC and isinstance(v["line"], int) for v in record["violations"])


def test_exactly_at_floor_passes(repo, limits):
    head, diff = scenario(repo, 4, [5])
    record = run(head, diff, limits())
    assert record["status"] == "pass"
    assert record["violations"] == []
    assert "80" in record["summary"]


def test_fully_covered_passes(repo, limits):
    head, diff = scenario(repo, 3, [])
    record = run(head, diff, limits())
    assert record["status"] == "pass"
    assert record["violations"] == []


def test_floor_is_read_from_limits_file(repo, limits):
    head, diff = simple(repo)
    assert run(head, diff, limits(50))["status"] == "pass"
    assert run(head, diff, limits(80))["status"] == "fail"
    failing = run(head, diff, limits(90))
    assert failing["status"] == "fail"
    assert "90" in failing["violations"][0]["message"]


def test_diff_without_executable_lines_passes(repo, limits):
    head = cobertura(repo, "head.xml", {1: 1}, (80, 100))
    diff = repo.parent / "docs.diff"
    diff.write_text(
        f"diff --git a/{SRC} b/{SRC}\n--- a/{SRC}\n+++ b/{SRC}\n@@ -1,0 +2,2 @@\n+# comment\n+\n"
        "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
        "@@ -1,0 +2,1 @@\n+docs\n"
    )
    record = run(head, diff, limits())
    assert record["status"] == "pass"
    assert record["violations"] == []
    assert "no changed executable lines" in record["summary"].lower()


def test_diff_outside_measured_package_and_empty_diff_pass(repo, limits):
    head = cobertura(repo, "head.xml", {1: 0}, (80, 100))
    outside = repo.parent / "outside.diff"
    outside.write_text(
        diff_adding(repo, 2, path="tests/test_fetch.py").read_text()
        + diff_adding(repo, 1, path="quality/limits.json").read_text()
    )
    empty = repo.parent / "empty.diff"
    empty.write_text("")
    for diff in (outside, empty):
        record = run(head, diff, limits())
        assert record["status"] == "pass"
        assert record["violations"] == []


def test_total_comparison_uses_baseline_artifact_value(repo, limits):
    head, diff = scenario(repo, 3, [], total=(75, 100))
    failing = run(head, diff, limits(), base(repo, (78, 100)))
    assert failing["status"] == "fail"
    [violation] = failing["violations"]
    assert "78" in violation["message"]
    assert "75" in violation["message"]
    passing = run(head, diff, limits(), base(repo, (70, 100)))
    assert passing["status"] == "pass"
    assert "78" not in passing["summary"]


def test_total_drop_fails_even_when_changed_lines_are_covered(repo, limits):
    head, diff = scenario(repo, 3, [], total=(74, 100))
    record = run(head, diff, limits(), base(repo, (75, 100)))
    assert record["status"] == "fail"
    [violation] = record["violations"]
    assert violation["file"] == "coverage.xml"
    assert violation.get("line") is None
    assert "74.0" in violation["message"]
    assert "75.0" in violation["message"]


def test_smallest_total_drop_fails(repo, limits):
    head, diff = scenario(repo, 3, [], total=(7499, 10000))
    record = run(head, diff, limits(), base(repo, (7500, 10000)))
    assert record["status"] == "fail"
    assert [v["file"] for v in record["violations"]] == ["coverage.xml"]


def test_changed_line_and_total_failures_are_both_reported(repo, limits):
    head, diff = simple(repo, total=(70, 100))
    record = run(head, diff, limits(), base(repo, (75, 100)))
    assert record["status"] == "fail"
    files = {(v["file"], v.get("line")) for v in record["violations"]}
    assert files == {(SRC, 3), ("coverage.xml", None)}


def test_total_equal_to_baseline_passes(repo, limits):
    head, diff = scenario(repo, 3, [], total=(85, 100))
    record = run(head, diff, limits(), base(repo, (85, 100)))
    assert record["status"] == "pass"
    assert record["violations"] == []
    assert "skipped" not in record["summary"]


def test_total_gain_passes_but_does_not_hide_changed_line_failure(repo, limits):
    head, diff = scenario(repo, 3, [], total=(90, 100))
    assert run(head, diff, limits(), base(repo, (85, 100)))["status"] == "pass"
    head, diff = simple(repo, total=(90, 100))
    record = run(head, diff, limits(), base(repo, (85, 100)))
    assert record["status"] == "fail"
    assert [v["file"] for v in record["violations"]] == [SRC]


def test_without_baseline_covered_changes_pass_whatever_the_total(repo, limits):
    head, diff = scenario(repo, 3, [], total=(10, 100))
    record = run(head, diff, limits())
    assert record["status"] == "pass"
    assert record["violations"] == []


def test_without_baseline_failure_has_only_changed_line_violations(repo, limits):
    head, diff = simple(repo, total=(10, 100))
    record = run(head, diff, limits())
    assert record["status"] == "fail"
    assert all(v["file"] != "coverage.xml" for v in record["violations"])


def test_summary_states_skipped_total_comparison_without_baseline(repo, limits):
    for build, status in ((lambda: scenario(repo, 3, []), "pass"), (lambda: simple(repo), "fail")):
        head, diff = build()
        record = run(head, diff, limits())
        assert record["status"] == status
        assert "total comparison skipped" in record["summary"].lower()


@pytest.mark.parametrize("head_total", [(90, 100), (80, 100)])
def test_summary_does_not_claim_skip_with_baseline(repo, limits, head_total):
    head, diff = scenario(repo, 3, [], total=head_total)
    record = run(head, diff, limits(), base(repo, (85, 100)))
    assert "skipped" not in record["summary"]
    assert f"{head_total[0]}.0" in record["summary"]
    assert "85.0" in record["summary"]


def test_malformed_or_missing_head_report_raises(repo, limits):
    diff = diff_adding(repo, 1)
    broken = repo.parent / "broken.xml"
    broken.write_text("<coverage")
    with pytest.raises(ValueError):
        run(broken, diff, limits())
    with pytest.raises(ValueError):
        run(repo.parent / "missing.xml", diff, limits())


def test_a_drop_that_stays_at_the_minimum_passes(repo, limits):
    head, diff = scenario(repo, 3, [], total=(80, 100))
    assert run(head, diff, limits(), base(repo, (95, 100)))["status"] == "pass"
