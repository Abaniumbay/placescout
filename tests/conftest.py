import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

Files = dict[str, str]


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def make_repository(root: Path, base: Files, change: Files) -> Path:
    """A Git repository whose main holds `base`, with `change` committed on a branch over it."""
    root.mkdir()
    git(root, "init", "--quiet", "--initial-branch=main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    for files, message in ((base, "base"), (change, "change")):
        for name, content in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(content)
        git(root, "add", "-A")
        git(root, "commit", "--quiet", "--allow-empty", "-m", message)
        if message == "base":
            git(root, "switch", "--quiet", "-c", "change")
    return root


@pytest.fixture
def repository(tmp_path: Path) -> Callable[[Files, Files], Path]:
    return lambda base, change: make_repository(tmp_path / "repository", base, change)
