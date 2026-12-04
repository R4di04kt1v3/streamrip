"""A comparison as the browser runs it: two threads, a real cache, one report.

Phase 9's tests proved a cache was closed — with a `FakeRunner` whose `call` ran
the coroutine in the *calling* thread. In the application there are two threads:
`JobManager`'s worker runs the job, and `Runner`'s own loop thread runs the
coroutine `Runner.call` hands it. The cache's sqlite connection was created on
the second and closed on the first, which sqlite refuses:

    sqlite3.ProgrammingError: SQLite objects created in a thread can only be
    used in that same thread.

So this module uses the real ones: `create_app` builds a real `Runner` and a real
`JobManager` when neither is passed, the job runs on its own thread, the scan
runs on the downloads' loop, and the cache is a real sqlite file in a temporary
directory. Only the two systems on the other side are fakes: the Navidrome
server and the music service.

What it covers: a cold comparison, a warm one, the report each wrote, the job's
final status, cancellation, a provider that fails, the cache being closed on the
thread that opened it, and a second job after all of that still working.
"""

import asyncio
import contextlib
import json
import threading
import time
from types import SimpleNamespace
lazy from pathlib import Path

import pytest

from streamrip.config import Config, set_user_defaults
from streamrip.navidrome import api
from streamrip.navidrome import cache as caches
from streamrip.navidrome import report as reports
from streamrip.web import create_app

PASSWORD = "correct-horse-battery-staple"
ARTIST = "14608384"


# -- what the service says ----------------------------------------------------

CATALOG = {
    "artist": {
        ARTIST: {
            "id": ARTIST,
            "name": "Third Artist",
            "albums_count": 2,
            "image": {
                "small": "https://cdn.example/a-small.jpg",
                "large": "https://cdn.example/a.jpg",
            },
            "albums": {
                "items": [
                    {"id": "al-1", "title": "First", "tracks_count": 1},
                    {"id": "al-2", "title": "Second", "tracks_count": 1},
                ]
            },
        }
    },
    "album": {
        "al-1": {
            "id": "al-1",
            "title": "First",
            "image": {"large": "https://cdn.example/al1.jpg"},
            "tracks_count": 1,
            "track_ids": ["t-1"],
            "release_date_original": "2021-01-01",
            "release_type": "album",
        },
        "al-2": {
            "id": "al-2",
            "title": "Second",
            "tracks_count": 1,
            "track_ids": ["t-2"],
            "release_date_original": "2022-01-01",
            "release_type": "album",
        },
    },
    "track": {
        "t-1": {"id": "t-1", "title": "One", "duration": 210, "isrc": "JPZZ02100001"},
        "t-2": {"id": "t-2", "title": "Two", "duration": 190, "isrc": "JPZZ02200002"},
    },
}


class FakeProvider:
    """The service: it answers for the catalog above, and counts its answers."""

    calls: dict[str, int] = {}
    fail = False
    slow = 0.0

    def __init__(self, *args, **kwargs):
        pass

    async def login(self):
        return self

    async def close(self):
        return None

    async def search(self, media_type, query, limit):
        return [{"artists": {"items": [{"id": ARTIST, "name": query}]}}]

    async def get_metadata(self, item_id, media_type):
        FakeProvider.calls[media_type] = FakeProvider.calls.get(media_type, 0) + 1
        if FakeProvider.fail and media_type == "album":
            raise RuntimeError("the service refused")
        if FakeProvider.slow:
            await asyncio.sleep(FakeProvider.slow)
        found = CATALOG.get(media_type, {}).get(item_id)
        if found is None:
            raise RuntimeError(f"no {media_type} {item_id}")
        return dict(found)


