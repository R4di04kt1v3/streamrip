"""The Navidrome tab of `streamrip web`: its pages, its jobs, its refusals.

The server and the provider are this file's own fakes: a test reads reports and
plans from a temporary configuration, starts the jobs the pages start, and never
asks Navidrome or a music service anything. What the pages render is checked as
markup — the elements and the words — because these are server-rendered pages,
not a client-side application.
"""

import asyncio
import contextlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from streamrip.config import Config, set_user_defaults
from streamrip.navidrome import download as dl
from streamrip.navidrome import report as reports
from streamrip.navidrome import scan as scans
from streamrip.navidrome import selection as selections
from streamrip.navidrome.catalog import CatalogError
from streamrip.navidrome.models import RemoteArtist
from streamrip.web import create_app
from streamrip.web import navidrome as tab

PASSWORD = "correct-horse-battery-staple"
SCAN = "20260101T000000Z-abcdef"
SELECTION = "20260102T000000Z-123456"
EXECUTION = "20260103T000000Z-abcdef"
FAILING = object()  # an artist name a test uses to make the provider fail


class FakeRunner:
    """The pages' way onto the downloads' loop, run in the calling thread."""

    def __init__(self):
        self.calls = 0
        self.turns = 0

    def call(self, coroutine):
        self.calls += 1
        return asyncio.run(coroutine)

    def exclusive(self, job, work):
        self.turns += 1
        return work()


@pytest.fixture(autouse=True)
def _password(monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)


class FakeClient:
    """A provider client: it logs in and closes, and nothing else."""

    async def login(self):
        return self

    async def close(self):
        return None


@pytest.fixture(autouse=True)
def _no_provider(monkeypatch):
    """No test logs in to, or speaks to, a music service."""

    @contextlib.asynccontextmanager
    async def logged_in(source, config):
        yield FakeClient()

    monkeypatch.setattr(tab, "logged_in", logged_in)
    monkeypatch.setattr(tab, "client_for", lambda source, config: FakeClient())


@pytest.fixture
def home(tmp_path) -> Path:
    """A streamrip configuration of its own, in a directory of its own."""
    return tmp_path


@pytest.fixture
def config(home) -> Config:
    path = home / "config.toml"
    set_user_defaults(path)
    config = Config(path)
    (home / "music").mkdir(exist_ok=True)
    config.session.downloads.folder = str(home / "music")
    config.save_file()
    settings(home, allowed=(home / "music",))
    return config


def settings(home: Path, *, allowed=(), url: str = "http://127.0.0.1:4533") -> Path:
    """navidrome.toml beside the streamrip config, as the module reads it."""
    path = home / "navidrome.toml"
    roots = "".join(f'"{root}",' for root in allowed)
    path.write_text(
        f'[navidrome]\nurl = "{url}"\nusername = "reader"\n'
        'password_env = "STREAMRIP_NAVIDROME_PASSWORD"\n'
        f"[download]\nallowed_roots = [{roots}]\n"
    )
    return path


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


@pytest.fixture
def app(config, runner):
    series = create_app(
        config,
        services=SimpleNamespace(),
        runner=runner,
        secret_key="test-secret",
    )
    series.config["PROPAGATE_EXCEPTIONS"] = False
    return series


@pytest.fixture
def client(app):
    return app.test_client()


def jobs(app):
    """The job manager of one test's app, outside any request."""
    return app.extensions["jobs"]


def html(response) -> str:
    assert response.status_code < 500, response.get_data(as_text=True)[:2000]
    return response.get_data(as_text=True)


# -- what a report says --------------------------------------------------------


def a_report(home: Path, **overrides) -> dict:
    """One stored report, as a scan of Sample Artist writes one, with markup in a name."""
    document = {
        "schema_version": 2,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "elapsed_seconds": 60.0,
        "mode": "artists",
        "source": "qobuz",
        "status": "complete",
        "policy": {
            "albums": True,
            "singles": True,
            "eps": True,
            "live": True,
            "remixes": True,
            "compilations": False,
        },
        "coverage": {
            "library": "verified",
            "absence_basis": "library",
            "remote": {},
        },
        "counts": {
            "artists": 1,
            "releases": 2,
            "states": {"complete": 1, "missing_album": 1},
            "missing_recordings": 1,
            "releases_not_inspected": 0,
            "failures": 0,
        },
        "cache": {"hits": 3, "misses": 1, "enabled": True},
        "requests": {"provider_operations": 4, "track_reads": 2},
        "timings": {"inventory_seconds": 1.0},
        "notes": ["the whole library was read for absence checks"],
        "failures": [],
        "artists": [
            {
                "remote": {
                    "id": "1234567",
                    "name": "Sample Artist <script>alert(1)</script>",
                    "album_count": 26,
                },
                "local": {"id": "42", "name": "Sample Artist"},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {"complete": 1, "missing_album": 1},
                "missing_recordings": [
                    {
                        "title": "Gone <i>away</i>",
                        "isrc": "JPZ920000001",
                        "releases": [
                            {"source": "qobuz", "id": "al-1", "title": "Missing Ones"}
                        ],
                    }
                ],
                "albums": [
                    {
                        "state": "missing_album",
                        "id": "al-1",
                        "title": "Missing Ones",
                        "release_types": ["album"],
                        "year": 2020,
                        "edition": None,
                        "upc": "1234567890123",
                        "available": True,
                        "local_id": None,
                        "tracks_inspected": True,
                        "same_local_album_as": None,
                        "confirmed": 0,
                        "missing": ["t1"],
                        "unresolved": [],
                        "local_only": [],
                        "reasons": ["the library does not have it"],
                        "evidence": [
                            {"kind": "title", "weight": 0.9, "detail": "titles alike"}
                        ],
                        "tracks": [
                            {
                                "id": "t1",
                                "title": "Gone <i>away</i>",
                                "state": "missing",
                                "local_id": None,
                                "disc_number": 1,
                                "track_number": 1,
                                "isrc": "JPZ920000001",
                                "duration_ms": 200_000,
                                "available": True,
                                "duration_delta_ms": None,
                                "evidence": [
                                    {"kind": "isrc", "weight": 1.0, "detail": "absent"}
                                ],
                            }
                        ],
                    },
                    {
                        "state": "complete",
                        "id": "al-2",
                        "title": "Already Yours",
                        "release_types": ["album"],
                        "year": 2019,
                        "edition": None,
                        "upc": None,
                        "available": True,
                        "local_id": "local-9",
                        "tracks_inspected": True,
                        "same_local_album_as": None,
                        "confirmed": 1,
                        "missing": [],
                        "unresolved": [],
                        "local_only": [],
                        "reasons": [],
                        "evidence": [],
                        "tracks": [
                            {
                                "id": "t9",
                                "title": "Kept",
                                "state": "confirmed",
                                "local_id": "lt9",
                                "disc_number": 1,
                                "track_number": 1,
                                "isrc": "JPZ920000009",
                                "duration_ms": 180_000,
                                "available": True,
                                "duration_delta_ms": 0,
                                "evidence": [],
                            }
                        ],
                    },
                ],
            }
        ],
    }
    document.update(overrides)
    reports.write(home, document)
    return document


def a_plan(home: Path, report: dict | None = None, *, album: str = "al-1") -> dict:
    """One stored plan, as the selection page writes one."""
    report = report if report is not None else a_report(home)
    document = reports.filter_report(report)
    choice = selections.Selection(view=selections.view(document), interactive=False)
    assert choice.add_release(album)
    plan = choice.plan()
    selections.write(home, plan)
    return plan


