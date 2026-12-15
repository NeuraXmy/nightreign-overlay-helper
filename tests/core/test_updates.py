"""Release filtering, multi-source deadlines and atomic download failures."""

import io
import json
import time
import zipfile
from pathlib import Path

import pytest

from nightreign_overlay.core import updates


def release(tag="v1.2.0", source="github"):
    return updates.Release(tag, "notes", source, "https://example.com/runtime.zip", "runtime.zip")


@pytest.mark.parametrize(
    ("tag", "current", "expected"),
    [
        ("v1.0.2", "1.0.1", True),
        ("v1.0.1", "1.0.1", False),
        ("v1.0.1", "1.0.2", False),
        ("v1.0.1", "1.0.1rc1", True),
        ("v1.0.2rc1", "1.0.1", False),
        ("v1.10.0", "1.9.0", True),
    ],
)
def test_version_comparison(tag, current, expected):
    assert updates.is_newer(tag, current) is expected


@pytest.mark.parametrize("failed", ["github", "cnb", None])
def test_all_sources_are_probed_and_github_is_preferred(monkeypatch, failed):
    seen = set()

    def fetch(source, deadline):
        seen.add(source)
        if source == failed:
            raise OSError("offline")
        return [release(source=source)]

    monkeypatch.setattr(updates, "fetch_releases", fetch)
    result = updates.check_releases()
    assert seen == {"github", "cnb"}
    assert result[0].source == ("cnb" if failed == "github" else "github")


@pytest.mark.parametrize(
    ("github_tag", "cnb_tag", "expected"),
    [
        ("v1.0.1", "v1.0.2", "cnb"),
        ("v1.0.3", "v1.0.2", "github"),
        ("v1.0.2", "v1.0.2", "github"),
        ("v1.9.0", "v1.10.0", "cnb"),
    ],
)
def test_newest_mirror_is_selected(monkeypatch, github_tag, cnb_tag, expected):
    histories = {
        "github": [release(github_tag, "github"), release("v1.0.1", "github")],
        "cnb": [release(cnb_tag, "cnb"), release("v1.0.1", "cnb")],
    }
    monkeypatch.setattr(updates, "fetch_releases", lambda source, deadline: histories[source])
    assert updates.check_releases() == histories[expected]


def test_stalled_mirror_does_not_exceed_shared_deadline(monkeypatch):
    def fetch(source, deadline):
        if source == "github":
            time.sleep(0.2)
        return [release(source=source)]

    monkeypatch.setattr(updates, "fetch_releases", fetch)
    start = time.monotonic()
    assert updates.check_releases(timeout=0.03)[0].source == "cnb"
    assert time.monotonic() - start < 0.15


def test_both_mirrors_fail(monkeypatch):
    monkeypatch.setattr(updates, "fetch_releases", lambda *args: [])
    with pytest.raises(ConnectionError):
        updates.check_releases()


class Response(io.BytesIO):
    def __init__(self, payload):
        super().__init__(payload)
        self.headers = {}


def test_filter_and_sort_releases(monkeypatch):
    items = [
        {"tag_name": tag, "body": tag}
        for tag in ["v1.0.0", "v1.0.1", "v1.10.0", "v1.2.0", "v2.0.0rc1", "v1.0.5-dev1", "legacy"]
    ]
    items.extend([{"tag_name": "v3.0.0", "prerelease": True}, {"tag_name": "v4.0.0", "draft": True}])
    monkeypatch.setattr(updates, "urlopen", lambda *a, **k: Response(json.dumps(items).encode()))
    assert [r.tag for r in updates.fetch_releases("github", time.monotonic() + 10)] == [
        "v1.10.0",
        "v1.2.0",
        "v1.0.1",
    ]


def test_incomplete_download_preserves_existing_file(monkeypatch, tmp_path: Path):
    destination = tmp_path / "update.zip"
    destination.write_bytes(b"original")
    response = Response(b"partial")
    response.headers = {"Content-Length": "100"}
    monkeypatch.setattr(updates, "urlopen", lambda *a, **k: response)
    with pytest.raises(OSError, match="Incomplete"):
        updates.download_release(release(), destination)
    assert destination.read_bytes() == b"original"
    assert not destination.with_suffix(".zip.part").exists()


