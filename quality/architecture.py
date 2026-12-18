"""PlaceScout's production import boundary, checked with import-linter (quality/importlinter.toml).

Run as a module, it lints the placescout package first on PYTHONPATH and prints the broken imports
as JSON. architecture_check runs it in a fresh interpreter, so the package it judges is the one in
the given source directory rather than one this process already imported.
"""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

from quality.report import Check, Violation

CONFIG = Path(__file__).with_name("importlinter.toml")
TITLE = "Import boundaries"


def lint() -> dict:
    # import-linter's report API registers its contract types only inside its CLI entry point.
    from importlinter import configuration
    from importlinter.application import use_cases

    configuration.configure()
    use_cases._register_built_in_contract_types()
    report = use_cases.create_report(use_cases.read_user_options(str(CONFIG)), cache_dir=None)
    if report.could_not_run:
        raise RuntimeError(f"import-linter could not run: {report.could_not_run}")
    broken = []
    for contract, check in report.get_contracts_and_checks():
        for invalid in check.metadata.get("invalid_chains", []):
            for chain in invalid["chains"]:
                link = chain[0]
                broken.append(
                    {
                        "contract": contract.name,
                        "importer": link["importer"],
                        "imported": link["imported"],
                        "line": min(link["line_numbers"]),
                    }
                )
    return {"broken": broken}


def module_file(src: Path, root: Path, module: str) -> str:
    base = src.joinpath(*module.split("."))
    path = base / "__init__.py" if base.is_dir() else base.with_suffix(".py")
    return path.relative_to(root).as_posix()


def architecture_check(root: Path, src: Path | None = None) -> Check:
    """Fails for each production import that breaks a contract in quality/importlinter.toml."""
    src = (src or root / "src").resolve()
    root = root.resolve()
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(src), str(CONFIG.parent.parent)]),
    }
    result = subprocess.run(
        [sys.executable, "-m", "quality.architecture"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "import-linter failed")
    linted = json.loads(result.stdout)
    rules = {
        c["name"]: c["id"]
        for c in tomllib.loads(CONFIG.read_text())["tool"]["importlinter"]["contracts"]
    }
    violations = [
        Violation(
            module_file(src, root, broken["importer"]),
            f"imports {broken['imported']}: {broken['contract']} ({rules[broken['contract']]})",
            line=broken["line"],
        )
        for broken in linted["broken"]
    ]
    summary = (
        f"{len(violations)} {'import breaks' if len(violations) == 1 else 'imports break'} "
        "the production import boundary"
        if violations
        else "The production import boundary holds"
    )
    return Check("architecture", TITLE, summary, violations)


if __name__ == "__main__":
    print(json.dumps(lint()))
