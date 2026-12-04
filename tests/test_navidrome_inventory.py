"""The inventory: what it reads, what it keeps, and what it refuses to guess.

The client here is a stub: the tests are about the traversal, the records and
the coverage, not about HTTP (tests/test_navidrome_api.py has that). One test at
the end goes through the real client against a local server, so the two halves
are known to fit together.
"""

import asyncio

import pytest

from streamrip.navidrome import inventory as inv
from streamrip.navidrome.api import (
    Album,
    AlbumListing,
    Artist,
    NavidromeNotFoundError,
    NavidromeResponseError,
    NavidromeUnsupportedError,
    Track,
)
from streamrip.navidrome.models import (
    Coverage,
    FailureKind,
    LibraryCoverage,
    LookupStatus,
    Mode,
)

# A name that must survive as the server wrote it.
JAPANESE_TITLE = "おいしいサバイバー"
JAPANESE_ARTIST = "サンプル"


def artist(
    item_id: str,
    name: str,
    *,
    album_count: int | None = None,
    musicbrainz_id: str | None = None,
    sort_name: str | None = None,
) -> Artist:
    return Artist(
        id=item_id,
        name=name,
        album_count=album_count,
        musicbrainz_id=musicbrainz_id,
        sort_name=sort_name,
    )


def album(
    item_id: str,
    name: str,
    *,
    artist_name: str | None = None,
    artist_id: str | None = None,
    artist_ids: tuple[str, ...] = (),
    year: int | None = None,
    release_date: str | None = None,
    release_types: tuple[str, ...] = (),
    version: str | None = None,
    compilation: bool = False,
    musicbrainz_id: str | None = None,
    track_count: int | None = None,
) -> Album:
    return Album(
        id=item_id,
        name=name,
        artist=artist_name,
        artist_id=artist_id,
        artist_ids=artist_ids,
        year=year,
        release_date=release_date,
        release_types=release_types,
        version=version,
        compilation=compilation,
        musicbrainz_id=musicbrainz_id,
        track_count=track_count,
    )


def track(
    item_id: str,
    title: str,
    *,
    album_id: str = "al-1",
    disc_number: int | None = 1,
    track_number: int | None = 1,
    duration_ms: int | None = 223_000,
    isrc: tuple[str, ...] = (),
    artists: tuple[str, ...] = (),
    album_artists: tuple[str, ...] = (),
    musicbrainz_id: str | None = None,
) -> Track:
    return Track(
        id=item_id,
        title=title,
        artist=artists[0] if artists else None,
        album="An album",
        album_id=album_id,
        disc_number=disc_number,
        track_number=track_number,
        duration_ms=duration_ms,
        isrc=isrc,
        artists=artists,
        album_artists=album_artists,
        musicbrainz_id=musicbrainz_id,
    )


