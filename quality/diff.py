"""What a change adds, read from Git: changed files and the added lines of each."""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Hunk:
    removed: list[str] = field(default_factory=list)
    added: list[int] = field(default_factory=list)


@dataclass
class FileChange:
    path: str
    base_path: str | None
    added: dict[int, str] = field(default_factory=dict)
    hunks: list[Hunk] = field(default_factory=list)


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args], cwd=root, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def merge_base(root: Path, base: str) -> str:
    return git(root, "merge-base", base, "HEAD").strip()


def file_at(root: Path, commit: str, path: str) -> str | None:
    """The file's text at a commit, or None when it does not exist there."""
    result = subprocess.run(
        ["git", "show", f"{commit}:{path}"], cwd=root, capture_output=True, text=True
    )
    return result.stdout if result.returncode == 0 else None


HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_diff(text: str) -> list[FileChange]:
    """Files a unified diff leaves in place, with their added lines; deleted files are left out."""
    changes: list[FileChange] = []
    current: FileChange | None = None
    base_path: str | None = None
    line = 0
    in_hunk = False
    for raw in text.splitlines():
        if raw.startswith("diff --git "):
            current, base_path, in_hunk = None, None, False
        elif not in_hunk and raw.startswith("--- "):
            base_path = None if raw == "--- /dev/null" else raw[len("--- a/") :]
        elif not in_hunk and raw.startswith("+++ "):
            if raw != "+++ /dev/null":
                current = FileChange(path=raw[len("+++ b/") :], base_path=base_path)
                changes.append(current)
        elif match := HUNK.match(raw):
            line, in_hunk = int(match.group(1)), True
            if current is not None:
                current.hunks.append(Hunk())
        elif in_hunk and current is not None:
            if raw.startswith("+"):
                current.added[line] = raw[1:]
                current.hunks[-1].added.append(line)
                line += 1
            elif raw.startswith("-"):
                current.hunks[-1].removed.append(raw[1:])
            elif raw.startswith(" "):
                line += 1
    return changes


def changed_files(root: Path, base_commit: str) -> list[FileChange]:
    diff = git(
        root,
        "diff",
        "--unified=0",
        "--find-renames",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base_commit,
        "HEAD",
    )
    return parse_diff(diff)
