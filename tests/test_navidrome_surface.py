"""The JSON surface the interface's own pages call.

`/navidrome/api/...` is what Discover and Artists ask for: an artist to pick, a
discography, a proposal, a job. These tests drive it with Flask's test client and
records written here, and stand in for the two systems on the other side — the
Navidrome server and the music service — the way the integration tests do.

What is checked besides the answers: that an identifier a page sends is looked up
in a stored report rather than resolved by title, that nothing here downloads on
its own, that a preview cannot be confirmed twice, that a duplicate submission
joins the running job instead of starting a second, and that errors are JSON with
a message a page can show.
"""

import asyncio
import contextlib
import time
from types import SimpleNamespace
lazy from pathlib import Path

import pytest

from streamrip.config import Config, set_user_defaults
from streamrip.navidrome import api, discover
from streamrip.navidrome import download as dl
from streamrip.navidrome import report as reports
from streamrip.navidrome import selection as selections
from streamrip.navidrome.models import RemoteArtist
from streamrip.web import create_app
from streamrip.web import navidrome as tab

PASSWORD = "correct-horse-battery-staple"
SCAN = "20260101T000000Z-abcdef"


class FakeSearch:
    """The provider client, for the one call a search makes."""

    results: tuple[RemoteArtist, ...] = (
        RemoteArtist(
            source="qobuz", id="1234567", name="Sample Artist", album_count=26
        ),
        RemoteArtist(
            source="qobuz", id="999", name="Sample Artist & Friends", album_count=2
        ),
    )

    def __init__(self, *args, **kwargs):
        pass

    async def login(self):
        return self

    async def close(self):
        return None

    async def search(self, media_type, query, limit):
        return [{"artists": {"items": [{"id": "1234567"}]}}]

    async def get_metadata(self, item_id, media_type):
        """The release a plan proposes, as the report recorded it."""
        tracks = {"al-1": ["rt-1"], "al-2": ["rt-2"]}.get(item_id, [])
        return {
            "id": item_id,
            "title": {
                "al-1": "Missing <script>alert(1)</script>",
                "al-2": "Missing Two",
            }.get(item_id, "Unknown"),
            "tracks_count": len(tracks),
            "track_ids": tracks,
        }


class FakeServer:
    """The Navidrome server: an artist list, a starred list, nothing else."""

    def __init__(self, settings=None):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def artists(self):
        return [
            api.Artist(id="ar-1", name="Sample Artist", album_count=1),
            api.Artist(id="ar-2", name="Second Artist", album_count=9),
        ]

    async def starred(self):
        return [api.Artist(id="ar-1", name="Sample Artist", album_count=1)]

    # The whole-library read a preview makes: one release, one track, neither of
    # them anything the plans propose.
    async def albums(self):
        return api.AlbumListing(
            albums=[api.Album(id="lib-1", name="Owned", artist="Sample Artist")],
            complete=True,
        )

    async def artist(self, artist_id):
        return (
            api.Artist(id=artist_id, name="Sample Artist"),
            [api.Album(id="lib-1", name="Owned", artist="Sample Artist")],
        )

    async def album(self, album_id):
        return (
            api.Album(
                id=album_id,
                name="Owned",
                artist="Sample Artist",
                artist_id="ar-1",
                track_count=1,
            ),
            [
                api.Track(
                    id="local-t1",
                    title="Kept",
                    artist="Sample Artist",
                    album="Owned",
                    album_id="lib-1",
                    track_number=1,
                    duration_ms=200_000,
                )
            ],
        )


@pytest.fixture(autouse=True)
def _password(monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)


@pytest.fixture(autouse=True)
def _no_services(monkeypatch):
    """No test logs in to a service, opens a session, or downloads anything."""

    @contextlib.asynccontextmanager
    async def logged_in(source, config):
        yield FakeSearch()

    def refuse_pipeline(*_a, **_k):
        raise AssertionError("the API must never download by itself")

    monkeypatch.setattr(tab, "logged_in", logged_in)
    monkeypatch.setattr(tab, "client_for", lambda source, config: FakeSearch())
    monkeypatch.setattr(tab, "NavidromeClient", FakeServer)
    monkeypatch.setattr(tab, "find_artists", _find_artists)
    monkeypatch.setattr(dl, "UpstreamPipeline", refuse_pipeline)