class StubClient:
    """A Navidrome client with recorded answers, and a request count."""

    def __init__(
        self,
        *,
        artists: list[Artist] | None = None,
        albums: dict[str, tuple[Album, list[Track]]] | None = None,
        artist_albums: dict[str, list[Album]] | None = None,
        starred: dict[str, list[dict]] | None = None,
        searches: dict[str, list[Artist]] | None = None,
        artist_error: dict[str, Exception] | None = None,
        album_error: dict[str, Exception] | None = None,
        artists_error: Exception | None = None,
        starred_error: Exception | None = None,
        search_error: Exception | None = None,
        album_listing: AlbumListing | None = None,
        albums_error: Exception | None = None,
    ):
        self._artists = artists or []
        self._albums = albums or {}
        self._artist_albums = artist_albums or {}
        self._starred = starred
        self._searches = searches or {}
        self._artist_error = artist_error or {}
        self._album_error = album_error or {}
        self._artists_error = artists_error
        self._starred_error = starred_error
        self._search_error = search_error
        self._album_listing = album_listing
        self._albums_error = albums_error
        self.calls: list[tuple[str, str]] = []
        self.in_flight = 0
        self.most_in_flight = 0

    async def artists(self) -> list[Artist]:
        self.calls.append(("getArtists", ""))
        if self._artists_error:
            raise self._artists_error
        return list(self._artists)

    async def artist(self, artist_id: str) -> tuple[Artist, list[Album]]:
        self.calls.append(("getArtist", artist_id))
        if (error := self._artist_error.get(artist_id)) is not None:
            raise error
        found = next(
            (a for a in self._artists if a.id == artist_id),
            Artist(id=artist_id, name="unnamed"),
        )
        return found, list(self._artist_albums.get(artist_id, []))

    async def album(self, album_id: str) -> tuple[Album, list[Track]]:
        self.calls.append(("getAlbum", album_id))
        if (error := self._album_error.get(album_id)) is not None:
            raise error
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            # Hand the event loop over, so a bounded gather is visible as a bound.
            await asyncio.sleep(0)
            return self._albums[album_id]
        finally:
            self.in_flight -= 1

    async def albums(self) -> AlbumListing:
        """The library's album index: by default, the releases this stub knows."""
        self.calls.append(("getAlbumList2", ""))
        if self._albums_error:
            raise self._albums_error
        if self._album_listing is not None:
            return self._album_listing
        return AlbumListing(
            albums=[entry for entry, _ in self._albums.values()], complete=True
        )

    async def starred(self) -> dict[str, list[dict]]:
        self.calls.append(("getStarred2", ""))
        if self._starred_error:
            raise self._starred_error
        return self._starred or {"artist": [], "album": [], "song": []}

    async def search(self, query: str, **_kwargs) -> dict[str, list[dict]]:
        self.calls.append(("search3", query))
        if self._search_error:
            raise self._search_error
        return {
            "artist": [
                {"id": a.id, "name": a.name, "albumCount": a.album_count}
                for a in self._searches.get(query, [])
            ],
            "album": [],
            "song": [],
        }

    def album_calls(self) -> list[str]:
        return [entity for call, entity in self.calls if call == "getAlbum"]


def one_artist_library() -> StubClient:
    """One artist, one album, two tracks."""
    return StubClient(
        artists=[artist("ar-1", "Example Artist", album_count=1)],
        artist_albums={"ar-1": [album("al-1", "Example Artist", artist_id="ar-1")]},
        albums={
            "al-1": (
                album(
                    "al-1",
                    "Example Artist",
                    artist_name="Example Artist",
                    artist_id="ar-1",
                    year=2014,
                    release_date="2014",
                    release_types=("Album",),
                ),
                [
                    track("tr-1", "Example Artist DEATH", isrc=("JPTF01217602",)),
                    track("tr-2", "Megitsune", track_number=2),
                ],
            )
        },
    )


# -- the three modes -------------------------------------------------------


async def test_every_artist_comes_with_their_albums_and_tracks():
    client = one_artist_library()
    found = await inv.all_artists(client)

    assert found.mode is Mode.ALL
    assert found.coverage is Coverage.COMPLETE
    assert found.failures == ()
    assert len(found.artists) == 1
    artist_record = found.artists[0]
    assert (artist_record.id, artist_record.name) == ("ar-1", "Example Artist")
    assert artist_record.starred is False
    assert artist_record.album_count == 1
    assert found.album_count == 1
    assert found.track_count == 2
    record = found.albums[0]
    assert record.title == "Example Artist"
    assert record.year == 2014
    assert record.release_types == ("Album",)
    assert record.artist_ids == ("ar-1",)
    assert record.tracks_read == 2
    assert record.disc_count == 1
    assert record.tracks[0].isrc == ("JPTF01217602",)
    assert found.empty is False