def a_record(home: Path, plan: dict, **overrides) -> dict:
    """One stored execution record: a limited run that fetched one release."""
    record = {
        "schema_version": 1,
        "execution_id": EXECUTION,
        "selection_id": plan["selection_id"],
        "scan_id": SCAN,
        "source": "qobuz",
        "started_at": "2026-01-03T00:00:00Z",
        "finished_at": "2026-01-03T00:00:10Z",
        "elapsed_seconds": 10.0,
        "destination": str(home / "music"),
        "status": "partial",
        "provider_checked": True,
        "targets": [
            {
                "kind": "release",
                "source": "qobuz",
                "id": "al-1",
                "album_id": "al-1",
                "title": "Missing Ones",
                "classification": "missing_album",
                "state": dl.DOWNLOADED,
                "detail": "1 track(s) downloaded",
                "tracks": [
                    {
                        "source": "qobuz",
                        "id": "t1",
                        "title": "Gone",
                        "state": dl.DOWNLOADED,
                    }
                ],
            },
            {
                "kind": "release",
                "source": "qobuz",
                "id": "al-4",
                "album_id": "al-4",
                "title": "Later",
                "classification": "missing_album",
                "state": dl.NOT_ATTEMPTED,
                "detail": dl.BEYOND_LIMIT,
            },
        ],
        "counts": {dl.DOWNLOADED: 1, dl.NOT_ATTEMPTED: 1},
        "totals": {"targets": 2, "executable": 2, "run": 1, "deferred": 1},
        "revalidation": {
            "library": {"releases": 10, "tracks": 100, "verified": True},
            "provider_checked": True,
            "refused": 0,
        },
        "notes": ["a target is only in Navidrome once a later inventory says so"],
    }
    record.update(overrides)
    dl.write(home, record)
    return record


# -- the tab, and the interface around it -------------------------------------


def test_the_blueprint_is_registered(app):
    rules = {rule.rule for rule in app.url_map.iter_rules()}

    assert "/navidrome/" in rules
    assert "/navidrome/scan" in rules
    assert "/navidrome/jobs/<job_id>" in rules
    assert "/navidrome/reports/<scan_id>" in rules


def test_the_tab_sits_in_the_interface_navigation(client):
    """The Navidrome entry, and the sections of the tab, on a page of its own."""
    page = html(client.get("/navidrome/status"))

    for href, label in tab.NAV:
        assert f'href="{href}"' in page
        assert label in page
    assert 'href="/navidrome" aria-current="page"' in page

    # The section strip: the three sections this blueprint renders, and the two
    # pages of the interface's own build.
    for href, label in tab.SECTIONS:
        assert f'href="{href}"' in page
        assert label in page


def test_a_section_marks_the_tab_it_belongs_to(client):
    assert 'href="/navidrome/scan" aria-current="page"' in html(
        client.get("/navidrome/scan")
    )
    assert 'href="/navidrome/reports" aria-current="page"' in html(
        client.get("/navidrome/reports")
    )
    assert 'href="/navidrome/settings" aria-current="page"' in html(
        client.get("/navidrome/settings")
    )


def test_discover_and_artists_are_the_interfaces_own_pages(client):
    """They are Svelte pages of the build, not templates: the app is served."""
    for path in ("/navidrome", "/navidrome/artists"):
        page = client.get(path).get_data(as_text=True)
        assert 'id="app"' in page, path
        assert "/static/app/assets/index-" in page, path


def test_the_pages_the_interface_had_still_answer(client):
    for path in (
        "/",
        "/playlists",
        "/accounts",
        "/library",
        "/settings",
        "/settings/file",
    ):
        assert client.get(path).status_code == 200, path
    assert client.get("/health").get_json()["status"] == "ok"


def test_the_tab_wears_the_interfaces_own_stylesheet(client):
    page = html(client.get("/navidrome/status"))

    assert "/static/app/assets/index-" in page
    assert "/static/navidrome.css" in page
    assert "/static/navidrome.js" in page


def test_an_unconfigured_tab_says_so_rather_than_failing(client, home):
    assert client.get("/navidrome").status_code == 200
    (home / "navidrome.toml").unlink()

    page = html(client.get("/navidrome/status"))

    assert "Navidrome is not configured" in page
    for path in (
        "/navidrome",
        "/navidrome/artists",
        "/navidrome/scan",
        "/navidrome/settings",
        "/navidrome/reports",
    ):
        assert client.get(path).status_code == 200, path


# -- the overview -------------------------------------------------------------


def test_the_overview_asks_no_server_and_no_provider(client, monkeypatch):
    def refuse(*_a, **_k):
        raise AssertionError("opening the page asked a service")

    monkeypatch.setattr(tab, "all_artists", refuse)
    monkeypatch.setattr(tab, "client_for", refuse)
    monkeypatch.setattr(tab, "_server", refuse)

    page = html(client.get("/navidrome/status"))

    assert "Not checked since this server started" in page


def test_the_overview_shows_the_last_report_with_its_date(client, home):
    a_report(home)

    page = html(client.get("/navidrome/status"))

    # By its artist and its date, in words: an identifier is secondary here.
    assert "Sample Artist" in page
    assert SCAN in page
    assert "1 Jan 2026, 00:00 UTC" in page
    assert "Last comparison" in page


def test_the_overview_lists_the_cache_plans_and_executions(client, home, config):
    plan = a_plan(home)
    a_record(home, plan)
    from streamrip.navidrome.cache import Cache
    from streamrip.navidrome.config import load

    cache = Cache.from_config(home, load(config.path).cache)
    cache.put("artist", "qobuz:abc", "qobuz", "1234567", {"artist": {}, "entries": []})
    cache.close()

    page = html(client.get("/navidrome/status"))

    assert plan["selection_id"] in page
    assert EXECUTION in page
    assert "artist" in page  # the cache's own kinds
    # A size a person reads, not a byte count.
    assert " kB" in page or " MB" in page or " B" in page


def test_a_connection_is_only_checked_when_asked(client, monkeypatch):
    asked = []

    async def answer(_settings):
        asked.append(1)
        return {
            "server_type": "navidrome",
            "server_version": "0.65.0",
            "api_version": "1.16.1",
            "open_subsonic": True,
            "extensions": ["apiKeyAuthentication"],
            "artists": 369,
            "checked_at": "2026-01-01T00:00:00Z",
        }

    monkeypatch.setattr(tab, "_server", answer)
    html(client.get("/navidrome/status"))
    assert asked == []

    response = client.post("/navidrome/check")
    assert response.status_code == 303

    page = html(client.get("/navidrome/status"))
    assert "0.65.0" in page
    assert "369" in page
    # When it was checked, in the words the page uses.
    assert "1 Jan 2026, 00:00 UTC" in page


def test_a_failed_connection_check_is_shown(client, monkeypatch):
    async def broken(_settings):
        raise tab.NavidromeError("connection refused")

    monkeypatch.setattr(tab, "_server", broken)

    client.post("/navidrome/check")

    assert "connection refused" in html(client.get("/navidrome/status"))


# -- the scan form ------------------------------------------------------------


def test_the_scan_form_follows_the_file(client):
    page = html(client.get("/navidrome/scan"))

    assert 'name="verify_library" value="1" checked' in page
    assert 'name="include_albums" value="1" checked' in page
    # Compilations are off by default, and the box says so.
    assert 'name="include_compilations" value="1">' in page
    for source in ("qobuz", "tidal", "spotify"):
        assert f'value="{source}"' in page
    assert "deezer" not in page


