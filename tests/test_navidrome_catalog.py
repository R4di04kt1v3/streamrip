"""The catalog adapter: what it asks upstream for, and what it refuses to lose.

The provider client here is a stub shaped like `streamrip.client.Client`: the
tests are about the adapter's mapping, coverage and identity rules, not about
HTTP. The upstream fixture `tests/qobuz_album_resp.json` is used as it is, so
the Qobuz mapping is exercised against a real recorded payload.
"""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from streamrip.config import set_user_defaults
from streamrip.exceptions import MissingCredentialsError
from streamrip.navidrome import catalog as cat
from streamrip.navidrome.models import Coverage, FailureKind
from streamrip.rip import cli as cli_module
from streamrip.rip import navidrome_cli

QOBUZ_ALBUM = json.loads(
    (Path(__file__).parent / "qobuz_album_resp.json").read_text(encoding="utf-8")
)


# -- recorded shapes -------------------------------------------------------


def qobuz_album(album_id: str, *, title: str | None = None, **overrides) -> dict:
    """The recorded Qobuz album, renamed: all its real fields are kept."""
    payload = dict(QOBUZ_ALBUM)
    payload["id"] = album_id
    payload["qobuz_id"] = abs(hash(album_id)) % 10**8
    if title:
        payload["title"] = title
    payload.update(overrides)
    payload.pop("tracks", None)  # Qobuz sends track_ids, not tracks
    payload["track_ids"] = [f"{album_id}-t1", f"{album_id}-t2"]
    # The count the service states, matching what it lists here.
    payload["tracks_count"] = len(payload["track_ids"])
    return payload


def qobuz_track(track_id: str, *, title: str = "A track", **overrides) -> dict:
    payload = {
        "id": track_id,
        "title": title,
        "duration": 157,
        "track_number": 1,
        "media_number": 1,
        "isrc": "uswb19900123",
        "parental_warning": False,
        "streamable": True,
        "performers": "Fleetwood Mac",
    }
    payload.update(overrides)
    return payload


def qobuz_artist(name: str, artist_id: str, releases: list[dict], count=None) -> dict:
    return {
        "id": artist_id,
        "name": name,
        "albums_count": len(releases) if count is None else count,
        "albums": {"items": releases},
    }


def tidal_album(album_id: str, *, title: str = "Rumours", **overrides) -> dict:
    payload = {
        "id": album_id,
        "title": title,
        "version": None,
        "numberOfTracks": 2,
        "numberOfVolumes": 1,
        "releaseDate": "1977-02-04",
        "type": "ALBUM",
        "upc": "0603497941032",
        "duration": 314,
        "allowStreaming": True,
        "streamable": True,
        "explicit": False,
        "audioQuality": "LOSSLESS",
        "artists": [{"id": 42, "name": "Fleetwood Mac"}],
        "artist": {"id": 42, "name": "Fleetwood Mac"},
        "tracks": [
            {
                "id": f"{album_id}-t1",
                "title": "Second Hand News",
                "trackNumber": 1,
                "volumeNumber": 1,
                "duration": 157,
                "isrc": "USWB19900123",
                "explicit": False,
                "streamable": True,
                "artists": [{"id": 42, "name": "Fleetwood Mac"}],
            },
            {
                "id": f"{album_id}-t2",
                "title": "Dreams",
                "trackNumber": 2,
                "volumeNumber": 1,
                "duration": 257,
                "isrc": "USWB19900124",
                "explicit": False,
                "streamable": True,
                "artists": [{"id": 42, "name": "Fleetwood Mac"}],
            },
        ],
    }
    payload.update(overrides)
    return payload


def spotify_album(album_id: str, *, title: str = "Rumours", **overrides) -> dict:
    payload = {
        "id": album_id,
        "name": title,
        "album_type": "album",
        "total_tracks": 2,
        "release_date": "1977-02-04",
        "artists": [{"id": "sp-ar", "name": "Fleetwood Mac"}],
        "external_ids": {"upc": "0603497941032"},
        "is_playable": True,
        # SpotifyClient hands the tracks back as a list, not the API's page.
        "tracks": [
            {
                "id": f"{album_id}-t1",
                "name": "Second Hand News",
                "track_number": 1,
                "disc_number": 1,
                "duration_ms": 157_000,
                "explicit": False,
                "external_ids": {"isrc": "uswb19900123"},
                "artists": [{"id": "sp-ar", "name": "Fleetwood Mac"}],
            },
            {
                "id": f"{album_id}-t2",
                "name": "Dreams",
                "track_number": 2,
                "disc_number": 1,
                "duration_ms": 257_000,
                "explicit": False,
                "external_ids": {"isrc": "uswb19900124"},
                "artists": [{"id": "sp-ar", "name": "Fleetwood Mac"}],
            },
        ],
    }
    payload.update(overrides)
    return payload


