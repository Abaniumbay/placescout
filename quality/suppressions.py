"""Report new lint, type and coverage suppressions compared with a base ref.

Entry point: ``check(root, base)`` returns a quality check record::

    {"id", "title", "status": "pass" | "fail", "summary", "violations": [...]}

A violation has ``file`` (repository-relative, forward slashes), ``line`` (only when
one exists), ``rule`` and ``message``. Standard library only.
"""

from __future__ import annotations

import configparser
import difflib
import io
import re
import subprocess
import tokenize
import tomllib
from pathlib import Path
from typing import Any

CHECK_ID = "suppressions"
TITLE = "No new lint, type or coverage suppressions"

_CODES = r"[A-Za-z]+[0-9]+(?:[\s,]+[A-Za-z]+[0-9]+)*"
_NOQA = re.compile(rf"#\s*(?:ruff:\s*)?noqa\b(?::\s*({_CODES}))?", re.IGNORECASE)
_TYPE_IGNORE = re.compile(r"#\s*type:\s*ignore\b", re.IGNORECASE)
_NO_COVER = re.compile(r"#\s*pragma:\s*no\s*cover\b", re.IGNORECASE)

# A directive is (kind, codes); codes is None for a bare directive.
Directive = tuple[str, frozenset[str] | None]

_RULE = {"noqa": "noqa", "type-ignore": "type-ignore", "no-cover": "pragma-no-cover"}
_LABEL = {"noqa": "# noqa", "type-ignore": "# type: ignore", "no-cover": "# pragma: no cover"}


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def _show(root: Path, base: str, path: str, base_paths: set[str]) -> str:
    return _git(root, "show", f"{base}:{path}") if path in base_paths else ""


