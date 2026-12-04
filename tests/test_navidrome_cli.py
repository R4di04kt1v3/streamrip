"""`streamrip navidrome`: the group's wiring, its two commands and its refusals.

The server here is the test file's own: CliRunner runs a command to completion,
so the command's event loop has the main thread; the API it talks to runs in a
thread of its own, with the recorded shapes of the OpenSubsonic API.
"""

import asyncio
import json
import threading
lazy from pathlib import Path

import pytest
from aiohttp import web
from click.testing import CliRunner
from test_navidrome_api import artists_body, envelope, failed

from streamrip.config import set_user_defaults
from streamrip.rip.cli import rip

PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
def server():
    """Start a local API: `url = server({"/rest/ping.view": handler})`."""
    running = []

    def start(routes: dict) -> str:
        app = web.Application()
        for path, handler in routes.items():
            app.router.add_route("GET", path, handler)
        runner = web.AppRunner(app, access_log=None)
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def serve():
            asyncio.set_event_loop(loop)
            loop.run_until_complete(runner.setup())
            loop.run_until_complete(web.TCPSite(runner, "127.0.0.1", 0).start())
            ready.set()
            loop.run_forever()

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        assert ready.wait(10), "the test server did not start"
        running.append((loop, thread, runner))
        host, port = runner.addresses[0][:2]
        return f"http://{host}:{port}"

    yield start
    for loop, thread, runner in running:
        asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result(10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)
        loop.close()


def reply(payload: dict):
    async def handler(_request):
        return web.json_response(payload)

    return handler


@pytest.fixture
def config(tmp_path) -> Path:
    """A streamrip config of its own, in a directory of its own."""
    path = tmp_path / "config.toml"
    set_user_defaults(path)
    return path


@pytest.fixture(autouse=True)
def _password(monkeypatch):
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)


@pytest.fixture(autouse=True)
def _fresh_pipeline():
    """Every test starts with a pipeline that has been asked for nothing.

    These are class attributes, and they were reset inside one helper: a test
    that did not call it inherited whatever the test before had left — including
    a failure set.
    """
    FakePipeline.resolved = []
    FakePipeline.ripped = []
    FakePipeline.history = set()
    FakePipeline.fail = set()
    FakePipeline.unavailable = set()


def settings_file(config: Path, url: str, username: str = "reader") -> Path:
    """navidrome.toml beside the streamrip config, as the module reads it."""
    path = config.with_name("navidrome.toml")
    path.write_text(
        f'[navidrome]\nurl = "{url}"\nusername = "{username}"\n'
        'password_env = "STREAMRIP_NAVIDROME_PASSWORD"\n'
    )
    return path


def run(config: Path, *args: str):
    """`streamrip --config-path config *args`."""
    return CliRunner().invoke(rip, ["--config-path", str(config), *args])


def text(result, capsys) -> str:
    """The command's output, from Click's capture or pytest's."""
    captured = capsys.readouterr()
    return result.output + captured.out + captured.err


def oneline(result, capsys) -> str:
    """The output without whitespace, so Rich's line wrapping does not matter."""
    return "".join(text(result, capsys).split())


def test_the_group_is_registered(config):
    result = run(config, "navidrome", "--help")

    assert result.exit_code == 0
    assert "check" in result.output
    assert "artists" in result.output


def test_it_is_listed_among_the_commands(config):
    result = run(config, "--help")

    assert result.exit_code == 0
    assert "navidrome" in result.output


def test_check_reports_the_server_it_reached(config, server, capsys):
    url = server(
        {
            "/rest/ping.view": reply(
                envelope(type="navidrome", serverVersion="0.64.2", openSubsonic=True)
            ),
            "/rest/getArtists.view": reply(artists_body()),
        }
    )
    settings_file(config, url)

    result = run(config, "navidrome", "check")

    assert result.exit_code == 0, text(result, capsys)
    output = text(result, capsys)
    assert "navidrome 0.64.2" in output
    assert "OpenSubsonic: yes" in output
    assert "Artists: 3" in output
    assert "ok" in output
    assert PASSWORD not in output


def test_a_wrong_password_fails_the_command_and_names_no_secret(config, server, capsys):
    url = server({"/rest/ping.view": reply(failed(40, "Wrong username or password"))})
    settings_file(config, url)

    result = run(config, "navidrome", "check")

    assert result.exit_code == 1
    output = text(result, capsys)
    assert "Subsonic error 40" in output
    assert PASSWORD not in output


def test_an_unreachable_server_fails_the_command(config, capsys):
    settings_file(config, "http://127.0.0.1:1")

    result = run(config, "navidrome", "check")

    assert result.exit_code == 1
    assert "could not be reached" in text(result, capsys)


def test_without_settings_it_says_which_file_is_missing(config, capsys):
    result = run(config, "navidrome", "check")

    assert result.exit_code == 1
    output = oneline(result, capsys)
    assert "notconfigured" in output
    assert "navidrome.toml" in output


def test_without_a_password_it_names_the_variable(config, monkeypatch, capsys):
    monkeypatch.delenv("STREAMRIP_NAVIDROME_PASSWORD")
    settings_file(config, "http://127.0.0.1:4533")

    result = run(config, "navidrome", "artists")

    assert result.exit_code == 1
    assert "STREAMRIP_NAVIDROME_PASSWORD" in oneline(result, capsys)