async def test_a_release_credited_to_two_artists_is_read_once():
    shared = album("al-1", "Shared", artist_ids=("ar-1", "ar-2"))
    client = StubClient(
        artists=[artist("ar-1", "One"), artist("ar-2", "Two")],
        artist_albums={"ar-1": [shared], "ar-2": [shared, album("al-2", "Own")]},
        albums={
            "al-1": (shared, [track("tr-1", "A")]),
            "al-2": (album("al-2", "Own"), [track("tr-2", "B")]),
        },
    )
    found = await inv.all_artists(client)

    assert sorted(client.album_calls()) == ["al-1", "al-2"]
    assert found.album_count == 2
    assert found.track_count == 2
    # Both artists keep their relationship to the shared release.
    assert [a.id for a in found.artists[0].albums] == ["al-1"]
    assert [a.id for a in found.artists[1].albums] == ["al-1", "al-2"]


async def test_a_release_listed_twice_under_one_artist_is_read_once():
    twice = album("al-1", "Twice")
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [twice, twice]},
        albums={"al-1": (twice, [track("tr-1", "A")])},
    )
    found = await inv.all_artists(client)

    assert client.album_calls() == ["al-1"]
    assert [a.id for a in found.artists[0].albums] == ["al-1"]


async def test_starred_artists_are_artists_and_nothing_else():
    client = StubClient(
        artists=[artist("ar-1", "Example Artist", album_count=1)],
        artist_albums={"ar-1": [album("al-1", "Example Artist")]},
        albums={"al-1": (album("al-1", "Example Artist"), [track("tr-1", "A")])},
        starred={
            "artist": [{"id": "ar-1", "name": "Example Artist", "albumCount": 1}],
            "album": [{"id": "al-9", "name": "Starred album"}],
            "song": [{"id": "tr-9", "title": "Starred track"}],
        },
    )
    found = await inv.starred_artists(client)

    assert found.mode is Mode.STARRED
    assert found.coverage is Coverage.COMPLETE
    assert [a.id for a in found.artists] == ["ar-1"]
    assert found.artists[0].starred is True
    assert found.starred_count == 1
    # Starred albums and tracks are not artists: said in a note, not invented.
    assert any(
        "1 starred album(s) and 1 starred track(s)" in note for note in found.notes
    )


async def test_no_starred_artists_is_an_empty_answer_not_a_failure():
    client = StubClient(starred={"artist": [], "album": [], "song": []})
    found = await inv.starred_artists(client)

    assert found.coverage is Coverage.COMPLETE
    assert found.artists == ()
    assert found.failures == ()
    assert found.empty is True


async def test_an_unsupported_starred_endpoint_fails_instead_of_emptying():
    client = StubClient(
        starred_error=NavidromeUnsupportedError(
            "Navidrome refused getStarred2 with Subsonic error 20."
        )
    )
    found = await inv.starred_artists(client)

    assert found.coverage is Coverage.FAILED
    assert found.artists == ()
    # Not the same thing as a library with no stars.
    assert found.empty is False
    assert found.failures[0].kind is FailureKind.UNSUPPORTED


async def test_an_empty_library_is_complete_and_empty():
    found = await inv.all_artists(StubClient(artists=[]))

    assert found.coverage is Coverage.COMPLETE
    assert found.empty is True


async def test_a_library_that_cannot_be_listed_is_failed_not_empty():
    client = StubClient(
        artists_error=NavidromeResponseError(
            "Navidrome answered HTTP 500 for getArtists."
        )
    )
    found = await inv.all_artists(client)

    assert found.coverage is Coverage.FAILED
    assert found.artists == ()
    assert found.empty is False
    assert found.failures[0].kind is FailureKind.LIBRARY
    assert "HTTP 500" in found.failures[0].detail


# -- what one artist and one release can cost ------------------------------