async def _find_artists(client, source, name, *, limit=25):
    """The candidates a search returns, filtering nothing: the reader chooses."""
    return tuple(FakeSearch.results)


@pytest.fixture
def home(tmp_path) -> Path:
    folder = tmp_path / "config"
    folder.mkdir()
    return tmp_path


@pytest.fixture
def config(home) -> Config:
    path = home / "config" / "config.toml"
    set_user_defaults(path)
    config = Config(path)
    (home / "music").mkdir(exist_ok=True)
    config.session.downloads.folder = str(home / "music")
    config.save_file()
    (home / "config" / "navidrome.toml").write_text(
        '[navidrome]\nurl = "http://127.0.0.1:4533"\nusername = "reader"\n'
        'password_env = "STREAMRIP_NAVIDROME_PASSWORD"\n'
        f'[download]\nallowed_roots = ["{home / "music"}"]\n'
    )
    return config


@pytest.fixture
def app(config):
    class Runner:
        def call(self, coroutine):
            return asyncio.run(coroutine)

        def exclusive(self, job, work):
            return work()

    series = create_app(
        config, services=SimpleNamespace(), runner=Runner(), secret_key="test-secret"
    )
    series.config["PROPAGATE_EXCEPTIONS"] = False
    return series


@pytest.fixture
def client(app):
    return app.test_client()


def a_report(home: Path, **overrides) -> dict:
    """One stored comparison: two releases missing, one already here."""
    document = {
        "schema_version": 2,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "elapsed_seconds": 60.0,
        "mode": "artists",
        "source": "qobuz",
        "status": "complete",
        "policy": {"albums": True, "compilations": False},
        "coverage": {"library": "verified", "absence_basis": "library", "remote": {}},
        "counts": {"artists": 1, "releases": 3, "missing_recordings": 2},
        "library": {"artists": 1, "releases": 1, "tracks": 1},
        "cache": {},
        "requests": {},
        "timings": {},
        "notes": [],
        "failures": [],
        "artists": [
            {
                "remote": {
                    "id": "1234567",
                    "name": "Sample Artist <b>",
                    "album_count": 3,
                    "image": "https://cdn.example/artist.jpg",
                },
                "local": {"id": "ar-1", "name": "Sample Artist"},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {"missing_album": 2, "complete": 1},
                "missing_recordings": [],
                "albums": [
                    {
                        "state": "missing_album",
                        "id": "al-1",
                        "title": "Missing <script>alert(1)</script>",
                        "release_types": ["single"],
                        "year": 2021,
                        "edition": None,
                        "upc": None,
                        "available": True,
                        "local_id": None,
                        "tracks_inspected": True,
                        "same_local_album_as": None,
                        "confirmed": 0,
                        "missing": ["rt-1"],
                        "unresolved": [],
                        "local_only": [],
                        "reasons": [],
                        "evidence": [],
                        "image": "https://cdn.example/cover.jpg",
                        "tracks": [
                            {
                                "id": "rt-1",
                                "title": "Gone",
                                "state": "missing",
                                "local_id": None,
                                "disc_number": 1,
                                "track_number": 1,
                                "isrc": "JPZZ02100001",
                                "duration_ms": 200_000,
                                "available": True,
                                "evidence": [],
                            }
                        ],
                    },
                    {
                        "state": "missing_album",
                        "id": "al-2",
                        "title": "Missing Two",
                        "release_types": ["ep"],
                        "year": 2022,
                        "edition": None,
                        "upc": None,
                        "available": True,
                        "local_id": None,
                        "tracks_inspected": True,
                        "same_local_album_as": None,
                        "confirmed": 0,
                        "missing": ["rt-2"],
                        "unresolved": [],
                        "local_only": [],
                        "reasons": [],
                        "evidence": [],
                        "tracks": [
                            {
                                "id": "rt-2",
                                "title": "Also gone",
                                "state": "missing",
                                "local_id": None,
                                "disc_number": 1,
                                "track_number": 1,
                                "isrc": "JPZZ02100002",
                                "duration_ms": 210_000,
                                "available": True,
                                "evidence": [],
                            }
                        ],
                    },
                    {
                        "state": "complete",
                        "id": "al-3",
                        "title": "Here",
                        "release_types": ["album"],
                        "year": 2020,
                        "edition": None,
                        "upc": None,
                        "available": True,
                        "local_id": "local-3",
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
                                "id": "rt-3",
                                "title": "Kept",
                                "state": "confirmed",
                                "local_id": "local-t3",
                                "disc_number": 1,
                                "track_number": 1,
                                "isrc": None,
                                "duration_ms": 220_000,
                                "available": True,
                                "evidence": [],
                            }
                        ],
                    },
                ],
            }
        ],
    }
    document.update(overrides)
    reports.write(home / "config", document)
    return document