def test_artists_are_listed(config, server, capsys):
    url = server(
        {
            "/rest/getArtists.view": reply(artists_body()),
            "/rest/ping.view": reply(envelope(type="navidrome")),
        }
    )
    settings_file(config, url)

    result = run(config, "navidrome", "artists")

    assert result.exit_code == 0, text(result, capsys)
    output = text(result, capsys)
    assert "Example Artist" in output
    assert "Another Band" in output
    assert "3 artists" in output


def test_artists_can_be_limited(config, server, capsys):
    url = server({"/rest/getArtists.view": reply(artists_body())})
    settings_file(config, url)

    result = run(config, "navidrome", "artists", "--limit", "1")

    assert result.exit_code == 0, text(result, capsys)
    output = text(result, capsys)
    assert "Another Band" in output  # the server's first artist
    assert "Example Artist" not in output
    assert "2 more (--limit)" in output


def test_artists_as_json(config, server, capsys):
    url = server({"/rest/getArtists.view": reply(artists_body())})
    settings_file(config, url)

    result = run(config, "navidrome", "artists", "--json", "--limit", "2")

    assert result.exit_code == 0, text(result, capsys)
    found = json.loads(result.output)
    assert [artist["name"] for artist in found] == ["Another Band", "Example Artist"]
    assert found[0]["album_count"] is None
    assert found[0]["musicbrainz_id"] is None
    assert found[1]["album_count"] == 20


def test_the_rest_of_streamrip_runs_without_any_navidrome_settings(config, capsys):
    result = run(config, "config", "path")

    assert result.exit_code == 0
    assert str(config) in oneline(result, capsys)
    assert not config.with_name("navidrome.toml").exists()


# -- inventory -------------------------------------------------------------

LIBRARY_ARTIST = {
    "id": "ar-1",
    "name": "Example Artist",
    "albumCount": 1,
    "musicBrainzId": "",
}
LIBRARY_ALBUM = {
    "id": "al-1",
    "name": "Example Artist",
    "displayArtist": "Example Artist",
    "artistId": "ar-1",
    "artists": [{"id": "ar-1", "name": "Example Artist"}],
    "releaseTypes": ["Album"],
    "songCount": 2,
    "duration": 629,
    "releaseDate": {"year": 2014},
    "musicBrainzId": "",
    "isCompilation": False,
}
LIBRARY_SONGS = [
    {
        "id": "s-1",
        "title": "Example Artist DEATH",
        "track": 1,
        "discNumber": 1,
        "duration": 346,
        "isrc": ["JPTF01217602"],
        "artists": [{"id": "ar-1", "name": "Example Artist"}],
        "albumArtists": [{"id": "ar-1", "name": "Example Artist"}],
    },
    {"id": "s-2", "title": "Megitsune", "track": 2, "discNumber": 1, "duration": 283},
]


def library_api(*, starred: dict | None = None) -> dict:
    """The routes of a one-artist library, as Navidrome answers them."""

    async def get_artist(request):
        if request.query["id"] != "ar-1":
            return web.json_response(failed(70, "Artist not found"))
        return web.json_response(
            envelope(artist={**LIBRARY_ARTIST, "album": [LIBRARY_ALBUM]})
        )

    async def get_album(request):
        if request.query["id"] != "al-1":
            return web.json_response(failed(70, "Album not found"))
        return web.json_response(
            envelope(album={**LIBRARY_ALBUM, "song": LIBRARY_SONGS})
        )

    return {
        "/rest/getArtists.view": reply(
            envelope(artists={"index": [{"name": "B", "artist": [LIBRARY_ARTIST]}]})
        ),
        "/rest/getArtist.view": get_artist,
        "/rest/getAlbum.view": get_album,
        "/rest/search3.view": reply(envelope(searchResult3={"artist": []})),
        # The album index: the same release the artist files, so nothing extra
        # is read and the library coverage comes out verified.
        "/rest/getAlbumList2.view": reply(
            envelope(albumList2={"album": [LIBRARY_ALBUM]})
        ),
        "/rest/getStarred2.view": reply(
            starred or envelope(starred2={"artist": [], "album": [], "song": []})
        ),
    }


def test_inventory_needs_a_mode(config, capsys):
    result = run(config, "navidrome", "inventory")

    assert result.exit_code == 2
    assert "chooseaninventorymode" in oneline(result, capsys)


def test_inventory_rejects_two_modes(config, capsys):
    result = run(config, "navidrome", "inventory", "--all", "--starred")

    assert result.exit_code == 2
    assert "differentinventories" in oneline(result, capsys)


def test_inventory_of_the_whole_library(config, server, capsys):
    url = server(library_api())
    settings_file(config, url)

    result = run(config, "navidrome", "inventory", "--all")

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "Mode:all" in output
    assert "Artists:1" in output
    assert "Albums:1" in output
    assert "Tracks:2" in output
    assert "Coverage:complete" in output
    assert "Librarycoverage:verified" in output
    assert "Failures:none" in output


