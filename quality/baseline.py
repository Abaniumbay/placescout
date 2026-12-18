"""Fetches main's coverage baseline: the Cobertura XML of the latest successful CI run on main.

Usage: python -m quality.baseline --out coverage-baseline   (needs gh, GH_TOKEN, GITHUB_REPOSITORY)
No such run or artifact is the normal case before main publishes one: it says so and writes
nothing. Any failure to ask GitHub exits nonzero, so an outage never passes for a missing baseline.
"""

import argparse
import json
import os
import subprocess
import sys

ARTIFACT = "quality-coverage-baseline"
WORKFLOW = "CI"


def gh(*args: str) -> str:
    result = subprocess.run(["gh", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def fetch(repository: str, out: str) -> str:
    runs = json.loads(
        gh(
            "run",
            "list",
            "--repo",
            repository,
            "--workflow",
            WORKFLOW,
            "--branch",
            "main",
            "--event",
            "push",
            "--status",
            "success",
            "--limit",
            "1",
            "--json",
            "databaseId",
        )
    )
    if not runs:
        return f"No successful {WORKFLOW} run on main yet: no coverage baseline."
    run = runs[0]["databaseId"]
    listing = json.loads(
        gh("api", f"repos/{repository}/actions/runs/{run}/artifacts?name={ARTIFACT}")
    )
    if not any(a["name"] == ARTIFACT and not a["expired"] for a in listing["artifacts"]):
        return f"{WORKFLOW} run {run} has no {ARTIFACT} artifact: no coverage baseline."
    gh("run", "download", str(run), "--repo", repository, "--name", ARTIFACT, "--dir", out)
    return f"Fetched the coverage baseline of {WORKFLOW} run {run}."


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    repository = os.environ.get("GITHUB_REPOSITORY")
    if not repository:
        print("GITHUB_REPOSITORY must name the repository (owner/name).", file=sys.stderr)
        return 2
    try:
        print(fetch(repository, args.out))
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