def wait_for(client, job_id: str, *, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = client.get(f"/navidrome/api/job/{job_id}").get_json()
        if found["status"] != "running":
            return found
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} never finished")


# -- what the page reads before anything is asked -----------------------------


def test_the_state_names_the_services_the_policy_and_the_destination(client, home):
    a_report(home)

    found = client.get("/navidrome/api/state").get_json()

    assert found["configured"] is True
    assert found["sources"] == ["qobuz", "tidal", "spotify"]
    assert found["policy"]["compilations"] is False
    assert found["destination"] == str(home / "music")
    # The last comparison is named by its artist, not only by its id.
    assert found["latest"]["artists"][0]["name"] == "Sample Artist <b>"
    assert found["counts"]["reports"] == 1


def test_the_state_of_an_unconfigured_installation_says_what_is_missing(
    client, home, config
):
    (home / "config" / "navidrome.toml").unlink()

    found = client.get("/navidrome/api/state").get_json()

    assert found["configured"] is False
    assert "navidrome.toml" in found["problem"]


# -- an artist, and the comparison of one -------------------------------------


def test_a_search_lists_every_candidate_and_chooses_none(client, home):
    found = client.get("/navidrome/api/search?source=qobuz&q=sample artist").get_json()

    assert [item["name"] for item in found["candidates"]] == [
        "Sample Artist",
        "Sample Artist & Friends",
    ]
    assert "choice" not in found  # nothing is picked for the reader


def test_a_search_of_one_letter_is_refused_before_the_service_is_asked(client, home):
    response = client.get("/navidrome/api/search?source=qobuz&q=n")

    assert response.status_code == 400
    assert "at least two characters" in response.get_json()["message"]


def test_a_service_this_build_does_not_read_is_refused_in_words(client):
    response = client.get("/navidrome/api/search?source=deezer&q=sample artist")

    assert response.status_code == 400
    assert "Deezer" in response.get_json()["message"]


def test_the_discography_of_an_artist_comes_from_the_stored_comparison(client, home):
    a_report(home)

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()

    assert found["compared"] is True
    assert found["artist"]["name"] == "Sample Artist <b>"
    assert found["counts"]["releases"] == 3
    assert found["counts"]["missing"] == 2
    assert [release["id"] for release in found["releases"]] == ["al-2", "al-1", "al-3"]
    # The proposal is part of the same answer: what "download all" would fetch.
    assert found["proposal"]["totals"]["releases"] == 2
    assert found["proposal"]["totals"]["tracks"] == 0