def _line_directives(text: str) -> dict[int, list[Directive]]:
    """Directives found in real Python comments, by 1-based line number."""
    found: dict[int, list[Directive]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type != tokenize.COMMENT:
                continue
            for m in _NOQA.finditer(tok.string):
                codes = m.group(1)
                parsed = frozenset(c.upper() for c in re.split(r"[\s,]+", codes)) if codes else None
                found.setdefault(tok.start[0], []).append(("noqa", parsed))
            if _TYPE_IGNORE.search(tok.string):
                found.setdefault(tok.start[0], []).append(("type-ignore", None))
            if _NO_COVER.search(tok.string):
                found.setdefault(tok.start[0], []).append(("no-cover", None))
    except tokenize.TokenError, SyntaxError:
        pass  # keep what was tokenised before the error
    return found


def _new_in_line(old: list[Directive], new: list[Directive]) -> list[tuple[str, str]]:
    """Messages for directives in `new` that are not already covered by `old`."""
    messages = []
    for kind, codes in new:
        before = [c for k, c in old if k == kind]
        label = _LABEL[kind]
        if not before:
            shown = f"{label}: {', '.join(sorted(codes))}" if codes else label
            messages.append((kind, f"new `{shown}` suppression (base: none on this line)"))
        elif kind == "noqa":
            if any(c is None for c in before):
                continue
            if codes is None:
                messages.append(
                    (kind, "noqa widened to a bare blanket `# noqa` (base: coded noqa)")
                )
                continue
            added = codes - frozenset().union(*before)
            if added:
                text = f"noqa widened: adds code {', '.join(sorted(added))} (base: coded noqa)"
                messages.append((kind, text))
    return messages


def _python_violations(path: str, old_text: str, new_text: str) -> list[dict[str, Any]]:
    old_dirs = _line_directives(old_text)
    new_dirs = _line_directives(new_text)
    if not new_dirs:
        return []
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    violations = []
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("equal", "delete"):
            continue
        for k, j in enumerate(range(j1, j2)):
            new = new_dirs.get(j + 1)
            if not new:
                continue
            old = old_dirs.get(i1 + k + 1, []) if tag == "replace" and i1 + k < i2 else []
            for kind, message in _new_in_line(old, new):
                violations.append(
                    {"file": path, "line": j + 1, "rule": _RULE[kind], "message": message}
                )
    return violations


# --- configuration -------------------------------------------------------------------


def _as_set(value: Any) -> set[str]:
    return {str(v) for v in value} if isinstance(value, list) else set()


def _ruff_scopes(data: dict[str, Any]) -> list[dict[str, Any]]:
    lint = data.get("lint")
    return [data, lint] if isinstance(lint, dict) else [data]


def _ruff_settings(data: dict[str, Any]) -> dict[str, dict[str, set[str]]]:
    """Ruff suppression settings: rule -> {group: entries}."""
    ignore: set[str] = set()
    exclude: set[str] = set()
    per_file: dict[str, set[str]] = {}
    for scope in _ruff_scopes(data):
        for key in ("ignore", "extend-ignore"):
            ignore |= _as_set(scope.get(key))
        for key in ("exclude", "extend-exclude"):
            exclude |= _as_set(scope.get(key))
        for key in ("per-file-ignores", "extend-per-file-ignores"):
            table = scope.get(key)
            if isinstance(table, dict):
                for pattern, codes in table.items():
                    per_file.setdefault(pattern, set()).update(_as_set(codes))
    return {
        "ruff-ignore": {"": ignore},
        "ruff-exclude": {"": exclude},
        "ruff-per-file-ignores": per_file,
    }


def _coverage_from_toml(data: dict[str, Any]) -> dict[str, dict[str, set[str]]]:
    cov = data.get("tool", {}).get("coverage", {})
    run, report = cov.get("run", {}), cov.get("report", {})
    lines = _as_set(report.get("exclude_lines")) | _as_set(report.get("exclude_also"))
    omit = _as_set(run.get("omit")) | _as_set(report.get("omit"))
    return {"coverage-exclude": {"": lines}, "coverage-omit": {"": omit}}


def _coverage_from_ini(text: str) -> dict[str, dict[str, set[str]]]:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    parser.read_string(text)

    def values(section: str, option: str) -> set[str]:
        if not parser.has_option(section, option):
            return set()
        return {v.strip() for v in parser.get(section, option).splitlines() if v.strip()}

    lines = values("report", "exclude_lines") | values("report", "exclude_also")
    omit = values("run", "omit") | values("report", "omit")
    return {"coverage-exclude": {"": lines}, "coverage-omit": {"": omit}}


def _config_texts(root: Path, base: str, base_paths: set[str], name: str) -> tuple[str, str]:
    current = root / name
    new = current.read_text(encoding="utf-8") if current.is_file() else ""
    return _show(root, base, name, base_paths), new


def _config_settings(name: str, text: str) -> dict[str, dict[str, set[str]]]:
    if not text.strip():
        return {}
    if name == ".coveragerc":
        return _coverage_from_ini(text)
    data = tomllib.loads(text)
    if name == "pyproject.toml":
        merged = _ruff_settings(data.get("tool", {}).get("ruff", {}))
        return merged | _coverage_from_toml(data)
    return _ruff_settings(data)


_WHAT = {
    "ruff-ignore": "Ruff global ignore",
    "ruff-exclude": "Ruff file exclusion",
    "ruff-per-file-ignores": "Ruff per-file-ignores",
    "coverage-exclude": "coverage exclusion",
    "coverage-omit": "coverage omit",
}


def _fmt(values: set[str]) -> str:
    return ", ".join(sorted(values)) if values else "none"


def _config_violations(name: str, old_text: str, new_text: str) -> list[dict[str, Any]]:
    old = _config_settings(name, old_text)
    new = _config_settings(name, new_text)
    violations = []
    for rule, groups in new.items():
        for group, entries in sorted(groups.items()):
            before = old.get(rule, {}).get(group, set())
            added = entries - before
            if not added:
                continue
            scope = f" for pattern '{group}'" if group else ""
            violations.append(
                {
                    "file": name,
                    "rule": rule,
                    "message": (
                        f"{_WHAT[rule]} widened{scope}: added {_fmt(added)}; "
                        f"limit: no new entries; base: {_fmt(before)}"
                    ),
                }
            )
    return violations


CONFIG_FILES = ("pyproject.toml", "ruff.toml", ".ruff.toml", ".coveragerc")


def check(root: Path, base: str = "main") -> dict[str, Any]:
    """Compare the working tree under `root` with `base` and report new suppressions."""
    root = Path(root)
    try:
        _git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    except ValueError as exc:
        raise ValueError(f"cannot resolve base ref {base!r}") from exc
    try:
        point = _git(root, "merge-base", base, "HEAD").strip()
    except ValueError as exc:
        raise ValueError(f"no merge base between {base!r} and HEAD") from exc
    base_paths = set(_git(root, "ls-tree", "-r", "--name-only", "-z", point).split("\0"))
    # Map each changed path to the path holding its text at the merge base (renames).
    changed: dict[str, str] = {}
    fields = _git(root, "diff", "--name-status", "-z", "-M", point).split("\0")
    i = 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        if status[0] in "RC":
            changed[fields[i + 2]] = fields[i + 1]
            i += 3
        else:
            changed[fields[i + 1]] = fields[i + 1]
            i += 2
    for path in _git(root, "ls-files", "-o", "--exclude-standard", "-z").split("\0"):
        if path:
            changed.setdefault(path, path)
    base = point
    violations: list[dict[str, Any]] = []
    for path in sorted(p for p in changed if p.endswith(".py")):
        old_path = changed[path]
        file = root / path
        if not file.is_file():
            continue
        new_text = file.read_text(encoding="utf-8", errors="replace")
        old_text = _show(root, base, old_path, base_paths)
        violations += _python_violations(path, old_text, new_text)
    for name in CONFIG_FILES:
        old_text, new_text = _config_texts(root, base, base_paths, name)
        violations += _config_violations(name, old_text, new_text)
    count = len(violations)
    return {
        "id": CHECK_ID,
        "title": TITLE,
        "status": "fail" if violations else "pass",
        "summary": (
            f"{count} new suppression(s) compared with {base}"
            if violations
            else f"No new suppressions compared with {base}"
        ),
        "violations": violations,
    }
