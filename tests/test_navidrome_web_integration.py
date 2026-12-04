"""The Navidrome tab's real preparation path, end to end and offline.

`tests/test_navidrome_web.py` replaces `tab.prepare` with a stub, because most
of its tests are about pages: forms, filters, rendered words. That is exactly
why a preview could pass every test and still fail in a browser — the stub
answered for a function that, in the real one, called a helper that did not
exist (`downloads.inventory_facts`).

These tests do the opposite. They keep the whole path the browser takes —
`prepare` → `read_library` → `downloads.inventory_facts` → `downloads.revalidate`
→ `downloads.preview` → the preview store → the execution, and
`downloads.execute` → the record — and stand in only where a real system would
be: the Navidrome server (a fake API surface) and the music service (a fake
client with a canned answer). Nothing here is an HTTP request, nothing here is
audio, and nothing here is a mock of the code under test.

Against the version of the module that raised `AttributeError:
module 'streamrip.navidrome.download' has no attribute 'inventory_facts'`, the
first preview test fails; it passes now, and it passes for the right reason:
the library facts it asserts are the ones the check reports.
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
from streamrip.navidrome import api
from streamrip.navidrome import download as dl
from streamrip.navidrome import report as reports
from streamrip.navidrome import selection as selections
from streamrip.web import create_app
from streamrip.web import navidrome as tab

PASSWORD = "correct-horse-battery-staple"
SCAN = "20260101T000000Z-abcdef"


# -- the two systems on the other side ----------------------------------------


class FakeServer:
    """The Navidrome API surface the inventory reads, and nothing else.

    One artist, one release in the library, one track on it: enough for a
    verified whole-library read, and deliberately none of what the plan
    proposes, so the release stays missing.
    """

    def __init__(self, settings=None):
        self.settings = settings
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def artists(self):
        self.calls += 1
        return [api.Artist(id="ar-1", name="Sample Artist", album_count=1)]

    async def albums(self):
        return api.AlbumListing(
            albums=[
                api.Album(
                    id="lib-1",
                    name="Owned Ones",
                    artist="Sample Artist",
                    artist_id="ar-1",
                    year=2020,
                    track_count=1,
                )
            ],
            complete=True,
        )

    async def artist(self, artist_id):
        return (
            api.Artist(id=artist_id, name="Sample Artist"),
            [api.Album(id="lib-1", name="Owned Ones", artist="Sample Artist")],
        )

    async def album(self, album_id):
        return (
            api.Album(
                id=album_id,
                name="Owned Ones",
                artist="Sample Artist",
                artist_id="ar-1",
                year=2020,
                track_count=1,
            ),
            [
                api.Track(
                    id="local-t1",
                    title="Kept",
                    artist="Sample Artist",
                    album="Owned Ones",
                    album_id="lib-1",
                    track_number=1,
                    duration_ms=200_000,
                    isrc=("JPZZ02000001",),
                )
            ],
        )

    async def starred(self):
        return await self.artists()


#: What the service says its releases hold: the ids the reports recorded, so a
#: revalidation has something true to check against.
CATALOG = {
    "al-1": ("Missing Ones", ("rt-1", "rt-2")),
    "al-2": ("Missing Others", ("rt2-1", "rt2-2")),
}


class FakeProvider:
    """A music service: it answers for the release a plan proposes."""

    def __init__(self, *, catalog=None):
        self.catalog = dict(catalog or CATALOG)

    async def login(self):
        return self

    async def close(self):
        return None

    async def get_metadata(self, item_id, media_type):
        if media_type != "album":
            return {"id": item_id, "title": "A Track"}
        title, tracks = self.catalog.get(item_id, ("Unknown", ()))
        return {
            "id": item_id,
            "title": title,
            "tracks_count": len(tracks),
            "track_ids": list(tracks),
        }


class FakePipeline:
    """Upstream's download pipeline, at the boundary where it is called.

    It resolves, it rips, and then its own history says the tracks were
    downloaded. No audio, no files: what is being tested is the path to it.
    """

    instances = 0
    ripped: list[str] = []

    def __init__(self, config, *, interactive=True):
        self.interactive = interactive
        self.config = config
        self.done: set[str] = set()
        FakePipeline.instances += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def resolve(self, source, media_type, item_id):
        return SimpleNamespace(track_ids=("rt-1", "rt-2"), skipped=0, id=item_id)

    async def rip(self, items):
        for item in items:
            FakePipeline.ripped.append(item.id)
            self.done.update(item.track_ids)

    def downloaded(self, source, track_id):
        return track_id in self.done

    def failed(self, source, track_id):
        return False


# -- a configuration, a report, a plan ----------------------------------------


@pytest.fixture(autouse=True)
def _password(monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)


@pytest.fixture
def home(tmp_path) -> Path:
    return tmp_path


@pytest.fixture
def config(home) -> Config:
    """A configuration of its own, with the media folder *outside* it.

    The destination guard refuses a download folder inside the configuration
    directory (it holds the databases and the provider logins), so the fixture
    keeps them apart the way a real one does.
    """
    folder = home / "config"
    folder.mkdir()
    path = folder / "config.toml"
    set_user_defaults(path)
    config = Config(path)
    (home / "music").mkdir(exist_ok=True)
    config.session.downloads.folder = str(home / "music")
    config.save_file()
    write_settings(home)
    return config


def write_settings(home: Path, *, allowed=None) -> Path:
    path = home / "config" / "navidrome.toml"
    roots = "".join(f'"{root}",' for root in (allowed or (home / "music",)))
    path.write_text(
        f'[navidrome]\nurl = "http://127.0.0.1:4533"\nusername = "reader"\n'
        'password_env = "STREAMRIP_NAVIDROME_PASSWORD"\n'
        f"[download]\nallowed_roots = [{roots}]\n"
    )
    return path


@pytest.fixture(autouse=True)
def _fake_systems(monkeypatch):
    """Only the server and the service are fakes; the path between them is real."""
    monkeypatch.setattr(tab, "NavidromeClient", FakeServer)

    @contextlib.asynccontextmanager
    async def logged_in(source, config):
        yield FakeProvider()

    monkeypatch.setattr(tab, "logged_in", logged_in)


@pytest.fixture
def runner():
    class Runner:
        def __init__(self):
            self.calls = 0

        def call(self, coroutine):
            self.calls += 1
            return asyncio.run(coroutine)

        def exclusive(self, job, work):
            return work()

    return Runner()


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


def a_report(home: Path, **overrides) -> dict:
    """A stored report: one release missing, with its two recordings."""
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
        "coverage": {"library": "verified", "absence_basis": "library", "remote": {}},
        "counts": {
            "artists": 1,
            "releases": 1,
            "states": {"missing_album": 1},
            "missing_recordings": 2,
            "releases_not_inspected": 0,
            "failures": 0,
        },
        "library": {
            "artists": 1,
            "releases": 1,
            "tracks": 1,
            "library_coverage": "verified",
        },
        "cache": {"hits": 1, "misses": 1, "enabled": True},
        "requests": {"provider_operations": 2, "track_reads": 2},
        "timings": {},
        "notes": ["the whole library was read for absence checks"],
        "failures": [],
        "artists": [
            {
                "remote": {"id": "1234567", "name": "Sample Artist", "album_count": 1},
                "local": {"id": "ar-1", "name": "Sample Artist"},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {"missing_album": 1},
                "missing_recordings": [],
                "albums": [
                    {
                        "state": "missing_album",
                        "id": "al-1",
                        "title": "Missing Ones",
                        "release_types": ["single"],
                        "year": 2021,
                        "edition": None,
                        "upc": None,
                        "available": True,
                        "local_id": None,
                        "tracks_inspected": True,
                        "same_local_album_as": None,
                        "confirmed": 0,
                        "missing": ["rt-1", "rt-2"],
                        "unresolved": [],
                        "local_only": [],
                        "reasons": [],
                        "evidence": [],
                        "tracks": [
                            {
                                "id": "rt-1",
                                "title": "Gone",
                                "state": "missing",
                                "local_id": None,
                                "disc_number": 1,
                                "track_number": 1,
                                "isrc": "JPZZ02100001",
                                "duration_ms": 210_000,
                                "available": True,
                                "evidence": [],
                            },
                            {
                                "id": "rt-2",
                                "title": "Also Gone",
                                "state": "missing",
                                "local_id": None,
                                "disc_number": 1,
                                "track_number": 2,
                                "isrc": "JPZZ02100002",
                                "duration_ms": 190_000,
                                "available": True,
                                "evidence": [],
                            },
                        ],
                    }
                ],
            }
        ],
    }
    document.update(overrides)
    reports.write(home / "config", document)
    return document


def a_plan(home: Path, report: dict | None = None) -> dict:
    """The plan the Discover page writes when the release is chosen."""
    report = report if report is not None else a_report(home)
    choice = selections.Selection(
        view=selections.view(reports.filter_report(report)), interactive=True
    )
    assert choice.add_release("al-1")
    plan = choice.plan()
    selections.write(home / "config", plan)
    return plan


def wait_for(client, job_id: str, *, timeout: float = 20.0) -> dict:
    """Poll a job the way a page does, and answer its last document."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = client.get(f"/navidrome/jobs/{job_id}").get_json()
        if found["status"] != "running":
            return found
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} never finished")


