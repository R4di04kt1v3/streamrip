"""Matching accuracy: a deluxe edition is not a shorter copy of its album.

The case these tests reproduce is a real one, stripped of its metadata: a
provider lists "Album (Deluxe Edition)" with two bonus tracks, the library holds
both the standard album and the deluxe edition, and the comparison — comparing
the deluxe against the *standard* release, because that one was filed first, and
never asking the rest of the library about the two tracks — reported the bonus
tracks as missing.

Two independent rules are under test here:

* a candidate is chosen on its evidence and its contents, not on where it came
  in the index (``_choose_candidate``);
* a recording the chosen release does not hold is looked up across the whole
  library before it is called missing (``_look_up_elsewhere``).

Every fixture is synthetic: no library data, no provider response, no scan id.
"""

import pytest

from streamrip.navidrome import compare as cmp
from streamrip.navidrome import discover
from streamrip.navidrome import report as reports
from streamrip.navidrome.models import (
    AbsenceBasis,
    AlbumRecord,
    AlbumState,
    ArtistRecord,
    Catalog,
    Coverage,
    LibraryCoverage,
    RemoteAlbum,
    RemoteArtist,
    RemoteTrack,
    TrackRecord,
    TrackState,
)

ARTIST = "Lantern Keep"
ALBUM = "Harbour Lights"
DELUXE = f"{ALBUM} (Deluxe Edition)"
BONUS = {4: "Deep Water", 5: "Night Ferry"}


# -- builders --------------------------------------------------------------


def local_track(
    track_id: str,
    title: str,
    *,
    number: int = 1,
    duration_ms: int = 200_000,
    isrc: str | None = None,
    album_id: str = "local-album",
    artists: tuple[str, ...] = (ARTIST,),
) -> TrackRecord:
    return TrackRecord(
        id=track_id,
        title=title,
        artists=artists,
        album_artists=artists,
        album_id=album_id,
        disc_number=1,
        track_number=number,
        duration_ms=duration_ms,
        isrc=(isrc,) if isrc else (),
    )


def local_album(
    album_id: str,
    title: str,
    tracks: tuple[TrackRecord, ...],
    *,
    albumartist: str | None = ARTIST,
    year: int | None = 2002,
    version: str | None = None,
    release_types: tuple[str, ...] = ("album",),
) -> AlbumRecord:
    return AlbumRecord(
        id=album_id,
        title=title,
        albumartist=albumartist,
        artist_ids=("local-artist",),
        year=year,
        version=version,
        track_count=len(tracks),
        release_types=release_types,
        tracks=tracks,
    )


def remote_track(
    track_id: str,
    title: str,
    *,
    number: int,
    duration_ms: int = 200_000,
    isrc: str | None = None,
) -> RemoteTrack:
    return RemoteTrack(
        source="qobuz",
        id=track_id,
        album_id="remote-album",
        title=title,
        artists=(ARTIST,),
        disc_number=1,
        track_number=number,
        duration_ms=duration_ms,
        isrc=isrc,
        available=True,
    )


def remote_album(
    album_id: str,
    title: str,
    tracks: tuple[RemoteTrack, ...],
    *,
    year: int | None = 2002,
    version: str | None = None,
    upc: str | None = None,
) -> RemoteAlbum:
    return RemoteAlbum(
        source="qobuz",
        id=album_id,
        title=title,
        albumartist=ARTIST,
        artist_ids=("remote-artist",),
        year=year,
        release_types=("album",),
        version=version,
        track_count=len(tracks),
        disc_count=1,
        upc=upc,
        available=True,
        tracks=tracks,
    )


def square_track(number: int) -> tuple[str, int, str]:
    """A recording of the release: title, length and code, by track number."""
    titles = {1: "First Light", 2: "Second Wind", 3: "Third Rail", **BONUS}
    return titles[number], 200_000 + number * 1000, f"GBAAA00000{number:02d}"


def local_release(
    album_id: str, title: str, numbers: tuple[int, ...], *, artist: str = ARTIST
) -> AlbumRecord:
    return local_album(
        album_id,
        title,
        tuple(
            local_track(
                f"{album_id}-{number}",
                square_track(number)[0],
                number=number,
                duration_ms=square_track(number)[1],
                isrc=square_track(number)[2],
                album_id=album_id,
                artists=(artist,),
            )
            for number in numbers
        ),
    )


