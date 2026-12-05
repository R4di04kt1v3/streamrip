"""The comparison engine: states, evidence, editions, and what is never claimed.

Everything here is offline: records are built by hand and the engine is called
directly. The last section drives the `compare` command with a stub provider and
a stub library, so the CLI is covered without any network at all.
"""

import json

import pytest
from click.testing import CliRunner

from streamrip.config import set_user_defaults
from streamrip.navidrome import compare as cmp
from streamrip.navidrome.models import (
    AbsenceBasis,
    AlbumRecord,
    AlbumState,
    ArtistRecord,
    Catalog,
    Coverage,
    Failure,
    Inventory,
    LibraryCoverage,
    Lookup,
    LookupStatus,
    Mode,
    RemoteAlbum,
    RemoteArtist,
    RemoteTrack,
    TrackRecord,
    TrackState,
)
from streamrip.rip import cli as cli_module
from streamrip.rip import navidrome_cli

# -- builders --------------------------------------------------------------


def local_track(
    track_id: str,
    title: str,
    *,
    artists: tuple[str, ...] = ("Artist",),
    disc: int = 1,
    number: int = 1,
    duration_ms: int | None = 200_000,
    isrc: tuple[str, ...] = (),
) -> TrackRecord:
    return TrackRecord(
        id=track_id,
        title=title,
        artists=artists,
        album_artists=artists,
        album_id="local-album",
        disc_number=disc,
        track_number=number,
        duration_ms=duration_ms,
        isrc=isrc,
    )


def local_album(
    album_id: str,
    title: str,
    *,
    tracks: tuple[TrackRecord, ...] = (),
    albumartist: str | None = "Artist",
    artist_ids: tuple[str, ...] = ("ar-1",),
    year: int | None = 2001,
    upc: str | None = None,
    version: str | None = None,
    track_count: int | None = None,
    release_types: tuple[str, ...] = ("album",),
) -> AlbumRecord:
    return AlbumRecord(
        id=album_id,
        title=title,
        albumartist=albumartist,
        artist_ids=artist_ids,
        year=year,
        upc=upc,
        version=version,
        track_count=track_count,
        release_types=release_types,
        tracks=tracks,
    )


def local_artist(
    albums: tuple[AlbumRecord, ...] = (),
    *,
    artist_id: str = "ar-1",
    name: str = "Artist",
    sort_name: str | None = None,
) -> ArtistRecord:
    return ArtistRecord(
        id=artist_id,
        name=name,
        sort_name=sort_name,
        album_count=len(albums),
        albums=albums,
    )


def remote_track(
    track_id: str,
    title: str,
    *,
    artists: tuple[str, ...] = ("Artist",),
    disc: int | None = 1,
    number: int | None = 1,
    duration_ms: int | None = 200_000,
    isrc: str | None = None,
    available: bool | None = True,
) -> RemoteTrack:
    return RemoteTrack(
        source="qobuz",
        id=track_id,
        album_id="remote-album",
        title=title,
        artists=artists,
        disc_number=disc,
        track_number=number,
        duration_ms=duration_ms,
        isrc=isrc,
        available=available,
    )


def remote_album(
    album_id: str,
    title: str,
    *,
    tracks: tuple[RemoteTrack, ...] = (),
    albumartist: str | None = "Artist",
    artist_ids: tuple[str, ...] = ("remote-artist",),
    year: int | None = 2001,
    upc: str | None = None,
    version: str | None = None,
    track_count: int | None = None,
    release_types: tuple[str, ...] = ("album",),
    available: bool | None = True,
) -> RemoteAlbum:
    return RemoteAlbum(
        source="qobuz",
        id=album_id,
        title=title,
        albumartist=albumartist,
        artist_ids=artist_ids,
        year=year,
        upc=upc,
        version=version,
        track_count=track_count,
        release_types=release_types,
        available=available,
        tracks=tracks,
    )


def catalog(
    albums: tuple[RemoteAlbum, ...] = (),
    *,
    name: str = "Artist",
    artist_id: str = "remote-artist",
    coverage: Coverage = Coverage.COMPLETE,
    failures: tuple[Failure, ...] = (),
    notes: tuple[str, ...] = (),
) -> Catalog:
    return Catalog(
        source="qobuz",
        artist=RemoteArtist(source="qobuz", id=artist_id, name=name),
        albums=albums,
        coverage=coverage,
        failures=failures,
        notes=notes,
    )


def three_track_release(
    *, prefix: str = "r", album_id: str = "remote-album", title: str = "Album"
):
    """A three-track release: same titles, lengths and ISRCs on both sides."""
    remote_tracks = tuple(
        remote_track(
            f"{prefix}{number}",
            f"Song {number}",
            number=number,
            duration_ms=200_000 + number * 1000,
            isrc=f"USAAA00000{number:02d}",
        )
        for number in (1, 2, 3)
    )
    local_tracks = tuple(
        local_track(
            f"{prefix}l{number}",
            f"Song {number}",
            number=number,
            duration_ms=200_000 + number * 1000,
            isrc=(f"USAAA00000{number:02d}",),
        )
        for number in (1, 2, 3)
    )
    return (
        remote_album(album_id, title, tracks=remote_tracks, track_count=3),
        local_album(f"{album_id}-local", title, tracks=local_tracks, track_count=3),
    )


# -- normalization ---------------------------------------------------------


def test_width_case_and_punctuation_are_the_only_differences_ignored():
    from streamrip.navidrome import normalize

    # The full-width and curly-quote spellings are the case under test.
    assert normalize.fold("ＥＸＡＭＰＬＥ ＡＲＴＩＳＴ") == "example artist"  # noqa: RUF001
    assert normalize.fold("Don’t Stop") == normalize.fold("dont stop")  # noqa: RUF001
    assert normalize.fold("  a   b  ") == "a b"


def test_japanese_characters_are_kept_apart():
    from streamrip.navidrome import normalize

    # Daku-ten is part of the character: が is not か.
    assert normalize.fold("が") != normalize.fold("か")
    assert normalize.fold("サンプル") == "サンプル"


def test_version_qualifiers_are_read_not_deleted():
    from streamrip.navidrome import normalize

    assert normalize.recording_tags("Song (Live)") == frozenset({"live"})
    assert normalize.recording_tags("Song - Major Lazer Remix") == frozenset({"remix"})
    assert normalize.title_key("Song (Live)") == normalize.title_key("Song")


def test_edition_words_are_recognized_apart():
    from streamrip.navidrome import normalize

    assert normalize.edition("Album (Deluxe Edition)") == "Deluxe Edition"
    assert normalize.edition("Album") is None


# -- artist identity -------------------------------------------------------