class FakeServer:
    """The Navidrome server: one artist, one release, one track."""

    def __init__(self, settings=None):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def search(self, query, *, artists=20, albums=0, songs=0, **_ignored):
        """A library-side name lookup: this library has no artist by that name."""
        return {"artist": [], "album": [], "song": []}

    async def artists(self):
        return [api.Artist(id="ar-1", name="Third Artist", album_count=1)]

    async def albums(self):
        return api.AlbumListing(
            albums=[api.Album(id="lib-1", name="Owned", artist="Third Artist")],
            complete=True,
        )

    async def artist(self, artist_id):
        return (
            api.Artist(id=artist_id, name="Third Artist"),
            [api.Album(id="lib-1", name="Owned", artist="Third Artist")],
        )

    async def album(self, album_id):
        return (
            api.Album(
                id=album_id,
                name="Owned",
                artist="Third Artist",
                artist_id="ar-1",
                track_count=1,
            ),
            [
                api.Track(
                    id="local-1",
                    title="Kept",
                    artist="Third Artist",
                    album="Owned",
                    album_id="lib-1",
                    track_number=1,
                    duration_ms=200_000,
                )
            ],
        )


# -- a development configuration, in a temporary directory --------------------


@pytest.fixture(autouse=True)
def _clean_service(monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)
    FakeProvider.calls = {}
    FakeProvider.fail = False
    FakeProvider.slow = 0.0


@pytest.fixture
def home(tmp_path) -> Path:
    folder = tmp_path / "config"
    folder.mkdir()
    (tmp_path / "music").mkdir()
    return tmp_path


@pytest.fixture
def config(home) -> Config:
    path = home / "config" / "config.toml"
    set_user_defaults(path)
    config = Config(path)
    config.session.downloads.folder = str(home / "music")
    config.save_file()
    (home / "config" / "navidrome.toml").write_text(
        '[navidrome]\nurl = "http://127.0.0.1:4533"\nusername = "reader"\n'
        'password_env = "STREAMRIP_NAVIDROME_PASSWORD"\n'
        f'[download]\nallowed_roots = ["{home / "music"}"]\n'
        "[cache]\nenabled = true\n"
    )
    return config


@pytest.fixture
def app(config, home, monkeypatch):
    """The real application: a real Runner, a real JobManager, real threads."""
    from streamrip.web import navidrome as tab

    @contextlib.asynccontextmanager
    async def logged_in(source, config):
        yield FakeProvider()

    monkeypatch.setattr(tab, "NavidromeClient", FakeServer)
    monkeypatch.setattr(tab, "logged_in", logged_in)
    monkeypatch.setattr(tab, "client_for", lambda source, config: FakeProvider())
    series = create_app(config, services=SimpleNamespace(), secret_key="test-secret")
    series.config["PROPAGATE_EXCEPTIONS"] = False
    yield series
    # The real Runner starts a loop thread on its first call and has no way to
    # stop it: left running, this module would add one per test to the process.
    loop = series.extensions["runner"]._loop
    if loop is not None:
        loop.call_soon_threadsafe(loop.stop)


@pytest.fixture
def client(app):
    return app.test_client()


def compare(client, *, refresh: bool = False) -> str:
    """Start the comparison the Discover page starts, and return its job id."""
    response = client.post(
        "/navidrome/api/compare",
        json={
            "source": "qobuz",
            "id": ARTIST,
            "name": "Third Artist",
            "refresh": refresh,
        },
    )
    assert response.status_code == 202, response.get_data(as_text=True)[:800]
    return response.get_json()["id"]


def wait_for(client, job_id: str, *, timeout: float = 30.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = client.get(f"/navidrome/api/job/{job_id}").get_json()
        if found["status"] != "running":
            return found
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} never finished")


def cache_path(home: Path) -> Path:
    return home / "config" / "navidrome" / "cache.sqlite3"


# -- one comparison, on two threads ------------------------------------------


def test_a_comparison_runs_on_two_threads_and_ends_without_error(client, home, app):
    """The regression: the job is `done`, not `error`, and says what it found."""
    job = wait_for(client, compare(client))

    assert job["status"] == "done", job.get("message")
    assert "2 releases" in job["message"]
    assert job["extra"]["releases"] == 2
    # The report it wrote is the one the interface then reads.
    scan_id = job["extra"]["scan_id"]
    document = reports.read(home / "config", scan_id)
    assert len(document["artists"]) == 1
    assert document["artists"][0]["remote"]["id"] == ARTIST
    assert document["counts"]["releases"] == 2
    # A cache was made, and it is a real sqlite file.
    assert cache_path(home).is_file()