def remote_release(
    album_id: str, title: str, numbers: tuple[int, ...], **kwargs
) -> RemoteAlbum:
    return remote_album(
        album_id,
        title,
        tuple(
            remote_track(
                f"{album_id}-{number}",
                square_track(number)[0],
                number=number,
                duration_ms=square_track(number)[1],
                isrc=square_track(number)[2],
            )
            for number in numbers
        ),
        **kwargs,
    )


def library_of(albums: tuple[AlbumRecord, ...]) -> cmp.LibraryIndex:
    return cmp.LibraryIndex.build(albums, coverage=LibraryCoverage.VERIFIED)


def compare(
    remote: RemoteAlbum,
    albums: tuple[AlbumRecord, ...],
    *,
    library: cmp.LibraryIndex | None = None,
    absence_basis: AbsenceBasis = AbsenceBasis.LIBRARY,
) -> cmp.ArtistComparison:
    """One release compared against a library of one artist."""
    artist = ArtistRecord(
        id="local-artist", name=ARTIST, album_count=len(albums), albums=albums
    )
    return cmp.compare_artist(
        Catalog(
            source="qobuz",
            artist=RemoteArtist(source="qobuz", id="remote-artist", name=ARTIST),
            albums=(remote,),
            coverage=Coverage.COMPLETE,
        ),
        artist,
        absence_basis=absence_basis,
        library_coverage=LibraryCoverage.VERIFIED,
        library=library if library is not None else library_of(albums),
    )


# -- the standard album and the deluxe one beside it ------------------------


def test_the_deluxe_edition_is_compared_with_its_own_release():
    """The reported defect: the deluxe was compared with the standard album."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    deluxe = local_release("local-deluxe", DELUXE, (1, 2, 3, 4, 5))
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    # Both releases are filed under this artist, the standard one first.
    comparison = compare(remote, (standard, deluxe))
    album = comparison.albums[0]

    assert album.local is not None
    assert album.local.id == "local-deluxe"
    assert album.state is AlbumState.COMPLETE
    assert [track.state for track in album.tracks] == [TrackState.CONFIRMED] * 5
    assert comparison.missing_recordings == ()


def test_the_bonus_tracks_of_a_deluxe_edition_are_not_missing():
    """Both bonus tracks are in the library: neither may be called missing."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    deluxe = local_release("local-deluxe", DELUXE, (1, 2, 3, 4, 5))
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    album = compare(remote, (standard, deluxe)).albums[0]

    titles = {track.remote.title: track for track in album.tracks}
    assert titles[BONUS[4]].state is TrackState.CONFIRMED
    assert titles[BONUS[5]].state is TrackState.CONFIRMED
    assert "Your copy is shorter" not in album.reasons


def test_one_local_recording_answers_for_one_listing_of_it():
    """A release that lists a recording twice does not get both confirmed.

    The library holds that recording once. The one-to-one assignment gives it to
    the first listing, and the library lookup for the second must not find it
    again: a local file stands in for one remoteside recording, not for two.
    """
    tracks = (
        remote_track("remote-a", "First Light", number=1, isrc="GBAAA0000001"),
        remote_track("remote-b", "First Light", number=2, isrc="GBAAA0000001"),
    )
    remote = remote_album("remote-twice", ALBUM, tracks)
    album = local_album(
        "local-standard",
        ALBUM,
        (
            local_track(
                "local-1",
                "First Light",
                number=1,
                duration_ms=200_000,
                isrc="GBAAA0000001",
            ),
        ),
    )

    comparison = compare(remote, (album,))
    states = [track.state for track in comparison.albums[0].tracks]

    assert states.count(TrackState.CONFIRMED) == 1
    assert comparison.albums[0].state is not AlbumState.COMPLETE


def test_the_release_filed_first_does_not_win_by_being_first():
    """Candidate order is not evidence: the same choice either way round."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    deluxe = local_release("local-deluxe", DELUXE, (1, 2, 3, 4, 5))
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    first = cmp._choose_candidate(remote, (standard, deluxe))[0]
    second = cmp._choose_candidate(remote, (deluxe, standard))[0]

    assert first is not None
    assert second is not None
    assert first.id == second.id == "local-deluxe"


def test_a_candidate_with_better_evidence_wins_even_when_filed_later():
    """The exact title outranks a title that only folds to the same main part."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    deluxe = local_release("local-deluxe", DELUXE, (1, 2, 3, 4, 5))
    remote = remote_release("remote-standard", ALBUM, (1, 2, 3))

    album = compare(remote, (deluxe, standard)).albums[0]

    assert album.local is not None
    assert album.local.id == "local-standard"
    assert album.state is AlbumState.COMPLETE