def test_an_artist_is_found_by_name_only():
    local = local_artist(name="Fleetwood Mac")
    match = cmp.find_local_artist((local,), "Fleetwood Mac")

    assert match.status == "found"
    assert match.artist is local


def test_a_sort_name_is_an_alias():
    local = local_artist(name="The Beatles", sort_name="Beatles")
    match = cmp.find_local_artist((local,), "Beatles")

    assert match.status == "found"


def test_a_collaboration_pseudo_artist_is_not_the_artist():
    collaborators = local_artist(name="Example Artist, Poppy")
    match = cmp.find_local_artist((collaborators,), "Example Artist")

    assert match.status == "absent"


def test_two_artists_of_one_name_are_ambiguous():
    one = local_artist(name="Sample Artist", artist_id="ar-1")
    two = local_artist(name="Sample Artist", artist_id="ar-2")
    match = cmp.find_local_artist((one, two), "Sample Artist")

    assert match.status == "ambiguous"
    assert {artist.id for artist in match.candidates} == {"ar-1", "ar-2"}


def test_a_name_differing_only_in_case_and_width_is_found():
    local = local_artist(name="サンプル")

    assert cmp.find_local_artist((local,), "サンプル").status == "found"
    assert cmp.find_local_artist((local,), "ＮＡＮＡＨＩＲＡ").status == "absent"  # noqa: RUF001


# -- tracks: identifier and metadata evidence ------------------------------


def test_a_shared_isrc_confirms_a_track():
    remote, local = three_track_release()
    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    # Different native ids, but the same release by everything both sides say.
    assert album.state is AlbumState.COMPLETE
    assert all(track.state is TrackState.CONFIRMED for track in album.tracks)
    assert any(
        evidence.kind == "isrc" and evidence.weight == "strong"
        for track in album.tracks
        for evidence in track.evidence
    )


def test_different_isrcs_prevent_confirmation():
    remote, local = three_track_release()
    # Same titles, same lengths, other recording codes: two masters.
    local = local_album(
        "local-album",
        "Album",
        tracks=tuple(
            local_track(t.id, t.title, number=t.track_number, isrc=("GBBBB0000001",))
            for t in local.tracks
        ),
        track_count=3,
    )
    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert not album.confirmed_tracks
    assert all(track.state is TrackState.AMBIGUOUS for track in album.tracks)
    assert any(
        "different ISRCs" in evidence.detail
        for track in album.tracks
        for evidence in track.evidence
    )
    # Nothing confirmed and nothing claimed missing.
    assert (
        album.state is AlbumState.PARTIAL_ALBUM
        or album.state is AlbumState.UNCERTAIN_MATCH
    )
    assert not album.missing_tracks


def test_no_identifiers_still_confirms_on_title_artist_and_length():
    remote = remote_album(
        "r1", "Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].tracks[0].state is TrackState.CONFIRMED


def test_a_live_recording_is_not_the_studio_one():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song (Live at Brixton)"),),
        track_count=1,
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    track = comparison.albums[0].tracks[0]
    assert track.state is TrackState.AMBIGUOUS
    assert any("recording versions" in e.detail for e in track.evidence)


def test_a_remix_is_not_the_original():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song - Boys Noize Remix"),),
        track_count=1,
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].tracks[0].state is TrackState.AMBIGUOUS