class StubProvider:
    """An upstream-shaped client: recorded answers, counted calls, no network."""

    def __init__(
        self,
        source: str,
        *,
        artists: dict[str, dict] | None = None,
        albums: dict[str, dict] | None = None,
        tracks: dict[str, dict] | None = None,
        search_candidates: list[dict] | None = None,
        errors: dict[str, Exception] | None = None,
        search_error: Exception | None = None,
        login_error: Exception | None = None,
        delay: bool = True,
    ):
        self.source = source
        self._artists = artists or {}
        self._albums = albums or {}
        self._tracks = tracks or {}
        self._search_candidates = search_candidates or []
        self._errors = errors or {}
        self._search_error = search_error
        self._login_error = login_error
        self._delay = delay
        self.calls: list[tuple[str, str]] = []
        self.closed = False
        self.logged_in = False
        self.in_flight = 0
        self.most_in_flight = 0

    async def login(self):
        if self._login_error:
            raise self._login_error
        self.logged_in = True

    async def close(self):
        self.closed = True

    async def search(self, media_type: str, query: str, limit: int) -> list[dict]:
        self.calls.append(("search", f"{media_type}:{query}"))
        if self._search_error:
            raise self._search_error
        if self.source == "qobuz":
            return [{"artists": {"items": self._search_candidates}}]
        return [{"items": self._search_candidates}]

    async def get_metadata(self, item_id: str, media_type: str) -> dict:
        self.calls.append((media_type, item_id))
        if (error := self._errors.get(f"{media_type}:{item_id}")) is not None:
            raise error
        table = {
            "artist": self._artists,
            "album": self._albums,
            "track": self._tracks,
        }[media_type]
        if media_type != "album":
            return table[item_id]
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            if self._delay:
                import asyncio

                await asyncio.sleep(0)
            return table[item_id]
        finally:
            self.in_flight -= 1

    # Helpers for assertions, not part of the client's interface.
    def calls_of(self, kind: str) -> list[str]:
        return [entity for call, entity in self.calls if call == kind]


def qobuz_client(**kwargs) -> StubProvider:
    """One artist, two releases: the original and a remaster of it."""
    original = qobuz_album("al-1", title="Rumours")
    remaster = qobuz_album("al-2", title="Rumours", version="2013 Remaster")
    defaults = {
        "search_candidates": [{"id": "ar-1", "name": "Fleetwood Mac"}],
    }
    defaults.update(kwargs)
    return StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [original, remaster])},
        albums={"al-1": original, "al-2": remaster},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1", title="Second Hand News"),
            "al-1-t2": qobuz_track("al-1-t2", title="Dreams", track_number=2),
            "al-2-t1": qobuz_track("al-2-t1", title="Second Hand News"),
            "al-2-t2": qobuz_track("al-2-t2", title="Dreams", track_number=2),
        },
        **defaults,
    )


ARTIST = cat_candidate = None  # filled in by the helpers below


# -- providers -------------------------------------------------------------


@pytest.mark.parametrize("source", ["qobuz", "tidal", "spotify"])
def test_the_three_services_are_supported(source):
    assert cat.check_source(source) == source


@pytest.mark.parametrize("source", [" Qobuz ", "TIDAL", "Spotify"])
def test_the_source_name_is_normalized(source):
    assert cat.check_source(source) == source.strip().lower()


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("deezer", "single page"),
        ("soundcloud", "no artist discography"),
        ("bandcamp", "choose from"),
    ],
)
def test_other_services_are_refused_with_a_reason(source, reason):
    with pytest.raises(cat.CatalogError) as caught:
        cat.check_source(source)
    assert reason in str(caught.value)


def test_a_client_is_the_upstream_one_and_is_not_opened():
    from streamrip.client import CLIENTS
    from streamrip.config import Config

    client = cat.client_for("qobuz", Config.defaults())

    assert isinstance(client, CLIENTS["qobuz"])
    # Nothing is opened until it is logged in: no session yet.
    assert getattr(client, "session", None) is None


# -- artist discovery ------------------------------------------------------


async def test_a_search_returns_candidates_and_chooses_none():
    client = StubProvider(
        "qobuz",
        search_candidates=[
            {"id": "ar-1", "name": "Example Artist"},
            {"id": "ar-9", "name": "Example Artist, Poppy"},
        ],
    )
    found = await cat.find_artists(client, "qobuz", "Example Artist")

    assert [artist.id for artist in found] == ["ar-1", "ar-9"]
    assert {artist.source for artist in found} == {"qobuz"}


