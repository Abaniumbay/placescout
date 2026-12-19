"""The architecture check: only placescout.app imports FastAPI; nothing imports placescout.app."""

import shutil
from pathlib import Path

import pytest
import yaml

from quality.architecture import check

ROOT = Path(__file__).resolve().parent.parent
FASTAPI_RULE = "fastapi-only-in-app"
APP_RULE = "app-not-imported"
APP = "import fastapi\n\n\ndef create_app():\n    return None\n"


def make_tree(tmp_path: Path, files: dict[str, str], init: bool = True) -> Path:
    """Write src/placescout/<name> files (and __init__.py) under tmp_path; return tmp_path."""
    package = tmp_path / "src" / "placescout"
    package.mkdir(parents=True, exist_ok=True)
    if init and "__init__.py" not in files:
        (package / "__init__.py").write_text("")
    for name, text in files.items():
        path = package / name if not name.startswith("/") else tmp_path / name.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def found(record: dict) -> list[tuple[str, int, str]]:
    return [(v["file"], v["line"], v["rule"]) for v in record["violations"]]


def test_fastapi_import_outside_app_fails(tmp_path):  # AC-1.1
    root = make_tree(
        tmp_path,
        {
            "app.py": APP,
            "geo.py": "x = 1\n",
            "fetch.py": "import os\n\nfrom fastapi import HTTPException\n",
        },
    )
    record = check(root)
    assert record["id"] == "architecture"
    assert record["title"] and record["summary"]
    assert record["status"] == "fail"
    assert found(record) == [("src/placescout/fetch.py", 3, FASTAPI_RULE)]
    message = record["violations"][0]["message"]
    assert "fastapi" in message and "only placescout.app" in message


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ("import fastapi\n", 1),
        ("x = 1\nimport fastapi.routing\n", 2),
        ("from fastapi.responses import JSONResponse\n", 1),
        ("import fastapi as f\n", 1),
        ("def f():\n    import fastapi\n", 2),
    ],
)
def test_every_fastapi_import_spelling_fails(tmp_path, source, line):  # AC-1.2
    record = check(make_tree(tmp_path, {"app.py": APP, "geo.py": source}))
    assert record["status"] == "fail"
    assert found(record) == [("src/placescout/geo.py", line, FASTAPI_RULE)]


def test_subpackage_violation_found_in_fixture_not_installed_package(
    tmp_path, monkeypatch
):  # AC-1.3
    monkeypatch.chdir(ROOT)
    root = make_tree(
        tmp_path,
        {
            "app.py": APP,
            "sub/__init__.py": "",
            "sub/routes.py": "from fastapi import APIRouter\n",
        },
    )
    record = check(root)
    assert record["status"] == "fail"
    assert found(record) == [("src/placescout/sub/routes.py", 1, FASTAPI_RULE)]


def test_only_placescout_app_is_exempt(tmp_path):  # AC-1.4
    allowed = make_tree(
        tmp_path / "a",
        {
            "app.py": "from fastapi import FastAPI\nfrom placescout import geo\n",
            "geo.py": "import httpx\nimport pydantic\n",
            "fetch.py": "from placescout import geo\n",
        },
    )
    record = check(allowed)
    assert (record["status"], record["violations"]) == ("pass", [])

    look_alikes = make_tree(
        tmp_path / "b",
        {"app.py": APP, "application.py": "import fastapi\n", "app_helpers.py": "import fastapi\n"},
    )
    record = check(look_alikes)
    assert record["status"] == "fail"
    assert found(record) == [
        ("src/placescout/app_helpers.py", 1, FASTAPI_RULE),
        ("src/placescout/application.py", 1, FASTAPI_RULE),
    ]

    mentions = make_tree(
        tmp_path / "c",
        {
            "app.py": APP,
            "geo.py": '"""fastapi docs."""\n# import fastapi\nname = "fastapi"\nfastapi_version = 1\n',
        },
    )
    record = check(mentions)
    assert (record["status"], record["violations"]) == ("pass", [])


def test_violation_reported_at_importer_only(tmp_path):  # AC-1.5
    root = make_tree(
        tmp_path,
        {
            "geo.py": "x = 1\nfrom fastapi import Query\n",
            "models.py": "from placescout import geo\n",
            "app.py": "import fastapi\nfrom placescout import models\n",
        },
    )
    record = check(root)
    assert record["status"] == "fail"
    assert found(record) == [("src/placescout/geo.py", 2, FASTAPI_RULE)]


def test_unanalysable_tree_never_passes(tmp_path):  # AC-1.6
    record = check(tmp_path / "missing")
    assert record["status"] == "fail"
    assert record["violations"][0]["file"] == "src/placescout"
    assert "not found" in record["violations"][0]["message"]

    broken = make_tree(tmp_path / "broken", {"app.py": APP, "geo.py": "def (:\n"})
    assert check(broken)["status"] == "fail"