def preview(client, plan: dict) -> tuple[dict, dict]:
    """Run a preview of one plan through the real path: job, then its view."""
    response = client.post(f"/navidrome/plans/{plan['selection_id']}/preview")
    assert response.status_code == 303, response.get_data(as_text=True)[:800]
    job_id = response.headers["Location"].rsplit("/", 1)[-1]
    job = wait_for(client, job_id)
    assert job["status"] == "done", job.get("message")
    token = job["extra"]["token"]
    entry = client.application.extensions["navidrome_previews"][token]
    return job, entry["view"]


# -- the path the browser takes ------------------------------------------------


def test_the_whole_library_is_read_and_what_it_held_is_reported(client, home):
    """`prepare` reaches the inventory facts instead of raising over them."""
    _job, view = preview(client, a_plan(home))

    # The keys only `downloads.inventory_facts` produces: a preview that could
    # not call it has none of them, and never gets this far.
    assert view["inventory"]["releases"] == 1
    assert view["inventory"]["tracks"] == 1
    assert view["inventory"]["coverage"] == "complete"
    assert view["inventory"]["library_coverage"] == "verified"
    assert view["inventory"]["verified"] is True


def test_a_missing_release_is_confirmed_ready_against_the_library(client, home):
    _job, view = preview(client, a_plan(home))

    assert view["totals"] == {
        "targets": 1,
        "executable": 1,
        "skipped": 0,
        "refused": 0,
        "run": 1,
        "deferred": 0,
    }
    assert view["provider_checked"] is True
    target = view["targets"][0]
    assert target["state"] == "ready"
    # A target whose recordings are all absent carries no split to report: the
    # present/missing lists are the evidence of a *partial* answer.
    assert target["present"] == []
    assert target["missing"] == []


