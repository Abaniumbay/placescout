import subprocess
from pathlib import Path

import pytest

from quality.suppressions import check

REAL_PYPROJECT = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
MOD = "src/placescout/mod.py"


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def make_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "config", "user.name", "t")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "commit.gpgsign", "false")
    write(tmp_path, files)
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def run(tmp_path, base_files, new_files):
    repo = make_repo(tmp_path, base_files)
    write(repo, new_files)
    return check(repo, base="main")


def only(record, rule_part=None):
    assert record["status"] == "fail"
    assert len(record["violations"]) == 1, record["violations"]
    v = record["violations"][0]
    if rule_part:
        assert rule_part in v["rule"]
    return v


def test_new_noqa_reports_record_shape(tmp_path):
    record = run(
        tmp_path,
        {MOD: "x = 1\n", "pyproject.toml": REAL_PYPROJECT},
        {MOD: "x = 1\ny = 2  # noqa\n"},
    )
    assert record["id"] == "suppressions"
    assert record["title"] and record["summary"]
    v = only(record, "noqa")
    assert (v["file"], v["line"]) == (MOD, 2)
    assert "noqa" in v["message"]


@pytest.mark.parametrize(
    "added",
    [
        "y = 2  # noqa: E501\n",
        "y = 2  # noqa: E501, F401\n",
        "y = 2  #noqa\n",
        "y = 2  # NOQA:F401\n",
        "y = 2  # NoQA\n",
        "# ruff: noqa\n",
        "# ruff: noqa: F401\n",
    ],
)
def test_noqa_spellings(tmp_path, added):
    record = run(tmp_path, {MOD: "x = 1\n"}, {MOD: "x = 1\n" + added})
    v = only(record, "noqa")
    assert v["line"] == 2


def test_noqa_on_edited_line(tmp_path):
    base = "a = 1\nb = 2\nvalue = compute(a, b)\n"
    new = "a = 1\nb = 2\nvalue = compute(a, b)  # noqa: F821\n"
    v = only(run(tmp_path, {MOD: base}, {MOD: new}), "noqa")
    assert (v["file"], v["line"]) == (MOD, 3)


def test_noqa_gaining_a_code(tmp_path):
    v = only(
        run(tmp_path, {MOD: "import os  # noqa: F401\n"}, {MOD: "import os  # noqa: F401, E501\n"}),
        "noqa",
    )
    assert v["line"] == 1
    assert "E501" in v["message"]
    assert "F401" not in v["message"]


def test_noqa_becoming_bare(tmp_path):
    v = only(
        run(tmp_path, {MOD: "import os  # noqa: F401\n"}, {MOD: "import os  # noqa\n"}), "noqa"
    )
    assert v["line"] == 1
    assert "bare" in v["message"]


def test_directives_across_files(tmp_path):
    base = {"src/placescout/a.py": "a = 1\nb = 2\n", "tests/test_a.py": "1\n2\n3\n4\n"}
    new = {
        "src/placescout/a.py": "a = 1\nb = 2  # noqa\n",
        "tests/test_a.py": "1\n2\n3\n4  # noqa: E501\n",
    }
    record = run(tmp_path, base, new)
    got = {(v["file"], v["line"]) for v in record["violations"]}
    assert len(record["violations"]) == 2
    assert got == {("src/placescout/a.py", 2), ("tests/test_a.py", 4)}


def test_new_type_ignore(tmp_path):
    new = "x: int = 1\ny: int = 'a'  # type: ignore\n"
    v = only(run(tmp_path, {MOD: "x: int = 1\n"}, {MOD: new}), "type")
    assert v["line"] == 2
    assert "type: ignore" in v["message"]


@pytest.mark.parametrize(
    "added",
    [
        "y = 1  # type: ignore[attr-defined]\n",
        "y = 1  #type:ignore\n",
        "y = 1  # type: ignore  # because upstream\n",
        "y = 1  # type: ignore[arg-type, misc]\n",
    ],
)
def test_type_ignore_spellings(tmp_path, added):
    v = only(run(tmp_path, {MOD: "x = 1\n"}, {MOD: "x = 1\n" + added}), "type")
    assert v["line"] == 2


def test_type_ignore_added_next_to_existing_noqa(tmp_path):
    base = "a = 1\nimport os  # noqa: F401\n"
    new = "a = 1\nimport os  # noqa: F401  # type: ignore\n"
    v = only(run(tmp_path, {MOD: base}, {MOD: new}), "type")
    assert v["line"] == 2