def test_app_import_from_other_module_fails(tmp_path):  # AC-2.1
    root = make_tree(
        tmp_path,
        {"app.py": APP, "lookup.py": "import os\nfrom placescout.app import create_app\n"},
    )
    record = check(root)
    assert record["status"] == "fail"
    assert found(record) == [("src/placescout/lookup.py", 2, APP_RULE)]
    assert APP_RULE != FASTAPI_RULE
    message = record["violations"][0]["message"]
    assert "placescout.app" in message and "no other production module" in message


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ("import placescout.app\n", 1),
        ("from placescout import app\n", 1),
        ("from placescout.app import create_app\n", 1),
        ("from . import app\n", 1),
        ("from .app import create_app\n", 1),
        ("x = 1\n\n\ndef f():\n    import placescout.app\n", 5),
    ],
)
def test_every_app_import_spelling_fails(tmp_path, source, line):  # AC-2.2
    record = check(make_tree(tmp_path, {"app.py": APP, "geo.py": source}))
    assert record["status"] == "fail"
    assert found(record) == [("src/placescout/geo.py", line, APP_RULE)]


def test_app_may_import_others_and_tests_may_import_app(tmp_path):  # AC-2.3
    app_side = make_tree(
        tmp_path / "a",
        {
            "app.py": "import fastapi\nfrom placescout import fetch, lookup, models, settings\n",
            "fetch.py": "",
            "lookup.py": "",
            "models.py": "",
            "settings.py": "",
        },
    )
    like = make_tree(
        tmp_path / "b",
        {
            "app.py": APP,
            "application.py": "",
            "app_helpers.py": "",
            "geo.py": "# placescout.app\nfrom placescout import application\nimport placescout.app_helpers\n",
        },
    )
    with_tests = make_tree(
        tmp_path / "c",
        {
            "app.py": APP,
            "/tests/test_x.py": "from placescout.app import create_app\nimport fastapi\n",
        },
    )
    for root in (app_side, like, with_tests):
        record = check(root)
        assert (record["status"], record["violations"]) == ("pass", [])


def test_both_rules_reported_each_under_own_rule(tmp_path):  # AC-2.4
    root = make_tree(
        tmp_path,
        {
            "app.py": APP,
            "fetch.py": "import fastapi\n",
            "lookup.py": "from placescout.app import create_app\n",
        },
    )
    record = check(root)
    assert record["status"] == "fail"
    assert found(record) == [
        ("src/placescout/fetch.py", 1, FASTAPI_RULE),
        ("src/placescout/lookup.py", 1, APP_RULE),
    ]
    for violation in record["violations"]:
        assert set(violation) == {"file", "line", "rule", "message"}


def test_repository_package_passes():  # AC-3.1
    record = check(ROOT)
    assert record["id"] == "architecture"
    assert record["status"] == "pass"
    assert record["violations"] == []
    assert record["title"] and record["summary"]


def test_injected_import_into_real_package_fails(tmp_path):  # AC-3.2
    def copy(name: str, extra: str) -> Path:
        root = tmp_path / name
        shutil.copytree(
            ROOT / "src" / "placescout",
            root / "src" / "placescout",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        geo = root / "src" / "placescout" / "geo.py"
        text = geo.read_text()
        if not text.endswith("\n"):
            text += "\n"
        geo.write_text(text + extra)
        return root

    control = check(copy("control", ""))
    assert (control["status"], control["violations"]) == ("pass", [])

    a = copy("a", "import fastapi\n")
    last = len((a / "src/placescout/geo.py").read_text().splitlines())
    assert found(check(a)) == [("src/placescout/geo.py", last, FASTAPI_RULE)]

    b = copy("b", "from placescout.app import create_app\n")
    last = len((b / "src/placescout/geo.py").read_text().splitlines())
    assert found(check(b)) == [("src/placescout/geo.py", last, APP_RULE)]


def test_result_independent_of_cwd(tmp_path, monkeypatch):  # AC-3.3
    fixture = make_tree(tmp_path / "fx", {"app.py": APP, "fetch.py": "import fastapi\n"})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert check(ROOT)["status"] == "pass"
    assert found(check(fixture)) == [("src/placescout/fetch.py", 1, FASTAPI_RULE)]


def test_runs_under_the_existing_pytest_step():  # AC-3.4
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    steps = yaml.safe_load(ci)["jobs"]["test"]["steps"]
    pytest_steps = [s for s in steps if "pytest" in s.get("run", "")]
    assert len(pytest_steps) == 1
    assert "lint-imports" not in ci and "import-linter" not in ci


def section() -> str:
    readme = (ROOT / "README.md").read_text()
    parts = readme.split("\n## ")
    matching = [p for p in parts if "placescout.app" in p and "`architecture`" in p]
    assert len(matching) == 1
    return matching[0]


def test_readme_documents_boundary():  # AC-4.1
    text = section()
    lowered = text.lower()
    for needle in ("placescout.app", "fastapi", "import", "import-linter", "`architecture`"):
        assert needle in lowered
    assert "only `placescout.app` may import fastapi" in lowered
    assert "no other production module" in lowered


def test_readme_scope_and_tests_exemption():  # AC-4.2
    text = section()
    assert "`src/placescout`" in text
    sentences = text.replace("\n", " ").split(". ")
    assert any("tests" in s.lower() and "app" in s.lower() and "may import" in s for s in sentences)
    assert "layer" not in text.lower()