@pytest.mark.parametrize("known_size", [True, False])
def test_successful_download(monkeypatch, tmp_path, known_size):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("test.txt", "test")
    response = Response(buffer.getvalue())
    size = len(buffer.getvalue())
    response.headers = {"Content-Length": str(size)} if known_size else {}
    monkeypatch.setattr(updates, "urlopen", lambda *a, **k: response)
    progress = []
    path = updates.download_release(
        release(), tmp_path / "update.zip", lambda done, total: progress.append((done, total))
    )
    assert path.read_bytes() == buffer.getvalue()
    assert progress == [(0, size if known_size else 0), (size, size if known_size else 0)]


def test_github_rate_limit_falls_back_to_feed_within_same_deadline(monkeypatch):
    from urllib.error import HTTPError

    feed = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>Arbitrary release title</title>
        <link rel="alternate" href="https://github.com/NeuraXmy/nightreign-overlay-helper/releases/tag/v1.0.1"/>
        <content type="html">&lt;p&gt;Release notes&lt;/p&gt;</content>
      </entry>
      <entry><link rel="alternate"
        href="https://github.com/NeuraXmy/nightreign-overlay-helper/releases/tag/v1.0.0-dev.3"/></entry>
      <entry><link rel="alternate"
        href="https://github.com/NeuraXmy/nightreign-overlay-helper/releases/tag/v0.10.5"/></entry>
    </feed>"""
    requests = []

    def get(request, timeout):
        requests.append((request.full_url, timeout))
        if "api.github.com" in request.full_url:
            raise HTTPError(request.full_url, 403, "rate limit exceeded", {}, None)
        return Response(feed)

    monkeypatch.setattr(updates, "urlopen", get)
    result = updates.fetch_releases("github", time.monotonic() + 10)
    assert [r.tag for r in result] == ["v1.0.1"]
    assert result[0].limited_history
    assert "Release notes" in result[0].body
    assert result[0].download_url.endswith(
        "/releases/download/v1.0.1/nightreign-overlay-helper-v1.0.1-windows-x64.zip"
    )
    assert requests[1][1] <= requests[0][1]
    assert not updates.is_newer(result[0].tag, "1.0.1")


def test_mirror_errors_preserve_http_status_and_source(monkeypatch):
    from urllib.error import HTTPError

    def fetch(source, deadline):
        raise HTTPError("https://example.com", 403 if source == "github" else 404, "unavailable", {}, None)

    monkeypatch.setattr(updates, "fetch_releases", fetch)
    with pytest.raises(ConnectionError) as error:
        updates.check_releases()
    assert "Github: HTTP Error 403" in str(error.value)
    assert "Cnb: HTTP Error 404" in str(error.value)


def test_cancel_download_cleans_partial(monkeypatch, tmp_path):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("app.txt", "application" * 30)
    requested = []

    def get(request, **kwargs):
        requested.append(request.full_url)
        return Response(buffer.getvalue())

    monkeypatch.setattr(updates, "urlopen", get)
    candidate = release()
    destination = tmp_path / "download.zip"
    destination.write_bytes(b"existing")
    cancellation = updates.DownloadCancellation()

    def progress(done, total):
        if done:
            cancellation.cancel()

    with pytest.raises(updates.DownloadCancelledError):
        updates.download_release(candidate, destination, progress, cancellation)
    assert destination.read_bytes() == b"existing"
    assert not destination.with_name(destination.name + ".part").exists()
    assert requested == [candidate.download_url]


def test_cancellation_interrupts_blocked_network_read(monkeypatch):
    import socket
    import threading

    # Match urllib's TCP transport and buffered makefile ownership.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        writer = socket.create_connection(listener.getsockname(), timeout=1)
        reader, _ = listener.accept()
    reader.settimeout(10)
    stream = reader.makefile("rb")
    entered = threading.Event()
    stopped = threading.Event()
    cancellation = updates.DownloadCancellation()

    class BlockedResponse:
        fp = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            stream.close()
            reader.close()

    monkeypatch.setattr(updates, "urlopen", lambda *a, **k: BlockedResponse())

    def work():
        try:
            with cancellation.open(updates.Request("https://example.com/file")):
                entered.set()
                stream.read(1024)
                cancellation.check()
        except updates.DownloadCancelledError:
            stopped.set()

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    try:
        assert entered.wait(1)
        cancellation.cancel()
        assert stopped.wait(1)
        worker.join(1)
        assert not worker.is_alive()
    finally:
        writer.close()


def test_cancelled_socket_error_is_reported_as_cancellation(monkeypatch):
    cancellation = updates.DownloadCancellation()
    monkeypatch.setattr(updates, "urlopen", lambda *a, **k: Response(b""))
    with (
        pytest.raises(updates.DownloadCancelledError),
        cancellation.open(updates.Request("https://example.com/file")),
    ):
        cancellation.cancel()
        raise OSError("socket shutdown")


def cnb_page(items, total=None):
    info = {"releases": items, "release_count": len(items) if total is None else total}
    data = {"props": {"pageProps": {"initialState": {"slug": {"repo": {"index": {"releasesInfo": info}}}}}}}
    return (
        '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps(data) + "</script></html>"
    ).encode()


def test_cnb_public_metadata_filters_versions_and_download_paths(monkeypatch):
    filename = "nightreign-overlay-helper-v1.0.3-windows-x64.zip"
    path = f"/{updates.CNB_REPO}/-/releases/download/v1.0.3/{filename}"
    items = [
        {"tag_ref": "refs/tags/v1.0.2", "body": "older", "assets": []},
        {"tag_ref": "refs/tags/v1.0.3", "body": "CNB notes", "assets": [{"name": filename, "path": path}]},
        {"tag_ref": "refs/tags/v1.0.4", "is_prerelease": True},
        {"tag_ref": "refs/tags/v1.0.5", "is_draft": True},
        {"tag_ref": "refs/tags/v1.0.5-dev1", "is_prerelease": True},
        {"tag_ref": "refs/tags/v1.0.5-dev2"},
        {"tag_ref": "refs/tags/v0.9.0"},
    ]
    requests = []

    def get(request, **kwargs):
        requests.append(request)
        assert 0 < kwargs["timeout"] <= 10
        return Response(cnb_page(items, total=30))

    monkeypatch.setattr(updates, "urlopen", get)
    releases = updates.fetch_releases("cnb", time.monotonic() + 10)
    assert [r.tag for r in releases] == ["v1.0.3", "v1.0.2"]
    assert releases[0].download_url == "https://cnb.cool" + path
    assert releases[0].body == "CNB notes"
    assert releases[0].limited_history
    assert releases[0].page_url == f"https://cnb.cool/{updates.CNB_REPO}/-/releases"
    assert "Authorization" not in requests[0].headers


@pytest.mark.parametrize("body", [b"<html>Login required</html>", cnb_page(None, total=1)])
def test_invalid_cnb_metadata_does_not_look_like_success(monkeypatch, body):
    monkeypatch.setattr(updates, "urlopen", lambda *a, **k: Response(body))
    with pytest.raises((ValueError, KeyError, TypeError)):
        updates.fetch_releases("cnb", time.monotonic() + 10)


@pytest.mark.parametrize("other_failed", [False, True])
def test_cnb_newest_selected_even_when_other_sources_fail(monkeypatch, other_failed):
    def fetch(source, deadline):
        if other_failed and source != "cnb":
            raise OSError("offline")
        return [release("v1.0.3" if source == "cnb" else "v1.0.2", source)]

    monkeypatch.setattr(updates, "fetch_releases", fetch)
    assert updates.check_releases()[0].source == "cnb"
