# Agent guide for PlaceScout

PlaceScout is a Python 3.15 FastAPI service managed with uv. [README.md](README.md) describes what
it does, how it is configured, and its production import boundary.

## Commands

| Purpose | Command |
| --- | --- |
| Install dependencies | `uv sync --locked` |
| Tests | `uv run pytest -q` |
| Lint and format check | `uv run ruff check . && uv run ruff format --check .` |
| Tests with coverage, then the quality gate | `uv run pytest -q --cov=placescout --cov-report=xml:coverage.xml && uv run python -m quality` |

## Before you push

1. Tests, lint and the format check pass.
2. Commit, then run the quality gate (the last row above). It judges the committed change against
   `origin/main` and writes `quality-report.json`; CI runs the same gate and fails the pull request
   when it fails. Fix what it reports: never raise a limit in `quality/limits.json`, add a `noqa`,
   `type: ignore` or `pragma: no cover`, or widen a Ruff or coverage exemption to pass it.

## Rules

- Only `placescout.app` imports FastAPI, and no other production module imports `placescout.app`.
- Tests never touch the network; HTTP is mocked with `respx`.
- The repository is public: never write a real hostname, login, private address or secret.