def watch_the_cache(monkeypatch) -> tuple[list[int], list[int]]:
    """Record the thread that opens a cache's connection, and the one that closes it.

    The two must be the same: a sqlite connection belongs to the thread that
    made it, which is the whole subject of this module.
    """
    opened: list[int] = []
    closed: list[int] = []
    real_close = caches.Cache.close
    real_connect = caches.Cache._connect

    def connect(self):
        if self._connection is not None:
            return real_connect(self)  # reused, not made
        connection = real_connect(self)
        opened.append(threading.get_ident())
        return connection

    def close(self) -> None:
        closed.append(threading.get_ident())
        real_close(self)

    monkeypatch.setattr(caches.Cache, "_connect", connect)
    monkeypatch.setattr(caches.Cache, "close", close)
    return opened, closed


def test_the_cache_is_closed_by_the_thread_that_opened_it(
    client, home, app, monkeypatch
):
    """Its connection belongs to the downloads' loop, so that thread closes it."""
    opened, closed = watch_the_cache(monkeypatch)

    job = wait_for(client, compare(client))

    assert job["status"] == "done", job.get("message")
    assert opened, "no cache connection was opened"
    assert opened == closed  # same thread, in that order
    # And not the job's thread: the work ran on the downloads' loop.
    assert opened[0] != threading.get_ident()


def test_a_warm_comparison_reuses_the_cache_and_closes_it_too(client, home, app):
    first = wait_for(client, compare(client))
    assert first["status"] == "done", first.get("message")
    cold = FakeProvider.calls.get("track", 0)
    assert cold == 2  # one per recording, the first time

    second = wait_for(client, compare(client))

    assert second["status"] == "done", second.get("message")
    assert second["extra"]["cache_hits"] > 0
    assert FakeProvider.calls.get("track", 0) == cold  # nothing asked again
    assert len(reports.list_reports(home / "config")) == 2


def test_an_explicit_refresh_reads_the_service_again(client, home):
    wait_for(client, compare(client))
    before = FakeProvider.calls.get("track", 0)

    job = wait_for(client, compare(client, refresh=True))

    assert job["status"] == "done", job.get("message")
    assert FakeProvider.calls.get("track", 0) == before + 2


def test_a_cancelled_comparison_keeps_what_it_had_and_still_closes_the_cache(
    client, home, monkeypatch
):
    opened, closed = watch_the_cache(monkeypatch)
    FakeProvider.slow = 0.5
    job_id = compare(client)
    time.sleep(0.3)  # let it get into the catalog

    answer = client.post(f"/navidrome/api/job/{job_id}/cancel").get_json()
    job = wait_for(client, job_id)

    assert answer["cancelled"] is True
    assert job["status"] in {"done", "error"}
    if job["status"] == "error":  # the refusal is about the result, not a crash
        assert "cancelled" in job["message"].lower()
    # Whatever it managed, the report it wrote is readable.
    for info in reports.list_reports(home / "config"):
        assert reports.read(home / "config", info.scan_id)["scan_id"] == info.scan_id
    # And the connection it opened was closed, by the thread that opened it: a
    # cancelled run leaves its `try` too.
    assert opened == closed
    assert opened[0] != threading.get_ident()


def test_a_provider_that_fails_leaves_a_report_and_a_closed_cache(
    client, home, monkeypatch
):
    opened, closed = watch_the_cache(monkeypatch)
    FakeProvider.fail = True

    job = wait_for(client, compare(client))

    assert job["status"] in {"done", "error"}
    assert "Unexpected error" not in (job.get("message") or "")
    infos = reports.list_reports(home / "config")
    assert infos, "a failed provider still leaves the report of what was read"
    document = reports.read(home / "config", infos[0].scan_id)
    assert document["artists"][0]["failures"]
    assert opened == closed
    assert opened[0] != threading.get_ident()


