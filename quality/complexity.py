"""Complexity of the Python functions a change adds or modifies, measured with Lizard."""

import re
from collections.abc import Callable
from dataclasses import dataclass

import lizard

from quality.diff import FileChange
from quality.report import Check, Violation

MEASURED = re.compile(r"^src/placescout/.+\.py$")
METRICS = (
    ("cyclomatic_complexity", "cyclomatic complexity"),
    ("lines_of_code", "lines of code"),
    ("parameters", "parameters"),
)


@dataclass(frozen=True)
class Function:
    key: str
    name: str
    start: int
    end: int
    cyclomatic_complexity: int
    lines_of_code: int
    parameters: int


def measure(path: str, source: str) -> list[Function]:
    """Each function in the source, keyed by its qualified name and its occurrence among equals."""
    seen: dict[str, int] = {}
    functions = []
    for info in lizard.analyze_file.analyze_source_code(path, source).function_list:
        occurrence = seen.get(info.long_name, 0)
        seen[info.long_name] = occurrence + 1
        functions.append(
            Function(
                key=f"{info.long_name}#{occurrence}",
                name=info.name,
                start=info.start_line,
                end=info.end_line,
                cyclomatic_complexity=info.cyclomatic_complexity,
                lines_of_code=info.nloc,
                parameters=info.parameter_count,
            )
        )
    return functions


def evaluate_complexity(
    changes: list[FileChange],
    read_head: Callable[[str], str | None],
    read_base: Callable[[str], str | None],
    limits: dict[str, int],
) -> Check:
    """Fails for a changed function over a limit, unless that metric is no worse than on main."""
    violations: list[Violation] = []
    changed = 0
    for change in changes:
        if not MEASURED.match(change.path) or not change.added:
            continue
        head = read_head(change.path)
        if head is None:
            continue
        base_source = read_base(change.base_path) if change.base_path else None
        base = {f.key: f for f in measure(change.base_path or "", base_source or "")}
        for function in measure(change.path, head):
            if not any(function.start <= line <= function.end for line in change.added):
                continue
            changed += 1
            before = base.get(function.key)
            for metric, label in METRICS:
                value, limit = getattr(function, metric), limits[metric]
                base_value = getattr(before, metric) if before else None
                if value <= limit or (base_value is not None and value <= base_value):
                    continue
                on_base = f" ({base_value} on the base branch)" if base_value is not None else ""
                violations.append(
                    Violation(
                        file=change.path,
                        line=function.start,
                        message=f"{function.name}(): {label} {value}, limit {limit}{on_base}",
                    )
                )
    failing = len({(v.file, v.line) for v in violations})
    summary = (
        f"{failing} of {changed} changed functions over a limit"
        if violations
        else f"{changed} changed functions within the limits"
    )
    return Check("complexity", "Complexity of changed functions", summary, violations)
