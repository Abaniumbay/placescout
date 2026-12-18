import json
from functools import partial
from pathlib import Path

from quality.complexity import evaluate_complexity
from quality.diff import changed_files, file_at, merge_base

LIMITS = {"cyclomatic_complexity": 15, "lines_of_code": 80, "parameters": 6}
PATH = "src/placescout/rules.py"


def branchy(name: str, branches: int) -> str:
    """A function whose cyclomatic complexity is branches + 1."""
    body = "".join(f"    if a == {i}:\n        return {i}\n" for i in range(branches))
    return f"def {name}(a):\n{body}    return -1\n"


def check(repository, base: str | None, head: str, limits=LIMITS):
    root = repository({PATH: base} if base is not None else {"README.md": "x\n"}, {PATH: head})
    base_commit = merge_base(root, "main")
    return evaluate_complexity(
        changed_files(root, base_commit),
        partial(file_at, root, "HEAD"),
        partial(file_at, root, base_commit),
        limits,
    )


def test_a_new_function_over_a_limit_fails(repository):
    result = check(repository, None, branchy("route", 15))

    assert (result.status, [v.message for v in result.violations]) == (
        "fail",
        ["route(): cyclomatic complexity 16, limit 15"],
    )


def test_a_modified_function_that_crosses_a_limit_fails(repository):
    result = check(repository, branchy("route", 14), branchy("route", 15))

    assert [v.message for v in result.violations] == [
        "route(): cyclomatic complexity 16, limit 15 (15 on the base branch)"
    ]


def test_an_over_limit_function_that_gets_worse_fails(repository):
    result = check(repository, branchy("route", 16), branchy("route", 17))

    assert result.status == "fail"


def test_an_over_limit_function_that_stays_the_same_passes(repository):
    over = branchy("route", 16)
    result = check(repository, over, over.replace("return -1", "return -2"))

    assert result.status == "pass"


def test_an_over_limit_function_that_improves_without_reaching_the_limit_passes(repository):
    result = check(repository, branchy("route", 18), branchy("route", 17))

    assert result.status == "pass"


def test_a_changed_function_at_each_limit_passes(repository):
    filler = "".join(f"    v{i} = a + {i}\n" for i in range(79 - 15 * 2 - 1))
    at_limits = branchy("route", 14).replace("(a):\n", "(a, b, c, d, e, f):\n" + filler, 1)
    result = check(repository, "def route(a):\n    return a\n", at_limits)

    assert (result.status, result.summary) == ("pass", "1 changed functions within the limits")


def test_each_metric_over_its_limit_is_reported(repository):
    filler = "".join(f"    v{i} = a + {i}\n" for i in range(80))
    head = "def wide(a, b, c, d, e, f, g):\n" + filler + "    return a\n"
    result = check(repository, None, head)

    assert [v.message for v in result.violations] == [
        "wide(): lines of code 82, limit 80",
        "wide(): parameters 7, limit 6",
    ]


def test_an_unchanged_function_contributes_no_violations(repository):
    over = branchy("route", 16)
    result = check(repository, over, over + "\n\ndef small(a):\n    return a\n")

    assert (result.violations, result.summary) == ([], "1 changed functions within the limits")


def test_base_metrics_come_from_the_function_on_main(repository):
    # Main holds a version with 16 branches; the change edits it to 17. Without main's value the
    # message would carry no base figure.
    result = check(repository, branchy("route", 16), branchy("route", 17))

    assert [v.message for v in result.violations] == [
        "route(): cyclomatic complexity 18, limit 15 (17 on the base branch)"
    ]


def test_the_checked_in_limits_are_the_agreed_defaults():
    limits = json.loads(Path("quality/limits.json").read_text())

    assert limits == {
        "complexity": {"cyclomatic_complexity": 15, "lines_of_code": 80, "parameters": 6},
        "coverage": {"changed_lines_percent": 80},
    }