def test_inventory_json_is_one_document(config, server, capsys):
    url = server(library_api())
    settings_file(config, url)

    result = run(config, "navidrome", "inventory", "--all", "--json")

    assert result.exit_code == 0, text(result, capsys)
    document = json.loads(result.output)
    assert document["schema_version"] == 1
    assert document["mode"] == "all"
    assert document["coverage"] == "complete"
    assert document["library_coverage"] == "verified"
    assert document["totals"] == {
        "artists": 1,
        "requested": 1,
        "albums": 1,
        "tracks": 2,
        "starred_artists": 0,
        "orphan_albums": 0,
        "albums_with_missing_tracks": 0,
    }
    assert document["failures"] == []
    album = document["artists"][0]["albums"][0]
    assert album["title"] == "Example Artist"
    assert album["release_types"] == ["Album"]
    assert album["artist_ids"] == ["ar-1"]
    assert album["disc_count"] == 1
    assert album["tracks_incomplete"] is False
    first = album["tracks"][0]
    assert first["duration_ms"] == 346_000  # whole seconds in, milliseconds out
    assert first["isrc"] == ["JPTF01217602"]
    assert first["artists"] == ["Example Artist"]


def test_inventory_of_one_artist_by_name(config, server, capsys):
    url = server(library_api())
    settings_file(config, url)

    result = run(config, "navidrome", "inventory", "--artist", "Example Artist")

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "found-byname" in output
    assert "[ExampleArtist(ar-1)]" in output  # the output is flattened
    assert "Tracks:2" in output


def test_inventory_of_an_artist_the_library_lacks(config, server, capsys):
    url = server(library_api())
    settings_file(config, url)

    result = run(config, "navidrome", "inventory", "--artist", "Nobody At All")

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "absent" in output
    assert "Artists:0" in output
    # An absent artist is an answer, not a broken inventory.
    assert "Coverage:complete" in output


def test_inventory_by_id(config, server, capsys):
    url = server(library_api())
    settings_file(config, url)

    found = run(config, "navidrome", "inventory", "--artist-id", "ar-1")
    missing = run(config, "navidrome", "inventory", "--artist-id", "ar-nope")

    assert found.exit_code == 0, text(found, capsys)
    assert "idar-1:found-byid" in oneline(found, capsys)
    assert missing.exit_code == 0, text(missing, capsys)
    assert "absent" in oneline(missing, capsys)


def test_inventory_of_starred_artists(config, server, capsys):
    starred = envelope(
        starred2={
            "artist": [LIBRARY_ARTIST],
            "album": [LIBRARY_ALBUM],
            "song": LIBRARY_SONGS,
        }
    )
    url = server(library_api(starred=starred))
    settings_file(config, url)

    result = run(config, "navidrome", "inventory", "--starred")

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "Starredartists:1" in output
    # Starred albums and tracks are said to be left out, not counted as artists.
    assert "note:" in output.lower()
    assert "1starredalbum(s)and2starredtrack(s)arenotcountedasstarredartists" in output


def test_inventory_of_an_unsupported_starred_endpoint_fails(config, server, capsys):
    api = library_api()
    api["/rest/getStarred2.view"] = reply(failed(20, "not supported"))
    url = server(api)
    settings_file(config, url)

    result = run(config, "navidrome", "inventory", "--starred")

    assert result.exit_code == 1
    output = oneline(result, capsys)
    assert "Coverage:failed" in output
    assert "unsupported" in output


# -- reading a stored report, and choosing from it -------------------------
#
# Both have to work from what is on disk: no login, no server, no password.

from streamrip.navidrome import report as reports  # noqa: E402
from streamrip.navidrome import selection as selections  # noqa: E402
from streamrip.rip import navidrome_cli  # noqa: E402


def flat(result, capsys) -> str:
    """Everything a command printed, on one line."""
    captured = capsys.readouterr()
    return " ".join((result.output + captured.out + captured.err).split())


SCAN_ID = "20260101T000000Z-aaaaaa"


def config_file(tmp_path) -> Path:
    """A streamrip config of its own, in a directory of its own."""
    path = tmp_path / "config.toml"
    set_user_defaults(path)
    return path


