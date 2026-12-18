"""New suppressions in a change: directives in Python comments and wider Ruff or coverage scopes."""

import io
import re
import tokenize
import tomllib
from collections import Counter
from collections.abc import Callable
from pathlib import PurePosixPath

from quality.diff import FileChange
from quality.report import Check, Violation

DIRECTIVES = (
    ("lint", re.compile(r"#\s*(?:ruff\s*:\s*)?noqa\b(?::[\s\w,]*\w)?", re.I)),
    ("lint", re.compile(r"#\s*pylint\s*:\s*disable\S*", re.I)),
    ("formatting", re.compile(r"#\s*fmt\s*:\s*(?:off|skip)\b", re.I)),
    ("type", re.compile(r"#\s*type\s*:\s*ignore\b(?:\[[^\]]*\])?", re.I)),
    ("type", re.compile(r"#\s*(?:pyright\s*:\s*ignore|mypy\s*:\s*ignore-errors)\S*", re.I)),
    ("coverage", re.compile(r"#\s*pragma\s*:\s*no\s*(?:cover|branch)\b", re.I)),
)
# Settings whose list may only shrink: each entry excludes more from a tool.
WIDENING_LISTS = (
    ("tool.ruff.exclude", "Excludes more files from Ruff"),
    ("tool.ruff.extend-exclude", "Excludes more files from Ruff"),
    ("tool.ruff.lint.exclude", "Excludes more files from Ruff's linter"),
    ("tool.ruff.lint.ignore", "Ignores more Ruff rules everywhere"),
    ("tool.ruff.lint.extend-ignore", "Ignores more Ruff rules everywhere"),
    ("tool.ruff.ignore", "Ignores more Ruff rules everywhere"),
    ("tool.ruff.extend-ignore", "Ignores more Ruff rules everywhere"),
    ("tool.coverage.run.omit", "Excludes more files from coverage"),
    ("tool.coverage.report.omit", "Excludes more files from coverage"),
    ("tool.coverage.report.exclude_lines", "Excludes more lines from coverage"),
    ("tool.coverage.report.exclude_also", "Excludes more lines from coverage"),
)
# Settings whose list may only grow: each entry is a rule set Ruff checks.
NARROWING_LISTS = (
    ("tool.ruff.lint.select", "Checks fewer Ruff rules"),
    ("tool.ruff.lint.extend-select", "Checks fewer Ruff rules"),
)
PER_FILE = (
    "tool.ruff.lint.per-file-ignores",
    "tool.ruff.lint.extend-per-file-ignores",
    "tool.ruff.per-file-ignores",
    "tool.ruff.extend-per-file-ignores",
)
# Ruff and coverage.py also read these; the check compares only pyproject.toml, so any change to
# one is reported rather than trusted.
OTHER_CONFIGURATION = {"ruff.toml", ".ruff.toml", ".coveragerc"}


def directives(text: str) -> list[tuple[str, str]]:
    found = []
    for kind, pattern in DIRECTIVES:
        found.extend((kind, " ".join(match.group(0).split())) for match in pattern.finditer(text))
    return found


def comments(source: str) -> dict[int, str]:
    """The comment on each line, read with Python's tokenizer so text in strings is not one."""
    found: dict[int, str] = {}
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                found[token.start[0]] = token.string
    except tokenize.TokenError, SyntaxError:
        # A file the tokenizer cannot read is judged line by line, from the first # on.
        for number, line in enumerate(source.splitlines(), start=1):
            if "#" in line:
                found[number] = line[line.index("#") :]
    return found


def new_directives(change: FileChange, head: str) -> list[Violation]:
    """Directives on added lines beyond those their hunk removed, as an edited line keeps them."""
    on_line = comments(head)
    violations = []
    for hunk in change.hunks:
        kept = Counter(d for text in hunk.removed for d in directives(text))
        for line in hunk.added:
            for kind, directive in directives(on_line.get(line, "")):
                if kept[(kind, directive)] > 0:
                    kept[(kind, directive)] -= 1
                    continue
                violations.append(
                    Violation(
                        change.path,
                        f"Adds a {kind} suppression ({directive}) (no-new-suppressions)",
                        line=line,
                    )
                )
    return violations


def setting(config: dict, dotted: str) -> object:
    value: object = config
    for key in dotted.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def entries(config: dict, dotted: str) -> list[str]:
    value = setting(config, dotted)
    return [str(entry) for entry in value] if isinstance(value, list) else []


def line_of(source: str, needle: str) -> int | None:
    for number, line in enumerate(source.splitlines(), start=1):
        if needle in line:
            return number
    return None


def scope_changes(base: str, head: str) -> list[Violation]:
    """Each way pyproject.toml's head widens Ruff's or coverage.py's exemptions from the base."""
    before, after = tomllib.loads(base), tomllib.loads(head)
    violations = []

    def report(message: str, needle: str) -> None:
        violations.append(
            Violation(
                "pyproject.toml", f"{message} (no-wider-exemptions)", line=line_of(head, needle)
            )
        )

    for dotted, rule in WIDENING_LISTS:
        for entry in sorted(set(entries(after, dotted)) - set(entries(before, dotted))):
            report(f'{rule}: {dotted} gains "{entry}"', f'"{entry}"')
    for dotted, rule in NARROWING_LISTS:
        for entry in sorted(set(entries(before, dotted)) - set(entries(after, dotted))):
            report(f'{rule}: {dotted} loses "{entry}"', dotted.rsplit(".", 1)[-1])
    for dotted in PER_FILE:
        old, new = setting(before, dotted), setting(after, dotted)
        old = old if isinstance(old, dict) else {}
        for pattern, codes in (new if isinstance(new, dict) else {}).items():
            gained = set(codes) - set(old.get(pattern, []))
            for code in sorted(gained):
                report(
                    f'Ignores more Ruff rules in some files: {dotted} gives "{pattern}" {code}',
                    f'"{pattern}"',
                )
    return violations


def evaluate_suppressions(
    changes: list[FileChange],
    read_head: Callable[[str], str | None],
    read_base: Callable[[str], str | None],
) -> Check:
    """Fails for each new suppression directive and each widened tool exemption."""
    violations: list[Violation] = []
    for change in changes:
        name = PurePosixPath(change.path).name
        if name in OTHER_CONFIGURATION:
            violations.append(
                Violation(
                    change.path,
                    f"Changes {name}, which this check does not compare: "
                    "configure Ruff and coverage.py in pyproject.toml (other-tool-configuration)",
                )
            )
        elif change.path == "pyproject.toml":
            base = read_base(change.base_path) if change.base_path else None
            violations.extend(scope_changes(base or "", read_head(change.path) or ""))
        elif change.path.endswith(".py"):
            head = read_head(change.path)
            if head is not None:
                violations.extend(new_directives(change, head))
    summary = (
        f"{len(violations)} new suppression{'' if len(violations) == 1 else 's'} or exclusion"
        f"{'' if len(violations) == 1 else 's'}"
        if violations
        else "No new suppressions or exclusions"
    )
    return Check("suppressions", "Suppressions and exclusions", summary, violations)