def test_a_scan_is_started_as_a_job(client, monkeypatch, home):
    started = []

    async def scan_and_store(client, navidrome, request, **kwargs):
        started.append(request)
        kwargs["report"](
            scans.ScanProgress(artists_done=1, artists_total=2, releases=5)
        )
        document = a_report(home)
        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[1],
                counts={
                    "artists": 1,
                    "releases": 2,
                    "states": {"missing_album": 1},
                    "missing_recordings": 1,
                },
                status="complete",
            ),
            document=document,
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", scan_and_store)

    response = client.post(
        "/navidrome/scan",
        data={"source": "qobuz", "mode": "artists", "artists": "Sample Artist"},
    )

    assert response.status_code == 303
    location = response.headers["Location"]
    assert location.startswith("/navidrome/job/")
    job = wait_for(client, location.rsplit("/", 1)[-1])
    assert job["kind"] == "navidrome-scan"
    assert job["status"] == "done"
    assert job["extra"]["scan_id"] == SCAN
    assert job["extra"]["releases"] == 5
    assert started
    assert started[0].mode == "artists"
    assert started[0].names == ("Sample Artist",)
    assert started[0].verify_library is True


def test_the_scan_job_page_shows_what_it_found(client, monkeypatch, home):
    async def scan_and_store(client, navidrome, request, **kwargs):
        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[1],
                counts={"artists": 1, "releases": 2, "missing_recordings": 1},
                status="complete",
            ),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", scan_and_store)

    location = client.post(
        "/navidrome/scan", data={"source": "qobuz", "mode": "all"}
    ).headers["Location"]
    wait_for(client, location.rsplit("/", 1)[-1])
    page = html(client.get(location))

    assert "Open the report" in page
    assert SCAN in page


def test_a_scan_needs_a_mode_and_an_artist(client):
    page = html(
        client.post(
            "/navidrome/scan",
            data={"source": "qobuz", "mode": "artists"},
        )
    )

    assert "Name at least one artist" in page


def test_artists_belong_to_the_mode_that_names_them(client):
    page = html(
        client.post(
            "/navidrome/scan",
            data={"source": "qobuz", "mode": "all", "artists": "Sample Artist"},
        )
    )

    assert "choose the artists mode instead" in page


def test_an_unsupported_provider_is_refused_with_its_reason(client):
    page = html(
        client.post("/navidrome/scan", data={"source": "deezer", "mode": "all"})
    )

    assert "deezer" in page.lower()
    assert "discography" in page.lower() or "supported" in page.lower()


def test_a_bad_number_is_refused(client):
    page = html(
        client.post(
            "/navidrome/scan",
            data={"source": "qobuz", "mode": "all", "max_track_reads": "many"},
        )
    )

    assert "not a number" in page