def test_new_pragma_no_cover(tmp_path):
    base = "def f():\n    return 1\n"
    new = base + "def g():  # pragma: no cover\n    return 2\n"
    v = only(run(tmp_path, {MOD: base}, {MOD: new}), "cover")
    assert v["line"] == 3


@pytest.mark.parametrize(
    "added",
    ["if x:  # pragma: no cover\n", "#pragma: no cover\n", "# pragma:no cover\n"],
)
def test_pragma_spellings(tmp_path, added):
    base = "def f():\n    return 1\n"
    v = only(run(tmp_path, {MOD: base}, {MOD: base + added}), "cover")
    assert v["line"] == 3


def test_pragma_on_edited_line(tmp_path):
    base = "def f():\n    return 1\n"
    new = "def f():\n    return 1  # pragma: no cover\n"
    v = only(run(tmp_path, {MOD: base}, {MOD: new}), "cover")
    assert v["line"] == 2


RUFF_BASE = REAL_PYPROJECT


def with_lint(extra: str) -> str:
    return RUFF_BASE.replace(
        'select = ["E", "F", "I", "B", "UP", "SIM"]\n',
        'select = ["E", "F", "I", "B", "UP", "SIM"]\n' + extra,
    )


def test_global_ignore_added(tmp_path):
    v = only(
        run(
            tmp_path,
            {"pyproject.toml": RUFF_BASE},
            {"pyproject.toml": with_lint('ignore = ["E501"]\n')},
        ),
        "ignore",
    )
    assert v["file"] == "pyproject.toml"
    assert "E501" in v["message"]
    assert "none" in v["message"]


def test_global_ignore_code_added_to_list(tmp_path):
    base = with_lint('ignore = ["E501"]\n')
    v = only(
        run(
            tmp_path,
            {"pyproject.toml": base},
            {"pyproject.toml": with_lint('ignore = ["E501", "F401"]\n')},
        ),
        "ignore",
    )
    assert "F401" in v["message"]
    assert "base: E501" in v["message"]
    assert "added E501" not in v["message"]


@pytest.mark.parametrize(
    ("new", "code"),
    [
        (with_lint('extend-ignore = ["B008"]\n'), "B008"),
        (
            RUFF_BASE.replace("line-length = 100\n", 'line-length = 100\nignore = ["UP007"]\n'),
            "UP007",
        ),
    ],
)
def test_other_ignore_settings(tmp_path, new, code):
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "ignore")
    assert code in v["message"]
    assert v["file"] == "pyproject.toml"


def test_ruff_toml_ignore(tmp_path):
    v = only(
        run(
            tmp_path,
            {"ruff.toml": "[lint]\nignore = []\n"},
            {"ruff.toml": '[lint]\nignore = ["E402"]\n'},
        ),
        "ignore",
    )
    assert v["file"] == "ruff.toml"
    assert "E402" in v["message"]


def test_per_file_ignore_new_pattern(tmp_path):
    new = RUFF_BASE + '"src/*" = ["F401"]\n'
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "per-file")
    assert v["file"] == "pyproject.toml"
    assert "src/*" in v["message"]
    assert "F401" in v["message"]


def test_per_file_ignore_extra_code(tmp_path):
    new = RUFF_BASE.replace('"tests/*" = ["E501"]', '"tests/*" = ["E501", "F841"]')
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "per-file")
    assert "F841" in v["message"]
    assert "added E501" not in v["message"]


def test_per_file_ignore_wider_pattern(tmp_path):
    new = RUFF_BASE.replace('"tests/*"', '"*"')
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "per-file")
    assert "pattern '*'" in v["message"]
    assert "E501" in v["message"]


def test_extend_per_file_ignores(tmp_path):
    new = RUFF_BASE + '\n[tool.ruff.lint.extend-per-file-ignores]\n"src/*" = ["B008"]\n'
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "per-file")
    assert "src/*" in v["message"]
    assert "B008" in v["message"]


@pytest.mark.parametrize(
    ("snippet", "path"),
    [
        ('exclude = ["build"]\n', "build"),
        ('extend-exclude = ["src/placescout/legacy"]\n', "src/placescout/legacy"),
        (None, "scripts/*.py"),
    ],
)
def test_added_exclusions(tmp_path, snippet, path):
    if snippet is None:
        new = with_lint('exclude = ["scripts/*.py"]\n')
    else:
        new = RUFF_BASE.replace("line-length = 100\n", "line-length = 100\n" + snippet)
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "exclude")
    assert v["file"] == "pyproject.toml"
    assert path in v["message"]