async def test_an_exact_name_reads_that_artist_only():
    client = qobuz_client(
        search_candidates=[
            {"id": "ar-9", "name": "Fleetwood Mac, Christine McVie"},
            {"id": "ar-1", "name": "Fleetwood Mac"},
        ]
    )
    found = await cat.catalog_for_name(client, "qobuz", "Fleetwood Mac")

    assert found.artist is not None
    assert found.artist.id == "ar-1"
    assert found.candidates == ()
    assert len(found.albums) == 2


async def test_two_artists_of_one_name_are_not_chosen_between():
    client = qobuz_client(
        search_candidates=[
            {"id": "ar-1", "name": "Fleetwood Mac"},
            {"id": "ar-7", "name": "Fleetwood Mac"},
        ]
    )
    found = await cat.catalog_for_name(client, "qobuz", "Fleetwood Mac")

    assert found.artist is None
    assert [c.id for c in found.candidates] == ["ar-1", "ar-7"]
    assert found.albums == ()
    assert found.coverage is Coverage.COMPLETE
    # No discography was enumerated at all.
    assert client.calls_of("artist") == []


async def test_candidates_without_an_exact_name_stay_candidates():
    client = qobuz_client(
        search_candidates=[{"id": "ar-9", "name": "Fleetwood Mac Tribute Band"}]
    )
    found = await cat.catalog_for_name(client, "qobuz", "Fleetwood Mac")

    assert found.artist is None
    assert [c.id for c in found.candidates] == ["ar-9"]
    assert "no artist of exactly this name" in found.notes[0]


async def test_an_artist_the_service_lacks_is_absent_not_failed():
    client = StubProvider("qobuz", search_candidates=[])
    found = await cat.catalog_for_name(client, "qobuz", "Heaven Pierce Her")

    assert found.artist is None
    assert found.candidates == ()
    assert found.coverage is Coverage.COMPLETE
    assert found.failures == ()
    assert "no artist of this name" in found.notes[0]


async def test_a_failed_search_is_not_an_empty_one():
    client = StubProvider("qobuz", search_error=RuntimeError("HTTP 502"))
    found = await cat.catalog_for_name(client, "qobuz", "Fleetwood Mac")

    assert found.coverage is Coverage.FAILED
    assert found.failures[0].kind is FailureKind.LIBRARY
    assert "HTTP 502" in found.failures[0].detail


async def test_a_lookup_by_id_needs_no_search():
    client = qobuz_client()
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.artist is not None
    assert (found.artist.id, found.artist.name) == ("ar-1", "Fleetwood Mac")
    assert client.calls_of("search") == []
    assert len(found.albums) == 2