def test_a_second_scan_is_not_started_over_a_running_one(client, home, monkeypatch):
    release = threading.Event()

    async def slow(client, navidrome, request, **kwargs):
        release.wait(5)
        return scans.StoredScan(
            result=SimpleNamespace(artists=[], counts={}, status="complete"),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", slow)
    try:
        first = client.post("/navidrome/scan", data={"source": "qobuz", "mode": "all"})
        second = client.post("/navidrome/scan", data={"source": "qobuz", "mode": "all"})
    finally:
        release.set()

    assert first.status_code == 303
    assert second.status_code == 303
    assert first.headers["Location"] == second.headers["Location"]


def test_an_artist_search_lists_candidates_and_chooses_none(client, monkeypatch):
    async def found(client, source, name, **_kwargs):
        return (
            RemoteArtist(
                source=source, id="1234567", name="Sample Artist", album_count=26
            ),
            RemoteArtist(
                source=source, id="999", name="Sample Artist Tribute", album_count=3
            ),
        )

    monkeypatch.setattr(tab, "find_artists", found)

    page = html(
        client.post(
            "/navidrome/scan/resolve",
            data={"source": "qobuz", "artist": "Sample Artist"},
        )
    )

    assert "1234567" in page
    assert "999" in page
    assert "None of them is chosen for you" in page


def test_an_empty_search_is_not_a_failure(client, monkeypatch):
    async def nothing(client, source, name, **_kwargs):
        return ()

    monkeypatch.setattr(tab, "find_artists", nothing)

    page = html(
        client.post(
            "/navidrome/scan/resolve", data={"source": "qobuz", "artist": "Nobody"}
        )
    )

    assert "successful, empty answer" in page


def test_a_failed_search_says_so(client, monkeypatch):
    async def broken(client, source, name, **_kwargs):
        raise CatalogError("qobuz answered 500")

    monkeypatch.setattr(tab, "find_artists", broken)

    page = html(
        client.post(
            "/navidrome/scan/resolve",
            data={"source": "qobuz", "artist": "Sample Artist"},
        )
    )

    assert "could not be searched" in page
    assert "qobuz answered 500" in page


# -- jobs ---------------------------------------------------------------------


def test_a_job_page_and_its_document(client, app):
    job = jobs(app).start(
        "navidrome-scan", "Scanning something", lambda started: "it went well"
    )
    job.extra["releases"] = 5

    page = html(client.get(f"/navidrome/job/{job.id}"))
    document = client.get(f"/navidrome/jobs/{job.id}").get_json()

    assert "Scanning something" in page
    assert document["kind"] == "navidrome-scan"
    assert document["extra"]["releases"] == 5


def test_an_unknown_job_is_not_found(client):
    assert client.get("/navidrome/job/nope").status_code == 404
    assert client.get("/navidrome/jobs/nope").status_code == 404


def test_cancelling_a_job_sets_its_flag(client, app):
    job = jobs(app).start(
        "navidrome-download", "Downloading something", lambda started: "done"
    )
    flag = threading.Event()
    app.extensions["navidrome_cancels"] = {job.id: flag}

    response = client.post(f"/navidrome/jobs/{job.id}/cancel")

    assert response.status_code == 303
    assert flag.is_set()


def test_a_jobs_own_refusal_is_its_message(client, app):
    def refused(_job):
        raise dl.DownloadError("nothing can be downloaded from that")

    jobs(app).start("navidrome-download", "Downloading", tab._told(refused))
    job = jobs(app).running() or list(jobs(app)._jobs.values())[-1]
    deadline = time.monotonic() + 5
    while job.status == "running" and time.monotonic() < deadline:
        time.sleep(0.01)

    assert job.status == "error"
    assert job.message == "nothing can be downloaded from that"


# -- reports ------------------------------------------------------------------


def test_a_report_is_read_without_a_server_or_a_provider(client, home, monkeypatch):
    a_report(home)

    def refuse(*_a, **_k):
        raise AssertionError("opening a report asked a service")

    monkeypatch.setattr(tab, "all_artists", refuse)
    monkeypatch.setattr(tab, "client_for", refuse)

    page = html(client.get(f"/navidrome/reports/{SCAN}"))

    assert "Missing Ones" in page
    assert "the library does not have it" in page


def test_filtering_does_not_change_the_stored_report(client, home):
    a_report(home)
    path = reports.reports_dir(home) / f"{SCAN}.json"
    before = path.read_bytes()

    page = html(
        client.get(f"/navidrome/reports/{SCAN}?missing_only=1&artist=Sample Artist")
    )

    assert "Missing Ones" in page
    assert "Already Yours" not in page
    assert path.read_bytes() == before


def test_a_filter_that_matches_nothing_says_so(client, home):
    a_report(home)

    page = html(client.get(f"/navidrome/reports/{SCAN}?artist=Nobody"))

    assert "Nothing matches this filter" in page


def test_a_large_report_is_paginated(client, home):
    document = a_report(home)
    albums = document["artists"][0]["albums"]
    document["artists"][0]["albums"] = [
        {**albums[0], "id": f"al-{index}", "title": f"Release {index}"}
        for index in range(tab.PAGE_SIZE + 5)
    ]
    reports.write(home, document)

    first = html(client.get(f"/navidrome/reports/{SCAN}"))
    second = html(client.get(f"/navidrome/reports/{SCAN}?page=2"))

    assert "page 1 of 2" in first
    assert "page 2 of 2" in second
    assert f"Release {tab.PAGE_SIZE}" in second


def test_an_export_is_one_json_document(client, home):
    a_report(home)

    response = client.get(f"/navidrome/reports/{SCAN}/json")

    document = json.loads(response.get_data(as_text=True))
    assert document["scan_id"] == SCAN
    assert response.mimetype == "application/json"


def test_an_export_can_be_filtered_and_downloaded(client, home):
    a_report(home)

    response = client.get(f"/navidrome/reports/{SCAN}/json?missing_only=1&download=1")

    document = json.loads(response.get_data(as_text=True))
    assert [album["id"] for album in document["artists"][0]["albums"]] == ["al-1"]
    assert "attachment" in response.headers["Content-Disposition"]


def test_an_older_report_is_read_and_its_gap_is_said(client, home):
    document = {
        "schema_version": 1,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "mode": "artists",
        "source": "qobuz",
        "status": "complete",
        "counts": {"artists": 1, "releases": 0},
        "coverage": {"library": "artist", "absence_basis": "artist"},
        "artists": [
            {
                "remote": {"id": "1", "name": "Older"},
                "local": None,
                "albums": [],
                "missing_recordings": [],
                "states": {},
                "failures": [],
                "notes": [],
            }
        ],
    }
    reports.write(home, document)

    page = html(client.get(f"/navidrome/reports/{SCAN}"))

    assert "Older" in page or "Nothing matches this filter" in page
    assert "written before per-track evidence" in page


def test_two_reports_are_compared(client, home):
    report = a_report(home)
    later = {
        **report,
        "scan_id": "20260105T000000Z-999999",
        "artists": [
            {
                **report["artists"][0],
                "albums": [report["artists"][0]["albums"][1]],
            }
        ],
    }
    reports.write(home, later)

    page = html(client.get(f"/navidrome/reports/diff?a={SCAN}&b={later['scan_id']}"))

    assert "comparable" in page
    assert "al-1" in page or "Missing Ones" in page
    assert "No longer listed" in page


def test_two_reports_that_asked_different_questions_say_so(client, home):
    report = a_report(home)
    other = {**report, "scan_id": "20260105T000000Z-999999", "source": "tidal"}
    reports.write(home, other)

    page = html(client.get(f"/navidrome/reports/diff?a={SCAN}&b={other['scan_id']}"))

    assert "not comparable" in page
    assert "provider" in page.lower()


def test_a_page_that_is_not_a_number_is_refused_not_a_crash(client, home):
    """A typed address is text; `int()` on it raised out of the view."""
    a_report(home)

    response = client.get(f"/navidrome/reports/{SCAN}?page=abc")

    assert response.status_code == 400
    assert "page number" in response.get_data(as_text=True)


def test_a_recording_filter_reaches_the_report(client, home):
    """The select sent `track`, and the reader looked for `track_state`."""
    a_report(home)

    page = html(client.get(f"/navidrome/reports/{SCAN}?track_state=missing"))

    assert "Missing Ones" in page


def test_the_page_is_registered_once_for_each_address(client):
    rules = [
        rule
        for rule in client.application.url_map.iter_rules()
        if rule.endpoint == "navidrome.discover"
    ]

    assert sorted(rule.rule for rule in rules) == [
        "/navidrome",
        "/navidrome/",
        "/navidrome/artists",
    ]


def test_an_identifier_that_is_not_one_is_refused(client, home):
    a_report(home)

    assert client.get("/navidrome/reports/..%2f..%2fconfig").status_code == 404
    assert client.get("/navidrome/reports/not-a-scan").status_code in {400, 404}
    assert client.get("/navidrome/executions/..%2f..%2fconfig").status_code == 404


# -- choosing -----------------------------------------------------------------


def test_only_what_is_established_as_missing_is_offered(client, home):
    a_report(home)

    page = html(client.get(f"/navidrome/reports/{SCAN}/select"))

    assert 'name="release" value="al-1"' in page
    assert 'name="release" value="al-2"' not in page
    assert "the library already has it" in page
    assert 'name="track" value="t1"' in page


def test_a_plan_is_written_from_the_ticks(client, home):
    a_report(home)

    response = client.post(
        f"/navidrome/reports/{SCAN}/select", data={"release": "al-1"}
    )

    assert response.status_code == 303
    assert response.headers["Location"].startswith("/navidrome/plans/")
    found = selections.list_plans(home)
    assert len(found) == 1
    plan = selections.read(home, found[0].selection_id)
    assert [entry["album_id"] for entry in plan["releases"]] == ["al-1"]
    assert plan["provenance"]["origin"] == "scan report"


def test_everything_in_view_can_be_chosen_at_once(client, home):
    a_report(home)

    client.post(f"/navidrome/reports/{SCAN}/select", data={"select_all": "1"})

    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    assert plan["totals"]["releases"] == 1
    assert plan["releases"][0]["album_id"] == "al-1"


def test_nothing_chosen_is_not_written(client, home):
    a_report(home)

    page = html(client.post(f"/navidrome/reports/{SCAN}/select", data={}))

    assert "nothing was chosen" in page
    assert selections.list_plans(home) == []


def test_a_filter_narrows_what_may_be_chosen(client, home):
    a_report(home)

    page = html(client.get(f"/navidrome/reports/{SCAN}/select?state=complete"))

    assert 'name="release" value="al-1"' not in page
    assert 'name="track" value="t1"' not in page
    assert "the library already has it" in page


def test_a_recording_can_be_chosen_on_its_own(client, home):
    document = a_report(home)
    album = document["artists"][0]["albums"][0]
    album["state"] = "partial_album"
    reports.write(home, document)

    client.post(f"/navidrome/reports/{SCAN}/select", data={"track": "t1"})

    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    assert plan["totals"] == {"releases": 0, "tracks": 1}
    assert plan["tracks"][0]["track_id"] == "t1"


def test_choosing_downloads_nothing(client, home, monkeypatch):
    a_report(home)

    def refuse(*_a, **_k):
        raise AssertionError("choosing started a download")

    monkeypatch.setattr(tab.downloads, "execute", refuse)
    monkeypatch.setattr(tab.downloads, "UpstreamPipeline", refuse)

    response = client.post(
        f"/navidrome/reports/{SCAN}/select", data={"select_all": "1"}
    )

    assert response.status_code == 303


# -- plans --------------------------------------------------------------------


def test_plans_are_listed_and_read(client, home):
    plan = a_plan(home)

    listing = html(client.get("/navidrome/plans"))
    page = html(client.get(f"/navidrome/plans/{plan['selection_id']}"))

    assert plan["selection_id"] in listing
    assert plan["selection_id"] in page
    assert "al-1" in page
    assert "None of them" not in page
    assert "It still reads as a valid plan" in page


def test_a_plan_that_does_not_add_up_says_why(client, home):
    a_report(home)
    plan = {
        "schema_version": 1,
        "selection_id": SELECTION,
        "scan_id": SCAN,
        "source": "qobuz",
        "provenance": {"origin": "scan report"},
        "releases": [{"source": "qobuz", "album_id": "al-9", "state": "missing_album"}],
        "tracks": [],
        "totals": {"releases": 3, "tracks": 0},  # it says three, and lists one
    }
    selections.write(home, plan)

    page = html(client.get(f"/navidrome/plans/{SELECTION}"))

    assert "cannot be used" in page
    assert disabled(page)


def disabled(page: str) -> bool:
    """Whether the button that would check the plan is disabled."""
    return "disabled" in page


def test_a_plan_export_is_json(client, home):
    plan = a_plan(home)

    document = json.loads(
        client.get(f"/navidrome/plans/{plan['selection_id']}/json").get_data(
            as_text=True
        )
    )

    assert document["selection_id"] == plan["selection_id"]
    assert document["releases"][0]["album_id"] == "al-1"


# -- a preview, and the confirmation it allows --------------------------------


def a_prepared(plan: dict, *, ready: bool = True):
    """A preview of one plan, as `downloads.revalidate` would work it out."""
    target = dl.Target(
        kind=dl.RELEASE,
        source="qobuz",
        id="al-1",
        album_id="al-1",
        title="Missing Ones",
        classification="missing_album",
        reported=(dl.ReportedTrack(id="t1", title="Gone"),),
    )
    validation = dl.Validation(
        selection_id=plan["selection_id"],
        scan_id=SCAN,
        source="qobuz",
        plan=plan,
        targets=(target,),
    )
    check = (
        dl.Check(target=target)
        if ready
        else dl.Check(
            target=target,
            state=dl.UNCERTAIN,
            detail="the library could not be verified",
        )
    )
    return dl.Prepared(
        validation=validation,
        checks=(check,),
        destination=Path("/tmp/the-downloads"),
        quality={"source": "qobuz", "level": 3, "label": "FLAC up to 24-bit/96 kHz"},
        inventory={"releases": 10, "tracks": 100, "verified": True},
        provider_checked=True,
    )


@pytest.fixture
def prepared(monkeypatch, home):
    """A preview that answers the way a real one would, without a library."""

    def install(plan: dict, *, ready: bool = True):
        calls = []

        async def prepare(settings, selection_id, job=None):
            calls.append(selection_id)
            current = selections.read(home, selection_id)
            return (
                current,
                a_prepared(current, ready=ready).validation,
                a_prepared(current, ready=ready),
            )

        monkeypatch.setattr(tab, "prepare", prepare)
        return calls

    return install


def previewed(client, plan: dict) -> str:
    """Start a preview, wait for it, and give the token its page carries."""
    location = client.post(f"/navidrome/plans/{plan['selection_id']}/preview").headers[
        "Location"
    ]
    job_id = location.rsplit("/", 1)[-1]
    return wait_for(client, job_id)


def wait_for(client, job_id: str) -> dict:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(f"/navidrome/jobs/{job_id}").get_json()
        if job["status"] != "running":
            return {**job, "id": job_id}
        time.sleep(0.01)
    raise AssertionError("the job did not finish")


def test_a_preview_is_a_job_and_shows_what_it_found(client, home, prepared):
    prepared(a_plan(home))

    job = previewed(
        client, selections.read(home, selections.list_plans(home)[0].selection_id)
    )
    page = html(client.get(f"/navidrome/job/{job['id']}"))

    assert job["status"] == "done", job
    assert job["extra"]["preview"]["executable"] == 1
    assert "What a download would do" in page
    assert "FLAC up to 24-bit/96 kHz" in page
    assert "Download 1 target(s) now" in page
    assert job["extra"]["token"] in page


def test_the_preview_says_why_something_is_refused(client, home, prepared):
    prepared(a_plan(home), ready=False)

    job = previewed(
        client, selections.read(home, selections.list_plans(home)[0].selection_id)
    )
    page = html(client.get(f"/navidrome/job/{job['id']}"))

    assert "the library could not be verified" in page
    # A confirmation with nothing to confirm says so, and offers no download.
    assert "No tracks eligible for download" in page
    assert "Download 0 target(s) now" not in page


def test_a_preview_of_nothing_keeps_its_reasons_and_stores_them(client, home, prepared):
    """The check outlives the job: the tab shows it after the page is gone."""
    prepared(a_plan(home), ready=False)
    plan = selections.read(home, selections.list_plans(home)[0].selection_id)

    job = previewed(client, plan)
    page = html(client.get(f"/navidrome/job/{job['id']}"))

    stored = dl.read_check(home, plan["selection_id"])
    assert stored["targets"][0]["state"] == dl.UNCERTAIN
    assert stored["totals"]["executable"] == 0
    assert stored["checked_at"]
    # It is the newest word on the selection, and there is one of it.
    assert [item["selection_id"] for item in dl.list_checks(home)] == [
        plan["selection_id"]
    ]
    assert "the library could not be verified" in page


def test_the_confirmation_of_nothing_offers_nothing_to_confirm():
    """The dialog's own words, which no server-rendered page can check.

    A confirmation with no eligible target used to be headed "Download nothing
    that can be downloaded" with the download button disabled. It says what it
    means now, and the only thing left to press is the way out.
    """
    source = (
        Path(__file__).parents[1]
        / "frontend"
        / "src"
        / "lib"
        / "NavidromeConfirm.svelte"
    ).read_text(encoding="utf-8")

    assert ': "No tracks eligible for download"' in source
    assert '<h2 class="text-lg font-semibold">Download {what}</h2>' not in source
    assert 'counted(ready) || "nothing that can be downloaded"' not in source
    without_a_target = source.split("{:else}", 1)[-1]
    assert "Close" in without_a_target
    assert "onconfirm" not in without_a_target


def a_check_document(selection_id: str, *, checked_at: str, **target) -> dict:
    """One stored check, as `downloads.write_check` would have written it."""
    return {
        "schema_version": dl.SCHEMA_VERSION,
        "selection_id": selection_id,
        "scan_id": SCAN,
        "source": "qobuz",
        "checked_at": checked_at,
        "provider_checked": True,
        "destination": "/tmp/music",
        "quality": {},
        "inventory": {"releases": 1, "tracks": 1, "verified": True},
        "totals": {"targets": 1, "executable": 0, "refused": 1, "run": 0},
        "counts": {dl.UNCERTAIN: 1},
        "targets": [
            {
                "kind": "release",
                "source": "qobuz",
                "id": "al-1",
                "album_id": "al-1",
                "title": "Missing",
                "state": dl.UNCERTAIN,
                "detail": "a same-titled recording of the same artist is in the library",
                "cause": "isrc_conflict",
                "conflicts": [],
                **target,
            }
        ],
        "notes": [],
    }


def test_the_newest_check_on_a_target_is_the_one_made_last(client, home):
    """A selection re-checked today outranks one first made yesterday."""
    a_report(home)
    dl.write_check(
        home,
        a_check_document("20261231T000000Z-bbbbbb", checked_at="2026-01-02T00:00:00Z"),
    )
    dl.write_check(
        home,
        a_check_document(
            "20260101T000000Z-aaaaaa",
            checked_at="2026-03-01T00:00:00Z",
            detail="the newer word",
        ),
    )

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()
    release = next(item for item in found["releases"] if item["id"] == "al-1")

    assert release["check"]["detail"] == "the newer word"
    assert release["check"]["checked_at"] == "2026-03-01T00:00:00Z"


def test_a_failed_request_is_never_kept_as_a_refusal(client, home):
    a_report(home)
    dl.write_check(
        home,
        a_check_document(
            "20260301T000000Z-cccccc",
            checked_at="2026-03-01T00:00:00Z",
            transient=True,
            cause="provider_failed",
            state="uncertain",
        ),
    )

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()
    release = next(item for item in found["releases"] if item["id"] == "al-1")

    assert release["needs_review"] is False
    assert release["ready"] is True


def test_a_corrupt_check_does_not_break_the_discography(client, home):
    a_report(home)
    dl.write_check(
        home,
        a_check_document("20260301T000000Z-cccccc", checked_at="2026-03-01T00:00:00Z"),
    )
    folder = home / dl.CHECKS_DIR
    (folder / "20260401T000000Z-dddddd.json").write_text("{not json", encoding="utf-8")
    (folder / "20260501T000000Z-eeeeee.json").write_text("[]", encoding="utf-8")
    (folder / "20260601T000000Z-ffffff.json").write_text(
        '{"selection_id": "20260601T000000Z-ffffff", "targets": "not a list"}',
        encoding="utf-8",
    )

    response = client.get("/navidrome/api/artist?source=qobuz&id=1234567")

    assert response.status_code == 200
    assert response.get_json()["compared"] is True


def test_a_check_never_touches_the_stored_report(client, home, prepared):
    """Historical comparisons are immutable: a check is a document of its own."""
    prepared(a_plan(home))
    folder = home / "navidrome" / "reports"
    before = {path.name: path.read_bytes() for path in folder.iterdir()}

    previewed(
        client, selections.read(home, selections.list_plans(home)[0].selection_id)
    )

    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before


def test_the_refused_card_can_be_checked_again():
    """A refusal is an observation, so the card offers the check, not a wall."""
    source = (
        Path(__file__).parents[1] / "frontend" / "src" / "pages" / "Navidrome.svelte"
    ).read_text(encoding="utf-8")

    assert "Check again" in source
    assert "release.ready" in source
    assert "track.ready" in source


def test_a_download_must_come_from_a_preview(client, home):
    plan = a_plan(home)

    page = html(
        client.post(f"/navidrome/plans/{plan['selection_id']}/download", data={})
    )

    assert "not confirmed from a preview" in page
    assert dl.list_records(home) == []


def test_a_preview_cannot_be_used_twice(client, home, prepared, monkeypatch):
    calls = prepared(a_plan(home))
    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    token = previewed(client, plan)["extra"]["token"]

    class Pipeline:
        def __init__(self, config, *, interactive=True):
            self.history = set()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def resolve(self, source, media_type, item_id):
            return SimpleNamespace(track_ids=("t1",), skipped=0)

        async def rip(self, items):
            self.history.add("t1")

        def downloaded(self, source, track_id):
            return track_id in self.history

        def failed(self, source, track_id):
            return False

    monkeypatch.setattr(tab.downloads, "UpstreamPipeline", Pipeline)
    first = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )
    second = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )

    assert first.status_code == 303
    # The second is refused before a job could fetch anything with it.
    assert second.status_code in {303, 400}
    records = dl.list_records(home)
    assert len(records) <= 1
    assert len(calls) >= 1