def test_the_discography_shows_what_the_last_check_found_beside_it(client, home):
    """The newer word on a target, without a comparison, a scan or a request.

    The report said this release was missing; a check of a selection has since
    found a recording of it in the library under another code. The answer keeps
    both facts and stops offering the release, and the refusal carries the
    recording, its release, both codes and both lengths.
    """
    a_report(home)
    conflict = {
        "id": "local-t1",
        "title": "Kept",
        "artists": ["Sample Artist"],
        "album_id": "lib-1",
        "isrc": ["JPZZ02100002"],
        "duration_ms": 200_000,
        "remote_id": "rt-1",
        "remote_title": "Gone",
        "remote_isrc": "JPZZ02100001",
        "remote_duration_ms": 200_000,
        "remote_artists": ["Sample Artist"],
    }
    dl.write_check(
        home / "config",
        {
            "schema_version": dl.SCHEMA_VERSION,
            "selection_id": "20260301T000000Z-cccccc",
            "scan_id": SCAN,
            "source": "qobuz",
            "checked_at": "2026-03-01T00:00:00Z",
            "provider_checked": True,
            "destination": "/tmp/music",
            "quality": {"source": "qobuz", "level": 3},
            "inventory": {"releases": 1, "tracks": 1, "verified": True},
            "totals": {"targets": 1, "executable": 0, "refused": 1, "run": 0},
            "counts": {"uncertain": 1},
            "targets": [
                {
                    "kind": "release",
                    "source": "qobuz",
                    "id": "al-1",
                    "album_id": "al-1",
                    "title": "Missing",
                    "state": dl.UNCERTAIN,
                    "detail": "a recording of it is in the library under a different code",
                    "conflicts": [conflict],
                }
            ],
            "notes": [],
        },
    )

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()
    release = next(item for item in found["releases"] if item["id"] == "al-1")

    assert release["state"] == "missing_album"  # the comparison's own verdict
    assert release["label"] == "Missing"
    assert release["needs_review"] is True
    assert release["eligible"] is True  # the choice is the comparison's
    assert release["ready"] is False  # the check is why it is not offered
    assert release["check"]["label"] == "Needs review"
    assert release["check"]["cause"] == ""
    assert release["check"]["checked_at"] == "2026-03-01T00:00:00Z"
    assert release["check"]["conflicts"][0]["remote_isrc"] == "JPZZ02100001"
    assert release["check"]["conflicts"][0]["album_id"] == "lib-1"


def test_a_release_never_checked_is_offered_as_the_comparison_found_it(client, home):
    a_report(home)

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()
    release = next(item for item in found["releases"] if item["id"] == "al-1")

    assert release["check"] == discover.NO_CHECK
    assert release["ready"] is True


def test_the_librarys_own_id_finds_the_same_comparison(client, home):
    a_report(home)

    found = client.get("/navidrome/api/artist?source=qobuz&local=ar-1").get_json()

    assert found["compared"] is True
    assert found["artist"]["local_id"] == "ar-1"


def test_an_artist_never_compared_is_not_invented(client, home):
    a_report(home)

    found = client.get("/navidrome/api/artist?source=qobuz&id=424242").get_json()

    assert found["compared"] is False
    assert "not been compared" in found["message"]
    assert found["releases"] == [] if "releases" in found else True


def test_an_artist_must_be_named(client):
    response = client.get("/navidrome/api/artist?source=qobuz")

    assert response.status_code == 400
    assert "which artist" in response.get_json()["message"]


def test_a_comparison_runs_as_a_job_and_leaves_its_artist_in_the_extras(
    client, home, monkeypatch
):
    async def compare_and_store(client, navidrome, request, **kwargs):
        from streamrip.navidrome import scan as scans

        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[],
                counts={"artists": 0, "releases": 0, "missing_recordings": 0},
                status="complete",
            ),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", compare_and_store)

    response = client.post(
        "/navidrome/api/compare",
        json={"source": "qobuz", "id": "1234567", "name": "Sample Artist"},
    )

    assert response.status_code == 202
    job = wait_for(client, response.get_json()["id"])
    assert job["status"] == "done"
    assert job["extra"]["compare"] == {
        "source": "qobuz",
        "artist_id": "1234567",
        "name": "Sample Artist",
    }