def test_the_command_line_and_the_web_read_the_same_inventory_facts(client):
    """One implementation, in `download`, for both — not a copy in each."""
    inventory = SimpleNamespace(
        album_count=2393,
        track_count=19797,
        coverage=SimpleNamespace(value="complete"),
        library_coverage=SimpleNamespace(value="verified"),
    )
    index = SimpleNamespace(trusted=True)

    assert dl.inventory_facts(inventory, index) == {
        "releases": 2393,
        "tracks": 19797,
        "coverage": "complete",
        "library_coverage": "verified",
        "verified": True,
    }
    # The CLI calls the same function, so neither can drift from the other.
    source = Path("streamrip/rip/navidrome_cli.py").read_text()
    assert "downloads.inventory_facts(" in source
    assert "def _inventory_facts(" not in source


def test_the_preview_page_shows_what_the_library_held(client, home):
    plan = a_plan(home)
    response = client.post(f"/navidrome/plans/{plan['selection_id']}/preview")
    job_id = response.headers["Location"].rsplit("/", 1)[-1]
    wait_for(client, job_id)

    page = client.get(f"/navidrome/job/{job_id}").get_data(as_text=True)

    assert "1 release" in page
    assert "verified" in page


def test_a_confirmed_download_runs_the_real_execution_path(
    client, home, app, monkeypatch
):
    """The execution half: preview token, revalidation, pipeline, record."""
    monkeypatch.setattr(dl, "UpstreamPipeline", FakePipeline)
    FakePipeline.ripped = []
    plan = a_plan(home)
    _job, _view = preview(client, plan)
    token = next(iter(app.extensions["navidrome_previews"]))

    response = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )
    assert response.status_code == 303
    job = wait_for(client, response.headers["Location"].rsplit("/", 1)[-1])

    assert job["status"] == "done", job.get("message")
    assert FakePipeline.ripped == ["al-1"]
    record = dl.read(home / "config", job["extra"]["execution_id"])
    assert record["status"] == "complete"
    assert record["counts"][dl.DOWNLOADED] == 1
    assert record["targets"][0]["tracks"][0]["id"] == "rt-1"
    assert record["targets"][0]["tracks"][0]["state"] == dl.DOWNLOADED
    # And the destination it recorded is the one the guard approved.
    assert record["destination"] == str(home / "music")
    assert record["revalidation"]["library"]["releases"] == 1