def a_report(config: Path, *, status: str = "complete") -> dict:
    """One report on disk: a missing release, an uncertain one, a complete one."""

    def track(track_id, title, state):
        return {"id": track_id, "title": title, "state": state, "evidence": []}

    def album(album_id, title, state, tracks, types=("album",), inspected=True):
        return {
            "state": state,
            "id": album_id,
            "title": title,
            "release_types": list(types),
            "year": 2024,
            "edition": None,
            "upc": None,
            "available": None,
            "local_id": None,
            "tracks_inspected": inspected,
            "same_local_album_as": None,
            "confirmed": 0,
            "missing": [item["id"] for item in tracks if item["state"] == "missing"],
            "unresolved": [],
            "local_only": [],
            "reasons": ["no release of this artist has this title"],
            "evidence": [],
            "tracks": tracks,
        }

    document = {
        "schema_version": reports.SCHEMA_VERSION,
        "scan_id": SCAN_ID,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:05Z",
        "elapsed_seconds": 5.0,
        "mode": "artists",
        "source": "qobuz",
        "status": status,
        "policy": {"compilations": False},
        "coverage": {"library": "verified", "absence_basis": "library", "remote": {}},
        "counts": {},
        "cache": {"hits": 1, "misses": 1, "enabled": True},
        "requests": {"provider_operations": 2},
        "timings": {},
        "notes": ["local absence basis: library"],
        "failures": [],
        "artists": [
            {
                "remote": {"id": "r1", "name": "Artist", "album_count": 3},
                "local": {"id": "l1", "name": "Artist"},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {},
                "missing_recordings": [
                    {
                        "title": "Gone",
                        "isrc": "USAAA0000001",
                        "releases": [
                            {"source": "qobuz", "id": "al-1", "title": "Missing"}
                        ],
                    }
                ],
                "albums": [
                    album(
                        "al-1",
                        "Missing",
                        "missing_album",
                        [
                            track("t1", "Gone", "missing"),
                            track("t2", "Also gone", "missing"),
                        ],
                    ),
                    album(
                        "al-2",
                        "Maybe",
                        "uncertain_match",
                        [track("t3", "Who", "unknown")],
                    ),
                    album(
                        "al-3",
                        "Owned",
                        "complete",
                        [track("t4", "Mine", "confirmed")],
                        types=("single",),
                    ),
                ],
            }
        ],
    }
    reports.write(config.parent, document)
    return document