# -- bonus tracks that live on another release -----------------------------


def test_a_bonus_track_on_another_release_is_not_missing():
    """A recording absent from this release can still be in the library."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    # The two bonus recordings, on a label compilation credited to nobody in
    # particular: the album-level facts could never match this release.
    compilation = local_album(
        "local-compilation",
        "Sampler 2002",
        tuple(
            local_track(
                f"local-compilation-{number}",
                square_track(number)[0],
                number=index,
                duration_ms=square_track(number)[1],
                isrc=square_track(number)[2],
                album_id="local-compilation",
                artists=(ARTIST,),
            )
            for index, number in enumerate((4, 5, 1), start=1)
        ),
        albumartist="Various Artists",
    )
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    comparison = compare(remote, (standard, compilation))
    album = comparison.albums[0]

    assert album.state is AlbumState.EQUIVALENT_EDITION
    assert comparison.missing_recordings == ()
    confirmed = {track.remote.title for track in album.tracks if track.local}
    assert BONUS[4] in confirmed
    assert BONUS[5] in confirmed
    assert any("other releases of the library" in reason for reason in album.reasons)


def test_the_library_lookup_says_where_it_found_the_recording():
    """A recording matched elsewhere keeps that evidence, for the report."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    compilation = local_album(
        "local-compilation",
        "Sampler 2002",
        (
            local_track(
                "local-compilation-4",
                BONUS[4],
                number=1,
                duration_ms=square_track(4)[1],
                isrc=square_track(4)[2],
                album_id="local-compilation",
            ),
        ),
        albumartist="Various Artists",
    )
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    album = compare(remote, (standard, compilation)).albums[0]
    found = next(track for track in album.tracks if track.remote.title == BONUS[4])

    assert found.local is not None
    assert found.local.id == "local-compilation-4"
    assert found.local.album_id == "local-compilation"
    assert any(
        item.kind == "library" and item.weight == "strong" for item in found.evidence
    )


def test_a_recording_spread_over_two_local_releases_is_counted_once():
    """Half of a release on one local album, half on another: all of it is here."""
    first_half = local_release("local-a", ALBUM, (1, 2, 3))
    second_half = local_release("local-b", "Harbour Lights, Part Two", (4, 5))
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    comparison = compare(remote, (first_half, second_half))

    assert comparison.albums[0].state is AlbumState.EQUIVALENT_EDITION
    assert comparison.missing_recordings == ()


def test_a_genuinely_missing_bonus_track_stays_missing():
    """The fix must not turn a real gap into a confirmation."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    comparison = compare(remote, (standard,))
    album = comparison.albums[0]

    assert album.state is AlbumState.ADDITIONAL_TRACKS
    missing = [
        track.remote.title
        for track in album.tracks
        if track.state is TrackState.MISSING
    ]
    assert missing == [BONUS[4], BONUS[5]]
    assert {entry.title for entry in comparison.missing_recordings} == {
        BONUS[4],
        BONUS[5],
    }


def test_an_incomplete_library_read_confirms_nothing_elsewhere():
    """Without a verified library, the release's own answer stands."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    compilation = local_album(
        "local-compilation",
        "Sampler 2002",
        tuple(
            local_track(
                f"local-compilation-{number}",
                square_track(number)[0],
                number=1,
                duration_ms=square_track(number)[1],
                isrc=square_track(number)[2],
            )
            for number in (4, 5)
        ),
        albumartist="Various Artists",
    )
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )
    untrusted = cmp.LibraryIndex.build(
        (standard, compilation), coverage=LibraryCoverage.ARTIST_ASSOCIATIONS
    )

    album = compare(
        remote,
        (standard, compilation),
        library=untrusted,
        absence_basis=AbsenceBasis.ARTIST,
    ).albums[0]

    assert untrusted.trusted is False
    assert album.state is AlbumState.ADDITIONAL_TRACKS
    assert [track.state for track in album.tracks].count(TrackState.MISSING) == 2
    assert not any(item.kind == "library" for item in album.tracks[-1].evidence)


# -- identifiers, lengths and versions -------------------------------------