async def test_an_artist_that_fails_costs_only_itself():
    client = StubClient(
        artists=[artist("ar-1", "One"), artist("ar-2", "Two")],
        artist_albums={"ar-2": [album("al-2", "Own")]},
        artist_error={"ar-1": NavidromeResponseError("Navidrome answered HTTP 500.")},
        albums={"al-2": (album("al-2", "Own"), [track("tr-2", "B")])},
    )
    found = await inv.all_artists(client)

    assert found.coverage is Coverage.PARTIAL
    assert [a.id for a in found.artists] == ["ar-2"]
    assert found.failures[0].kind is FailureKind.ARTIST
    assert found.failures[0].entity == "ar-1"


async def test_a_release_that_fails_costs_only_itself():
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album("al-1", "Good"), album("al-2", "Bad")]},
        albums={"al-1": (album("al-1", "Good"), [track("tr-1", "A")])},
        album_error={"al-2": NavidromeResponseError("Subsonic error 70: not found")},
    )
    found = await inv.all_artists(client)

    assert found.coverage is Coverage.PARTIAL
    assert [a.id for a in found.albums] == ["al-1"]
    # The album the server said the artist has, and the one actually read.
    assert found.artists[0].album_count is None
    assert found.failures[0].kind is FailureKind.ALBUM
    assert found.failures[0].entity == "al-2"


# -- the records ----------------------------------------------------------


async def test_multi_disc_order_is_kept_and_the_disc_count_derived():
    tracks = [
        track("tr-3", "Third", disc_number=2, track_number=1),
        track("tr-1", "First", disc_number=1, track_number=1),
        track("tr-2", "Second", disc_number=1, track_number=2),
    ]
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album("al-1", "Both")]},
        albums={"al-1": (album("al-1", "Both"), tracks)},
    )
    record = (await inv.all_artists(client)).albums[0]

    # The server's order, not a re-sorted one.
    assert [t.id for t in record.tracks] == ["tr-3", "tr-1", "tr-2"]
    assert [(t.disc_number, t.track_number) for t in record.tracks] == [
        (2, 1),
        (1, 1),
        (1, 2),
    ]
    assert record.disc_count == 2


async def test_missing_optional_metadata_stays_missing():
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album("al-1", "Bare")]},
        albums={
            "al-1": (
                album("al-1", "Bare"),
                [
                    track(
                        "tr-1",
                        "Bare",
                        disc_number=None,
                        track_number=None,
                        duration_ms=None,
                        isrc=(),
                        artists=(),
                        musicbrainz_id=None,
                    )
                ],
            )
        },
    )
    record = (await inv.all_artists(client)).albums[0]

    assert record.year is None
    assert record.release_date is None
    assert record.musicbrainz_id is None
    assert record.upc is None
    assert record.musicbrainz_release_group_id is None
    assert record.track_count is None
    item = record.tracks[0]
    assert item.disc_number is None
    assert item.track_number is None
    assert item.duration_ms is None
    assert item.isrc == ()
    assert item.artists == ()
    assert item.musicbrainz_id is None
    assert record.disc_count is None


async def test_a_zero_from_the_server_is_a_value_not_a_missing_one():
    client = StubClient(
        artists=[artist("ar-0", "Zero", album_count=0)],
        artist_albums={"ar-0": []},
    )
    found = await inv.all_artists(client)

    assert found.artists[0].album_count == 0


async def test_non_latin_metadata_is_kept_as_written():
    client = StubClient(
        artists=[artist("ar-1", JAPANESE_ARTIST)],
        artist_albums={"ar-1": [album("al-1", "アルバム")]},
        albums={
            "al-1": (
                album("al-1", "アルバム"),
                [track("tr-1", JAPANESE_TITLE, artists=(JAPANESE_ARTIST,))],
            )
        },
    )
    found = await inv.all_artists(client)

    assert found.artists[0].name == JAPANESE_ARTIST
    assert found.albums[0].title == "アルバム"
    assert found.tracks[0].title == JAPANESE_TITLE
    assert found.tracks[0].artists == (JAPANESE_ARTIST,)