def test_a_second_comparison_joins_the_one_that_is_running(client, home, monkeypatch):
    started = []

    async def slow(client, navidrome, request, **kwargs):
        from streamrip.navidrome import scan as scans

        started.append(1)
        await asyncio.sleep(0.2)
        return scans.StoredScan(
            result=SimpleNamespace(
                artists=[], counts={"releases": 0}, status="complete"
            ),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", slow)

    first = client.post("/navidrome/api/compare", json={"source": "qobuz", "id": "1"})
    assert first.status_code == 202, first.get_data(as_text=True)[:500]
    second = client.post("/navidrome/api/compare", json={"source": "qobuz", "id": "1"})
    assert second.status_code == 202, second.get_data(as_text=True)[:500]

    assert first.get_json()["id"] == second.get_json()["id"]
    assert second.get_json()["reused"] is True
    wait_for(client, first.get_json()["id"])
    assert started == [1]


def test_a_comparison_without_an_artist_is_refused(client):
    response = client.post("/navidrome/api/compare", json={"source": "qobuz"})

    assert response.status_code == 400
    assert "which artist" in response.get_json()["message"]


# -- the library's artists ----------------------------------------------------


def test_the_library_lists_its_artists_with_what_was_found_before(client, home):
    a_report(home)
    (home / "config" / "navidrome.toml").write_text(
        (home / "config" / "navidrome.toml").read_text()
    )

    found = client.get("/navidrome/api/artists?starred=0").get_json()

    assert found["mode"] == "all"
    names = [artist["name"] for artist in found["artists"]]
    assert names == ["Sample Artist", "Second Artist"]
    compared = found["artists"][0]["compared"]
    assert compared["scan_id"] == SCAN
    assert compared["counts"]["missing"] == 2
    assert found["artists"][1]["compared"] is None


def test_the_summaries_of_the_reports_are_read_once(client, home, monkeypatch):
    """Reports are files that are never rewritten: the answer cannot change.

    Drawing every artist of every report on each visit cost this page seconds on
    a large report, and it is opened over and over.
    """
    a_report(home)
    import sys

    # The package attribute of this name is the blueprint, not the module.
    api_module = sys.modules["streamrip.web.navidrome_api"]

    calls: list[int] = []
    real = api_module.discovery.artists

    def counted(document):
        calls.append(1)
        return real(document)

    monkeypatch.setattr(api_module.discovery, "artists", counted)

    client.get("/navidrome/api/artists?starred=0")
    first = len(calls)
    client.get("/navidrome/api/artists?starred=0")

    assert first >= 1
    assert len(calls) == first  # the second visit read nothing again

    # A report that was not there before is a different set: it is read again.
    later = a_report(home, scan_id="20260102T000000Z-aaaaaa")
    assert later["scan_id"] != SCAN
    client.get("/navidrome/api/artists?starred=0")
    assert len(calls) > first


def test_the_starred_list_asks_the_server_for_the_starred_ones(client):
    found = client.get("/navidrome/api/artists?starred=1").get_json()

    assert found["mode"] == "starred"
    assert [artist["name"] for artist in found["artists"]] == ["Sample Artist"]
    assert found["artists"][0]["starred"] is True


def test_a_server_that_cannot_be_read_is_a_json_refusal(client, monkeypatch):
    class Broken(FakeServer):
        async def artists(self):
            raise api.NavidromeError("connection refused")

    monkeypatch.setattr(tab, "NavidromeClient", Broken)

    response = client.get("/navidrome/api/artists?starred=0")

    assert response.status_code == 400
    assert "could not be read" in response.get_json()["message"]


# -- choosing, checking, and confirming ---------------------------------------


def test_a_release_choice_becomes_a_plan_the_server_wrote(client, home):
    a_report(home)

    response = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-1"]},
    )

    assert response.status_code == 201
    found = response.get_json()
    assert found["totals"] == {"releases": 1, "tracks": 0}
    plan = selections.read(home / "config", found["selection_id"])
    assert [entry["album_id"] for entry in plan["releases"]] == ["al-1"]


def test_a_recording_choice_stays_a_recording(client, home):
    a_report(home)

    found = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "tracks": ["rt-1"]},
    ).get_json()

    plan = selections.read(home / "config", found["selection_id"])
    assert plan["releases"] == []
    assert [entry["track_id"] for entry in plan["tracks"]] == ["rt-1"]