def test_an_old_preview_is_refused(client, home, prepared, app):
    prepared(a_plan(home))
    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    token = previewed(client, plan)["extra"]["token"]
    entry = app.extensions["navidrome_previews"][token]
    entry["created"] = time.time() - tab.PREVIEW_TTL - 1

    location = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    ).headers["Location"]
    job = wait_for(client, location.rsplit("/", 1)[-1])

    assert "minutes old" in job["message"]
    assert dl.list_records(home) == []


def test_a_changed_plan_invalidates_its_preview(client, home, prepared):
    prepared(a_plan(home))
    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    token = previewed(client, plan)["extra"]["token"]
    changed = json.loads(json.dumps(plan))
    changed["notes"] = ["written again, somewhere else"]
    selections.write(home, changed)

    location = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    ).headers["Location"]
    job = wait_for(client, location.rsplit("/", 1)[-1])

    assert "changed since it was previewed" in job["message"]
    assert dl.list_records(home) == []


# -- the download itself ------------------------------------------------------


class RecordingPipeline:
    """streamrip's pipeline, without streamrip: it says what it was asked."""

    asked: list = []

    def __init__(self, config, *, interactive=True):
        self.history: set[str] = set()
        assert interactive is False  # a web run has no terminal to ask in

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def resolve(self, source, media_type, item_id):
        RecordingPipeline.asked.append((source, media_type, item_id))
        return SimpleNamespace(track_ids=("t1",), skipped=0)

    async def rip(self, items):
        self.history.add("t1")

    def downloaded(self, source, track_id):
        return track_id in self.history

    def failed(self, source, track_id):
        return False