async def test_releases_that_share_a_title_are_not_merged():
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album("al-1", "Same"), album("al-2", "Same")]},
        albums={
            "al-1": (album("al-1", "Same", year=2014), [track("tr-1", "A")]),
            "al-2": (album("al-2", "Same", year=2019), [track("tr-2", "A")]),
        },
    )
    found = await inv.all_artists(client)

    assert found.album_count == 2
    assert found.track_count == 2


async def test_tracks_that_share_a_title_are_not_merged():
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album("al-1", "Both")]},
        albums={
            "al-1": (
                album("al-1", "Both"),
                [track("tr-1", "Intro"), track("tr-2", "Intro", track_number=2)],
            )
        },
    )
    found = await inv.all_artists(client)

    assert [t.id for t in found.tracks] == ["tr-1", "tr-2"]


async def test_nothing_from_the_raw_answer_is_kept():
    # The payloads carry cover-art ids, image URLs with share tokens, and file
    # paths: none of it may end up in a record.
    secret = "coverArt=al-TOKEN123?jwt=SECRET456"
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album("al-1", "One")]},
        albums={
            "al-1": (
                album("al-1", "One"),
                [track("tr-1", "One", album_artists=("One",))],
            )
        },
    )
    found = await inv.all_artists(client)

    assert secret not in repr(found)
    assert "coverArt" not in repr(found)
    assert "jwt" not in repr(found)


# -- manual lookups -------------------------------------------------------


def lookup_library() -> StubClient:
    return StubClient(
        artists=[
            artist("ar-1", "Example Artist", album_count=2),
            artist("ar-2", "Example Artist, Poppy", album_count=1),
            artist("ar-3", "サンプル", album_count=1),
        ],
        artist_albums={
            "ar-1": [album("al-1", "Example Artist")],
            "ar-3": [album("al-3", "アルバム")],
        },
        albums={
            "al-1": (album("al-1", "Example Artist"), [track("tr-1", "A")]),
            "al-3": (album("al-3", "アルバム"), [track("tr-3", "い")]),
        },
        searches={"Example Artist": [artist("ar-2", "Example Artist, Poppy")]},
    )


async def test_a_lookup_by_id_prefers_the_id():
    client = lookup_library()
    found = await inv.manual_artists(client, ids=("ar-1",))

    assert found.mode is Mode.ARTISTS
    assert found.lookups[0].status is LookupStatus.FOUND
    assert found.lookups[0].artist_id == "ar-1"
    assert [a.id for a in found.artists] == ["ar-1"]
    assert ("getArtists", "") not in client.calls


async def test_an_id_the_server_does_not_have_is_absent_not_a_failure():
    client = lookup_library()
    client._artist_error["ar-nope"] = NavidromeNotFoundError("Subsonic error 70")
    found = await inv.manual_artists(client, ids=("ar-nope",))

    assert found.lookups[0].status is LookupStatus.ABSENT
    assert found.artists == ()
    assert found.failures == ()
    assert found.coverage is Coverage.COMPLETE
    assert found.empty is True


async def test_a_lookup_by_name_does_not_pick_the_collaboration():
    client = lookup_library()
    found = await inv.manual_artists(client, names=("Example Artist",))

    assert found.lookups[0].status is LookupStatus.FOUND
    assert found.lookups[0].candidates[0].id == "ar-1"
    assert [a.id for a in found.artists] == ["ar-1"]
    # An exact match in the index needs no search at all.
    assert ("search3", "Example Artist") not in client.calls


# The full-width spelling is the case under test: NFKC folds it to "Example Artist".
FULL_WIDTH = "ＥＸＡＭＰＬＥ ＡＲＴＩＳＴ"  # noqa: RUF001


@pytest.mark.parametrize("asked", ["example artist", "  Example Artist  ", FULL_WIDTH])
async def test_case_width_and_spacing_do_not_make_an_artist_absent(asked):
    found = await inv.manual_artists(lookup_library(), names=(asked,))

    assert found.lookups[0].status is LookupStatus.FOUND
    assert found.artists[0].id == "ar-1"