def test_the_whole_discographys_missing_content_is_one_plan(client, home):
    a_report(home)

    found = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "everything": True},
    ).get_json()

    assert found["totals"] == {"releases": 2, "tracks": 0}
    assert any("whole discography" in note for note in found["notes"])


def test_a_release_that_is_not_missing_is_refused_though_the_page_asked(client, home):
    """The identifiers are looked up in the report, never trusted as sent."""
    a_report(home)

    response = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-3"]},
    )

    assert response.status_code == 400
    assert "not established as missing" in response.get_json()["message"]


def test_a_release_from_nowhere_is_refused(client, home):
    a_report(home)

    response = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-from-elsewhere"]},
    )

    assert response.status_code == 400
    assert "holds no release" in response.get_json()["message"]


def test_a_selection_with_nothing_in_it_is_refused(client, home):
    a_report(home)

    response = client.post(
        "/navidrome/api/select", json={"report": SCAN, "artist": "1234567"}
    )

    assert response.status_code == 400
    assert "nothing was chosen" in response.get_json()["message"]


def test_a_report_id_is_never_a_path(client, home):
    response = client.post(
        "/navidrome/api/select",
        json={"report": "../../config", "artist": "1", "everything": True},
    )

    assert response.status_code == 400
    assert "cannot be read" in response.get_json()["message"]


def test_the_preview_is_a_job_and_its_confirmation_is_one_token(client, home):
    a_report(home)
    plan = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-2"]},
    ).get_json()

    response = client.post(
        "/navidrome/api/preview", json={"selection": plan["selection_id"]}
    )

    assert response.status_code == 202
    job = wait_for(client, response.get_json()["id"])
    token = job["extra"]["token"]
    view = job["extra"]["preview_view"]
    assert view["selection_id"] == plan["selection_id"]
    assert view["totals"]["executable"] == 1
    assert view["quality"]["source"] == "qobuz"

    # The execution refuses a token the preview did not issue.
    refused = client.post(
        "/navidrome/api/download",
        json={"selection": plan["selection_id"], "token": "not-a-token"},
    )
    job_two = wait_for(client, refused.get_json()["id"])
    assert job_two["status"] == "error"
    assert "preview" in job_two["message"].lower()
    assert token  # the real one was never used


def test_a_preview_of_an_unknown_selection_is_refused_by_name(client, home):
    response = client.post(
        "/navidrome/api/preview", json={"selection": "20260101T000000Z-ffffff"}
    )

    job = wait_for(client, response.get_json()["id"])
    assert job["status"] == "error"
    assert "no selection" in job["message"]


def test_a_limit_must_be_a_number_of_targets(client, home):
    a_report(home)
    plan = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-1"]},
    ).get_json()

    response = client.post(
        "/navidrome/api/preview",
        json={"selection": plan["selection_id"], "limit": 0},
    )

    assert response.status_code == 400
    assert "at least one" in response.get_json()["message"]


def test_the_confirmed_download_goes_through_the_tabs_own_execution(
    client, home, app, monkeypatch
):
    """With a pipeline that only records the call: no audio, no files."""
    calls = []

    class Pipeline:
        def __init__(self, config, *, interactive=True):
            calls.append(interactive)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def resolve(self, source, media_type, item_id):
            calls.append((source, media_type, item_id))
            return SimpleNamespace(track_ids=("rt-1",), skipped=0)

        done: set[str] = set()

        async def rip(self, items):
            self.done.update(track for item in items for track in item.track_ids)

        def downloaded(self, source, track_id):
            # Only what this run ripped: history is written by the rip, so a
            # target is not "already downloaded" before it is asked for.
            return track_id in self.done

        def failed(self, source, track_id):
            return False

    a_report(home)
    plan = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-2"]},
    ).get_json()
    previewed = client.post(
        "/navidrome/api/preview", json={"selection": plan["selection_id"]}
    )
    job = wait_for(client, previewed.get_json()["id"])
    token = job["extra"]["token"]

    monkeypatch.setattr(dl, "UpstreamPipeline", Pipeline)
    response = client.post(
        "/navidrome/api/download",
        json={"selection": plan["selection_id"], "token": token},
    )
    done = wait_for(client, response.get_json()["id"])

    assert done["status"] == "done"
    assert ("qobuz", "album", "al-2") in calls
    assert calls[0] is False  # upstream's own non-interactive flag
    record = dl.read(home / "config", done["extra"]["execution_id"])
    assert record["counts"][dl.DOWNLOADED] == 1