def test_a_confirmed_download_runs_through_the_pipeline(
    client, home, prepared, monkeypatch
):
    RecordingPipeline.asked = []
    monkeypatch.setattr(tab.downloads, "UpstreamPipeline", RecordingPipeline)
    prepared(a_plan(home))
    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    token = previewed(client, plan)["extra"]["token"]

    location = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    ).headers["Location"]

    job = wait_for(client, location.rsplit("/", 1)[-1])
    assert job["status"] == "done", job
    assert job["extra"]["execution_status"] == "complete"
    # The exact provider identifier reached upstream, never a title.
    assert RecordingPipeline.asked == [("qobuz", "album", "al-1")]
    records = dl.list_records(home)
    assert len(records) == 1
    assert records[0].status == "complete"
    assert records[0].downloaded == 1
    record = dl.read(home, records[0].execution_id)
    assert record["targets"][0]["state"] == dl.DOWNLOADED
    assert record["targets"][0]["tracks"][0]["id"] == "t1"
    page = html(client.get(f"/navidrome/executions/{records[0].execution_id}"))
    assert "downloaded" in page


def test_a_second_download_is_not_started_over_a_running_one(
    client, home, prepared, monkeypatch
):
    prepared(a_plan(home))
    plan = selections.read(home, selections.list_plans(home)[0].selection_id)
    token = previewed(client, plan)["extra"]["token"]
    holding = threading.Event()

    def slow(*_a, **_k):
        holding.wait(5)
        raise dl.DownloadError("stopped")

    monkeypatch.setattr(tab.downloads, "execute", slow)
    first = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )
    second = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )
    holding.set()

    assert first.status_code == 303
    assert second.status_code == 303
    assert first.headers["Location"] == second.headers["Location"]


# -- executions ---------------------------------------------------------------


def test_executions_are_listed_and_a_limited_run_is_marked(client, home):
    plan = a_plan(home)
    a_record(home, plan)

    page = html(client.get("/navidrome/executions"))

    assert EXECUTION in page
    assert "limited" in page


def test_an_execution_shows_every_target_and_its_recordings(client, home):
    plan = a_plan(home)
    a_record(home, plan)

    page = html(client.get(f"/navidrome/executions/{EXECUTION}"))

    assert "Missing Ones" in page
    assert "Later" in page
    assert "1 recording(s)" in page
    assert "a target is only in Navidrome once a later inventory says so" in page