def test_a_length_further_apart_than_rounding_explains_is_not_confirmed():
    remote = remote_album(
        "r1", "Album", tracks=(remote_track("rt1", "Song", duration_ms=206_000),)
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song", duration_ms=200_000),)
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    track = comparison.albums[0].tracks[0]
    assert track.state is not TrackState.CONFIRMED
    assert any("lengths" in e.detail for e in track.evidence)


@pytest.mark.parametrize(
    ("delta", "confirmed"),
    [(1_000, True), (2_400, True), (4_000, True), (6_000, False)],
)
def test_whole_second_precision_is_allowed_for(delta, confirmed):
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song", duration_ms=200_000 + delta),),
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song", duration_ms=200_000),)
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert (comparison.albums[0].tracks[0].state is TrackState.CONFIRMED) is confirmed


def test_japanese_titles_compare_without_transliteration():
    remote = remote_album(
        "r1",
        "アルバム",
        tracks=(remote_track("rt1", "おいしいサバイバー", artists=("サンプル",)),),
        albumartist="サンプル",
    )
    local = local_album(
        "l1",
        "アルバム",
        tracks=(local_track("lt1", "おいしいサバイバー", artists=("サンプル",)),),
        albumartist="サンプル",
    )
    comparison = cmp.compare_artist(
        catalog((remote,), name="サンプル"),
        local_artist((local,), name="サンプル"),
        absence_basis=AbsenceBasis.ARTIST,
    )

    assert comparison.albums[0].tracks[0].state is TrackState.CONFIRMED


def test_a_transliterated_title_is_not_the_same_recording():
    remote = remote_album(
        "r1",
        "アルバム",
        tracks=(remote_track("rt1", "Tasty Survivor", artists=("サンプル",)),),
        albumartist="サンプル",
    )
    local = local_album(
        "l1",
        "アルバム",
        tracks=(local_track("lt1", "おいしいサバイバー", artists=("サンプル",)),),
        albumartist="サンプル",
    )

    comparison = cmp.compare_artist(
        catalog((remote,), name="サンプル"),
        local_artist((local,), name="サンプル"),
        absence_basis=AbsenceBasis.ARTIST,
    )

    assert comparison.albums[0].tracks[0].state is not TrackState.CONFIRMED


# -- one-to-one assignment -------------------------------------------------


def test_one_local_track_satisfies_one_remote_track():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(
            remote_track("rt1", "Intro", duration_ms=200_000),
            remote_track("rt2", "Intro", duration_ms=200_000),
        ),
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Intro", duration_ms=200_000),)
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    states = [track.state for track in comparison.albums[0].tracks]
    assert states.count(TrackState.CONFIRMED) == 1
    assert states.count(TrackState.AMBIGUOUS) == 1


def test_the_assignment_maximises_the_number_of_confirmed_pairs():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(
            remote_track("rt1", "Song", duration_ms=200_000),
            remote_track("rt2", "Song", duration_ms=201_000),
        ),
    )
    local = local_album(
        "l1",
        "Album",
        tracks=(
            local_track("lt1", "Song", duration_ms=200_500),
            local_track("lt2", "Song", duration_ms=201_500),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert len(album.confirmed_tracks) == 2
    assert {track.local.id for track in album.confirmed_tracks} == {"lt1", "lt2"}


def test_reordered_tracks_are_matched():
    remote, local = three_track_release()
    local = local_album(
        "local-album",
        "Album",
        tracks=tuple(reversed(local.tracks)),
        track_count=3,
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert len(comparison.albums[0].confirmed_tracks) == 3


def test_multi_disc_releases_compare_by_track_not_by_position():
    remote = remote_album(
        "r1",
        "Both",
        tracks=(
            remote_track("rt1", "One", disc=1, number=1),
            remote_track("rt2", "Two", disc=2, number=1),
        ),
    )
    local = local_album(
        "l1",
        "Both",
        tracks=(
            local_track("lt1", "One", disc=1, number=1),
            local_track("lt2", "Two", disc=2, number=1),
        ),
        track_count=2,
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert len(comparison.albums[0].confirmed_tracks) == 2


def test_the_same_input_gives_the_same_result():
    remote, local = three_track_release()
    first = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )
    second = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert first == second


def test_an_exact_identifier_outranks_a_title_match():
    """Two local tracks share the title; only one carries the remote ISRC."""
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song", isrc="USAAA0000001"),),
        track_count=1,
    )
    local = local_album(
        "l1",
        "Album",
        track_count=2,
        tracks=(
            local_track("wrong", "Song", isrc=("GBBBB0000001",)),
            local_track("right", "Song", number=2, isrc=("USAAA0000001",)),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    track = comparison.albums[0].tracks[0]
    assert track.state is TrackState.CONFIRMED
    assert track.local is not None
    assert track.local.id == "right"


def test_conflicting_isrcs_are_never_a_confident_absence():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song", isrc="USAAA0000001"),),
        track_count=1,
    )
    local = local_album(
        "l1",
        "Album",
        track_count=1,
        tracks=(local_track("lt1", "Song", isrc=("GBBBB0000001",)),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.tracks[0].state is TrackState.AMBIGUOUS
    assert album.state is not AlbumState.MISSING_ALBUM
    assert comparison.missing_recordings == ()


def test_a_collaboration_release_is_not_called_missing_from_one_artist():
    """A release credited to two artists may be filed under the other one."""
    remote = remote_album(
        "r1",
        "Together",
        albumartist="Artist",
        artist_ids=("remote-artist", "other-artist"),
        tracks=(remote_track("rt1", "Song"),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist((local_album("l1", "Solo"),)),
        absence_basis=AbsenceBasis.ARTIST,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.UNCERTAIN_MATCH
    assert not album.missing_tracks
    assert any(
        "filed in the library under another one" in reason for reason in album.reasons
    )


def test_a_release_of_the_artist_alone_may_still_be_called_missing():
    remote = remote_album(
        "r1",
        "Solo",
        tracks=(remote_track("rt1", "Song"),),
        artist_ids=("remote-artist",),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist(()), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].state is AlbumState.MISSING_ALBUM


def test_missing_recordings_merge_punctuation_variants():
    first = remote_album(
        "r1",
        "One",
        tracks=(remote_track("t1", "FORBIDDEN-PIZZA!"),),
    )
    second = remote_album(
        "r2",
        "Two",
        tracks=(remote_track("t2", "Forbidden Pizza!"),),
    )

    comparison = cmp.compare_artist(
        catalog((first, second)), local_artist(()), absence_basis=AbsenceBasis.LIBRARY
    )

    assert len(comparison.missing_recordings) == 1
    assert {
        release_id for _, release_id, _ in comparison.missing_recordings[0].releases
    } == {"r1", "r2"}


def test_two_recordings_with_different_codes_are_not_one():
    first = remote_album(
        "r1", "One", tracks=(remote_track("t1", "Same Name", isrc="USAAA0000001"),)
    )
    second = remote_album(
        "r2", "Two", tracks=(remote_track("t2", "Same Name", isrc="USAAA0000002"),)
    )

    comparison = cmp.compare_artist(
        catalog((first, second)), local_artist(()), absence_basis=AbsenceBasis.LIBRARY
    )

    assert len(comparison.missing_recordings) == 2


def test_an_uninspected_release_has_no_invented_missing_tracks():
    remote = remote_album("r1", "New", tracks=(), track_count=11)

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist(()), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.MISSING_ALBUM
    assert album.tracks == ()
    assert album.tracks_inspected is False


# -- album states ---------------------------------------------------------


def test_a_release_with_the_same_id_and_tracks_is_complete():
    remote = remote_album(
        "same", "Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )
    local = local_album(
        "same", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].state is AlbumState.COMPLETE


def test_a_release_nobody_has_is_missing_when_absence_is_licensed():
    remote = remote_album(
        "r1", "New Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(
            (local_album("l1", "Other", tracks=(local_track("lt1", "Other song"),)),)
        ),
        absence_basis=AbsenceBasis.ARTIST,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.MISSING_ALBUM
    assert album.tracks[0].state is TrackState.MISSING
    assert comparison.missing_recordings[0].title == "Song"


def test_without_licensed_absence_nothing_is_called_missing():
    remote = remote_album(
        "r1", "New Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(
            (local_album("l1", "Other", tracks=(local_track("lt1", "Other"),)),)
        ),
        absence_basis=AbsenceBasis.NONE,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.UNCERTAIN_MATCH
    assert album.tracks[0].state is TrackState.UNKNOWN
    assert not album.missing_tracks
    assert not comparison.missing_recordings
    assert any("absence is not established" in note for note in comparison.notes)


def test_a_deluxe_edition_reports_only_the_additional_tracks():
    remote, local = three_track_release()
    remote = remote_album(
        remote.id,
        remote.title,
        version="Deluxe Edition",
        track_count=5,
        tracks=(
            *remote.tracks,
            remote_track("rt4", "Bonus One", number=4),
            remote_track("rt5", "Bonus Two", number=5),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.ADDITIONAL_TRACKS
    assert [track.remote.title for track in album.missing_tracks] == [
        "Bonus One",
        "Bonus Two",
    ]
    assert len(album.local_only) == 0


def test_a_regional_edition_keeps_its_local_exclusive_track():
    remote, local = three_track_release()
    local = local_album(
        "local-album",
        "Album",
        track_count=4,
        tracks=(*local.tracks, local_track("lt9", "Japan Only")),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.EQUIVALENT_EDITION
    assert [track.title for track in album.local_only] == ["Japan Only"]


def test_an_equivalent_remaster_is_an_edition_not_a_missing_album():
    remote, local = three_track_release()
    local = local_album(
        "local-album",
        "Album (2011 Remaster)",
        version="2011 Remaster",
        tracks=local.tracks,
        track_count=3,
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.EQUIVALENT_EDITION
    assert not album.missing_tracks
    assert not comparison.missing_recordings


def test_two_editions_of_one_local_release_are_not_two_recommendations():
    remote, local = three_track_release()
    standard = remote
    deluxe = remote_album(
        "r-deluxe",
        "Album",
        version="Deluxe Edition",
        track_count=4,
        tracks=(*remote.tracks, remote_track("rt4", "Bonus")),
    )

    comparison = cmp.compare_artist(
        catalog((deluxe, standard)),
        local_artist((local,)),
        absence_basis=AbsenceBasis.ARTIST,
    )

    assert len(comparison.missing_recordings) == 1
    recording = comparison.missing_recordings[0]
    assert recording.title == "Bonus"
    assert [release_id for _, release_id, _ in recording.releases] == ["r-deluxe"]
    states = [album.state for album in comparison.albums]
    assert AlbumState.ADDITIONAL_TRACKS in states


def test_a_recording_two_editions_share_is_counted_once():
    remote, local = three_track_release()
    first = remote_album(
        "r1",
        "Album",
        version="Deluxe Edition",
        track_count=4,
        tracks=(*remote.tracks, remote_track("rt4", "Bonus")),
    )
    second = remote_album(
        "r2",
        "Album",
        version="Japan Edition",
        track_count=4,
        tracks=(*remote.tracks, remote_track("rt5", "Bonus")),
    )

    comparison = cmp.compare_artist(
        catalog((second, first)),
        local_artist((local,)),
        absence_basis=AbsenceBasis.ARTIST,
    )

    assert len(comparison.missing_recordings) == 1
    assert {
        release_id for _, release_id, _ in comparison.missing_recordings[0].releases
    } == {"r1", "r2"}


def test_a_release_matched_by_upc_survives_a_different_title():
    remote = remote_album(
        "r1",
        "Rumours (2013 Reissue)",
        upc="00602527851128",
        tracks=(remote_track("rt1", "Song"),),
    )
    local = local_album(
        "l1",
        "Rumours",
        upc="00602527851128",
        tracks=(local_track("lt1", "Song"),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state in {AlbumState.COMPLETE, AlbumState.EQUIVALENT_EDITION}
    assert any(
        item.kind == "upc" and item.weight == "strong" for item in album.evidence
    )


def test_a_different_upc_is_recorded_even_when_the_tracks_agree():
    remote = remote_album(
        "r1", "Album", upc="00602527851128", tracks=(remote_track("rt1", "Song"),)
    )
    local = local_album(
        "l1", "Album", upc="00000000000000", tracks=(local_track("lt1", "Song"),)
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert any(
        item.kind == "upc" and item.weight == "conflicting" for item in album.evidence
    )
    # The tracks still confirm; the conflict is on the record, not hidden.
    assert album.tracks[0].state is TrackState.CONFIRMED


def test_the_same_title_under_another_artist_is_not_a_complete_album():
    remote = remote_album(
        "r1",
        "Greatest Hits",
        albumartist="Band A",
        tracks=(remote_track("rt1", "Song", artists=("Band A",)),),
    )
    local = local_album(
        "l1",
        "Greatest Hits",
        albumartist="Band B",
        tracks=(local_track("lt1", "Another song", artists=("Band B",)),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state not in {AlbumState.COMPLETE, AlbumState.EQUIVALENT_EDITION}
    assert not album.missing_tracks


def test_a_remote_only_artist_is_a_valid_comparison():
    remote, _ = three_track_release()
    comparison = cmp.compare_artist(
        catalog((remote,)), None, absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.local is None
    assert comparison.albums[0].state is AlbumState.MISSING_ALBUM
    assert len(comparison.missing_recordings) == 3


def test_an_unavailable_release_is_never_a_missing_album():
    remote = remote_album(
        "r1", "Gone", available=False, tracks=(remote_track("rt1", "Song"),)
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist(()), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].state is AlbumState.UNAVAILABLE
    assert not comparison.missing_recordings


def test_an_unreadable_local_track_list_is_a_scan_error():
    remote = remote_album("r1", "Album", tracks=(remote_track("rt1", "Song"),))
    local = local_album("l1", "Album", tracks=(), track_count=3)

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].state is AlbumState.SCAN_ERROR


def test_a_short_local_track_list_never_becomes_a_missing_track():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song"), remote_track("rt2", "Elsewhere")),
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=5
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    states = {track.remote.title: track.state for track in album.tracks}
    assert states["Song"] is TrackState.CONFIRMED
    assert states["Elsewhere"] is TrackState.UNKNOWN
    assert not album.missing_tracks


def test_a_short_remote_track_list_is_partial_not_complete():
    remote = remote_album(
        "r1",
        "Album",
        tracks=(remote_track("rt1", "Song"),),
        track_count=3,  # the service says three
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].state is AlbumState.PARTIAL_ALBUM
    assert any("fewer tracks" in note for note in comparison.notes)


def test_an_orphan_release_is_not_called_missing():
    remote, orphan = three_track_release()
    orphan = local_album(
        orphan.id,
        orphan.title,
        tracks=orphan.tracks,
        track_count=3,
        artist_ids=(),  # filed under no artist at all
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.ARTIST,
        orphans=(orphan,),
    )

    album = comparison.albums[0]
    assert album.state is not AlbumState.MISSING_ALBUM
    assert len(album.confirmed_tracks) == 3


def test_an_incomplete_remote_catalog_is_said_to_be_incomplete():
    remote, local = three_track_release()
    comparison = cmp.compare_artist(
        catalog((remote,), coverage=Coverage.PARTIAL),
        local_artist((local,)),
        absence_basis=AbsenceBasis.ARTIST,
    )

    assert any("not read completely" in note for note in comparison.notes)


# -- policy ----------------------------------------------------------------


def test_compilations_are_left_out_by_default():
    album = remote_album(
        "r1",
        "Best Of",
        release_types=("compilation",),
        tracks=(remote_track("t1", "S"),),
    )
    kept, dropped = cmp.apply_policy((album,), cmp.Policy())

    assert kept == ()
    assert dropped[0][0] == "r1"


def test_including_compilations_is_a_policy_choice():
    album = remote_album(
        "r1",
        "Best Of",
        release_types=("compilation",),
        tracks=(remote_track("t1", "S"),),
    )
    kept, dropped = cmp.apply_policy((album,), cmp.Policy(compilations=True))

    assert len(kept) == 1
    assert dropped == ()


def test_live_and_singles_and_eps_are_in_by_default():
    albums = (
        remote_album("r1", "Album", release_types=("album",)),
        remote_album("r2", "Single", release_types=("single",)),
        remote_album("r3", "EP", release_types=("ep",)),
        remote_album("r4", "Live at Budokan", release_types=("album",)),
    )
    kept, dropped = cmp.apply_policy(albums, cmp.Policy())

    assert {album.id for album in kept} == {"r1", "r2", "r3", "r4"}
    assert dropped == ()


def test_each_kind_can_be_left_out():
    single = remote_album("r1", "Single", release_types=("single",))
    live = remote_album("r2", "Live", release_types=("live",))

    kept, dropped = cmp.apply_policy(
        (single, live), cmp.Policy(singles=False, live=False)
    )

    assert kept == ()
    assert len(dropped) == 2


def test_an_unknown_release_type_is_kept_and_named():
    album = remote_album("r1", "Odd", release_types=("mixtape",))

    kept, dropped = cmp.apply_policy((album,), cmp.Policy())

    assert len(kept) == 1
    assert dropped == ()
    assert cmp.release_categories(album) == frozenset({"mixtape"})


def test_a_live_title_is_recognized_without_a_stated_type():
    album = remote_album("r1", "Live at Brixton", release_types=())

    assert cmp.release_categories(album) == frozenset({"live"})


def test_policy_filtering_is_reported_in_the_comparison():
    remote = remote_album(
        "r1",
        "Best Of",
        release_types=("compilation",),
        tracks=(remote_track("t1", "S"),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist(()), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums == ()
    assert comparison.filtered[0][0] == "r1"
    assert any("release policy" in note for note in comparison.notes)


# -- the command -----------------------------------------------------------


class StubProvider:
    """An upstream-shaped provider client, for the command's own wiring."""

    def __init__(self, result: Catalog):
        self._result = result
        self.closed = False
        self.calls: list[tuple[str, str]] = []

    async def login(self):
        return None

    async def close(self):
        self.closed = True

    async def search(self, media_type, query, limit):
        self.calls.append(("search", query))
        return [
            {
                "artists": {
                    "items": [
                        {"id": self._result.artist.id, "name": self._result.artist.name}
                    ]
                }
            }
        ]

    async def get_metadata(self, item_id, media_type):
        self.calls.append((media_type, item_id))
        return {
            "id": self._result.artist.id,
            "name": self._result.artist.name,
            "albums_count": len(self._result.albums),
            "albums": {"items": []},
        }


class StubNavidrome:
    def __init__(self, *_args, **_kwargs):
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        self.closed = True


def config_file(tmp_path):
    path = tmp_path / "config.toml"
    set_user_defaults(path)
    return path


def run(config, *args):
    return CliRunner().invoke(cli_module.rip, ["--config-path", str(config), *args])


def text(result, capsys) -> str:
    captured = capsys.readouterr()
    return result.output + captured.out + captured.err


def oneline(result, capsys) -> str:
    return " ".join(text(result, capsys).split())


def write_settings(config):
    """A navidrome.toml beside the config: `_settings` reads one before any request."""
    config.with_name("navidrome.toml").write_text(
        '[navidrome]\nurl = "http://127.0.0.1:4533"\nusername = "reader"\n'
    )


def wire(config, monkeypatch, *, catalog_result: Catalog, inventory: Inventory):
    write_settings(config)
    # The module reads the password from the environment, never from the file.
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", "test-password")

    async def local(_client, **_kwargs):
        return inventory

    monkeypatch.setattr(navidrome_cli, "NavidromeClient", StubNavidrome)
    monkeypatch.setattr(navidrome_cli, "manual_artists", local)
    # The whole library, as the default `--verify-library` reads it. Here it is
    # the same records, so it verifies nothing across artists — which is exactly
    # what an unverified library must do.
    monkeypatch.setattr(navidrome_cli, "all_artists", local)
    monkeypatch.setattr(
        navidrome_cli, "client_for", lambda source, config: StubProvider(catalog_result)
    )

    # The catalog the command would have read, without any request.
    async def read_catalog(*_args, **_kwargs):
        return catalog_result

    monkeypatch.setattr(navidrome_cli, "catalog_for_name", read_catalog)
    monkeypatch.setattr(navidrome_cli, "catalog_for_id", read_catalog)


def inventory_of(artist: ArtistRecord | None, *, status: str = "found", lookups=None):
    return Inventory(
        mode=Mode.ARTISTS,
        coverage=Coverage.COMPLETE,
        artists=(artist,) if artist else (),
        lookups=lookups
        if lookups is not None
        else (
            Lookup(
                LookupStatus.FOUND if artist else LookupStatus.ABSENT, query="Artist"
            ),
        ),
        library_coverage=LibraryCoverage.ARTIST_ASSOCIATIONS,
        requested=1,
    )


def test_the_command_needs_a_source_and_one_artist(tmp_path, capsys):
    config = config_file(tmp_path)

    assert run(config, "navidrome", "compare", "--artist", "X").exit_code == 2
    assert run(config, "navidrome", "compare", "--source", "qobuz").exit_code == 2
    assert (
        run(
            config,
            "navidrome",
            "compare",
            "--source",
            "qobuz",
            "--artist",
            "X",
            "--library-artist",
            "Y",
            "--library-artist-id",
            "1",
        ).exit_code
        == 2
    )
    assert "one of --library-artist" in oneline(
        run(
            config,
            "navidrome",
            "compare",
            "--source",
            "qobuz",
            "--artist",
            "X",
            "--library-artist",
            "Y",
            "--library-artist-id",
            "1",
        ),
        capsys,
    )


def test_the_command_refuses_unsupported_providers(tmp_path, capsys):
    result = run(
        config_file(tmp_path),
        "navidrome",
        "compare",
        "--source",
        "deezer",
        "--artist",
        "X",
    )

    assert result.exit_code == 2
    assert "single page" in oneline(result, capsys)


def test_the_command_compares_and_reports(tmp_path, monkeypatch, capsys):
    remote = remote_album(
        "r1", "Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote,)),
        inventory=inventory_of(local_artist((local,))),
    )

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
    )

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "Remote artist: Artist" in output
    assert "Local artist: Artist" in output
    assert "Releases compared: 1" in output
    assert "complete: 1" in output
    assert "Local absence: artist" in output
    assert "Failures: none" in output


def test_the_command_checks_the_whole_library_by_default(tmp_path, monkeypatch, capsys):
    remote = remote_album("r1", "Album", tracks=(remote_track("rt1", "Song"),))
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote,)),
        inventory=inventory_of(local_artist((local_album("l1", "Album"),))),
    )
    read = {"count": 0}
    original = navidrome_cli.all_artists

    async def counted(*args, **kwargs):
        read["count"] += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(navidrome_cli, "all_artists", counted)

    result = run(
        config, "navidrome", "compare", "--source", "qobuz", "--artist", "Artist"
    )

    assert result.exit_code == 0, text(result, capsys)
    assert read["count"] == 1


def test_the_artist_scoped_mode_reads_only_that_artist(tmp_path, monkeypatch, capsys):
    remote = remote_album("r1", "Album", tracks=(remote_track("rt1", "Song"),))
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote,)),
        inventory=inventory_of(local_artist((local_album("l1", "Album"),))),
    )
    read = {"count": 0}

    async def counted(*_args, **_kwargs):
        read["count"] += 1
        raise AssertionError("the whole library must not be read in this mode")

    monkeypatch.setattr(navidrome_cli, "all_artists", counted)

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
        "--no-verify-library",
    )

    assert result.exit_code == 0, text(result, capsys)
    assert read["count"] == 0
    assert "Local absence: artist" in oneline(result, capsys)


def test_the_command_can_check_a_release_against_the_whole_library(
    tmp_path, monkeypatch, capsys
):
    """A collaboration single, whose one track is on somebody else's album."""
    remote = remote_album(
        "r1",
        "Shared Song",
        albumartist="Artist, Other",
        artist_ids=("remote-artist", "a2"),
        tracks=(remote_track("rt1", "Shared Song"),),
        track_count=1,
    )
    theirs = local_album(
        "l9",
        "Their Album",
        albumartist="Other",
        artist_ids=("ar-2",),
        tracks=(local_track("lt9", "Shared Song"),),
        track_count=1,
    )
    whole = Inventory(
        mode=Mode.ALL,
        coverage=Coverage.COMPLETE,
        artists=(local_artist((theirs,), artist_id="ar-2", name="Other"),),
        library_coverage=LibraryCoverage.VERIFIED,
    )
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote,)),
        inventory=inventory_of(local_artist(())),
    )

    async def whole_library(*_args, **_kwargs):
        return whole

    monkeypatch.setattr(navidrome_cli, "all_artists", whole_library)

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
        "--verify-library",
    )

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "Local absence: library" in output
    assert "equivalent_edition: 1" in output
    assert "Missing recordings: 0" in output


def test_the_command_reports_a_remote_only_artist(tmp_path, monkeypatch, capsys):
    remote = remote_album(
        "r1", "Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote,)),
        inventory=inventory_of(None),
    )

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
    )

    assert result.exit_code == 0, text(result, capsys)
    output = oneline(result, capsys)
    assert "Local artist: not in the library" in output
    assert "missing_album: 1" in output
    assert "Missing recordings: 1" in output


def test_the_command_does_not_choose_an_ambiguous_library_artist(
    tmp_path, monkeypatch, capsys
):
    lookups = (
        Lookup(
            LookupStatus.AMBIGUOUS,
            query="Artist",
        ),
    )
    inventory = Inventory(
        mode=Mode.ARTISTS,
        coverage=Coverage.COMPLETE,
        lookups=lookups,
        library_coverage=LibraryCoverage.ARTIST_ASSOCIATIONS,
    )
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote_album("r1", "Album"),)),
        inventory=inventory,
    )

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
    )

    assert result.exit_code == 0, text(result, capsys)
    assert "choose one with --library-artist-id" in oneline(result, capsys)


def test_the_command_json_is_one_document(tmp_path, monkeypatch, capsys):
    remote = remote_album(
        "r1", "Album", tracks=(remote_track("rt1", "Song"),), track_count=1
    )
    local = local_album(
        "l1", "Album", tracks=(local_track("lt1", "Song"),), track_count=1
    )
    config = config_file(tmp_path)
    wire(
        config,
        monkeypatch,
        catalog_result=catalog((remote,)),
        inventory=inventory_of(local_artist((local,))),
    )

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
        "--json",
    )

    assert result.exit_code == 0, text(result, capsys)
    document = json.loads(result.output)
    assert document["schema_version"] == 1
    assert document["source"] == "qobuz"
    assert document["artist"]["name"] == "Artist"
    assert document["local_artist"]["id"] == "ar-1"
    assert document["absence_basis"] == "artist"
    assert document["totals"]["releases"] == 1
    assert document["totals"]["states"] == {"complete": 1}
    album = document["albums"][0]
    assert album["state"] == "complete"
    assert album["confirmed"] == 1
    assert album["tracks"][0]["state"] == "confirmed"
    assert album["tracks"][0]["local_id"] == "lt1"


def test_the_command_never_downloads_anything(tmp_path, monkeypatch):
    provider = StubProvider(catalog((remote_album("r1", "Album"),)))

    async def local(_client, **_kwargs):
        return inventory_of(None)

    async def read_catalog(*_args, **_kwargs):
        return catalog((remote_album("r1", "Album"),))

    monkeypatch.setattr(navidrome_cli, "NavidromeClient", StubNavidrome)
    monkeypatch.setattr(navidrome_cli, "manual_artists", local)
    monkeypatch.setattr(navidrome_cli, "all_artists", local)
    monkeypatch.setattr(navidrome_cli, "client_for", lambda source, config: provider)
    monkeypatch.setattr(navidrome_cli, "catalog_for_name", read_catalog)
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", "test-password")
    config = config_file(tmp_path)
    write_settings(config)

    result = run(
        config,
        "navidrome",
        "compare",
        "--source",
        "qobuz",
        "--artist",
        "Artist",
    )

    assert result.exit_code == 0
    # The adapter has no path to audio at all: no such method exists to call.
    assert not hasattr(provider, "get_downloadable")
    assert provider.closed is True


# -- the whole library as one scope ----------------------------------------
#
# An artist's own releases cannot answer for a release credited to several
# artists: it may be filed under another one, or sit on a compilation. This is
# the narrower question the whole library can answer.


def library(*albums: AlbumRecord) -> cmp.LibraryIndex:
    return cmp.LibraryIndex.build(albums, coverage=LibraryCoverage.VERIFIED)


def test_the_index_finds_a_recording_by_its_code():
    held = local_track("lt1", "Somebody Else's Song", isrc=("USAAA0000042",))
    index = library(local_album("la-1", "Their Album", tracks=(held,)))

    found = index.look(remote_track("rt1", "Another Title", isrc="USAAA0000042"))

    assert found.state is TrackState.CONFIRMED
    assert found.track.id == "lt1"
    assert found.evidence[0].kind == "isrc"


def test_the_index_finds_a_recording_by_title_artist_and_length():
    held = local_track("lt1", "Chocolate Adventure", artists=("Sample Artist",))
    index = library(
        local_album("la-1", "Their Album", tracks=(held,), albumartist="Other")
    )

    found = index.look(
        remote_track(
            "rt1",
            "Chocolate Adventure",
            artists=("Sample Artist",),
            duration_ms=200_500,
        )
    )

    assert found.state is TrackState.CONFIRMED
    assert found.track.id == "lt1"


def test_a_different_code_on_the_local_track_is_a_conflict_not_a_confirmation():
    held = local_track("lt1", "Song", isrc=("USAAA0000001",))
    index = library(local_album("la-1", "Their Album", tracks=(held,)))

    found = index.look(remote_track("rt1", "Song", isrc="USAAA0000002"))

    assert found.state is TrackState.AMBIGUOUS
    assert found.track is None


def test_a_version_difference_keeps_two_recordings_apart():
    held = local_track("lt1", "Song (Live)")
    index = library(local_album("la-1", "Their Album", tracks=(held,)))

    assert index.look(remote_track("rt1", "Song")).state is TrackState.MISSING


def test_a_length_far_apart_is_not_the_same_recording():
    held = local_track("lt1", "Song", duration_ms=100_000)
    index = library(local_album("la-1", "Their Album", tracks=(held,)))

    assert index.look(remote_track("rt1", "Song", duration_ms=260_000)).state is (
        TrackState.MISSING
    )


def test_another_artist_with_the_same_title_is_not_the_recording():
    held = local_track("lt1", "Song", artists=("Somebody Else",))
    index = library(local_album("la-1", "Their Album", tracks=(held,)))

    assert index.look(remote_track("rt1", "Song", artists=("Artist",))).state is (
        TrackState.MISSING
    )


def test_an_index_of_a_library_that_was_not_verified_is_not_trusted():
    assert (
        cmp.LibraryIndex.build((), coverage=LibraryCoverage.INCOMPLETE).trusted is False
    )
    assert cmp.LibraryIndex.build((), coverage=LibraryCoverage.VERIFIED).trusted is True


def test_a_release_with_a_short_track_list_makes_the_index_untrusted():
    short = AlbumRecord(id="la-1", title="Album", track_count=9, tracks=())
    index = cmp.LibraryIndex.build((short,), coverage=LibraryCoverage.VERIFIED)

    assert index.trusted is False


def test_a_collaboration_release_the_library_has_elsewhere_is_an_edition():
    """The Sample Artist case: a single credited to two artists, on their album."""
    held = local_track("lt1", "Chocolate Adventure", artists=("Sample Artist", "Other"))
    index = library(
        local_album("la-1", "Other's Album", tracks=(held,), albumartist="Other")
    )
    remote = remote_album(
        "ra-1",
        "Chocolate Adventure (feat. Sample Artist)",
        albumartist="Other, Sample Artist",
        artist_ids=("remote-artist", "a2"),
        tracks=(
            remote_track(
                "rt1", "Chocolate Adventure", artists=("Other", "Sample Artist")
            ),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist((local_album("la-9", "Ours", tracks=()),)),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    assert comparison.albums[0].state is AlbumState.EQUIVALENT_EDITION
    assert comparison.missing_recordings == ()


def test_a_collaboration_release_nowhere_in_the_library_is_missing():
    index = library(
        local_album(
            "la-1", "Their Album", tracks=(local_track("lt1", "Something Else"),)
        )
    )
    remote = remote_album(
        "ra-1",
        "Pastel Pixel",
        albumartist="Other, Sample Artist",
        artist_ids=("remote-artist", "a2"),
        tracks=(
            remote_track("rt1", "Pastel Pixel", artists=("Other", "Sample Artist")),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist((local_album("la-9", "Ours", tracks=()),)),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    assert comparison.albums[0].state is AlbumState.MISSING_ALBUM
    assert [item.title for item in comparison.missing_recordings] == ["Pastel Pixel"]


def test_a_partly_held_release_is_additional_tracks():
    held = local_track("lt1", "One", artists=("Artist",))
    index = library(local_album("la-1", "Their Album", tracks=(held,)))
    remote = remote_album(
        "ra-1",
        "Two Songs",
        artist_ids=("remote-artist", "a2"),
        albumartist="Artist, Somebody",
        tracks=(
            remote_track("rt1", "One"),
            remote_track("rt2", "Two", number=2),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.ADDITIONAL_TRACKS
    assert [item.title for item in comparison.missing_recordings] == ["Two"]


def test_without_a_trusted_library_the_same_release_stays_uncertain():
    index = cmp.LibraryIndex.build((), coverage=LibraryCoverage.INCOMPLETE)
    remote = remote_album(
        "ra-1",
        "Pastel Pixel",
        albumartist="Other, Sample Artist",
        artist_ids=("remote-artist", "a2"),
        tracks=(remote_track("rt1", "Pastel Pixel"),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.ARTIST,
        library=index,
    )

    assert comparison.albums[0].state is AlbumState.UNCERTAIN_MATCH


def test_a_release_found_elsewhere_in_the_library_is_compared_with_it():
    """A release filed under another artist is compared, not called missing."""
    other = local_album(
        "la-2",
        "Shared Album",
        albumartist="Somebody",
        artist_ids=("ar-2",),
        tracks=(local_track("lt2", "Shared Song"),),
    )
    index = library(other)
    remote = remote_album(
        "ra-1",
        "Shared Album",
        albumartist="Somebody",
        artist_ids=("ar-2",),
        tracks=(remote_track("rt1", "Shared Song"),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.COMPLETE
    assert album.local is not None
    assert album.local.id == "la-2"


def test_a_release_whose_tracks_were_not_inspected_is_not_called_missing():
    index = library()
    remote = remote_album("ra-1", "Unknown Contents", tracks=())

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.UNCERTAIN_MATCH
    assert album.tracks_inspected is False
    assert album.missing_tracks == ()


def test_one_recording_on_two_releases_is_one_missing_recording():
    index = library()
    remote = (
        remote_album(
            "ra-1", "Single", tracks=(remote_track("rt1", "Song", isrc="USAAA0000001"),)
        ),
        remote_album(
            "ra-2", "Deluxe", tracks=(remote_track("rt2", "Song", isrc="USAAA0000001"),)
        ),
    )

    comparison = cmp.compare_artist(
        catalog(remote),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    assert len(comparison.missing_recordings) == 1
    assert len(comparison.missing_recordings[0].releases) == 2


def test_the_index_is_built_from_an_inventory():
    inventory = Inventory(
        mode=Mode.ALL,
        coverage=Coverage.COMPLETE,
        artists=(
            local_artist(
                (local_album("la-1", "One", tracks=(local_track("lt1", "A"),)),)
            ),
        ),
        library_coverage=LibraryCoverage.VERIFIED,
    )

    index = cmp.LibraryIndex.from_inventory(inventory)

    assert index.tracks == 1
    assert index.trusted is True
    assert index.look(remote_track("rt1", "A")).state is TrackState.CONFIRMED


# -- owning the release, and owning its recordings -------------------------
#
# `complete` is "the library has this release"; `equivalent_edition` is "the
# library has its recordings, under something else". The difference is what a
# download decision rests on, so it is not blurred.


def test_a_release_the_library_has_is_complete():
    local = local_album(
        "la-1",
        "Album",
        tracks=(local_track("lt1", "One"), local_track("lt2", "Two", number=2)),
        track_count=2,
    )
    remote = remote_album(
        "ra-1",
        "Album",
        tracks=(
            remote_track("rt1", "One"),
            remote_track("rt2", "Two", number=2),
        ),
        track_count=2,
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].state is AlbumState.COMPLETE


def test_the_recordings_under_another_release_are_an_edition_not_the_release():
    """Every recording is there — under a release of another length and year."""
    local = local_album(
        "la-1",
        "Album",
        tracks=(local_track("lt1", "One"), local_track("lt2", "Two", number=2)),
        track_count=2,
        year=2001,
    )
    remote = remote_album(
        "ra-1",
        "Album",
        tracks=(
            remote_track("rt1", "One"),
            remote_track("rt2", "Two", number=2),
        ),
        track_count=2,
        year=2019,
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.EQUIVALENT_EDITION
    assert album.local is not None  # its recordings are the ones the library has
    assert comparison.missing_recordings == ()


def test_recordings_found_only_through_the_library_are_an_edition_too():
    held = local_track("lt1", "A Song", artists=("Artist", "Other"))
    index = cmp.LibraryIndex.build(
        (local_album("la-9", "Somebody Else's Album", tracks=(held,)),),
        coverage=LibraryCoverage.VERIFIED,
    )
    remote = remote_album(
        "ra-1",
        "A Single",
        albumartist="Artist, Other",
        artist_ids=("remote-artist", "a2"),
        tracks=(remote_track("rt1", "A Song", artists=("Artist", "Other")),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    album = comparison.albums[0]
    assert album.state is AlbumState.EQUIVALENT_EDITION
    assert album.local is None  # the library does not have this release
    assert comparison.missing_recordings == ()


def test_a_release_whose_recordings_the_service_will_not_serve_is_not_complete():
    """Region-locked and not in the library is not owned.

    The library-wide path counted the recording as unavailable but not as
    unsettled, so a release whose every track was region-locked and none of
    which the library had came out settled on zero confirmations.
    """
    index = library(
        local_album("la-1", "Another Album", tracks=(local_track("lt1", "Else"),))
    )
    remote = remote_album(
        "ra-1",
        "Album",
        track_count=2,
        tracks=(
            remote_track("rt1", "One", available=False),
            remote_track("rt2", "Two", number=2, available=False),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    assert comparison.albums[0].state is AlbumState.UNCERTAIN_MATCH


def test_a_recording_the_service_will_not_serve_is_present_if_the_library_has_it():
    """The two paths must read one pair the same way.

    The library-wide path skipped every region-locked recording before asking
    the index, so a release the library owns in full was reported as a partially
    owned one; the album path confirmed the same pair.
    """
    held = local_track("lt1", "One")
    index = library(local_album("la-1", "Their Album", tracks=(held,)))
    remote = remote_album(
        "ra-1",
        "Their Album",
        track_count=1,
        tracks=(remote_track("rt1", "One", available=False),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist((local_album("la-1", "Their Album", tracks=(held,)),)),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    assert comparison.albums[0].tracks[0].state is TrackState.CONFIRMED
    assert comparison.albums[0].state is AlbumState.COMPLETE
    assert comparison.missing_recordings == ()


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("Song (English Version)", "Song (Japanese Version)"),
        ("Song (Part 1)", "Song (Part 2)"),
        ("Song (Album Version)", "Song (Single Version)"),
        ("Song (Orchestral Version)", "Song (Piano Version)"),
    ],
)
def test_two_qualifiers_of_one_title_are_two_recordings(theirs, ours):
    """A qualifier streamrip has no word for is still a qualifier.

    `title_key` leaves bracketed parts out, so these pairs were one recording on
    a folded main title, the same artist and lengths within two seconds.
    """
    remote = remote_album(
        "ra-1",
        "Album",
        track_count=1,
        tracks=(remote_track("rt1", theirs, duration_ms=200_000),),
    )
    local = local_album(
        "la-1",
        "Album",
        track_count=1,
        tracks=(local_track("lt1", ours, duration_ms=200_500),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    # Not confirmed, and not silently called missing either: a local recording
    # that could be this one was weighed and could not be settled.
    assert comparison.albums[0].tracks[0].state is TrackState.AMBIGUOUS


def test_one_qualifier_on_one_side_is_not_a_clash():
    """ "Song (Live)" against "Song" may be one recording with a tag missing."""
    remote = remote_album(
        "ra-1",
        "Album",
        track_count=1,
        tracks=(remote_track("rt1", "Song (Album Version)", duration_ms=200_000),),
    )
    local = local_album(
        "la-1",
        "Album",
        track_count=1,
        tracks=(local_track("lt1", "Song", duration_ms=200_000),),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)), local_artist((local,)), absence_basis=AbsenceBasis.ARTIST
    )

    assert comparison.albums[0].tracks[0].state is TrackState.CONFIRMED


def test_one_library_recording_does_not_answer_for_two_recordings():
    """Two remote recordings, one local file: it may be evidence for one.

    The set of local ids that could be claimed again was filled with the ids
    themselves, so once a recording had been matched by *any* coded track, every
    later track could match it again — whatever code it carried.
    """
    held = local_track("lt1", "Song")  # no ISRC of its own
    index = library(local_album("la-1", "Their Album", tracks=(held,)))
    remote = remote_album(
        "ra-1",
        "Two Songs",
        track_count=2,
        tracks=(
            remote_track("rt1", "Song", isrc="USAAA0000001"),
            remote_track("rt2", "Song", number=2, isrc="USAAA0000002"),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    confirmed = [
        track
        for track in comparison.albums[0].tracks
        if track.state is TrackState.CONFIRMED
    ]
    assert len(confirmed) == 1


def test_two_listings_of_one_recording_do_share_their_local_file():
    """The other way: the same code twice *is* one recording listed twice."""
    held = local_track("lt1", "Song")
    index = library(local_album("la-1", "Their Album", tracks=(held,)))
    remote = remote_album(
        "ra-1",
        "Two Songs",
        track_count=2,
        tracks=(
            remote_track("rt1", "Song", isrc="USAAA0000001"),
            remote_track("rt2", "Song", number=2, isrc="USAAA0000001"),
        ),
    )

    comparison = cmp.compare_artist(
        catalog((remote,)),
        local_artist(()),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index,
    )

    states = [track.state for track in comparison.albums[0].tracks]
    assert states == [TrackState.CONFIRMED, TrackState.CONFIRMED]