def test_a_conflicting_isrc_is_not_confirmed_on_a_shared_title():
    """Same title, same artist, same length, different code: not the same track."""
    local = local_album(
        "local-standard",
        ALBUM,
        (
            local_track("local-1", "First Light", number=1, isrc="GBAAA0000001"),
            local_track("local-2", "Second Wind", number=2, isrc="GBAAA0000099"),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track("remote-2", "Second Wind", number=2, isrc="GBAAA0000002"),
        ),
    )

    album = compare(remote, (local,)).albums[0]

    assert album.tracks[0].state is TrackState.CONFIRMED
    assert album.tracks[1].state is TrackState.AMBIGUOUS
    assert album.state is AlbumState.PARTIAL_ALBUM
    assert not any(track.state is TrackState.MISSING for track in album.tracks)


def test_a_code_on_one_side_only_does_not_prevent_a_match():
    """A library that kept no ISRC still holds the recording."""
    local = local_album(
        "local-standard",
        ALBUM,
        (local_track("local-1", "First Light", number=1, duration_ms=201_000),),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track(
                "remote-1",
                "First Light",
                number=1,
                duration_ms=201_000,
                isrc="GBAAA0000001",
            ),
        ),
    )

    album = compare(remote, (local,)).albums[0]

    assert album.tracks[0].state is TrackState.CONFIRMED
    assert album.state is AlbumState.COMPLETE


def test_a_recording_kept_without_a_code_is_still_found_elsewhere():
    """Optional metadata the library did not keep must not lose the recording."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    other = local_album(
        "local-single",
        BONUS[4],
        (
            local_track(
                "local-single-1",
                BONUS[4],
                number=1,
                duration_ms=square_track(4)[1],
            ),
        ),
    )
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4), version="Deluxe Edition"
    )

    album = compare(remote, (standard, other)).albums[0]
    bonus = next(track for track in album.tracks if track.remote.title == BONUS[4])

    assert bonus.state is TrackState.CONFIRMED
    assert bonus.local is not None
    assert bonus.local.id == "local-single-1"


def test_corroborating_evidence_elsewhere_settles_a_conflicting_code():
    """A copy that carries the release's own code is the recording."""
    local = local_album(
        "local-standard",
        ALBUM,
        (local_track("local-2", "Second Wind", number=1, isrc="GBAAA0000099"),),
    )
    other = local_album(
        "local-single",
        "Second Wind",
        (local_track("local-other", "Second Wind", number=1, isrc="GBAAA0000002"),),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (remote_track("remote-2", "Second Wind", number=1, isrc="GBAAA0000002"),),
    )

    album = compare(remote, (local, other)).albums[0]

    assert album.tracks[0].state is TrackState.CONFIRMED
    assert album.tracks[0].local is not None
    assert album.tracks[0].local.id == "local-other"


@pytest.mark.parametrize(
    ("gap_ms", "confirmed"),
    [(0, True), (1_500, True), (4_000, True), (6_000, False)],
)
def test_lengths_within_the_tolerance_do_not_prevent_a_match(gap_ms, confirmed):
    """Rounding and a remaster's seconds are not another recording; a minute is."""
    local = local_album(
        "local-standard",
        ALBUM,
        (
            local_track(
                "local-1",
                "First Light",
                number=1,
                duration_ms=200_000,
                isrc="GBAAA0000001",
            ),
            local_track(
                "local-2", "Second Wind", number=2, duration_ms=202_000 + gap_ms
            ),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track("remote-2", "Second Wind", number=2, duration_ms=202_000),
        ),
    )

    track = compare(remote, (local,)).albums[0].tracks[1]

    assert (track.state is TrackState.CONFIRMED) is confirmed


def test_a_live_take_is_not_confirmed_as_the_studio_recording():
    """Not locally, and not through the library index either."""
    live = local_album(
        "local-live",
        "Live at the Harbour",
        (
            local_track(
                "local-live-1",
                "First Light (Live)",
                number=1,
                duration_ms=201_000,
                isrc="GBAAA0000001",
            ),
        ),
        release_types=("live",),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),),
    )

    comparison = compare(remote, (live,))
    album = comparison.albums[0]

    assert album.tracks[0].state is not TrackState.CONFIRMED
    assert album.state is not AlbumState.COMPLETE


