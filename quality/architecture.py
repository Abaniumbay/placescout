"""Report violations of the production import boundary with import-linter.

Entry point: ``check(root)`` returns a quality check record::

    {"id", "title", "status": "pass" | "fail", "summary", "violations": [...]}

A violation has ``file`` (repository-relative, forward slashes), ``line``, ``rule`` and
``message``. The rules live in ``quality/importlinter.ini``: only ``placescout.app`` may
import FastAPI, and no other module of ``src/placescout`` may import ``placescout.app``.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from importlinter import configuration
from importlinter.application.use_cases import create_report, read_user_options
from importlinter.contracts.forbidden import ForbiddenContract
from importlinter.domain.contract import registry

CHECK_ID = "architecture"
TITLE = "Production import boundary (FastAPI and placescout.app)"
PACKAGE = "placescout"
CONFIG = Path(__file__).resolve().parent / "importlinter.ini"

# contract name in importlinter.ini -> (rule id, message tail)
_RULES = {
    "Only placescout.app may import fastapi": (
        "fastapi-only-in-app",
        "imports fastapi; limit: only placescout.app may import fastapi",
    ),
    "No other production module may import placescout.app": (
        "app-not-imported",
        "imports placescout.app; limit: no other production module may import placescout.app",
    ),
}


@contextlib.contextmanager
def _source_tree(src: Path) -> Iterator[None]:
    """Make `src` the only place `placescout` is found, whatever the cwd or sys.path say."""
    saved_path = list(sys.path)
    saved = {
        name: mod
        for name, mod in sys.modules.items()
        if name == PACKAGE or name.startswith(PACKAGE + ".")
    }
    for name in saved:
        del sys.modules[name]
    sys.path.insert(0, str(src))
    try:
        yield
    finally:
        for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
            del sys.modules[name]
        sys.modules.update(saved)
        sys.path[:] = saved_path


def _module_file(module: str, root: Path) -> str:
    base = root.joinpath("src", *module.split("."))
    path = base / "__init__.py" if base.is_dir() else base.with_suffix(".py")
    return path.relative_to(root).as_posix()


def _record(violations: list[dict[str, Any]], summary: str) -> dict[str, Any]:
    return {
        "id": CHECK_ID,
        "title": TITLE,
        "status": "fail" if violations else "pass",
        "summary": summary,
        "violations": violations,
    }


def _failure(file: str, message: str) -> dict[str, Any]:
    violation = {"file": file, "line": None, "rule": "analysis", "message": message}
    return _record([violation], "The production package could not be analysed")


def check(root: Path) -> dict[str, Any]:
    """Check the import boundary of `root`/src/placescout."""
    root = Path(root).resolve()
    src = root / "src"
    if not (src / PACKAGE / "__init__.py").is_file():
        return _failure(
            "src/placescout", "package not found: src/placescout/__init__.py is missing"
        )
    try:
        configuration.configure()
        registry.register(ForbiddenContract, "forbidden")
        with _source_tree(src):
            report = create_report(read_user_options(str(CONFIG)), cache_dir=None)
    except Exception as exc:
        return _failure("src/placescout", f"import analysis failed: {type(exc).__name__}: {exc}")
    if report.could_not_run:
        return _failure("src/placescout", "import-linter could not run the contracts")
    violations: list[dict[str, Any]] = []
    for contract, result in report.get_contracts_and_checks():
        rule = _RULES[contract.name]
        for upstream in result.metadata["invalid_chains"]:
            for chain in upstream["chains"]:
                for link in chain:
                    file = _module_file(link["importer"], root)
                    for line in link["line_numbers"]:
                        violations.append(
                            {
                                "file": file,
                                "line": line,
                                "rule": rule[0],
                                "message": f"{link['importer']} {rule[1]}",
                            }
                        )
    violations.sort(key=lambda v: (v["file"], v["line"], v["rule"]))
    count = len(violations)
    summary = (
        f"{count} import boundary violation(s) in src/placescout"
        if count
        else "src/placescout respects the import boundary"
    )
    return _record(violations, summary)