async def test_a_lookup_by_id_the_service_refuses_fails():
    client = StubProvider(
        "qobuz", errors={"artist:ar-x": RuntimeError("Subsonic-less: 404")}
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-x")

    assert found.coverage is Coverage.FAILED
    assert found.artist is None
    assert found.failures[0].entity == "qobuz:ar-x"


# -- discographies, per service -------------------------------------------


async def test_qobuz_releases_are_adapted_with_their_ids_intact():
    client = qobuz_client()
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.coverage is Coverage.COMPLETE
    assert [album.id for album in found.albums] == ["al-1", "al-2"]
    first = found.albums[0]
    assert first.title.startswith("Rumours")
    assert first.albumartist == "Fleetwood Mac"
    assert first.year == 1977
    assert first.release_date == "1977-02-04"
    assert first.release_types == ("album",)
    assert first.upc == "0603497941032"
    assert first.available is True
    # Qobuz sends no MusicBrainz id: none is invented.
    assert first.musicbrainz_id is None


async def test_qobuz_tracks_are_read_one_by_one_and_converted():
    client = qobuz_client()
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    # Two releases, two tracks each, each read on its own: Qobuz inlines none.
    assert sorted(client.calls_of("track")) == [
        "al-1-t1",
        "al-1-t2",
        "al-2-t1",
        "al-2-t2",
    ]
    track = found.albums[0].tracks[0]
    assert track.title == "Second Hand News"
    assert track.duration_ms == 157_000  # seconds in, milliseconds out
    assert track.isrc == "USWB19900123"  # normalized to upper case
    assert track.disc_number == 1
    assert track.track_number == 1
    assert track.explicit is False
    assert track.available is True
    assert track.album_id == "al-1"


async def test_tidal_releases_are_adapted():
    album = tidal_album("ta-1")
    client = StubProvider(
        "tidal",
        artists={
            "42": {
                "id": 42,
                "name": "Fleetwood Mac",
                "albums": [
                    {"id": "ta-1", "title": "Rumours"},
                ],
            }
        },
        albums={"ta-1": album},
    )
    found = await cat.catalog_for_id(client, "tidal", "42")

    assert found.coverage is Coverage.COMPLETE
    first = found.albums[0]
    assert first.source == "tidal"
    assert first.title == "Rumours"
    assert first.upc == "0603497941032"
    assert first.disc_count == 1
    assert first.release_types == ("album",)
    # Tidal inlines the tracks: no per-track request.
    assert client.calls_of("track") == []
    track = first.tracks[0]
    assert track.duration_ms == 157_000
    assert track.disc_number == 1  # volumeNumber
    assert track.isrc == "USWB19900123"


async def test_spotify_releases_are_adapted():
    album = spotify_album("sp-1", title="Rumours (Deluxe Edition)")
    client = StubProvider(
        "spotify",
        artists={
            "sp-ar": {
                "id": "sp-ar",
                "name": "Fleetwood Mac",
                "albums": [
                    {"id": "sp-1", "name": "Rumours (Deluxe Edition)"},
                ],
            }
        },
        albums={"sp-1": album},
    )
    found = await cat.catalog_for_id(client, "spotify", "sp-ar")

    first = found.albums[0]
    assert first.source == "spotify"
    assert first.id == "sp-1"
    # The edition is in the title on Spotify; upstream's helper finds it.
    assert first.version == "Deluxe Edition"
    assert first.upc == "0603497941032"
    assert first.available is True
    assert first.tracks[0].duration_ms == 157_000  # already milliseconds
    assert first.tracks[0].isrc == "USWB19900123"
    assert first.tracks[0].disc_number == 1


async def test_releases_that_upstream_would_deduplicate_are_all_kept():
    """Same artists, title, edition and track count: upstream keeps one."""
    one = qobuz_album("al-1", title="Rumours")
    two = qobuz_album("al-2", title="Rumours")
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [one, two])},
        albums={"al-1": one, "al-2": two},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1"),
            "al-1-t2": qobuz_track("al-1-t2", track_number=2),
            "al-2-t1": qobuz_track("al-2-t1"),
            "al-2-t2": qobuz_track("al-2-t2", track_number=2),
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    # Two ids, not one: the comparison phase decides what is an edition.
    assert [album.id for album in found.albums] == ["al-1", "al-2"]


async def test_a_deluxe_and_a_regional_edition_keep_their_versions():
    plain = qobuz_album("al-1", title="Rumours", version="")
    deluxe = qobuz_album("al-2", title="Rumours", version="Deluxe Edition")
    regional = qobuz_album("al-3", title="Rumours", version="Japan Edition")
    client = StubProvider(
        "qobuz",
        artists={
            "ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [plain, deluxe, regional])
        },
        albums={"al-1": plain, "al-2": deluxe, "al-3": regional},
        tracks={
            f"al-{n}-t{m}": qobuz_track(f"al-{n}-t{m}", track_number=m)
            for n in (1, 2, 3)
            for m in (1, 2)
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert [album.id for album in found.albums] == ["al-1", "al-2", "al-3"]
    versions = [album.version for album in found.albums]
    assert "Deluxe Edition" in versions
    assert "Japan Edition" in versions


async def test_a_release_listed_twice_is_read_once():
    album = qobuz_album("al-1", title="Rumours")
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [album, album])},
        albums={"al-1": album},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1"),
            "al-1-t2": qobuz_track("al-1-t2", track_number=2),
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert client.calls_of("album") == ["al-1"]
    assert len(found.albums) == 1


async def test_missing_optional_metadata_stays_unknown():
    album = spotify_album(
        "sp-1",
        title="Bare",
        release_date=None,
        external_ids={},
        is_playable=None,
        artists=[],
        tracks=[{"id": "sp-1-t1", "name": "Bare"}],
    )
    client = StubProvider(
        "spotify",
        artists={
            "sp-ar": {"id": "sp-ar", "name": "Nobody", "albums": [{"id": "sp-1"}]}
        },
        albums={"sp-1": album},
    )
    found = await cat.catalog_for_id(client, "spotify", "sp-ar")

    first = found.albums[0]
    assert first.year is None
    assert first.release_date is None
    assert first.upc is None
    assert first.available is None
    assert first.musicbrainz_id is None
    assert first.albumartist is None
    track = first.tracks[0]
    assert track.duration_ms is None
    assert track.isrc is None
    assert track.explicit is None
    assert track.disc_number is None


async def test_an_unavailable_release_is_listed_as_unavailable():
    album = qobuz_album("al-1", title="Gone", streamable=False)
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [album])},
        albums={"al-1": album},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1", streamable=False),
            "al-1-t2": qobuz_track("al-1-t2", track_number=2),
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.albums[0].available is False
    assert found.albums[0].tracks[0].available is False