async def test_a_non_latin_name_is_matched_exactly():
    found = await inv.manual_artists(lookup_library(), names=("サンプル",))

    assert found.lookups[0].status is LookupStatus.FOUND
    assert found.artists[0].name == "サンプル"


async def test_two_artists_of_one_name_stay_two_candidates():
    client = lookup_library()
    client._artists.append(artist("ar-4", "Example Artist", album_count=7))
    found = await inv.manual_artists(client, names=("Example Artist",))

    assert found.lookups[0].status is LookupStatus.AMBIGUOUS
    assert [c.id for c in found.lookups[0].candidates] == ["ar-1", "ar-4"]
    assert found.artists == ()
    # Ambiguity is an answer, not a failure: nothing was misread.
    assert found.coverage is Coverage.COMPLETE


async def test_a_search_finds_an_artist_the_index_does_not_list():
    client = lookup_library()
    client._artists = [a for a in client._artists if a.id != "ar-1"]
    client._searches["Example Artist"] = [
        artist("ar-1", "Example Artist", album_count=2)
    ]
    found = await inv.manual_artists(client, names=("Example Artist",))

    assert found.lookups[0].status is LookupStatus.FOUND
    assert found.artists[0].id == "ar-1"


async def test_search_results_without_an_exact_name_stay_candidates():
    client = lookup_library()
    client._artists = [a for a in client._artists if a.id != "ar-1"]
    found = await inv.manual_artists(client, names=("Example Artist",))

    assert found.lookups[0].status is LookupStatus.AMBIGUOUS
    assert [c.name for c in found.lookups[0].candidates] == ["Example Artist, Poppy"]
    assert "no exact name match" in found.lookups[0].detail


async def test_an_artist_the_library_lacks_is_absent():
    found = await inv.manual_artists(lookup_library(), names=("Heaven Pierce Her",))

    assert found.lookups[0].status is LookupStatus.ABSENT
    assert found.artists == ()
    assert found.coverage is Coverage.COMPLETE
    assert found.empty is True


async def test_absence_is_not_claimed_when_the_index_could_not_be_read():
    client = StubClient(
        artists_error=NavidromeResponseError("Navidrome answered HTTP 500."),
    )
    found = await inv.manual_artists(client, names=("Nobody",))

    assert found.lookups[0].status is LookupStatus.FAILED
    assert found.coverage is Coverage.FAILED
    assert "absence cannot be confirmed" in found.lookups[0].detail
    assert found.failures[0].kind is FailureKind.LIBRARY


async def test_a_name_lookup_survives_a_search_that_fails():
    client = lookup_library()
    client._artists = [a for a in client._artists if a.id != "ar-1"]
    client._search_error = NavidromeResponseError("Navidrome answered HTTP 502.")
    found = await inv.manual_artists(client, names=("Example Artist",))

    assert found.lookups[0].status is LookupStatus.FAILED
    assert found.coverage is Coverage.FAILED


async def test_ids_and_names_can_be_asked_for_together():
    found = await inv.manual_artists(
        lookup_library(), ids=("ar-3",), names=("Example Artist",)
    )

    assert [lookup.status for lookup in found.lookups] == [
        LookupStatus.FOUND,
        LookupStatus.FOUND,
    ]
    assert [a.id for a in found.artists] == ["ar-3", "ar-1"]
    assert found.requested == 2


# -- concurrency ----------------------------------------------------------


async def test_artist_associations_only_when_the_index_is_not_wanted():
    client = one_artist_library()
    found = await inv.all_artists(client, verify_albums=False)

    assert found.library_coverage is LibraryCoverage.ARTIST_ASSOCIATIONS
    assert ("getAlbumList2", "") not in client.calls
    assert found.orphan_albums == ()