def test_report_show_filters_by_state(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(
        config, "navidrome", "report", "show", SCAN_ID, "--state", "missing_album"
    )

    assert result.exit_code == 0, flat(result, capsys)
    text = flat(result, capsys)
    assert "Missing" in text
    assert "Maybe" not in text


def test_report_show_missing_only_lists_the_missing_recordings(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(config, "navidrome", "report", "show", SCAN_ID, "--missing-only")

    text = flat(result, capsys)
    assert "missing: t1 Gone" in text
    assert "Owned" not in text


def test_report_show_filters_by_release_type(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(
        config, "navidrome", "report", "show", SCAN_ID, "--release-type", "single"
    )

    text = flat(result, capsys)
    assert "Owned (al-3)" in text
    assert "Missing (al-1)" not in text


def test_report_show_refuses_a_state_that_is_not_one(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(config, "navidrome", "report", "show", SCAN_ID, "--state", "gone")

    assert result.exit_code == 2
    assert "missing_album" in flat(result, capsys)


def test_report_show_json_is_one_document(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(config, "navidrome", "report", "show", SCAN_ID, "--json")

    document = json.loads(result.output)
    assert document["filter"]["artist"] is None
    assert document["counts"]["releases"] == 3


def test_a_report_is_read_without_a_password_or_a_server(tmp_path, monkeypatch, capsys):
    """Browsing what is on disk must not need the server at all."""
    config = config_file(tmp_path)
    a_report(config)
    monkeypatch.delenv("STREAMRIP_NAVIDROME_PASSWORD", raising=False)

    listed = run(config, "navidrome", "report", "list")
    shown = run(config, "navidrome", "report", "show", SCAN_ID)

    assert listed.exit_code == 0
    assert SCAN_ID in flat(listed, capsys)
    assert shown.exit_code == 0


def test_report_diff_names_the_difference(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)
    later = a_report(config)  # the same document under another id
    later["scan_id"] = "20260201T000000Z-bbbbbb"
    later["artists"][0]["albums"] = [
        album for album in later["artists"][0]["albums"] if album["id"] != "al-1"
    ]
    later["artists"][0]["missing_recordings"] = []
    reports.write(config.parent, later)

    result = run(
        config, "navidrome", "report", "diff", SCAN_ID, "20260201T000000Z-bbbbbb"
    )

    assert result.exit_code == 0, flat(result, capsys)
    text = flat(result, capsys)
    assert "Comparable: yes" in text
    assert "Recordings now present: 1" in text


def test_select_writes_a_plan(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(
        config,
        "navidrome",
        "select",
        SCAN_ID,
        "--select-release",
        "al-1",
        "--yes",
    )

    assert result.exit_code == 0, flat(result, capsys)
    plans = selections.list_plans(config.parent)
    assert len(plans) == 1
    assert plans[0].releases == 1
    assert "Nothing was downloaded" in flat(result, capsys)
    # Nothing that was only uncertain was taken.
    plan = selections.read(config.parent, plans[0].selection_id)
    assert [release["album_id"] for release in plan["releases"]] == ["al-1"]


def test_select_an_individual_track(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(
        config, "navidrome", "select", SCAN_ID, "--select-track", "t2", "--yes"
    )

    assert result.exit_code == 0, flat(result, capsys)
    plan = selections.read(
        config.parent, selections.list_plans(config.parent)[0].selection_id
    )
    assert [item["track_id"] for item in plan["tracks"]] == ["t2"]
    assert plan["tracks"][0]["album_id"] == "al-1"


def test_select_dry_run_writes_nothing(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(
        config, "navidrome", "select", SCAN_ID, "--select-release", "al-1", "--dry-run"
    )

    assert result.exit_code == 0, flat(result, capsys)
    assert selections.list_plans(config.parent) == []
    assert "Dry run" in flat(result, capsys)


def test_select_all_eligible_is_the_missing_releases_and_tracks(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(config, "navidrome", "select", SCAN_ID, "--all-eligible", "--json")

    plan = json.loads(result.output)
    assert [release["album_id"] for release in plan["releases"]] == ["al-1"]
    assert plan["tracks"] == []  # the release covers its own tracks


def test_select_refuses_a_release_that_is_not_missing(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    result = run(config, "navidrome", "select", SCAN_ID, "--select-release", "al-3")

    assert result.exit_code != 0
    assert "not a release this report establishes as missing" in flat(result, capsys)
    assert selections.list_plans(config.parent) == []


def test_select_says_so_when_nothing_is_established(tmp_path, capsys):
    config = config_file(tmp_path)
    a_report(config)

    # The uncertain release is neither chosen nor invented.
    result = run(
        config,
        "navidrome",
        "select",
        SCAN_ID,
        "--artist",
        "Artist",
        "--select-release",
        "al-2",
    )

    assert result.exit_code != 0
    assert selections.list_plans(config.parent) == []


def test_select_can_be_cancelled_without_touching_the_report(
    tmp_path, monkeypatch, capsys
):
    config = config_file(tmp_path)
    document = a_report(config)
    before = json.dumps(document, sort_keys=True)

    monkeypatch.setattr(navidrome_cli.Prompt, "ask", staticmethod(lambda *a, **k: ""))
    result = run(config, "navidrome", "select", SCAN_ID)

    assert result.exit_code == 0
    assert "Nothing chosen" in flat(result, capsys)
    assert selections.list_plans(config.parent) == []
    stored = reports.read(config.parent, SCAN_ID)
    assert json.dumps(stored, sort_keys=True) == before


def test_select_asks_before_writing_and_refusal_writes_nothing(
    tmp_path, monkeypatch, capsys
):
    config = config_file(tmp_path)
    a_report(config)
    monkeypatch.setattr(navidrome_cli.Prompt, "ask", staticmethod(lambda *a, **k: "1"))
    monkeypatch.setattr(
        navidrome_cli.Confirm, "ask", staticmethod(lambda *a, **k: False)
    )

    result = run(config, "navidrome", "select", SCAN_ID)

    assert result.exit_code == 0
    assert "Nothing chosen" in flat(result, capsys)
    assert selections.list_plans(config.parent) == []


def test_select_interactively_takes_the_numbers_typed(tmp_path, monkeypatch, capsys):
    config = config_file(tmp_path)
    a_report(config)
    monkeypatch.setattr(navidrome_cli.Prompt, "ask", staticmethod(lambda *a, **k: "1"))
    monkeypatch.setattr(
        navidrome_cli.Confirm, "ask", staticmethod(lambda *a, **k: True)
    )

    result = run(config, "navidrome", "select", SCAN_ID)

    assert result.exit_code == 0, flat(result, capsys)
    plans = selections.list_plans(config.parent)
    assert len(plans) == 1
    assert plans[0].releases == 1


def test_select_needs_a_report_that_exists(tmp_path, capsys):
    config = config_file(tmp_path)

    result = run(config, "navidrome", "select", SCAN_ID, "--all-eligible")

    assert result.exit_code != 0
    assert "no report" in flat(result, capsys)


def test_scan_accepts_a_provider_id_as_the_whole_mode(tmp_path, capsys):
    config = config_file(tmp_path)
    settings_file(config, "http://127.0.0.1:1")

    # A usage error is exit 2: this must get past the mode check and fail later,
    # on the login, which is what an unauthenticated run does.
    result = run(
        config, "navidrome", "scan", "--source", "qobuz", "--remote-artist-id", "42"
    )

    assert result.exit_code != 2
    assert "choose a scan mode" not in flat(result, capsys)


# -- downloading a selection ----------------------------------------------
#
# Every test here stops at the integration boundary: the pipeline is a stub that
# records what it was asked for, the library is a stub, and the provider answers
# from a dictionary. No audio is fetched and no server is contacted.

from streamrip.navidrome import download as dl  # noqa: E402
from streamrip.navidrome.models import (  # noqa: E402
    AlbumRecord,
    ArtistRecord,
    Coverage,
    Inventory,
    LibraryCoverage,
    Mode,
    RemoteAlbum,
    RemoteTrack,
    TrackRecord,
)

PLAN_ID = "20260301T000000Z-dddddd"
EXEC_ID = "20260302T000000Z-eeeeee"


class StubClient:
    def __init__(self, *_args, **_kwargs):
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.closed = True


def verified_library(*albums, coverage=LibraryCoverage.VERIFIED) -> Inventory:
    """A whole library read through the album index, holding these releases."""
    artists = (
        (ArtistRecord(id="local-1", name="Artist", albums=tuple(albums)),)
        if albums
        else ()
    )
    return Inventory(
        mode=Mode.ALL,
        coverage=Coverage.COMPLETE,
        artists=artists,
        library_coverage=coverage,
    )


class FakePipeline:
    """Upstream's pipeline, asked for items instead of downloading them."""

    resolved: list = []
    ripped: list = []
    history: set = set()
    fail: set = set()
    unavailable: set = set()

    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None

    async def resolve(self, source, media_type, item_id):
        FakePipeline.resolved.append((source, media_type, item_id))
        if item_id in FakePipeline.unavailable:
            return None
        tracks = (
            (f"{item_id}-1", f"{item_id}-2") if media_type == "album" else (item_id,)
        )
        return _Item(tracks)

    async def rip(self, items):
        for item in items:
            FakePipeline.ripped.append(item.track_ids)
            for track_id in item.track_ids:
                if track_id in FakePipeline.fail:
                    continue
                FakePipeline.history.add(track_id)

    def downloaded(self, _source, track_id):
        return track_id in FakePipeline.history

    def failed(self, _source, track_id):
        return track_id in FakePipeline.fail


class _Item:
    def __init__(self, track_ids):
        self.media = object()
        self.track_ids = tuple(track_ids)
        self.skipped = 0


def a_selection(config: Path, *, release: str = "al-1") -> str:
    a_report(config)
    plan = {
        "schema_version": 1,
        "selection_id": PLAN_ID,
        "scan_id": SCAN_ID,
        "created_at": "2026-03-01T00:00:00Z",
        "source": "qobuz",
        "provenance": {"origin": "scan report", "interactive": False},
        "releases": [
            {
                "source": "qobuz",
                "album_id": release,
                "title": "Missing",
                "state": "missing_album",
            }
        ],
        "tracks": [],
        "totals": {"releases": 1, "tracks": 0},
        "notes": [],
    }
    selections.write(config.parent, plan)
    return PLAN_ID


def wire_download(tmp_path, monkeypatch, *, library=None, provider_album=None):
    """Everything `download` reaches for, stubbed, and the folder it may use."""
    config = config_file(tmp_path)
    settings_file(config, "http://127.0.0.1:1")
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", "test-password")
    # Outside the configuration directory, which is where reports, plans and
    # the databases live: the guard would refuse anything inside it.
    sandbox = tmp_path.parent / f"{tmp_path.name}-downloads"
    sandbox.mkdir(exist_ok=True)
    text = config.read_text(encoding="utf-8")
    lines = [
        f'folder = "{sandbox}"' if line.startswith("folder =") else line
        for line in text.splitlines()
    ]
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")

    FakePipeline.resolved = []
    FakePipeline.ripped = []
    FakePipeline.history = set()
    FakePipeline.fail = set()
    FakePipeline.unavailable = set()

    async def read_library(*_args, **_kwargs):
        return library if library is not None else verified_library()

    monkeypatch.setattr(navidrome_cli, "NavidromeClient", StubClient)
    monkeypatch.setattr(navidrome_cli, "all_artists", read_library)
    monkeypatch.setattr(navidrome_cli.downloads, "UpstreamPipeline", FakePipeline)

    class Provider:
        async def login(self):
            return None

        async def close(self):
            return None

    monkeypatch.setattr(navidrome_cli, "client_for", lambda *_a, **_k: Provider())

    answer = provider_album or RemoteAlbum(
        source="qobuz", id="al-1", title="Missing", track_count=2, available=True
    )

    async def read_album(_client, _source, album_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def read_track(_client, _source, track_id):
        if isinstance(answer, Exception):
            raise answer
        return RemoteTrack(
            source="qobuz", id=track_id, album_id="al-1", title="Gone", available=True
        )

    monkeypatch.setattr(navidrome_cli.downloads, "read_album", read_album)
    monkeypatch.setattr(navidrome_cli.downloads, "read_track", read_track)
    return config


def test_download_dry_run_shows_what_would_happen(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)

    result = run(config, "navidrome", "download", PLAN_ID, "--dry-run")

    assert result.exit_code == 0, flat(result, capsys)
    text = flat(result, capsys)
    assert f"Selection: {PLAN_ID}" in text
    assert "Targets: 1 - 1 to download, 0 refused" in text
    # The path is wrapped by Rich, so its exact form is checked through --json.
    assert "Destination:" in text
    assert FakePipeline.resolved == []
    assert not run(config, "navidrome", "execution", "list").exit_code


def test_download_dry_run_json_is_one_document(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)

    result = run(config, "navidrome", "download", PLAN_ID, "--dry-run", "--json")

    document = json.loads(result.output)
    assert document["totals"] == {
        "targets": 1,
        "executable": 1,
        "skipped": 0,
        "refused": 0,
        "run": 1,
        "deferred": 0,
    }
    assert document["provider_checked"] is False
    assert document["destination"].endswith("-downloads")


def test_download_executes_through_the_pipeline(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)

    result = run(config, "navidrome", "download", PLAN_ID, "--yes")

    assert result.exit_code == 0, flat(result, capsys)
    assert FakePipeline.resolved == [("qobuz", "album", "al-1")]
    records = dl.list_records(config.parent)
    assert len(records) == 1
    assert records[0].status == "complete"
    assert records[0].downloaded == 1
    assert "Status: complete" in flat(result, capsys)


def test_download_asks_before_downloading(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)
    monkeypatch.setattr(
        navidrome_cli.Confirm, "ask", staticmethod(lambda *a, **k: False)
    )

    result = run(config, "navidrome", "download", PLAN_ID)

    assert result.exit_code == 0
    assert "Nothing was downloaded" in flat(result, capsys)
    assert FakePipeline.resolved == []
    assert dl.list_records(config.parent) == []


def test_download_refuses_a_scan_where_a_selection_belongs(
    tmp_path, monkeypatch, capsys
):
    config = wire_download(tmp_path, monkeypatch)
    a_report(config)

    result = run(config, "navidrome", "download", SCAN_ID, "--yes")

    assert result.exit_code != 0
    assert "is a scan report, not a selection" in flat(result, capsys)
    assert FakePipeline.resolved == []


def test_download_refuses_a_plan_the_report_does_not_support(
    tmp_path, monkeypatch, capsys
):
    config = wire_download(tmp_path, monkeypatch)
    a_report(config)
    plan = {
        "schema_version": 1,
        "selection_id": PLAN_ID,
        "scan_id": SCAN_ID,
        "source": "qobuz",
        "provenance": {"origin": "scan report"},
        "releases": [
            {
                "source": "qobuz",
                "album_id": "al-3",
                "title": "Owned",
                "state": "missing_album",
            }
        ],
        "tracks": [],
        "totals": {"releases": 1, "tracks": 0},
    }
    selections.write(config.parent, plan)

    result = run(config, "navidrome", "download", PLAN_ID, "--yes")

    assert result.exit_code != 0
    assert "not a missing release" in flat(result, capsys)
    assert FakePipeline.resolved == []


def test_download_says_when_the_library_already_has_it(tmp_path, monkeypatch, capsys):
    held = AlbumRecord(
        id="local-1",
        title="Missing",
        albumartist="Artist",
        tracks=(
            TrackRecord(
                id="lt1", title="Gone", artists=("Artist",), duration_ms=200_000
            ),
            TrackRecord(
                id="lt2", title="Also gone", artists=("Artist",), duration_ms=200_000
            ),
        ),
        track_count=2,
    )
    config = wire_download(tmp_path, monkeypatch, library=verified_library(held))
    a_selection(config)

    result = run(config, "navidrome", "download", PLAN_ID, "--yes")

    assert result.exit_code == 0, flat(result, capsys)
    assert FakePipeline.resolved == []
    assert "already_present" in flat(result, capsys)
    assert dl.list_records(config.parent)[0].status == "complete"


def test_download_refuses_when_the_library_cannot_be_verified(
    tmp_path, monkeypatch, capsys
):
    config = wire_download(
        tmp_path,
        monkeypatch,
        library=verified_library(coverage=LibraryCoverage.INCOMPLETE),
    )
    a_selection(config)

    result = run(config, "navidrome", "download", PLAN_ID, "--yes")

    assert result.exit_code == 1
    assert "could not be verified" in flat(result, capsys)
    assert FakePipeline.resolved == []


def test_plan_commands_list_and_show(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)

    listed = run(config, "navidrome", "plan", "list")
    shown = run(config, "navidrome", "plan", "show", PLAN_ID)
    as_json = run(config, "navidrome", "plan", "show", PLAN_ID, "--json")

    assert PLAN_ID in flat(listed, capsys)
    assert "Releases: 1" in flat(shown, capsys)
    assert json.loads(as_json.output)["selection_id"] == PLAN_ID


def test_execution_commands_list_and_show(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)
    run(config, "navidrome", "download", PLAN_ID, "--yes")
    execution_id = dl.list_records(config.parent)[0].execution_id

    listed = run(config, "navidrome", "execution", "list")
    shown = run(config, "navidrome", "execution", "show", execution_id)
    as_json = run(config, "navidrome", "execution", "show", execution_id, "--json")

    assert execution_id in flat(listed, capsys)
    assert "Status: complete" in flat(shown, capsys)
    assert json.loads(as_json.output)["execution_id"] == execution_id


def test_execution_retry_needs_something_to_retry(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)
    run(config, "navidrome", "download", PLAN_ID, "--yes")
    execution_id = dl.list_records(config.parent)[0].execution_id

    result = run(config, "navidrome", "execution", "retry", execution_id, "--dry-run")

    assert result.exit_code != 0
    assert "left nothing to retry" in flat(result, capsys)


def test_execution_retry_downloads_what_failed(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)
    FakePipeline.fail = {"al-1-1"}
    first = run(config, "navidrome", "download", PLAN_ID, "--yes")
    assert first.exit_code == 1  # a target failed
    execution_id = dl.list_records(config.parent)[0].execution_id

    FakePipeline.fail = set()
    FakePipeline.resolved = []
    retried = run(config, "navidrome", "execution", "retry", execution_id, "--yes")

    assert retried.exit_code == 0, flat(retried, capsys)
    assert FakePipeline.resolved == [("qobuz", "album", "al-1")]
    assert len(dl.list_records(config.parent)) == 2
    plans = selections.list_plans(config.parent)
    assert any(
        "execution"
        in (
            selections.read(config.parent, plan.selection_id).get("provenance") or {}
        ).get("origin", "")
        for plan in plans
    )


def test_a_retry_that_cannot_be_used_is_not_written(tmp_path, monkeypatch, capsys):
    """A plan file is a promise a later command can use it.

    A retry derived from a record whose report has since been pruned used to be
    written first and refused afterwards, leaving a plan in the listing that no
    command could ever run.
    """
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)
    FakePipeline.fail = {"al-1-1"}
    run(config, "navidrome", "download", PLAN_ID, "--yes")
    execution_id = dl.list_records(config.parent)[0].execution_id
    before = len(selections.list_plans(config.parent))

    # The report the retry would validate against is gone.
    for info in reports.list_reports(config.parent):
        info.path.unlink()

    result = run(config, "navidrome", "execution", "retry", execution_id)

    assert result.exit_code != 0
    assert "cannot be written" in flat(result, capsys)
    assert len(selections.list_plans(config.parent)) == before


def test_no_command_downloads_by_accident(tmp_path, monkeypatch, capsys):
    """scan, compare, report and select never reach the pipeline."""
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)
    entered = {"count": 0}

    class Never:
        def __init__(self, *_a, **_k):
            entered["count"] += 1

    monkeypatch.setattr(navidrome_cli.downloads, "UpstreamPipeline", Never)

    assert run(config, "navidrome", "report", "show", SCAN_ID).exit_code == 0
    assert run(config, "navidrome", "plan", "show", PLAN_ID).exit_code == 0
    assert run(config, "navidrome", "download", PLAN_ID, "--dry-run").exit_code == 0
    assert entered["count"] == 0


# -- what a limit does, and what quality a run will use ---------------------


def a_pair(tmp_path, monkeypatch, *, library=None) -> Path:
    """A report with two missing releases, and a plan naming both of them."""
    config = wire_download(tmp_path, monkeypatch, library=library)
    # Each release as the service still has it: `wire_download` answers every
    # album with al-1, which would make the second one look renamed.
    known = {
        "al-1": RemoteAlbum(
            source="qobuz", id="al-1", title="Missing", track_count=2, available=True
        ),
        "al-2": RemoteAlbum(
            source="qobuz", id="al-2", title="Maybe", track_count=1, available=True
        ),
    }

    async def read_album(_client, _source, album_id):
        return known[album_id]

    monkeypatch.setattr(navidrome_cli.downloads, "read_album", read_album)
    document = a_report(config)
    for album in document["artists"][0]["albums"]:
        if album["id"] == "al-2":
            album["state"] = "missing_album"
            album["tracks"] = [
                {"id": "t5", "title": "Later", "state": "missing", "evidence": []}
            ]
            album["missing"] = ["t5"]
    reports.write(config.parent, document)
    plan = {
        "schema_version": 1,
        "selection_id": PLAN_ID,
        "scan_id": SCAN_ID,
        "created_at": "2026-03-01T00:00:00Z",
        "source": "qobuz",
        "provenance": {"origin": "scan report", "interactive": False},
        "releases": [
            {
                "source": "qobuz",
                "album_id": "al-1",
                "title": "Missing",
                "state": "missing_album",
            },
            {
                "source": "qobuz",
                "album_id": "al-2",
                "title": "Maybe",
                "state": "missing_album",
            },
        ],
        "tracks": [],
        "totals": {"releases": 2, "tracks": 0},
        "notes": [],
    }
    selections.write(config.parent, plan)
    return config


def test_the_confirmation_counts_what_the_limit_will_fetch(
    tmp_path, monkeypatch, capsys
):
    """A confirmation that says two and fetches one is a lie."""
    config = a_pair(tmp_path, monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(
        navidrome_cli.Confirm,
        "ask",
        staticmethod(lambda question, *a, **k: asked.append(question) or False),
    )

    result = run(config, "navidrome", "download", PLAN_ID, "--limit", "1")

    assert result.exit_code == 0, flat(result, capsys)
    assert len(asked) == 1
    assert "Download 1 target(s)" in asked[0]
    assert "1 more are left for a later run" in asked[0]
    assert FakePipeline.resolved == []


def test_a_limited_run_leaves_the_rest_and_says_so(tmp_path, monkeypatch, capsys):
    config = a_pair(tmp_path, monkeypatch)

    result = run(config, "navidrome", "download", PLAN_ID, "--yes", "--limit", "1")

    assert result.exit_code == 0, flat(result, capsys)
    text = flat(result, capsys)
    assert "This run fetched 1 of 2 target(s)" in text
    assert "left by --limit" in text
    assert len(FakePipeline.resolved) == 1
    records = navidrome_cli.downloads.list_records(config.parent)
    assert records[0].status == "partial"


def test_a_failed_target_is_still_a_failure(tmp_path, monkeypatch, capsys):
    config = a_pair(tmp_path, monkeypatch)
    FakePipeline.fail = {"al-1-1", "al-1-2"}

    result = run(config, "navidrome", "download", PLAN_ID, "--yes")

    assert result.exit_code == 1, flat(result, capsys)
    assert "failed" in flat(result, capsys)


def test_the_preview_names_the_quality_of_one_provider(tmp_path, monkeypatch, capsys):
    config = wire_download(tmp_path, monkeypatch)
    a_selection(config)

    result = run(config, "navidrome", "download", PLAN_ID, "--dry-run")

    text = oneline(result, capsys)
    assert result.exit_code == 0, text
    assert "Quality:qobuz4(FLACupto24-bit/192kHz)" in text
    assert "Quality:tidal" not in text