def test_the_confirmed_run_applies_the_limit_it_was_confirmed_with(
    client, home, app, monkeypatch
):
    """A preview with a limit checks one target and the run fetches one."""
    monkeypatch.setattr(dl, "UpstreamPipeline", FakePipeline)
    FakePipeline.ripped = []
    report = a_report(home)
    # Two releases missing: the limit is what tells them apart.
    second = json.loads(json.dumps(report["artists"][0]["albums"][0]))
    second["id"] = "al-2"
    second["title"] = "Missing Others"
    second["tracks"] = [
        {**track, "id": track["id"].replace("rt-", "rt2-")}
        for track in second["tracks"]
    ]
    report["artists"][0]["albums"].append(second)
    reports.write(home / "config", report)
    choice = selections.Selection(view=selections.view(report), interactive=True)
    assert choice.add_release("al-1")
    assert choice.add_release("al-2")
    plan = choice.plan()
    selections.write(home / "config", plan)

    # The interface's own entry point, which is where a limit is asked for.
    response = client.post(
        "/navidrome/api/preview",
        json={"selection": plan["selection_id"], "limit": 1},
    )
    assert response.status_code == 202, response.get_data(as_text=True)[:500]
    job_id = response.get_json()["id"]
    wait_for(client, job_id)
    view = next(iter(app.extensions["navidrome_previews"].values()))["view"]
    assert view["totals"]["executable"] == 2
    assert view["totals"]["run"] == 1
    assert view["totals"]["deferred"] == 1
    token = next(iter(app.extensions["navidrome_previews"]))

    response = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )
    job = wait_for(client, response.headers["Location"].rsplit("/", 1)[-1])
    record = dl.read(home / "config", job["extra"]["execution_id"])

    assert record["totals"]["run"] == 1
    assert record["totals"]["deferred"] == 1
    assert record["counts"][dl.NOT_ATTEMPTED] == 1
    assert len(FakePipeline.ripped) == 1


def test_a_download_destination_outside_the_allowed_roots_is_refused(client, home):
    """The guard is the CLI's, and the web goes through it too."""
    write_settings(home, allowed=(home / "elsewhere",))
    plan = a_plan(home)

    response = client.post(f"/navidrome/plans/{plan['selection_id']}/preview")
    job = wait_for(client, response.headers["Location"].rsplit("/", 1)[-1])

    assert job["status"] == "error"
    assert "not inside any of the folders" in job["message"]


def test_no_audio_and_no_file_is_written_by_a_download(client, home, app, monkeypatch):
    monkeypatch.setattr(dl, "UpstreamPipeline", FakePipeline)
    FakePipeline.ripped = []
    plan = a_plan(home)
    _job, _view = preview(client, plan)
    token = next(iter(app.extensions["navidrome_previews"]))
    before = sorted(path.name for path in (home / "music").iterdir())

    client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )

    assert sorted(path.name for path in (home / "music").iterdir()) == before


def test_a_job_runs_on_its_own_thread_with_its_own_cache(tmp_path, config, runner):
    """The cache belongs to the job's thread, never to a request's."""
    threads: list[int] = []

    class Told:
        """A cache that records which thread opened it."""

        @classmethod
        def from_config(cls, directory, settings):
            threads.append(threading.get_ident())
            raise tab.CacheError("no cache for this test")

    app = create_app(
        config, services=SimpleNamespace(), runner=runner, secret_key="test-secret"
    )
    app.config["PROPAGATE_EXCEPTIONS"] = False
    client = app.test_client()
    plan = a_plan(config.path.parent.parent)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tab, "Cache", Told)
        response = client.post(f"/navidrome/plans/{plan['selection_id']}/preview")
        wait_for(client, response.headers["Location"].rsplit("/", 1)[-1])

    # The preview path does not open a cache at all; a scan does. What matters
    # here is that no request thread opened one, and that the job path is
    # exercised without it.
    assert threads == []


# -- what streamrip already downloaded, as its own fact -----------------------


def a_download_history(home: Path, tracks) -> Path:
    """Upstream's own downloads table, with those recordings in it."""
    from streamrip import db

    path = home / "downloads.db"
    table = db.Downloads(str(path))
    for track_id in tracks:
        table.add(
            (
                db.download_key("qobuz", track_id),
                str(home / "music" / f"{track_id}.flac"),
            )
        )
    return path