async def test_the_album_index_reveals_releases_no_artist_files():
    orphan = album("al-orphan", "Nowhere")
    client = one_artist_library()
    client._albums["al-orphan"] = (
        orphan,
        [track("tr-3", "Lost", album_id="al-orphan")],
    )
    client._album_listing = AlbumListing(
        albums=[
            album("al-1", "Example Artist"),
            album("al-orphan", "Nowhere"),
        ],
        complete=True,
    )

    found = await inv.all_artists(client)

    assert found.library_coverage is LibraryCoverage.VERIFIED
    assert [a.id for a in found.orphan_albums] == ["al-orphan"]
    # Counted once, and its tracks with it: the library, not just the artists.
    assert found.album_count == 2
    assert found.track_count == 3
    assert any("filed under no artist" in note for note in found.notes)
    # Read once, from the index: the artist pass had no reason to read it.
    assert client.album_calls().count("al-orphan") == 1


async def test_a_release_already_read_is_not_read_again_from_the_index():
    client = one_artist_library()
    found = await inv.all_artists(client)

    assert found.library_coverage is LibraryCoverage.VERIFIED
    assert client.album_calls() == ["al-1"]
    assert found.orphan_albums == ()


async def test_an_index_that_stops_short_leaves_coverage_unverified():
    client = one_artist_library()
    client._album_listing = AlbumListing(
        albums=[album("al-1", "Example Artist")], complete=False
    )

    found = await inv.all_artists(client)

    # The artists were read; the library-wide claim was not established.
    assert found.coverage is Coverage.COMPLETE
    assert found.library_coverage is LibraryCoverage.INCOMPLETE
    assert [a.id for a in found.artists] == ["ar-1"]


async def test_an_index_that_cannot_be_read_keeps_the_artists():
    client = one_artist_library()
    client._albums_error = NavidromeResponseError(
        "Navidrome answered HTTP 500 for getAlbumList2."
    )

    found = await inv.all_artists(client)

    assert found.coverage is Coverage.PARTIAL
    assert found.library_coverage is LibraryCoverage.INCOMPLETE
    assert [a.id for a in found.artists] == ["ar-1"]
    assert found.failures[0].kind is FailureKind.LIBRARY
    assert found.failures[0].entity == "getAlbumList2"


async def test_an_orphan_whose_read_fails_leaves_coverage_unverified():
    client = one_artist_library()
    client._album_listing = AlbumListing(
        albums=[album("al-1", "Example Artist"), album("al-orphan", "Nowhere")],
        complete=True,
    )
    client._album_error["al-orphan"] = NavidromeResponseError("Subsonic error 70")

    found = await inv.all_artists(client)

    assert found.library_coverage is LibraryCoverage.INCOMPLETE
    assert found.failures[0].kind is FailureKind.ALBUM


async def test_an_album_with_fewer_tracks_than_the_server_says_is_incomplete():
    album_entry = album("al-1", "Short", track_count=2)
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [album_entry]},
        # The server says two tracks; one came back.
        albums={"al-1": (album_entry, [track("tr-1", "A")])},
    )

    found = await inv.all_artists(client)

    record = found.albums[0]
    assert record.track_count == 2
    assert record.tracks_read == 1
    assert record.tracks_incomplete is True
    assert [a.id for a in found.albums_with_missing_tracks] == ["al-1"]


async def test_an_album_without_a_track_count_is_not_called_incomplete():
    found = await inv.all_artists(one_artist_library())

    assert found.albums[0].track_count is None
    assert found.albums[0].tracks_incomplete is False
    assert found.albums_with_missing_tracks == ()


async def test_release_requests_are_bounded():
    albums = {
        f"al-{n}": (album(f"al-{n}", f"Album {n}"), [track(f"tr-{n}", "A")])
        for n in range(20)
    }
    client = StubClient(
        artists=[artist("ar-1", "One")],
        artist_albums={"ar-1": [entry for entry, _ in albums.values()]},
        albums=albums,
    )
    found = await inv.all_artists(client, album_concurrency=3)

    assert found.album_count == 20
    assert client.most_in_flight <= 3
