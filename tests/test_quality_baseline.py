import io
import zipfile
from pathlib import Path

import httpx
import pytest
import respx

from quality.baseline import ARTIFACT_NAME, BaselineError, fetch_baseline
from quality.coverage import total_percent

REPO = "Abaniumbay/placescout"
API = "https://api.github.com"
ACTIONS = f"{API}/repos/{REPO}/actions"
XML = (
    '<?xml version="1.0" ?><coverage line-rate="0.90" lines-covered="90" lines-valid="100" '
    'version="7"><packages/></coverage>'
)


def make_zip(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def artifact(name=ARTIFACT_NAME, id=1, expired=False):
    return {
        "id": id,
        "name": name,
        "expired": expired,
        "archive_download_url": f"{ACTIONS}/artifacts/{id}/zip",
    }


@pytest.fixture
def api():
    with respx.mock(assert_all_called=False) as mock:
        yield mock


def runs_route(api, runs):
    return api.get(f"{ACTIONS}/workflows/ci.yml/runs").respond(json={"workflow_runs": runs})


def fetch(tmp_path: Path):
    return fetch_baseline(REPO, "tok", tmp_path / "out")


def test_latest_successful_main_run_artifact_is_returned(api, tmp_path):
    runs = runs_route(api, [{"id": 300}, {"id": 200}])
    api.get(f"{ACTIONS}/runs/300/artifacts").respond(
        json={"artifacts": [artifact("other", 5), artifact(ARTIFACT_NAME, 7)]}
    )
    older = api.get(f"{ACTIONS}/runs/200/artifacts")
    download = api.get(f"{ACTIONS}/artifacts/7/zip").respond(
        content=make_zip({"coverage.xml": XML})
    )
    other = api.get(f"{ACTIONS}/artifacts/5/zip")

    path = fetch(tmp_path)

    assert path is not None and total_percent(path) == 90
    assert runs.calls.last.request.url.params["branch"] == "main"
    assert runs.calls.last.request.url.params["status"] == "success"
    assert not older.called and not other.called and download.called
    assert all(c.request.headers["Authorization"] == "Bearer tok" for c in api.calls)


def test_member_outside_extraction_dir_is_rejected(api, tmp_path):
    runs_route(api, [{"id": 300}])
    api.get(f"{ACTIONS}/runs/300/artifacts").respond(json={"artifacts": [artifact()]})
    api.get(f"{ACTIONS}/artifacts/1/zip").respond(content=make_zip({"../evil.xml": XML}))
    with pytest.raises(BaselineError):
        fetch(tmp_path)
    assert not (tmp_path / "evil.xml").exists()
    assert not list((tmp_path / "out").glob("*"))


def test_absent_baseline_is_none_without_download(api, tmp_path):
    runs = runs_route(api, [])
    assert fetch(tmp_path) is None  # no successful run yet

    runs.respond(json={"workflow_runs": [{"id": 300}, {"id": 200}]})
    api.get(f"{ACTIONS}/runs/300/artifacts").respond(json={"artifacts": [artifact("other")]})
    older = api.get(f"{ACTIONS}/runs/200/artifacts")
    assert fetch(tmp_path) is None  # artifact not on the latest run
    assert not older.called

    api.get(f"{ACTIONS}/runs/300/artifacts").respond(json={"artifacts": [artifact(expired=True)]})
    assert fetch(tmp_path) is None  # expired
    assert not any("/zip" in str(c.request.url) for c in api.calls)


def error_cases():
    ok_runs = {"workflow_runs": [{"id": 300}]}
    listing = {"artifacts": [artifact()]}
    return {
        "runs-500": (httpx.Response(500), None, None, "listing workflow runs", "500"),
        "runs-403": (httpx.Response(403), None, None, "listing workflow runs", "403"),
        "artifacts-401": (ok_runs, httpx.Response(401), None, "listing artifacts", "401"),
        "download-404": (ok_runs, listing, httpx.Response(404), "downloading artifact", "404"),
        "download-500": (ok_runs, listing, httpx.Response(500), "downloading artifact", "500"),
        "not-a-zip": (ok_runs, listing, httpx.Response(200, content=b"nope"), "zip", ""),
        "no-coverage": (
            ok_runs,
            listing,
            httpx.Response(200, content=make_zip({"x.txt": "x"})),
            "coverage.xml",
            "",
        ),
        "bad-xml": (
            ok_runs,
            listing,
            httpx.Response(200, content=make_zip({"coverage.xml": "<coverage"})),
            "Cobertura",
            "",
        ),
    }


def as_response(value):
    return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)


@pytest.mark.parametrize("case", list(error_cases()))
def test_retrieval_errors_raise(api, tmp_path, case):
    runs, artifacts, download, step, status = error_cases()[case]
    api.get(f"{ACTIONS}/workflows/ci.yml/runs").mock(return_value=as_response(runs))
    if artifacts is not None:
        api.get(f"{ACTIONS}/runs/300/artifacts").mock(return_value=as_response(artifacts))
    if download is not None:
        api.get(f"{ACTIONS}/artifacts/1/zip").mock(return_value=download)
    with pytest.raises(BaselineError) as error:
        fetch(tmp_path)
    assert step in str(error.value)
    assert status in str(error.value)


def test_connection_timeout_raises(api, tmp_path):
    api.get(f"{ACTIONS}/workflows/ci.yml/runs").mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(BaselineError, match="listing workflow runs"):
        fetch(tmp_path)