def test_two_releases_with_one_title_and_no_shared_recording_are_not_chosen():
    """Equal facts, different contents: neither release is taken for this one.

    Nothing decides between them, so the pairing is refused rather than guessed,
    and the release is then judged on its recordings — which the library was read
    in full to answer.
    """
    first = local_album(
        "local-one",
        ALBUM,
        (local_track("local-one-1", "Some Other Song", number=1, isrc="GBAAA0000777"),),
    )
    second = local_album(
        "local-two",
        ALBUM,
        (
            local_track(
                "local-two-1", "Yet Another Song", number=1, isrc="GBAAA0000888"
            ),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),),
    )

    album = compare(remote, (first, second)).albums[0]

    assert album.local is None
    assert album.state is AlbumState.MISSING_ALBUM
    assert album.tracks[0].state is TrackState.MISSING


# -- what the report says about all this -----------------------------------


def test_the_report_carries_the_confirmed_release_and_no_missing_track():
    """The end of the path: the JSON a comparison writes."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    deluxe = local_release("local-deluxe", DELUXE, (1, 2, 3, 4, 5))
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    album = compare(remote, (standard, deluxe)).albums[0]
    entry = reports._album(album)

    assert entry["state"] == AlbumState.COMPLETE.value
    assert entry["local_id"] == "local-deluxe"
    assert entry["missing"] == []
    assert entry["unresolved"] == []
    assert entry["confirmed"] == 5


# -- what the release checks ask of the corrected engine --------------------


def test_the_comparison_does_not_depend_on_inventory_order():
    """The same library, filed the other way round, must give the same verdict."""
    standard = local_release("local-standard", ALBUM, (1, 2, 3))
    deluxe = local_release("local-deluxe", DELUXE, (1, 2, 3, 4, 5))
    # A second release with this title in neither edition, holding nothing of it.
    stranger = local_album(
        "local-stranger",
        ALBUM,
        (local_track("local-stranger-1", "Some Other Song", isrc="GBAAA0000777"),),
    )
    remote = remote_release(
        "remote-deluxe", DELUXE, (1, 2, 3, 4, 5), version="Deluxe Edition"
    )

    def signature(albums: tuple[AlbumRecord, ...]) -> tuple:
        album = compare(remote, albums).albums[0]
        return (
            album.state,
            album.local.id if album.local else None,
            tuple(
                (track.state, track.local.id if track.local else None)
                for track in album.tracks
            ),
        )

    forward = signature((standard, deluxe, stranger))
    backward = signature((stranger, deluxe, standard))

    assert forward == backward
    assert forward[1] == "local-deluxe"


def test_the_candidate_chosen_by_its_contents_still_confirms_every_track():
    """Overlap picks the release to compare; it never confirms a recording."""
    local = local_album(
        "local-full",
        ALBUM,
        (
            local_track("local-full-1", "First Light", number=1, isrc="GBAAA0000001"),
            local_track("local-full-2", "Second Wind", number=2, isrc="GBAAA0000002"),
            # The third recording, on this release, only as another take.
            local_track(
                "local-full-3",
                "Third Rail (Live)",
                number=3,
                duration_ms=square_track(3)[1],
                isrc="GBAAA0000003",
            ),
        ),
        release_types=("live",),
    )
    thinner = local_album(
        "local-thin",
        ALBUM,
        (local_track("local-thin-1", "First Light", number=1, isrc="GBAAA0000001"),),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track("remote-2", "Second Wind", number=2, isrc="GBAAA0000002"),
            remote_track("remote-3", "Third Rail", number=3, isrc="GBAAA0000003"),
        ),
    )

    album = compare(remote, (local, thinner)).albums[0]

    assert album.local is not None
    assert album.local.id == "local-full"
    assert [track.state for track in album.tracks] == [
        TrackState.CONFIRMED,
        TrackState.CONFIRMED,
        TrackState.AMBIGUOUS,
    ]
    assert album.tracks[2].local is None


def test_a_qualifier_naming_another_version_is_not_confirmed_globally():
    """(English Version) and (Japanese Version) are two recordings, code or not."""
    chosen = local_album(
        "local-standard",
        ALBUM,
        (local_track("local-1", "First Light", number=1, isrc="GBAAA0000001"),),
    )
    other = local_album(
        "local-single",
        "Second Wind (Japanese Version)",
        (
            local_track(
                "local-single-1",
                "Second Wind (Japanese Version)",
                duration_ms=square_track(2)[1],
                isrc="GBAAA0000002",
            ),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track(
                "remote-2",
                "Second Wind (English Version)",
                number=2,
                duration_ms=square_track(2)[1],
                isrc="GBAAA0000002",
            ),
        ),
    )

    album = compare(remote, (chosen, other)).albums[0]

    assert album.tracks[1].state is not TrackState.CONFIRMED
    assert album.tracks[1].local is None


@pytest.mark.parametrize(
    ("remote_ms", "confirmed"), [(203_500, True), (260_000, False)]
)
def test_a_shared_code_does_not_confirm_a_materially_longer_recording(
    remote_ms, confirmed
):
    """One code and two very different lengths is a conflict, not a match."""
    chosen = local_album(
        "local-standard",
        ALBUM,
        (local_track("local-1", "First Light", number=1, isrc="GBAAA0000001"),),
    )
    other = local_album(
        "local-single",
        "Second Wind",
        (
            local_track(
                "local-single-1",
                "Second Wind",
                duration_ms=202_000,
                isrc="GBAAA0000002",
            ),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track(
                "remote-2",
                "Second Wind",
                number=2,
                duration_ms=remote_ms,
                isrc="GBAAA0000002",
            ),
        ),
    )

    track = compare(remote, (chosen, other)).albums[0].tracks[1]

    assert (track.state is TrackState.CONFIRMED) is confirmed


def test_a_conflicting_code_in_the_library_makes_a_recording_ambiguous():
    """Same title, same length, another code: doubt, never a confident absence."""
    standard = local_release("local-standard", ALBUM, (1, 2))
    other = local_album(
        "local-other",
        "Third Rail",
        (
            local_track(
                "local-other-1",
                "Third Rail",
                duration_ms=square_track(3)[1],
                isrc="GBAAA0000999",
            ),
        ),
    )
    remote = remote_release("remote-standard", ALBUM, (1, 2, 3))

    comparison = compare(remote, (standard, other))
    album = comparison.albums[0]

    assert album.tracks[2].state is TrackState.AMBIGUOUS
    assert album.tracks[2].local is None
    assert album.state is AlbumState.PARTIAL_ALBUM
    assert {entry.title for entry in comparison.missing_recordings} == set()


def test_one_library_recording_answers_for_one_listing_only():
    """The album path's one-to-one rule holds for the library lookup as well."""
    standard = local_album(
        "local-standard",
        ALBUM,
        (local_track("local-standard-1", "First Light", isrc="GBAAA0000001"),),
    )
    elsewhere = local_album(
        "local-elsewhere",
        "Interlude",
        (
            local_track(
                "local-elsewhere-1",
                "Interlude",
                duration_ms=101_000,
                isrc="GBAAA0000500",
            ),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track(
                "remote-2",
                "Interlude",
                number=2,
                duration_ms=100_000,
                isrc="GBAAA0000500",
            ),
            remote_track(
                "remote-3",
                "Interlude",
                number=3,
                duration_ms=103_000,
                isrc="GBAAA0000500",
            ),
        ),
    )

    album = compare(remote, (standard, elsewhere)).albums[0]
    interludes = [track for track in album.tracks if track.remote.title == "Interlude"]

    assert sum(1 for track in interludes if track.state is TrackState.CONFIRMED) == 1