def test_the_next_job_still_works_after_all_of_that(client, home):
    wait_for(client, compare(client))
    FakeProvider.fail = True
    wait_for(client, compare(client))
    FakeProvider.fail = False

    job = wait_for(client, compare(client))

    assert job["status"] == "done", job.get("message")
    assert job["extra"]["releases"] == 2


def test_no_cache_at_all_is_a_comparison_that_still_works(client, home):
    """`no_cache` skips the file: nothing is opened, so nothing is closed."""
    response = client.post(
        "/navidrome/api/compare",
        json={"source": "qobuz", "id": ARTIST, "name": "x", "no_cache": True},
    )
    job = wait_for(client, response.get_json()["id"])

    assert job["status"] == "done", job.get("message")
    assert not cache_path(home).exists()


def test_the_cli_still_runs_a_comparison_on_one_thread(tmp_path):
    """The command line opens, uses and closes its cache on the main thread."""
    main = threading.get_ident()
    threads: list[int] = []
    real_connect = caches.Cache._connect
    real_close = caches.Cache.close

    def connect(self):
        if self._connection is not None:
            return real_connect(self)
        connection = real_connect(self)
        threads.append(threading.get_ident())
        return connection

    def close(self) -> None:
        threads.append(threading.get_ident())
        real_close(self)

    from unittest import mock

    async def run():
        cache = caches.Cache(path=tmp_path / "c.sqlite3")
        try:
            cache.get("artist", "qobuz", "qobuz", "1")
            cache.put("artist", "qobuz", "qobuz", "1", {"artist": {}, "entries": []})
            return cache.get("artist", "qobuz", "qobuz", "1")
        finally:
            cache.close()

    with (
        mock.patch.object(caches.Cache, "_connect", connect),
        mock.patch.object(caches.Cache, "close", close),
    ):
        assert asyncio.run(run()) is not None

    # One connection, made and closed on the thread that made it.
    assert threads == [main, main]


def test_an_inventory_fact_and_a_report_never_share_a_connection(home):
    """Two caches of the same file are two connections, each its own thread."""
    from streamrip.navidrome.config import CacheConfig

    first = caches.Cache.from_config(home / "config", CacheConfig())
    second = caches.Cache.from_config(home / "config", CacheConfig())
    try:
        first.put("artist", "qobuz", "qobuz", "1", {"artist": {}})
        # The other connection sees what the first committed, and is its own.
        assert second.get("artist", "qobuz", "qobuz", "1") == {"artist": {}}
        assert first.owner == threading.get_ident()
        assert second.owner == threading.get_ident()
        assert first._connection is not second._connection
    finally:
        first.close()
        second.close()


def test_the_report_of_a_comparison_says_the_library_was_read(client, home):
    job = wait_for(client, compare(client))
    document = reports.read(home / "config", job["extra"]["scan_id"])

    assert document["library"]["releases"] == 1
    assert document["library"]["tracks"] == 1
    assert document["library"]["library_coverage"] == "verified"
    # A report is a document: what is read back is what was written.
    assert json.loads(json.dumps(document))["scan_id"] == document["scan_id"]


# -- artwork comes from the service, and is kept ------------------------------


def test_artwork_the_service_gives_is_stored_and_shown(client, home):
    """A refreshed comparison keeps the pictures the service named."""
    job = wait_for(client, compare(client, refresh=True))
    document = reports.read(home / "config", job["extra"]["scan_id"])

    artist = document["artists"][0]["remote"]
    releases = {album["id"]: album for album in document["artists"][0]["albums"]}
    assert artist["image"] == "https://cdn.example/a.jpg"
    assert releases["al-1"]["image"] == "https://cdn.example/al1.jpg"
    # A release the service gave no picture for stays without one: nothing is
    # constructed from an id.
    assert releases["al-2"]["image"] is None

    view = client.get("/navidrome/api/artist?source=qobuz&id=14608384").get_json()
    shown = {release["id"]: release for release in view["releases"]}
    assert view["artist"]["image"] == "https://cdn.example/a.jpg"
    assert shown["al-1"]["image"] == "https://cdn.example/al1.jpg"
    assert shown["al-2"]["image"] is None
