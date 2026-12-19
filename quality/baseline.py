"""Resolve the coverage baseline: the ``quality-coverage-baseline`` artifact of the latest
successful CI run on ``main``.

``fetch_baseline`` returns the path of the downloaded ``coverage.xml``, or ``None`` when there
is legitimately no baseline (no successful run yet, no such artifact, or it expired). Every
retrieval failure raises ``BaselineError`` so that it can never be mistaken for an absent
baseline.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

import httpx

from quality.coverage import total_percent

ARTIFACT_NAME = "quality-coverage-baseline"
WORKFLOW_FILE = "ci.yml"
MEMBER = "coverage.xml"
API = "https://api.github.com"


class BaselineError(RuntimeError):
    """The baseline could not be retrieved (as opposed to there being none)."""


def _get(client: httpx.Client, step: str, url: str, **params: Any) -> httpx.Response:
    try:
        response = client.get(url, params=params or None)
    except httpx.HTTPError as exc:
        raise BaselineError(f"{step} failed: {exc!r}") from exc
    if response.status_code != 200:
        raise BaselineError(f"{step} failed: HTTP {response.status_code}")
    return response


def _json(response: httpx.Response, step: str) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError as exc:
        raise BaselineError(f"{step} failed: response is not JSON") from exc
    if not isinstance(data, dict):
        raise BaselineError(f"{step} failed: unexpected response")
    return data


def _extract(body: bytes, dest: Path) -> Path:
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            if MEMBER not in archive.namelist():
                raise BaselineError(f"artifact archive has no {MEMBER}")
            content = archive.read(MEMBER)
    except zipfile.BadZipFile as exc:
        raise BaselineError("artifact download is not a zip archive") from exc
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / MEMBER
    target.write_bytes(content)
    try:
        total_percent(target)
    except ValueError as exc:
        target.unlink()
        raise BaselineError(f"artifact {MEMBER} is not a valid Cobertura report: {exc}") from exc
    return target


def fetch_baseline(
    repo: str, token: str, dest: str | Path, api_url: str = API, timeout: float = 30.0
) -> Path | None:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    base = f"{api_url}/repos/{repo}/actions"
    with httpx.Client(headers=headers, timeout=timeout, follow_redirects=True) as client:
        runs = _json(
            _get(
                client,
                "listing workflow runs",
                f"{base}/workflows/{WORKFLOW_FILE}/runs",
                branch="main",
                status="success",
                per_page=1,
            ),
            "listing workflow runs",
        ).get("workflow_runs")
        if not isinstance(runs, list):
            raise BaselineError("listing workflow runs failed: no workflow_runs list")
        if not runs:
            return None
        run_id = runs[0]["id"]
        listing = _json(
            _get(client, "listing artifacts", f"{base}/runs/{run_id}/artifacts", per_page=100),
            "listing artifacts",
        ).get("artifacts")
        if not isinstance(listing, list):
            raise BaselineError("listing artifacts failed: no artifacts list")
        found = [a for a in listing if a.get("name") == ARTIFACT_NAME and not a.get("expired")]
        if not found:
            return None
        url = found[0].get("archive_download_url")
        if not url:
            raise BaselineError("listing artifacts failed: artifact has no download url")
        body = _get(client, "downloading artifact", url).content
    return _extract(body, Path(dest))