def test_exclusion_list_grows(tmp_path):
    def cfg(items):
        return RUFF_BASE.replace(
            "line-length = 100\n", f"line-length = 100\nextend-exclude = {items}\n"
        )

    v = only(
        run(
            tmp_path,
            {"pyproject.toml": cfg('["build"]')},
            {"pyproject.toml": cfg('["build", "migrations"]')},
        ),
        "exclude",
    )
    assert "added migrations" in v["message"]
    assert "base: build" in v["message"]


@pytest.mark.parametrize(
    ("snippet", "pattern"),
    [
        ('[tool.coverage.report]\nexclude_also = ["if TYPE_CHECKING:"]\n', "if TYPE_CHECKING:"),
        (
            '[tool.coverage.report]\nexclude_lines = ["pragma: no cover", "raise NotImplementedError"]\n',
            "raise NotImplementedError",
        ),
    ],
)
def test_coverage_line_exclusions(tmp_path, snippet, pattern):
    new = RUFF_BASE + "\n" + snippet
    v = only(run(tmp_path, {"pyproject.toml": RUFF_BASE}, {"pyproject.toml": new}), "coverage")
    assert v["file"] == "pyproject.toml"
    assert pattern in v["message"]


@pytest.mark.parametrize(
    ("base", "new", "expected", "absent"),
    [
        ("", '[tool.coverage.run]\nomit = ["src/placescout/app.py"]\n', "app.py", None),
        ("", '[tool.coverage.report]\nomit = ["tests/*"]\n', "tests/*", None),
        (
            '[tool.coverage.run]\nomit = ["a.py"]\n',
            '[tool.coverage.run]\nomit = ["a.py", "b.py"]\n',
            "added b.py",
            "added a.py",
        ),
    ],
)
def test_coverage_omit(tmp_path, base, new, expected, absent):
    v = only(
        run(tmp_path, {"pyproject.toml": RUFF_BASE + base}, {"pyproject.toml": RUFF_BASE + new}),
        "coverage",
    )
    assert expected in v["message"]
    if absent:
        assert absent not in v["message"]


def test_coveragerc(tmp_path):
    base = "[report]\nexclude_lines =\n    pragma: no cover\n"
    new = base + "    if __name__ == .__main__.:\n"
    v = only(run(tmp_path, {".coveragerc": base}, {".coveragerc": new}), "coverage")
    assert v["file"] == ".coveragerc"
    assert "if __name__ == .__main__.:" in v["message"]


def assert_pass(record):
    assert record["id"] == "suppressions"
    assert record["title"] and record["summary"]
    assert record["status"] == "pass"
    assert record["violations"] == []


def test_empty_diff_and_unrelated_edit_pass(tmp_path):
    repo = make_repo(tmp_path, {MOD: "x = 1\n", "pyproject.toml": REAL_PYPROJECT})
    assert_pass(check(repo, base="main"))
    write(repo, {MOD: "x = 1\nz = 3\n"})
    assert_pass(check(repo, base="main"))


def test_existing_directives_survive_line_shift(tmp_path):
    base = "a = 1\nimport os  # noqa: F401\ny = f()  # type: ignore[misc]\ndef g():  # pragma: no cover\n    pass\n"
    new = "# one\n# two\n# three\na = 2\nimport os  # noqa: F401\ny = f()  # type: ignore[misc]\ndef g():  # pragma: no cover\n    pass\n"
    assert_pass(run(tmp_path, {MOD: base}, {MOD: new}))


def test_edited_line_keeping_same_directive(tmp_path):
    assert_pass(run(tmp_path, {MOD: "x = 1  # noqa: E501\n"}, {MOD: "x = 2  # noqa: E501\n"}))


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s.replace('version = "0.2.0"', 'version = "0.3.0"'),
        lambda s: s.replace("line-length = 100", "line-length = 88"),
        lambda s: s.replace(
            '[tool.ruff.lint.per-file-ignores]\n"tests/*" = ["E501"]',
            '[tool.ruff.lint.per-file-ignores]\n"tests/*" = [\n    "E501",\n]',
        ),
        lambda s: s.replace(
            '["E", "F", "I", "B", "UP", "SIM"]', '["SIM", "UP", "B", "I", "F", "E"]'
        ),
        lambda s: s.replace('"protego>=0.7.0",', '"protego>=0.7.0",\n    "anyio>=4",'),
    ],
)
def test_existing_tests_e501_ignore_stays_valid(tmp_path, edit):
    edited = edit(REAL_PYPROJECT)
    assert edited != REAL_PYPROJECT
    assert_pass(run(tmp_path, {"pyproject.toml": REAL_PYPROJECT}, {"pyproject.toml": edited}))