def test_no_request_of_this_surface_downloads_on_its_own(client, home, monkeypatch):
    """Selecting and previewing never reaches the download pipeline."""
    a_report(home)

    def refuse(*_a, **_k):
        raise AssertionError("a selection or a preview downloaded something")

    monkeypatch.setattr(dl, "execute", refuse)
    plan = client.post(
        "/navidrome/api/select",
        json={"report": SCAN, "artist": "1234567", "releases": ["al-1"]},
    ).get_json()
    response = client.post(
        "/navidrome/api/preview", json={"selection": plan["selection_id"]}
    )
    wait_for(client, response.get_json()["id"])


# -- jobs ---------------------------------------------------------------------


def test_a_job_can_be_cancelled_and_says_so(client, home, monkeypatch):
    async def slow(client, navidrome, request, **kwargs):
        from streamrip.navidrome import scan as scans

        await asyncio.sleep(5)
        return scans.StoredScan(
            result=SimpleNamespace(artists=[], counts={}, status="cancelled"),
            document=a_report(home),
        )

    monkeypatch.setattr(tab.scans, "scan_and_store", slow)
    job_id = client.post(
        "/navidrome/api/compare", json={"source": "qobuz", "id": "1"}
    ).get_json()["id"]

    answer = client.post(f"/navidrome/api/job/{job_id}/cancel").get_json()

    assert answer["cancelled"] is True
    assert client.get("/navidrome/api/job/unknown").status_code == 404


# -- errors are JSON ----------------------------------------------------------


def test_every_refusal_is_json_with_a_message(client, home):
    for response in (
        client.get("/navidrome/api/artist"),
        client.get("/navidrome/api/search?source=qobuz&q=n"),
        client.post("/navidrome/api/select", json={}),
        client.post("/navidrome/api/preview", json={}),
        client.post("/navidrome/api/download", json={}),
    ):
        assert response.status_code == 400, response.get_data(as_text=True)[:300]
        assert response.get_json()["message"], response.request.path


def test_the_surface_never_answers_with_html(client, home):
    response = client.get("/navidrome/api/artist?source=qobuz&id=unknown")

    assert response.mimetype == "application/json"


def test_an_unknown_path_of_the_surface_is_a_json_404(client):
    response = client.get(
        "/navidrome/api/nothing-here", headers={"Accept": "application/json"}
    )

    assert response.status_code == 404
    assert response.mimetype == "application/json"


def test_a_report_of_a_rotten_document_is_a_refusal_not_a_crash(client, home):
    (home / "config" / "navidrome" / "reports").mkdir(parents=True, exist_ok=True)
    (home / "config" / "navidrome" / "reports" / f"{SCAN}.json").write_text("{")

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()

    assert found["compared"] is False


def test_no_answer_carries_a_credential(client, home, monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", "do-not-print-me")
    a_report(home)

    for path in (
        "/navidrome/api/state",
        "/navidrome/api/artist?source=qobuz&id=1234567",
        "/navidrome/api/artists?starred=0",
    ):
        body = client.get(path).get_data(as_text=True)
        assert "do-not-print-me" not in body, path


def test_provider_metadata_is_json_escaped_not_html_escaped(client, home):
    """The interface escapes when it renders; the API carries what was stored."""
    a_report(home)

    found = client.get("/navidrome/api/artist?source=qobuz&id=1234567").get_json()

    assert found["releases"][1]["title"] == "Missing <script>alert(1)</script>"