def test_a_missing_recording_is_offered_and_an_ambiguous_one_is_not():
    """What Discover may propose, straight out of the corrected comparison."""
    local = local_album(
        "local-standard",
        ALBUM,
        (
            local_track("local-1", "First Light", number=1, isrc="GBAAA0000001"),
            # Same title as the second recording, another code: ambiguous.
            local_track("local-2", "Second Wind", number=2, isrc="GBAAA0000999"),
        ),
    )
    remote = remote_album(
        "remote-standard",
        ALBUM,
        (
            remote_track("remote-1", "First Light", number=1, isrc="GBAAA0000001"),
            remote_track("remote-2", "Second Wind", number=2, isrc="GBAAA0000002"),
            remote_track("remote-3", "Third Rail", number=3, isrc="GBAAA0000003"),
        ),
    )

    comparison = compare(remote, (local,))
    album = comparison.albums[0]
    document = reports.build(
        scan_id="offline",
        started_at=0.0,
        finished_at=1.0,
        mode="artists",
        source="qobuz",
        status="complete",
        policy={},
        library_coverage=LibraryCoverage.VERIFIED.value,
        absence_basis=AbsenceBasis.LIBRARY.value,
        artists=[comparison],
        failures=(),
        notes=(),
        cache={},
        requests={},
        timings={},
        counts={},
    )
    proposed = discover.proposal(document)
    titles = {track["title"] for track in proposed["tracks"]}

    assert album.tracks[1].state is TrackState.AMBIGUOUS
    assert album.tracks[2].state is TrackState.MISSING
    assert titles == {"Third Rail"}