def test_only_new_suppression_is_reported(tmp_path):
    def cfg(ignore):
        return (
            RUFF_BASE.replace(
                "line-length = 100\n", 'line-length = 100\nextend-exclude = ["build"]\n'
            ).replace(
                'select = ["E", "F", "I", "B", "UP", "SIM"]\n',
                f'select = ["E"]\nignore = {ignore}\n',
            )
            + '\n[tool.coverage.run]\nomit = ["a.py"]\n'
        )

    files = {MOD: "x = 1  # noqa: E501\n"}
    record = run(
        tmp_path,
        {**files, "pyproject.toml": cfg('["E501"]')},
        {"pyproject.toml": cfg('["E501", "F401"]')},
    )
    v = only(record, "ignore")
    assert "F401" in v["message"]


def test_removing_suppressions_passes(tmp_path):
    base_src = "a = 1  # noqa\nb = 2  # type: ignore\ndef f():  # pragma: no cover\n    pass\n"

    def cfg(ignore, exclude, omit):
        return (
            RUFF_BASE.replace(
                "line-length = 100\n", f"line-length = 100\nextend-exclude = {exclude}\n"
            ).replace(
                'select = ["E", "F", "I", "B", "UP", "SIM"]\n',
                f'select = ["E"]\nignore = {ignore}\n',
            )
            + f"\n[tool.coverage.run]\nomit = {omit}\n"
        )

    base = {
        MOD: base_src,
        "src/placescout/gone.py": "q = 1  # noqa\n",
        "pyproject.toml": cfg('["E501", "F401"]', '["build", "x"]', '["a.py", "b.py"]'),
    }
    repo = make_repo(tmp_path, base)
    write(
        repo,
        {
            MOD: "a = 1\nb = 2\ndef f():\n    pass\n",
            "pyproject.toml": cfg('["E501"]', '["build"]', '["a.py"]'),
        },
    )
    (repo / "src/placescout/gone.py").unlink()
    assert_pass(check(repo, base="main"))


def test_non_python_and_string_contents_ignored(tmp_path):
    new = {
        "README.md": "# noqa\n# type: ignore\n",
        "ci.yaml": "# pragma: no cover\n",
        "run.sh": "# pragma: no cover\n",
        "src/placescout/fixture.py": 'FIXTURE = "x = 1  # noqa\\n"\n"""\n# type: ignore\n"""\n',
    }
    assert_pass(run(tmp_path, {MOD: "x = 1\n"}, new))


def test_unresolvable_base_raises(tmp_path):
    repo = make_repo(tmp_path, {MOD: "x = 1\n"})
    with pytest.raises(ValueError, match="no-such-ref"):
        check(repo, base="no-such-ref")


def test_moved_file_keeps_its_existing_suppressions(tmp_path):
    repo = make_repo(tmp_path, {"src/a.py": "import os  # noqa: F401\n"})
    git(repo, "mv", "src/a.py", "src/b.py")
    record = check(repo, base="main")
    assert record["status"] == "pass", record["violations"]


def test_moved_file_reports_only_its_new_directive(tmp_path):
    repo = make_repo(tmp_path, {"src/a.py": "import os  # noqa: F401\n"})
    git(repo, "mv", "src/a.py", "src/b.py")
    write(repo, {"src/b.py": "import os  # noqa: F401\ny = 1  # noqa\n"})
    v = only(check(repo, base="main"), "noqa")
    assert (v["file"], v["line"]) == ("src/b.py", 2)


def test_changes_made_on_main_after_the_branch_point_are_ignored(tmp_path):
    repo = make_repo(tmp_path, {"src/d.py": "import os  # noqa: F401\n"})
    git(repo, "checkout", "-q", "-b", "pr")
    write(repo, {"src/other.py": "z = 1\n"})
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pr")
    git(repo, "checkout", "-q", "main")
    write(repo, {"src/d.py": "import os\n"})
    git(repo, "commit", "-q", "-am", "main drops noqa")
    git(repo, "checkout", "-q", "pr")
    record = check(repo, base="main")
    assert record["status"] == "pass", record["violations"]