async def test_a_short_release_list_is_partial_not_complete():
    album = qobuz_album("al-1", title="Rumours")
    client = StubProvider(
        "qobuz",
        # The service says five, sends one.
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [album], count=5)},
        albums={"al-1": album},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1"),
            "al-1-t2": qobuz_track("al-1-t2", track_number=2),
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.coverage is Coverage.PARTIAL
    assert found.listed == 1
    assert any("1 of 5 releases" in note for note in found.notes)


async def test_a_short_track_list_is_flagged_not_hidden():
    album = qobuz_album("al-1", title="Rumours")
    # The service says three; it lists two.
    album["tracks_count"] = 3
    album["track_ids"] = ["al-1-t1", "al-1-t2"]
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [album])},
        albums={"al-1": album},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1"),
            "al-1-t2": qobuz_track("al-1-t2", track_number=2),
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    record = found.albums[0]
    assert record.track_count == 3
    assert record.tracks_read == 2
    assert record.tracks_incomplete is True
    assert found.coverage is Coverage.PARTIAL
    assert any("fewer tracks" in note for note in found.notes)


async def test_one_failed_release_costs_only_itself():
    good = qobuz_album("al-1", title="Good")
    bad = qobuz_album("al-2", title="Bad")
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [good, bad])},
        albums={"al-1": good, "al-2": bad},
        tracks={
            "al-1-t1": qobuz_track("al-1-t1"),
            "al-1-t2": qobuz_track("al-1-t2", track_number=2),
        },
        errors={"album:al-2": RuntimeError("Subsonic-free: 404")},
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert [album.id for album in found.albums] == ["al-1"]
    assert found.coverage is Coverage.PARTIAL
    assert found.failures[0].kind is FailureKind.ALBUM
    assert found.failures[0].entity == "qobuz:al-2"
    assert "404" in found.failures[0].detail


async def test_a_failed_track_leaves_the_release_short_and_the_rest_intact():
    album = qobuz_album("al-1", title="Rumours")
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", [album])},
        albums={"al-1": album},
        tracks={"al-1-t1": qobuz_track("al-1-t1")},
        errors={"track:al-1-t2": RuntimeError("gone")},
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.albums[0].tracks_read == 1
    assert found.albums[0].tracks_incomplete is True
    assert found.failures[0].kind is FailureKind.TRACK
    assert found.coverage is Coverage.PARTIAL


async def test_release_requests_are_bounded():
    releases = [qobuz_album(f"al-{n}", title=f"Album {n}") for n in range(10)]
    client = StubProvider(
        "qobuz",
        artists={"ar-1": qobuz_artist("Fleetwood Mac", "ar-1", releases)},
        albums={album["id"]: album for album in releases},
        tracks={
            f"al-{n}-t{m}": qobuz_track(f"al-{n}-t{m}", track_number=m)
            for n in range(10)
            for m in (1, 2)
        },
    )
    found = await cat.catalog_for_id(client, "qobuz", "ar-1", album_concurrency=2)

    assert len(found.albums) == 10
    assert client.most_in_flight <= 2


async def test_provider_ids_are_namespaced():
    qobuz = StubProvider(
        "qobuz",
        artists={"123": qobuz_artist("Fleetwood Mac", "123", [])},
        albums={},
    )
    tidal = StubProvider(
        "tidal",
        artists={"123": {"id": 123, "name": "Fleetwood Mac", "albums": []}},
        albums={},
    )

    one = await cat.catalog_for_id(qobuz, "qobuz", "123")
    two = await cat.catalog_for_id(tidal, "tidal", "123")

    assert one.artist.id == two.artist.id == "123"
    # Same number, different services: not the same artist.
    assert one.artist.key != two.artist.key
    assert one.artist.key == ("qobuz", "123")
    assert two.artist.key == ("tidal", "123")


async def test_an_artist_with_no_releases_is_complete_and_empty():
    client = StubProvider("qobuz", artists={"ar-1": qobuz_artist("Nobody", "ar-1", [])})
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.coverage is Coverage.COMPLETE
    assert found.albums == ()
    assert found.empty is True


async def test_no_release_is_ever_downloaded():
    """The adapter has no path to audio at all: the stub has no such method."""
    client = qobuz_client()
    found = await cat.catalog_for_id(client, "qobuz", "ar-1")

    assert found.track_count == 4
    assert not hasattr(client, "get_downloadable")


# -- the command -----------------------------------------------------------


def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    set_user_defaults(path)
    return path


def run(config: Path, *args: str):
    return CliRunner().invoke(cli_module.rip, ["--config-path", str(config), *args])


