# Agent guide

## Pre-push quality check

This is the pre-push check. Run the quality command before pushing; it is the same check
the CI `test` job gates pull requests on. It reads the `coverage.xml` that the pytest run writes (it never starts tests
itself) and compares your branch with `origin/main`, so run pytest first and make sure
`origin/main` is fetched (`git fetch origin main`):

```bash
uv run pytest -q --cov=placescout --cov-report=xml:coverage.xml
uv run python -m quality
```

The command writes `quality-report.json` and exits non-zero when any of the four checks
(`complexity`, `coverage`, `architecture`, `suppressions`) fails. Set `GITHUB_TOKEN` and
`GITHUB_REPOSITORY` to also compare total coverage with the latest baseline from `main`;
without them that comparison is skipped. Total coverage of 80% or more always passes; the comparison applies only below 80%.
