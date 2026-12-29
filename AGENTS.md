# Agent guide

## Quality check

The CI `test` job gates pull requests with the shared `Abaniumbay/quality-gate` action. It
runs after pytest has written `coverage.xml` and checks complexity, changed-line and total
coverage, architecture (import-linter) and suppressions. The limits and rules are in
`quality/config.toml`; do not raise a limit or add an exclusion. The import-linter contracts
are in `quality/importlinter.ini`.

To run the same check locally, run pytest with coverage first, then the tool
(see the action's README for installation):

```bash
uv run pytest -q --cov=placescout --cov-report=xml:coverage.xml
quality-gate run
```