def text(result, capsys) -> str:
    captured = capsys.readouterr()
    return result.output + captured.out + captured.err


def flat(result, capsys) -> str:
    return "".join(text(result, capsys).split())


def oneline(result, capsys) -> str:
    """The output with its line breaks and runs of spaces collapsed."""
    return " ".join(text(result, capsys).split())


def patch_client(monkeypatch, client: StubProvider) -> StubProvider:
    # The command's `lazy from` binds the name the first time it is used, so the
    # patch goes where the command reads it.
    monkeypatch.setattr(navidrome_cli, "client_for", lambda source, config: client)
    return client


def test_the_command_needs_a_source(tmp_path, capsys):
    result = run(config_file(tmp_path), "navidrome", "catalog", "--artist", "X")

    assert result.exit_code == 2
    assert "--source" in oneline(result, capsys)


def test_the_command_needs_one_artist_argument(tmp_path, capsys):
    config = config_file(tmp_path)

    for args in (
        ("--source", "qobuz"),
        ("--source", "qobuz", "--artist", "X", "--artist-id", "1"),
    ):
        result = run(config, "navidrome", "catalog", *args)
        assert result.exit_code == 2
        assert "one of --artist NAME or --artist-id ID" in oneline(result, capsys)


@pytest.mark.parametrize(
    ("source", "reason"),
    [("deezer", "single page"), ("soundcloud", "no artist discography")],
)
def test_the_command_refuses_unsupported_providers(tmp_path, capsys, source, reason):
    result = run(
        config_file(tmp_path),
        "navidrome",
        "catalog",
        "--source",
        source,
        "--artist",
        "X",
    )

    assert result.exit_code == 2
    assert reason in oneline(result, capsys)


def test_the_command_prints_a_catalog(tmp_path, monkeypatch, capsys):
    client = patch_client(monkeypatch, qobuz_client())

    result = run(
        config_file(tmp_path),
        "navidrome",
        "catalog",
        "--source",
        "qobuz",
        "--artist",
        "Fleetwood Mac",
    )

    assert result.exit_code == 0, text(result, capsys)
    output = flat(result, capsys)
    assert "Provider:qobuz" in output
    assert "Artist:FleetwoodMac(ar-1)" in output
    assert "Releases:2" in output
    assert "Tracks:4" in output
    assert "Coverage:complete" in output
    assert "Failures:none" in output
    assert client.closed is True


def test_the_command_prints_candidates_instead_of_choosing(
    tmp_path, monkeypatch, capsys
):
    client = qobuz_client(
        search_candidates=[
            {"id": "ar-1", "name": "Fleetwood Mac"},
            {"id": "ar-7", "name": "Fleetwood Mac"},
        ]
    )
    patch_client(monkeypatch, client)

    result = run(
        config_file(tmp_path),
        "navidrome",
        "catalog",
        "--source",
        "qobuz",
        "--artist",
        "Fleetwood Mac",
    )

    assert result.exit_code == 0, text(result, capsys)
    output = flat(result, capsys)
    assert "Artist:notresolved" in output
    assert "Candidates:2" in output
    assert "ar-7" in output
    assert "Releases:0" in output
    assert client.calls_of("artist") == []


def test_the_command_json_is_one_document(tmp_path, monkeypatch, capsys):
    patch_client(monkeypatch, qobuz_client())

    result = run(
        config_file(tmp_path),
        "navidrome",
        "catalog",
        "--source",
        "qobuz",
        "--artist",
        "Fleetwood Mac",
        "--json",
    )

    assert result.exit_code == 0, text(result, capsys)
    document = json.loads(result.output)
    assert document["schema_version"] == 1
    assert document["source"] == "qobuz"
    assert document["artist"] == {
        "id": "ar-1",
        "name": "Fleetwood Mac",
        "album_count": 2,
    }
    assert document["coverage"] == "complete"
    assert document["totals"] == {
        "releases": 2,
        "tracks": 4,
        "releases_with_missing_tracks": 0,
    }
    album = document["albums"][0]
    assert album["source"] == "qobuz"
    assert album["upc"] == "0603497941032"
    assert album["tracks"][0]["duration_ms"] == 157_000
    assert album["tracks"][0]["isrc"] == "USWB19900123"


def test_the_command_says_what_to_do_without_a_login(tmp_path, monkeypatch, capsys):
    client = qobuz_client(login_error=MissingCredentialsError())
    patch_client(monkeypatch, client)

    result = run(
        config_file(tmp_path),
        "navidrome",
        "catalog",
        "--source",
        "qobuz",
        "--artist",
        "Fleetwood Mac",
    )

    assert result.exit_code == 1
    output = oneline(result, capsys)
    assert "not logged in to qobuz" in output
    assert "streamrip login qobuz" in output
    assert client.closed is True


