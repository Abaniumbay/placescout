"""The `complexity` quality check: complexity regressions in changed Python functions."""

import ast
import contextlib
import json
import subprocess
from pathlib import Path

import lizard

DEFAULT_LIMITS = Path(__file__).resolve().parent / "limits.json"

# (limits key, Lizard attribute, name used in messages)
METRICS = (
    ("max_cyclomatic", "cyclomatic_complexity", "cyclomatic complexity"),
    ("max_lines_of_code", "nloc", "lines of code"),
    ("max_parameters", "parameter_count", "parameters"),
)


def _git(repo_root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args], cwd=repo_root, capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout


def _qualified_names(source: str) -> dict[int, str]:
    """Map each function's start line to its dotted name (Lizard does not qualify methods)."""
    names: dict[int, str] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                names[child.lineno] = f"{prefix}{child.name}"
                walk(child, f"{prefix}{child.name}.<locals>.")
            else:
                walk(child, prefix)

    with contextlib.suppress(SyntaxError):
        walk(ast.parse(source), "")
    return names


def _functions(path: str, source: str) -> dict[tuple[str, int], object]:
    """Key every function by (qualified name, occurrence index in source order)."""
    qualified = _qualified_names(source)
    found = lizard.analyze_file.analyze_source_code(path, source).function_list
    seen: dict[str, int] = {}
    result: dict[tuple[str, int], object] = {}
    for f in sorted(found, key=lambda f: f.start_line):
        name = qualified.get(f.start_line, f.name)
        result[(name, seen.get(name, 0))] = f
        seen[name] = seen.get(name, 0) + 1
    return result


def _base_source(repo_root: Path, base_ref: str, path: str) -> str | None:
    done = subprocess.run(
        ["git", "show", f"{base_ref}:{path}"], cwd=repo_root, capture_output=True, text=True
    )
    return done.stdout if done.returncode == 0 else None


def _violations(path, name, func, base_func, limits) -> list[dict]:
    found = []
    for key, attr, label in METRICS:
        measured, limit = getattr(func, attr), limits[key]
        base = getattr(base_func, attr) if base_func is not None else None
        if measured <= limit or (base is not None and measured <= base):
            continue
        message = f"{name}: {label} {measured} exceeds limit {limit}"
        if base is not None:
            message += f" (base {base})"
        found.append({"file": path, "line": func.start_line, "message": message})
    return found


def check(repo_root, base_ref: str = "main", limits_path=None) -> dict:
    """Compare Python functions changed since `base_ref` with their base metrics."""
    repo_root = Path(repo_root)
    limits = json.loads(Path(limits_path or DEFAULT_LIMITS).read_text())["complexity"]
    _git(repo_root, "rev-parse", "--verify", "--quiet", f"{base_ref}^{{commit}}")
    changed = _git(
        repo_root, "diff", "--name-only", "--no-renames", "--diff-filter=AM", "-z",
        f"{base_ref}...HEAD",
    ).split("\0")  # fmt: skip
    violations: list[dict] = []
    paths = sorted(p for p in changed if p.endswith(".py"))
    for path in paths:
        current = _functions(path, _git(repo_root, "show", f"HEAD:{path}"))
        base_source = _base_source(repo_root, base_ref, path)
        base = _functions(path, base_source) if base_source is not None else {}
        for key, func in current.items():
            violations += _violations(path, key[0], func, base.get(key), limits)
    failed = bool(violations)
    return {
        "id": "complexity",
        "title": "Complexity of changed functions",
        "status": "fail" if failed else "pass",
        "summary": (
            f"{len(violations)} complexity regression(s) in {len(paths)} changed Python file(s)"
            if failed
            else f"No complexity regressions in {len(paths)} changed Python file(s)"
        ),
        "violations": violations,
    }