def test_a_limited_run_is_not_a_failure(client, home):
    plan = a_plan(home)
    a_record(home, plan)

    page = html(client.get(f"/navidrome/executions/{EXECUTION}"))

    assert "Limited run." in page
    assert "That is not a failure" in page
    assert "target(s) failed" not in page


def test_a_failed_run_says_how_many(client, home):
    plan = a_plan(home)
    record = a_record(home, plan)
    record["targets"][0]["state"] = dl.FAILED
    record["targets"][0]["detail"] = "the pipeline stopped: TimeoutError"
    record["counts"] = {dl.FAILED: 1, dl.NOT_ATTEMPTED: 1}
    dl.write(home, record)

    page = html(client.get(f"/navidrome/executions/{EXECUTION}"))

    assert "1 target(s) failed" in page
    assert "the pipeline stopped" in page


def test_an_execution_can_be_proposed_again(client, home):
    plan = a_plan(home)
    a_record(home, plan)

    response = client.post(f"/navidrome/executions/{EXECUTION}/retry")

    assert response.status_code == 303
    found = selections.list_plans(home)
    assert len(found) == 2
    again = selections.read(home, response.headers["Location"].rsplit("/", 1)[-1])
    assert "execution " + EXECUTION in again["provenance"]["origin"]
    assert [entry["album_id"] for entry in again["releases"]] == ["al-4"]


def test_nothing_left_to_retry_is_refused(client, home):
    plan = a_plan(home)
    record = a_record(home, plan)
    record["targets"] = [record["targets"][1]]
    record["targets"][0]["state"] = dl.DOWNLOADED
    record["targets"][0]["detail"] = "1 track(s) downloaded"
    dl.write(home, record)

    page = html(client.post(f"/navidrome/executions/{EXECUTION}/retry"))

    assert "nothing in that execution to try again" in page


# -- settings and the cache ---------------------------------------------------