def test_the_command_closes_the_client_even_when_the_read_fails(tmp_path, monkeypatch):
    client = patch_client(monkeypatch, qobuz_client())
    monkeypatch.setattr(
        navidrome_cli, "catalog_for_name", _raise(RuntimeError("the read broke"))
    )

    result = run(
        config_file(tmp_path),
        "navidrome",
        "catalog",
        "--source",
        "qobuz",
        "--artist",
        "Fleetwood Mac",
    )

    assert result.exit_code != 0
    assert client.closed is True


def _raise(error: Exception):
    async def fail(*_args, **_kwargs):
        raise error

    return fail


# -- which artist a name is, and how long that is remembered ---------------
#
# A name is settled once and the answer is cached on its own, separately from
# the discography: a warm scan must not pay for one search per artist, and an
# answer the service never gave must never be remembered as one.

from test_navidrome_scan import Clock, make_cache  # noqa: E402


async def resolve(provider, name="Fleetwood Mac", cache=None, **kwargs):
    return await cat.resolve_artist(
        provider,
        provider.source,
        name,
        cache=cache,
        scope="qobuz:test",
        **kwargs,
    )


async def test_a_name_is_settled_and_then_remembered(tmp_path):
    provider = qobuz_client()
    cache = make_cache(tmp_path, Clock())

    first = await resolve(provider, cache=cache)
    second = await resolve(provider, cache=cache)
    cache.close()

    assert first.status is cat.LookupStatus.FOUND
    assert first.artist.id == "ar-1"
    assert first.cached is False
    assert provider.calls_of("search") == ["artist:Fleetwood Mac"]
    assert second.cached is True
    assert second.status is cat.LookupStatus.FOUND
    assert second.artist.name == "Fleetwood Mac"


async def test_a_resolution_is_counted_as_a_provider_operation():
    stats = cat.CatalogStats()

    await resolve(qobuz_client(), stats=stats)

    assert stats.provider_calls == 1


async def test_an_ambiguous_name_is_remembered_with_its_candidates(tmp_path):
    provider = qobuz_client(
        search_candidates=[
            {"id": "ar-1", "name": "Fleetwood Mac"},
            {"id": "ar-2", "name": "Fleetwood Mac"},
        ]
    )
    cache = make_cache(tmp_path, Clock())

    first = await resolve(provider, cache=cache)
    second = await resolve(provider, cache=cache)
    cache.close()

    assert first.status is cat.LookupStatus.AMBIGUOUS
    assert first.artist is None  # never one of them
    assert [item.id for item in first.candidates] == ["ar-1", "ar-2"]
    assert second.cached is True
    assert [item.id for item in second.candidates] == ["ar-1", "ar-2"]
    assert provider.calls_of("search") == ["artist:Fleetwood Mac"]


async def test_a_name_the_service_does_not_know_is_remembered_as_absent(tmp_path):
    provider = qobuz_client(search_candidates=[])
    cache = make_cache(tmp_path, Clock())

    first = await resolve(provider, cache=cache)
    second = await resolve(provider, cache=cache)
    cache.close()

    assert first.status is cat.LookupStatus.ABSENT
    assert second.status is cat.LookupStatus.ABSENT
    assert second.cached is True


async def test_a_search_that_failed_is_never_remembered(tmp_path):
    provider = qobuz_client(search_error=RuntimeError("the service timed out"))
    cache = make_cache(tmp_path, Clock())

    failed = await resolve(provider, cache=cache)
    provider._search_error = None
    recovered = await resolve(provider, cache=cache)
    cache.close()

    assert failed.status is cat.LookupStatus.FAILED
    assert "timed out" in failed.detail
    assert recovered.status is cat.LookupStatus.FOUND
    assert len(provider.calls_of("search")) == 2


async def test_a_refresh_asks_again_and_stores_the_answer(tmp_path):
    clock = Clock()
    provider = qobuz_client()
    cache = make_cache(tmp_path, clock)
    await resolve(provider, cache=cache)

    provider._search_candidates = [{"id": "ar-9", "name": "Fleetwood Mac"}]
    refreshed = await resolve(provider, cache=cache, refresh=True)
    after = await resolve(provider, cache=cache)
    cache.close()

    assert refreshed.artist.id == "ar-9"
    assert refreshed.cached is False
    assert after.artist.id == "ar-9"  # what the refresh read was stored
    assert after.cached is True


