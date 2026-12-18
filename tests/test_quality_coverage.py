from pathlib import Path

from quality.coverage import ChangedFile, Counts, changed_lines, evaluate_coverage, totals
from quality.diff import merge_base

PATH = "src/placescout/geo.py"


def cobertura(root: Path, hits: dict[int, int], total: tuple[int, int] = (0, 0)) -> Path:
    lines = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in hits.items())
    covered, valid = total
    xml = (
        f'<?xml version="1.0" ?><coverage lines-valid="{valid}" lines-covered="{covered}">'
        f'<sources><source>{root}</source></sources><packages><package name="src.placescout">'
        f'<classes><class name="geo.py" filename="{PATH}"><lines>{lines}</lines></class>'
        "</classes></package></packages></coverage>"
    )
    path = root.parent / "coverage.xml"
    path.write_text(xml)
    return path


HEAD = Counts(80, 100)


def evaluate(changed, head=HEAD, baseline=None):
    return evaluate_coverage(changed, head, baseline, 80, "coverage.xml")


def test_changed_lines_below_the_floor_fail_with_diff_cover_and_cobertura(repository):
    root = repository(
        {PATH: "def a():\n    return 1\n"},
        {PATH: "def a():\n    return 1\n\n\ndef b():\n    return 2\n"},
    )
    xml = cobertura(root, {1: 1, 2: 1, 5: 1, 6: 0})

    result = evaluate(changed_lines(root, xml, merge_base(root, "main")))

    assert (result.status, [(v.file, v.line, v.message) for v in result.violations]) == (
        "fail",
        [(PATH, 6, "Changed line 6 not covered by any test")],
    )


def test_changed_lines_at_the_floor_pass():
    result = evaluate({PATH: ChangedFile(covered=[1, 2, 3, 4], uncovered=[5])})

    assert (result.status, result.summary.split(";")[0]) == (
        "pass",
        "Changed lines 80.0% covered (4 of 5, limit 80%)",
    )


def test_no_changed_executable_lines_pass():
    result = evaluate({})

    assert (result.status, result.summary.split(";")[0]) == ("pass", "No changed executable lines")


def test_the_total_comparison_uses_the_baseline_line_coverage(tmp_path):
    (tmp_path / "repository").mkdir()
    baseline = totals(cobertura(tmp_path / "repository", {}, total=(81, 100)))

    result = evaluate({}, head=Counts(80, 100), baseline=baseline)

    assert result.summary == (
        "No changed executable lines; total 80.00% (80 of 100), main 81.00% (81 of 100)"
    )


def test_total_coverage_below_the_baseline_fails():
    result = evaluate({}, head=Counts(799, 1000), baseline=Counts(80, 100))

    assert [(v.file, v.line, v.message) for v in result.violations] == [
        (
            "coverage.xml",
            None,
            "Total line coverage 79.90% (799 of 1000) is below main's 80.00% (80 of 100)",
        )
    ]


def test_total_coverage_at_the_baseline_passes():
    result = evaluate({}, head=Counts(800, 1000), baseline=Counts(80, 100))

    assert result.status == "pass"


def test_without_a_baseline_the_status_comes_from_changed_lines_alone():
    result = evaluate({PATH: ChangedFile(covered=[], uncovered=[1])}, head=Counts(0, 100))

    assert [v.message for v in result.violations] == ["Changed line 1 not covered by any test"]


def test_without_a_baseline_the_summary_says_the_total_comparison_was_skipped():
    result = evaluate({})

    assert result.summary.endswith(
        "; no coverage baseline from main, so the total comparison was skipped"
    )