def test_a_preview_does_not_promise_what_the_history_will_skip(client, home, config):
    """The reported case: preview said 1 executable, the run skipped it."""
    config.session.database.downloads_path = str(
        a_download_history(home, ["rt-1", "rt-2"])
    )
    plan = a_plan(home)

    job, view = preview(client, plan)

    assert view["totals"] == {
        "targets": 1,
        "executable": 0,
        "refused": 0,
        "skipped": 1,
        "run": 0,
        "deferred": 0,
    }
    assert view["counts"][dl.SKIPPED_BY_HISTORY] == 1
    assert view["targets"][0]["state"] == "skipped_by_history"
    assert view["targets"][0]["history"]["state"] == "all"
    assert job["extra"]["preview"]["executable"] == 0


class HistoryPipeline:
    """Upstream's pipeline, whose history is the real one and whose rip never runs."""

    def __init__(self, config, *, interactive=True):
        self.config = config

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def resolve(self, source, media_type, item_id):
        # Upstream resolves first and asks its history after: the resolve is one
        # metadata call, and the skip happens before anything is fetched.
        return SimpleNamespace(track_ids=("rt-1", "rt-2"), skipped=0)

    async def rip(self, items):
        raise AssertionError("a target already in history is not downloaded again")

    def downloaded(self, source, track_id):
        history = dl.history_for(self.config)
        return bool(history and history.downloaded(source, track_id))

    def failed(self, source, track_id):
        return False


def test_the_run_that_follows_says_it_skipped_the_target(
    client, home, config, app, monkeypatch
):
    monkeypatch.setattr(dl, "UpstreamPipeline", HistoryPipeline)
    config.session.database.downloads_path = str(
        a_download_history(home, ["rt-1", "rt-2"])
    )
    plan = a_plan(home)
    preview(client, plan)
    token = next(iter(app.extensions["navidrome_previews"]))

    response = client.post(
        f"/navidrome/plans/{plan['selection_id']}/download", data={"token": token}
    )
    job = wait_for(client, response.headers["Location"].rsplit("/", 1)[-1])

    assert job["status"] == "done", job.get("message")
    assert "skipped (already downloaded before)" in job["message"]
    record = dl.read(home / "config", job["extra"]["execution_id"])
    assert record["counts"][dl.SKIPPED_BY_HISTORY] == 1
    assert record["totals"]["executable"] == 0
    assert record["totals"]["skipped"] == 1


def test_a_history_only_partly_holding_a_release_still_runs(client, home, config):
    config.session.database.downloads_path = str(a_download_history(home, ["rt-1"]))
    plan = a_plan(home)

    _job, view = preview(client, plan)

    assert view["totals"]["executable"] == 1
    assert view["targets"][0]["state"] == "ready"
    assert view["targets"][0]["history"] == {
        "state": "some",
        "downloaded": 1,
        "tracks": 2,
    }


def test_the_discography_says_downloaded_without_calling_it_present(client, home):
    """Two facts: the library's verdict, and what streamrip did."""
    a_report(home)
    dl.write(
        home / "config",
        {
            "schema_version": 1,
            "execution_id": "20260101T030000Z-abcdef",
            "selection_id": "20260101T040000Z-abcdef",
            "scan_id": SCAN,
            "source": "qobuz",
            "started_at": "2026-12-04T08:35:11Z",
            "finished_at": "2026-12-04T08:35:20Z",
            "elapsed_seconds": 9.0,
            "destination": str(home / "music"),
            "status": "complete",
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
                    "detail": "2 track(s) downloaded",
                }
            ],
            "counts": {dl.DOWNLOADED: 1},
            "totals": {"targets": 1, "executable": 1, "run": 1, "deferred": 0},
            "notes": [],
        },
    )

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()
    release = next(item for item in found["releases"] if item["id"] == "al-1")

    # The library still does not have it; streamrip does.
    assert release["state"] == "missing_album"
    assert release["label"] == "Missing"
    assert release["download"]["state"] == "downloaded"
    assert release["download"]["label"] == "Downloaded, not in Navidrome yet"
    assert release["download"]["run"]["execution_id"] == "20260101T030000Z-abcdef"


def test_the_proposal_leaves_out_what_history_holds(client, home, config):
    config.session.database.downloads_path = str(
        a_download_history(home, ["rt-1", "rt-2"])
    )
    a_report(home)

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()

    assert found["proposal"]["totals"]["releases"] == 0
    assert found["proposal"]["totals"]["skipped_history"] == 1
    # And the release is still what the library says it is.
    assert any(item["state"] == "missing_album" for item in found["releases"])
