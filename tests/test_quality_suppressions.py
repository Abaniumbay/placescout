from functools import partial

from quality.diff import changed_files, file_at, merge_base
from quality.suppressions import evaluate_suppressions

CODE = "src/placescout/geo.py"
PYPROJECT = """[tool.ruff]
line-length = 100

[tool.ruff.lint]
select = ["E", "F"]

[tool.ruff.lint.per-file-ignores]
"tests/*" = ["E501"]
"""


def check(repository, base: dict, head: dict):
    root = repository(base, head)
    base_commit = merge_base(root, "main")
    return evaluate_suppressions(
        changed_files(root, base_commit),
        partial(file_at, root, "HEAD"),
        partial(file_at, root, base_commit),
    )


def messages(result):
    return [(v.file, v.line, v.message) for v in result.violations]


def edit_line(repository, comment: str):
    return check(repository, {CODE: "x = 1\ny = 2\n"}, {CODE: f"x = 1\ny = 3  {comment}\n"})


def test_an_added_noqa_fails_even_on_an_edited_line(repository):
    assert messages(edit_line(repository, "# noqa: E501")) == [
        (CODE, 2, "Adds a lint suppression (# noqa: E501) (no-new-suppressions)")
    ]


def test_an_added_type_ignore_fails(repository):
    assert messages(edit_line(repository, "# type: ignore[assignment]")) == [
        (CODE, 2, "Adds a type suppression (# type: ignore[assignment]) (no-new-suppressions)")
    ]


def test_an_added_pragma_no_cover_fails(repository):
    assert messages(edit_line(repository, "# pragma: no cover")) == [
        (CODE, 2, "Adds a coverage suppression (# pragma: no cover) (no-new-suppressions)")
    ]


def test_widening_ruffs_global_ignores_fails(repository):
    head = PYPROJECT.replace('select = ["E", "F"]', 'select = ["E", "F"]\nignore = ["B008"]')

    assert messages(check(repository, {"pyproject.toml": PYPROJECT}, {"pyproject.toml": head})) == [
        (
            "pyproject.toml",
            6,
            'Ignores more Ruff rules everywhere: tool.ruff.lint.ignore gains "B008" '
            "(no-wider-exemptions)",
        )
    ]


def test_widening_ruffs_per_file_ignores_fails(repository):
    head = PYPROJECT.replace('"tests/*" = ["E501"]', '"tests/*" = ["E501", "B011"]')

    assert messages(check(repository, {"pyproject.toml": PYPROJECT}, {"pyproject.toml": head})) == [
        (
            "pyproject.toml",
            8,
            "Ignores more Ruff rules in some files: tool.ruff.lint.per-file-ignores gives "
            '"tests/*" B011 (no-wider-exemptions)',
        )
    ]


def test_widening_ruffs_file_exclusions_fails(repository):
    head = PYPROJECT.replace("line-length = 100", 'line-length = 100\nextend-exclude = ["src/*"]')

    assert messages(check(repository, {"pyproject.toml": PYPROJECT}, {"pyproject.toml": head})) == [
        (
            "pyproject.toml",
            3,
            'Excludes more files from Ruff: tool.ruff.extend-exclude gains "src/*" '
            "(no-wider-exemptions)",
        )
    ]


def test_widening_coverage_exclusions_fails(repository):
    head = PYPROJECT + '\n[tool.coverage.report]\nexclude_also = ["def __repr__"]\n'

    assert messages(check(repository, {"pyproject.toml": PYPROJECT}, {"pyproject.toml": head})) == [
        (
            "pyproject.toml",
            11,
            "Excludes more lines from coverage: tool.coverage.report.exclude_also gains "
            '"def __repr__" (no-wider-exemptions)',
        )
    ]


def test_existing_suppressions_at_their_current_scope_create_no_violations(repository):
    base = {CODE: "x = 1  # noqa: E501\n", "pyproject.toml": PYPROJECT}
    head = {
        CODE: "x = 2  # noqa: E501\n",
        "pyproject.toml": PYPROJECT.replace("line-length = 100", "line-length = 99"),
    }

    assert check(repository, base, head).violations == []


def test_a_directive_inside_a_string_is_no_suppression(repository):
    result = check(repository, {CODE: "x = 1\n"}, {CODE: 'x = 1\nfixture = "y = 1  # noqa"\n'})

    assert result.violations == []


def test_a_ruff_toml_outside_pyproject_is_reported(repository):
    result = check(repository, {CODE: "x = 1\n"}, {"ruff.toml": 'extend-exclude = ["src"]\n'})

    assert [v.file for v in result.violations] == ["ruff.toml"]
