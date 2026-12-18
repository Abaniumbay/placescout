import os
import subprocess
import sys
from pathlib import Path

import pytest

# A stand-in for the gh CLI: answers run list and the artifact listing from the environment, and
# writes a Cobertura file on download.
FAKE_GH = """#!/bin/sh
case "$1 $2" in
  "run list") printf '%s' "$FAKE_RUNS" ;;
  "run download") while [ "$1" != "--dir" ]; do shift; done; mkdir -p "$2";
    echo '<coverage lines-covered="3" lines-valid="4"/>' > "$2/coverage.xml" ;;
  api*) if [ -n "$FAKE_API_FAILS" ]; then echo "HTTP 502" >&2; exit 1; fi;
    printf '%s' "$FAKE_ARTIFACTS" ;;
esac
"""
ARTIFACT = '{"artifacts":[{"name":"quality-coverage-baseline","expired":false}]}'


def fetch(tmp_path: Path, runs='[{"databaseId":7}]', artifacts=ARTIFACT, api_fails=False):
    if sys.platform == "win32":
        pytest.skip("the fake gh is a shell script")
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    out = tmp_path / "baseline"
    environment = {
        **os.environ,
        "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "owner/placescout",
        "FAKE_RUNS": runs,
        "FAKE_ARTIFACTS": artifacts,
        "FAKE_API_FAILS": "1" if api_fails else "",
    }
    result = subprocess.run(
        [sys.executable, "-m", "quality.baseline", "--out", str(out)],
        env=environment,
        capture_output=True,
        text=True,
    )
    return result.returncode, (out / "coverage.xml").is_file()


def test_downloads_the_artifact_of_the_latest_successful_run_on_main(tmp_path):
    assert fetch(tmp_path) == (0, True)


def test_a_run_without_the_artifact_is_an_absent_baseline(tmp_path):
    assert fetch(tmp_path, artifacts='{"artifacts":[]}') == (0, False)


def test_no_successful_run_yet_is_an_absent_baseline(tmp_path):
    assert fetch(tmp_path, runs="[]") == (0, False)


def test_a_failure_to_ask_github_is_an_error(tmp_path):
    assert fetch(tmp_path, api_fails=True)[0] != 0