async def test_an_identity_does_not_cross_providers_or_scopes(tmp_path):
    clock = Clock()
    provider = qobuz_client()
    cache = make_cache(tmp_path, clock)
    await resolve(provider, cache=cache)

    other_scope = await cat.resolve_artist(
        provider, "qobuz", "Fleetwood Mac", cache=cache, scope="qobuz:other"
    )
    cache.close()

    assert other_scope.cached is False
    assert len(provider.calls_of("search")) == 2


async def test_a_mapping_a_person_chose_is_theirs_and_is_reused(tmp_path):
    clock = Clock()
    provider = qobuz_client()
    cache = make_cache(tmp_path, clock)
    chosen = cat.RemoteArtist(source="qobuz", id="ar-7", name="Fleetwood Mac")

    cat.remember_identity(cache, "qobuz:test", "qobuz", "Fleetwood Mac", chosen)
    resolution = await resolve(provider, cache=cache)
    cache.close()

    assert provider.calls_of("search") == []  # the mapping answered it
    assert resolution.cached is True
    assert resolution.origin == "user"
    assert resolution.artist.id == "ar-7"
    assert "chosen by the user" in resolution.detail


async def test_an_automatic_resolution_says_it_was_automatic(tmp_path):
    cache = make_cache(tmp_path, Clock())

    resolution = await resolve(qobuz_client(), cache=cache)
    cache.close()

    assert resolution.origin == "automatic"


async def test_a_cached_identity_is_ignored_when_it_cannot_be_read(tmp_path):
    """A record that does not describe an artist is a miss, not an answer."""
    clock = Clock()
    provider = qobuz_client()
    cache = make_cache(tmp_path, clock)
    cache.put(
        "identity",
        "qobuz:test",
        "qobuz",
        "name:fleetwood mac",
        {"status": "found", "artist": None},
    )

    resolution = await resolve(provider, cache=cache)
    cache.close()

    assert resolution.status is cat.LookupStatus.FOUND
    assert resolution.cached is False


# -- what the cache keeps of a recording -----------------------------------
#
# A service states which artists a recording is by, with their own identifiers.
# That evidence is what tells a featured appearance from a same-name act, so the
# cache has to keep it: a warm read is weighed against a cold one, and a field
# dropped on the way to disk is evidence the second read no longer has.


def a_remote_track():
    from streamrip.navidrome.models import RemoteTrack

    return RemoteTrack(
        source="tidal",
        id="t-1",
        album_id="al-1",
        title="One",
        artists=("Lantern Keep", "Nine Bells"),
        artist_ids=("artist-1", "artist-3"),
        disc_number=1,
        track_number=1,
        duration_ms=200_000,
        isrc="QZAAA2500001",
    )


def test_a_cached_recording_keeps_the_identifiers_of_its_artists(tmp_path):
    cache = make_cache(tmp_path, Clock())
    track = a_remote_track()

    cache.put("track", "tidal:test", "tidal", track.id, cat._track_payload(track))
    stored = cache.get("track", "tidal:test", "tidal", track.id)
    cache.close()

    back = cat._track_from_payload("tidal", stored)

    assert back.artist_ids == ("artist-1", "artist-3")
    assert back.artists == ("Lantern Keep", "Nine Bells")
    assert back == track


def test_a_recording_cached_before_identifiers_were_kept_still_reads():
    """An old payload has no identifiers: empty is the truth about it."""
    back = cat._track_from_payload(
        "tidal",
        {
            "track": {
                "id": "t-1",
                "album_id": "al-1",
                "title": "One",
                "artists": ["Lantern Keep"],
            }
        },
    )

    assert back.artist_ids == ()
    assert back.artists == ("Lantern Keep",)


def test_a_cache_written_before_identifiers_were_kept_is_read_as_it_is(tmp_path):
    """Old rows stay usable: the cache is not migrated, and nothing is lost.

    What such a payload states is a recording with credits and no identifiers,
    which is exactly what it holds; the recording is weighed on its credits until
    the entry expires or is refreshed.
    """
    cache = make_cache(tmp_path, Clock())
    old_payload = {
        "track": {
            "source": "tidal",
            "id": "t-old",
            "album_id": "al-1",
            "title": "One",
            "artists": ["Lantern Keep"],
            "disc_number": 1,
            "track_number": 1,
            "duration_ms": 200_000,
            "isrc": "QZAAA2500001",
            "explicit": False,
            "available": True,
        }
    }
    cache.put("track", "tidal:test", "tidal", "t-old", old_payload)
    stored = cache.get("track", "tidal:test", "tidal", "t-old")
    cache.close()

    back = cat._track_from_payload("tidal", stored)

    assert back.id == "t-old"
    assert back.title == "One"
    assert back.artists == ("Lantern Keep",)
    assert back.artist_ids == ()
