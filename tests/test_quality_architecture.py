from pathlib import Path

from quality.architecture import architecture_check

ROOT = Path(__file__).resolve().parent.parent


def package(root: Path, modules: dict[str, str]) -> Path:
    """A placescout package under root/src with the given modules, beside an app module."""
    package = root / "src" / "placescout"
    package.mkdir(parents=True)
    files = {"__init__.py": "", "app.py": "from fastapi import FastAPI\n", **modules}
    for name, source in files.items():
        (package / name).write_text(source)
    return root


def messages(root: Path):
    result = architecture_check(root)
    return [(v.file, v.line, v.message) for v in result.violations]


def test_a_fastapi_import_outside_the_app_fails(tmp_path):
    root = package(tmp_path, {"geo.py": "import math\nfrom fastapi import HTTPException\n"})

    assert messages(root) == [
        (
            "src/placescout/geo.py",
            2,
            "imports fastapi: Only placescout.app imports FastAPI (only-app-imports-fastapi)",
        )
    ]


def test_an_import_of_the_app_from_another_module_fails(tmp_path):
    root = package(tmp_path, {"lookup.py": "from placescout import app\n"})

    assert messages(root) == [
        (
            "src/placescout/lookup.py",
            1,
            "imports placescout.app: No production module imports placescout.app "
            "(nothing-imports-app)",
        )
    ]


def test_the_current_production_package_passes():
    assert architecture_check(ROOT).status == "pass"


def test_the_readme_documents_the_boundary():
    readme = (ROOT / "README.md").read_text()

    assert (
        "Only `placescout.app` imports FastAPI, and no other production module imports "
        "`placescout.app`." in readme
    )