def test_the_settings_page_never_shows_the_password(client, monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", "do-not-print-me")

    page = html(client.get("/navidrome/settings"))

    assert "do-not-print-me" not in page
    assert "password in the environment" in page
    assert "found" in page
    assert "http://127.0.0.1:4533" in page


def test_the_settings_page_reads_without_a_password(client, monkeypatch):
    monkeypatch.delenv("STREAMRIP_NAVIDROME_PASSWORD", raising=False)

    page = html(client.get("/navidrome/settings"))

    assert "not set" in page
    assert "navidrome.toml" not in page or "Settings file" in page


def test_the_cache_is_cleared_only_when_asked_twice(client, home, config):
    from streamrip.navidrome.cache import Cache
    from streamrip.navidrome.config import load

    cache = Cache.from_config(home, load(config.path).cache)
    cache.put("artist", "qobuz:abc", "qobuz", "5189001", {"artist": {}, "entries": []})
    cache.close()

    refused = html(client.post("/navidrome/settings/cache/clear", data={}))
    assert "ticked" in refused

    response = client.post("/navidrome/settings/cache/clear", data={"confirm": "1"})
    assert response.status_code == 303
    assert "cleared=1" in response.headers["Location"]


def test_clearing_the_cache_touches_nothing_else(client, home, config):
    plan = a_plan(home)
    record = a_record(home, plan)
    from streamrip.navidrome.cache import Cache
    from streamrip.navidrome.config import load

    cache = Cache.from_config(home, load(config.path).cache)
    cache.put("artist", "qobuz:abc", "qobuz", "5189002", {"artist": {}, "entries": []})
    cache.close()

    client.post("/navidrome/settings/cache/clear", data={"confirm": "1"})

    assert (reports.reports_dir(home) / f"{SCAN}.json").is_file()
    assert dl.read(home, record["execution_id"])["execution_id"] == EXECUTION
    assert (
        selections.read(home, plan["selection_id"])["selection_id"]
        == plan["selection_id"]
    )


# -- security -----------------------------------------------------------------


def test_a_change_started_by_another_site_is_refused(client, home):
    a_report(home)

    response = client.post(
        f"/navidrome/reports/{SCAN}/select",
        data={"select_all": "1"},
        headers={"Origin": "http://evil.example"},
    )

    assert response.status_code == 403
    assert selections.list_plans(home) == []


def test_every_change_is_a_post(client, home):
    plan = a_plan(home)
    a_report(home)

    for path in (
        "/navidrome/check",
        "/navidrome/scan/resolve",
        f"/navidrome/plans/{plan['selection_id']}/preview",
        f"/navidrome/plans/{plan['selection_id']}/download",
        f"/navidrome/executions/{EXECUTION}/retry",
        "/navidrome/settings/cache/clear",
    ):
        assert client.get(path).status_code == 405, path


def test_markup_in_a_report_is_escaped_not_run(client, home):
    a_report(home)

    page = html(client.get(f"/navidrome/reports/{SCAN}"))

    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<i>away</i>" not in page


def test_no_page_carries_a_credential(client, home, monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", "do-not-print-me")
    plan = a_plan(home)
    a_record(home, plan)

    for path in (
        "/navidrome",
        "/navidrome/artists",
        "/navidrome/status",
        "/navidrome/scan",
        "/navidrome/settings",
        f"/navidrome/reports/{SCAN}",
        f"/navidrome/reports/{SCAN}/json",
        f"/navidrome/plans/{plan['selection_id']}",
        f"/navidrome/plans/{plan['selection_id']}/json",
        f"/navidrome/executions/{EXECUTION}",
        f"/navidrome/executions/{EXECUTION}/json",
    ):
        assert "do-not-print-me" not in html(client.get(path)), path


def test_the_cross_origin_hook_covers_the_tab(app):
    """The tab adds no authentication of its own: it inherits the interface's."""
    hooks = [hook.__name__ for hook in app.before_request_funcs[None]]
    assert "_reject_cross_origin" in hooks


# -- the cache, from a job's own thread ---------------------------------------


def test_a_scan_builds_its_cache_in_the_job_thread(client, home, monkeypatch):
    seen = []

    def from_config(directory, cache_config, **kwargs):
        from streamrip.navidrome.cache import Cache

        seen.append(threading.current_thread().name)
        return Cache.from_config(directory, cache_config, **kwargs)

    async def scan_and_store(client, navidrome, request, **kwargs):
        return scans.StoredScan(
            result=SimpleNamespace(artists=[], counts={}, status="complete"),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.Cache, "from_config", staticmethod(from_config))
    monkeypatch.setattr(tab.scans, "scan_and_store", scan_and_store)

    location = client.post(
        "/navidrome/scan", data={"source": "qobuz", "mode": "all"}
    ).headers["Location"]
    wait_for(client, location.rsplit("/", 1)[-1])

    assert seen  # the job made its own cache …
    assert threading.current_thread().name not in seen  # … not this thread's


def test_no_page_starts_a_provider_or_a_download(client, home, monkeypatch):
    a_report(home)

    def refuse(*_a, **_k):
        raise AssertionError("a plain page asked a service")

    monkeypatch.setattr(tab, "client_for", refuse)
    monkeypatch.setattr(tab, "all_artists", refuse)
    monkeypatch.setattr(tab.downloads, "execute", refuse)

    for path in (
        "/navidrome",
        "/navidrome/artists",
        "/navidrome/status",
        "/navidrome/scan",
        "/navidrome/reports",
        f"/navidrome/reports/{SCAN}",
        f"/navidrome/reports/{SCAN}/select",
        "/navidrome/plans",
        "/navidrome/executions",
        "/navidrome/settings",
    ):
        assert client.get(path).status_code == 200, path
    assert dl.list_records(home) == []


# -- what a run says it did ---------------------------------------------------


def test_the_sentence_of_a_run_names_only_what_happened():
    assert (
        tab.execution_sentence(
            {"counts": {dl.DOWNLOADED: 2, dl.ALREADY_PRESENT: 0}, "deferred": 0}
        )
        == "2 downloaded"
    )
    assert (
        tab.execution_sentence(
            {
                "counts": {dl.SKIPPED_BY_HISTORY: 1},
                "deferred": 0,
            }
        )
        == "1 skipped (already downloaded before)"
    )
    assert (
        tab.execution_sentence(
            {
                "counts": {dl.DOWNLOADED: 1, dl.FAILED: 1, dl.CANCELLED: 1},
                "deferred": 2,
            }
        )
        == "1 downloaded, 1 failed, 1 cancelled, 2 left for a later run"
    )
    assert tab.execution_sentence({"counts": {}, "deferred": 0}) == "nothing to do"


# -- a job that is over says what it finished ---------------------------------


def a_finished(kind: str, **overrides) -> SimpleNamespace:
    """A job as `JobManager` leaves it: over, on its last step's text."""
    job = SimpleNamespace(
        id="job-1",
        kind=kind,
        title="Comparing Sample Artist with Qobuz",
        status="done",
        phase="report",
        text="Writing the report",  # what it was doing when it ended
        done=0,
        total=None,
        current="",
        message="1 artist, 26 releases, 0 missing recordings; complete",
        extra={"status": "complete"},
        started=100.0,
        finished=160.0,
    )
    for key, value in overrides.items():
        setattr(job, key, value)
    return job


def test_a_finished_comparison_says_it_finished_not_what_it_was_writing():
    view = tab.job_view(a_finished("navidrome-scan"))

    assert view["headline"] == "Comparison complete"
    assert view["message"] == "1 artist, 26 releases, 0 missing recordings; complete"
    assert view["finished"] is True
    assert view["steps_done"] is True
    assert view["progress"] == {"done": 1, "total": 1}  # a full bar, not a sliding one
    assert view["elapsed"] == 60.0


def test_a_running_job_still_says_which_step_it_is_on():
    running = a_finished(
        "navidrome-scan", status="running", finished=None, text="Comparing"
    )

    view = tab.job_view(running)

    assert view["headline"] == "Comparing"
    assert view["running"] is True
    assert view["steps_done"] is False
    assert view["progress"] == {"done": 0, "total": None}  # still indeterminate


def test_a_finished_download_says_what_became_of_it():
    downloaded = a_finished(
        "navidrome-download",
        extra={"counts": {dl.DOWNLOADED: 1}, "failed": 0, "skipped": 0, "deferred": 0},
    )
    skipped = a_finished(
        "navidrome-download",
        extra={"counts": {dl.SKIPPED_BY_HISTORY: 1}, "failed": 0, "skipped": 1},
    )
    failed = a_finished("navidrome-download", extra={"failed": 1})
    cancelled = a_finished(
        "navidrome-download",
        extra={"execution_status": "cancelled", "failed": 0, "skipped": 0},
    )

    assert tab.job_view(downloaded)["headline"] == "Download complete"
    assert tab.job_view(skipped)["headline"] == "Nothing to download"
    assert tab.job_view(failed)["headline"] == "Download finished with failures"
    assert tab.job_view(cancelled)["headline"] == "Download cancelled"


def test_a_comparison_that_was_cancelled_or_failed_says_so():
    cancelled = a_finished("navidrome-scan", extra={"status": "cancelled"})
    failed = a_finished("navidrome-scan", extra={"status": "failed"})
    partial = a_finished("navidrome-scan", extra={"status": "partial"})

    assert tab.job_view(cancelled)["headline"] == "Comparison cancelled"
    assert tab.job_view(failed)["headline"] == "Comparison failed"
    assert tab.job_view(partial)["headline"] == "Comparison incomplete"


def test_a_job_that_stopped_is_not_dressed_up_as_a_completion():
    stopped = a_finished("navidrome-scan", status="error", message="the server refused")

    view = tab.job_view(stopped)

    assert view["headline"] == "Comparison stopped"
    assert view["failed"] is True
    assert view["steps_done"] is True
    assert view["message"] == "the server refused"


def test_the_job_page_shows_the_terminal_sentence(client, home, monkeypatch, app):
    """The server-rendered page, for a job that is over, says what it finished."""

    async def scan_and_store(client, navidrome, request, **kwargs):
        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[1],
                counts={"artists": 1, "releases": 2, "missing_recordings": 0},
                status="complete",
            ),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", scan_and_store)
    location = client.post(
        "/navidrome/scan", data={"source": "qobuz", "mode": "all"}
    ).headers["Location"]
    job_id = location.rsplit("/", 1)[-1]
    for _ in range(200):
        if jobs(app).get(job_id).status != "running":
            break
        time.sleep(0.02)

    page = html(client.get(location))

    assert "Comparison complete" in page
    assert "Writing the report" not in page
    # A finished bar is full, and does not slide.
    assert 'class="nd-bar-fill nd-full"' in page


def test_the_api_of_a_finished_job_carries_how_to_draw_it(
    client, home, monkeypatch, app
):
    async def scan_and_store(client, navidrome, request, **kwargs):
        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[1], counts={"releases": 1}, status="complete"
            ),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", scan_and_store)
    job_id = client.post(
        "/navidrome/api/compare", json={"source": "qobuz", "id": "1"}
    ).get_json()["id"]
    for _ in range(200):
        if jobs(app).get(job_id).status != "running":
            break
        time.sleep(0.02)

    document = client.get(f"/navidrome/api/job/{job_id}").get_json()

    assert document["status"] == "done"
    assert document["view"]["headline"] == "Comparison complete"
    assert document["view"]["steps_done"] is True
    assert document["view"]["progress"] == {"done": 1, "total": 1}
    assert document["view"]["elapsed"] >= 0


def test_the_shared_job_endpoint_carries_the_view_the_card_reads(
    client, home, monkeypatch, app
):
    """The Svelte card follows `/jobs/<id>`, so that is where the view must be."""

    async def scan_and_store(client, navidrome, request, **kwargs):
        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[1], counts={"releases": 1}, status="complete"
            ),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", scan_and_store)
    job_id = client.post(
        "/navidrome/api/compare", json={"source": "qobuz", "id": "1"}
    ).get_json()["id"]
    for _ in range(200):
        if jobs(app).get(job_id).status != "running":
            break
        time.sleep(0.02)

    document = client.get(f"/jobs/{job_id}").get_json()

    assert document["status"] == "done"
    assert document["text"] == "Writing the report"  # what it left behind
    assert document["view"]["headline"] == "Comparison complete"
    assert document["view"]["steps_done"] is True
    assert document["view"]["progress"] == {"done": 1, "total": 1}


def test_the_other_pages_jobs_are_left_as_they_were(client, app):
    """A download's job on the Download page carries no Navidrome view."""
    job = jobs(app).start("download", "Downloading", lambda started: "4 tracks")
    for _ in range(200):
        if job.status != "running":
            break
        time.sleep(0.02)

    document = client.get(f"/jobs/{job.id}").get_json()

    assert document["status"] == "done"
    assert "view" not in document
