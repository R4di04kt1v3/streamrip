"""Which artist a release belongs to: the catalog's word, and the release's.

A provider's artist catalog is a list of releases it associates with an artist,
and that association is not always supported by the release itself. This module
tests the rule that weighs the two — identifiers first, credits only when no
identifier was stated — and everything that follows from it: a release whose own
metadata contradicts its catalog is reported as needing review rather than as
missing, is never proposed for download (whole, per recording or in bulk), and
cannot be smuggled in by a selection written before the rule existed.

Every fixture is synthetic: invented artists, invented identifiers, invented
codes. Nothing here is library data, and nothing is fetched.
"""

import asyncio
from pathlib import Path

from streamrip.navidrome import compare as cmp
from streamrip.navidrome import discover
from streamrip.navidrome import download as dl
from streamrip.navidrome import report as reports
from streamrip.navidrome import selection as selections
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
)

SOURCE = "qobuz"
SCAN = "20260101T000000Z-aaaaaa"
PLAN = "20260201T000000Z-bbbbbb"

ARTIST = "Lantern Keep"
ARTIST_ID = "artist-1"
OTHER = "Harbour Lights"
OTHER_ID = "artist-2"
GUEST = "Nine Bells"
GUEST_ID = "artist-3"


# -- builders --------------------------------------------------------------


def remote_track(
    track_id: str,
    title: str,
    *,
    artists=(ARTIST,),
    artist_ids=(),
    number: int = 1,
    duration_ms: int = 200_000,
    isrc: str | None = None,
) -> RemoteTrack:
    return RemoteTrack(
        source=SOURCE,
        id=track_id,
        album_id="remote-album",
        title=title,
        artists=artists,
        artist_ids=tuple(artist_ids),
        disc_number=1,
        track_number=number,
        duration_ms=duration_ms,
        isrc=isrc,
    )


def remote_album(
    album_id: str = "remote-album",
    title: str = "Their Album",
    *,
    albumartist: str = ARTIST,
    artist_ids=(ARTIST_ID,),
    tracks=None,
    compilation: bool | None = None,
) -> RemoteAlbum:
    return RemoteAlbum(
        source=SOURCE,
        id=album_id,
        title=title,
        albumartist=albumartist,
        artist_ids=tarist(artist_ids),
        year=2024,
        release_types=("album",),
        track_count=1 if tracks is None else len(tracks),
        compilation=compilation,
        tracks=(
            # The recordings of a release are credited to its album artist unless
            # the fixture says otherwise: an unrelated release is not secretly
            # this artist's recording.
            (remote_track(f"{album_id}-t1", title, artists=(albumartist or ARTIST,)),)
            if tracks is None
            else tuple(tracks)
        ),
    )


def tarist(values) -> tuple[str, ...]:
    """The identifiers, however the fixture wrote them."""
    return tuple(values)


def local_track(track_id: str, title: str, *, artists=(ARTIST,)) -> TrackRecord:
    return TrackRecord(
        id=track_id,
        title=title,
        artists=artists,
        album_artists=artists,
        album_id="local-album",
        disc_number=1,
        track_number=1,
        duration_ms=200_000,
        isrc=(),
    )


def a_library(*tracks) -> cmp.LibraryIndex:
    """A verified library holding these recordings, and nothing else."""
    if not tracks:
        return cmp.LibraryIndex.build((), coverage=LibraryCoverage.VERIFIED)
    held = AlbumRecord(
        id="local-album",
        title="Their Album",
        albumartist=ARTIST,
        artist_ids=(ARTIST_ID,),
        year=2024,
        track_count=len(tracks),
        tracks=tuple(tracks),
    )
    return cmp.LibraryIndex.build((held,), coverage=LibraryCoverage.VERIFIED)


def a_catalog(*albums, artist_id: str = ARTIST_ID, name: str = ARTIST) -> Catalog:
    return Catalog(
        source=SOURCE,
        artist=RemoteArtist(source=SOURCE, id=artist_id, name=name),
        albums=tuple(albums),
        coverage=Coverage.COMPLETE,
    )


def a_local_artist(*albums) -> ArtistRecord:
    return ArtistRecord(
        id="local-1",
        name=ARTIST,
        album_count=len(albums),
        albums=tuple(albums),
    )


def compared(*albums, artist_id: str = ARTIST_ID, name: str = ARTIST, index=None):
    return cmp.compare_artist(
        a_catalog(*albums, artist_id=artist_id, name=name),
        a_local_artist(),
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index if index is not None else a_library(),
    )


def a_report(*albums, association: str | None = None) -> dict:
    """One stored comparison of one artist, as a scan writes it."""
    entries = []
    for album in albums:
        album_id = str(album.get("id") or "")
        entries.append(
            {
                "state": album.get("state") or "missing_album",
                "id": album_id,
                "title": album.get("title") or "Their Album",
                "release_types": ["album"],
                "year": 2024,
                "edition": None,
                "upc": None,
                "available": True,
                "image": None,
                "local_id": None,
                "tracks_inspected": True,
                "same_local_album_as": None,
                "confirmed": 0,
                "missing": [
                    str(track["id"])
                    for track in album.get("tracks") or ()
                    if track.get("id")
                ],
                "unresolved": [],
                "local_only": [],
                "reasons": [],
                "association": album.get("association", association or ""),
                "evidence": [],
                "tracks": [
                    {
                        "id": str(track["id"]),
                        "title": track.get("title"),
                        "state": "missing",
                        "local_id": None,
                        "disc_number": 1,
                        "track_number": 1,
                        "isrc": track.get("isrc"),
                        "artists": list(track.get("artists") or ()),
                        "duration_ms": track.get("duration_ms"),
                        "available": True,
                        "duration_delta_ms": None,
                        "evidence": [],
                    }
                    for track in album.get("tracks") or ()
                    if track.get("id")
                ],
            }
        )
    return {
        "schema_version": reports.SCHEMA_VERSION,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "mode": "artists",
        "source": SOURCE,
        "status": "complete",
        "policy": {},
        "coverage": {"library": "verified", "absence_basis": "library", "remote": {}},
        "counts": {},
        "cache": {},
        "requests": {},
        "timings": {},
        "notes": [],
        "failures": [],
        "artists": [
            {
                "remote": {
                    "id": ARTIST_ID,
                    "name": ARTIST,
                    "album_count": len(entries),
                },
                "local": {"id": "local-1", "name": ARTIST},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {},
                "missing_recordings": [],
                "albums": entries,
            }
        ],
    }


def album_dict(album: RemoteAlbum, state: str = "missing_album", **extra) -> dict:
    """The report's own shape for one release, made from the fixture."""
    entry = {
        "state": state,
        "id": album.id,
        "title": album.title,
        "release_types": ["album"],
        "year": 2024,
        "edition": None,
        "upc": None,
        "available": True,
        "image": None,
        "local_id": None,
        "tracks_inspected": True,
        "same_local_album_as": None,
        "confirmed": 0,
        "missing": [track.id for track in album.tracks],
        "unresolved": [],
        "local_only": [],
        "reasons": [],
        "association": "",
        "evidence": [],
        "tracks": [
            {
                "id": track.id,
                "title": track.title,
                "state": "missing",
                "local_id": None,
                "disc_number": 1,
                "track_number": 1,
                "isrc": track.isrc,
                "artists": list(track.artists),
                "duration_ms": track.duration_ms,
                "available": True,
                "duration_delta_ms": None,
                "evidence": [],
            }
            for track in album.tracks
        ],
    }
    entry.update(extra)
    return entry


# -- the rule --------------------------------------------------------------


def test_a_release_of_the_artist_alone_is_confirmed_by_its_identifier():
    found = cmp.association(remote_album(), artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.CONFIRMED_ASSOCIATION
    assert "names this artist" in found.evidence[0].detail


def test_a_multi_artist_release_is_confirmed_when_it_states_the_artist():
    album = remote_album(
        albumartist=f"{ARTIST}, {OTHER}", artist_ids=(ARTIST_ID, OTHER_ID)
    )

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.CONFIRMED_ASSOCIATION


def test_a_featured_artist_participates_without_owning_the_release():
    """A track-level contribution is participation, and that is an association."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(
            remote_track("t1", "One", artists=(OTHER,)),
            remote_track("t2", "Two", artists=(OTHER, GUEST), number=2),
        ),
    )

    found = cmp.association(album, artist_id=GUEST_ID, names=(GUEST,))

    # The album belongs to somebody else — its identifier says so, and that is
    # not a claim about who appears on it.
    assert found.state == cmp.PARTICIPATING_ASSOCIATION
    assert "a recording of the release credits this artist" in found.evidence[0].detail


def test_a_recording_identifier_establishes_participation_over_the_album_artist():
    """Native identifiers, at recording level: the strongest participation."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(
            remote_track("t1", "One", artists=(OTHER,)),
            remote_track(
                "t2",
                "Two",
                artists=(GUEST,),
                artist_ids=(GUEST_ID,),
                number=2,
            ),
        ),
    )

    found = cmp.association(album, artist_id=GUEST_ID, names=(GUEST,))

    assert found.state == cmp.PARTICIPATING_ASSOCIATION
    assert "names this artist" in found.evidence[0].detail


def test_a_recording_whose_identifier_contradicts_its_credit_is_reviewed():
    """The same-name case, one level down: a credit and an identifier disagree."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(
            remote_track(
                "t1",
                "One",
                artists=(GUEST,),
                artist_ids=(OTHER_ID,),
            ),
        ),
    )

    found = cmp.association(album, artist_id=GUEST_ID, names=(GUEST,))

    assert found.state == cmp.CONFLICTING_ASSOCIATION
    assert "not settled" in found.evidence[0].detail


def test_a_compilation_crediting_the_artist_on_a_recording_is_confirmed():
    album = remote_album(
        albumartist="Various Artists",
        artist_ids=("various",),
        compilation=True,
        tracks=(remote_track("t1", "One", artists=(ARTIST,)),),
    )

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    # The compilation is not the artist's — its identifiers name "Various
    # Artists" — and the recording that credits the artist is participation.
    assert found.state == cmp.PARTICIPATING_ASSOCIATION


def test_a_compilation_without_identifiers_is_confirmed_by_the_recording():
    album = remote_album(
        albumartist="Various Artists",
        artist_ids=(),
        compilation=True,
        tracks=(remote_track("t1", "One", artists=(ARTIST,)),),
    )

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.PARTICIPATING_ASSOCIATION


def test_a_release_credited_to_an_unrelated_artist_is_conflicting():
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.CONFLICTING_ASSOCIATION
    assert OTHER_ID in found.evidence[0].detail


def test_the_same_name_with_another_identifier_is_conflicting():
    """Two artists of one name: the identifier is what decides."""
    album = remote_album(albumartist=ARTIST, artist_ids=(OTHER_ID,))

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.CONFLICTING_ASSOCIATION
    assert "carries this artist's name" in found.evidence[0].detail


def test_an_alias_counts_as_a_name_of_the_artist():
    album = remote_album(
        albumartist="The Lanterns",
        artist_ids=(),
        tracks=(remote_track("t1", "One", artists=("The Lanterns",)),),
    )

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST, "The Lanterns"))

    assert found.state == cmp.CONFIRMED_ASSOCIATION


def test_a_release_that_states_nothing_is_insufficient_evidence():
    album = remote_album(albumartist=None, artist_ids=(), tracks=())

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.INSUFFICIENT_ASSOCIATION


def test_missing_track_credits_alone_are_not_a_wrong_association():
    """Names on the release, silence on the recordings: not enough to decide."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(),
        tracks=(remote_track("t1", "One", artists=()),),
    )

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.INSUFFICIENT_ASSOCIATION


def test_identical_titles_and_lengths_are_not_evidence_about_who_made_them():
    """Two releases with one title and one length, credited to two artists."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(
            remote_track("t1", "Their Album", artists=(OTHER,), duration_ms=200_000),
        ),
    )

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    # The track credits the other artist, the title and length match nothing
    # here: the association is conflicting, and no inference is made about the
    # audio from a title and a length.
    assert found.state == cmp.CONFLICTING_ASSOCIATION


# -- what the comparison does with it --------------------------------------


def test_a_conflicting_release_is_not_reported_as_missing():
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))

    comparison = compared(album)

    entry = comparison.albums[0]
    assert entry.state is AlbumState.UNCERTAIN_MATCH
    assert entry.association == cmp.CONFLICTING_ASSOCIATION
    assert any("association is unverified" in reason for reason in entry.reasons)
    # The catalog's membership is not revised: the release is still listed.
    assert entry.remote.id == album.id
    assert entry.remote.artist_ids == (OTHER_ID,)


def test_a_release_whose_recordings_are_here_keeps_its_verdict():
    """Presence is a fact of its own, and a wrong association does not undo it."""
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    index = a_library(local_track("lt1", "Their Album", artists=(OTHER,)))

    comparison = compared(album, index=index)

    entry = comparison.albums[0]
    assert entry.state in {AlbumState.COMPLETE, AlbumState.EQUIVALENT_EDITION}
    assert entry.association == cmp.CONFLICTING_ASSOCIATION
    assert any("association is unverified" in reason for reason in entry.reasons)


def test_a_confirmed_association_leaves_the_release_as_it_was():
    album = remote_album()

    entry = compared(album).albums[0]

    assert entry.state is AlbumState.MISSING_ALBUM
    assert entry.association == cmp.CONFIRMED_ASSOCIATION


def test_an_insufficient_association_changes_nothing():
    """Silence about who made it is not a verdict about who made it."""
    album = remote_album(albumartist=None, artist_ids=(), tracks=())

    entry = compared(album).albums[0]

    assert entry.association == cmp.INSUFFICIENT_ASSOCIATION
    # It is unsettled for its own reason (no tracks were read), and no word
    # about an association was added: the verdict is what it was.
    assert entry.state is AlbumState.UNCERTAIN_MATCH
    assert not any("association" in reason for reason in entry.reasons)


def test_the_report_records_what_the_association_rested_on():
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    comparison = compared(album)

    document = reports.build(
        scan_id=SCAN,
        started_at=0.0,
        finished_at=1.0,
        mode="artists",
        source=SOURCE,
        status="complete",
        policy={},
        library_coverage="verified",
        absence_basis="library",
        artists=[comparison],
        failures=(),
        notes=(),
        cache={},
        requests={},
        timings={},
        counts={},
    )

    entry = document["artists"][0]["albums"][0]
    assert entry["association"] == cmp.CONFLICTING_ASSOCIATION
    assert any(
        "identifier is another artist's" in item["detail"] for item in entry["evidence"]
    )


# -- nothing offers it ------------------------------------------------------


def test_neither_the_release_nor_its_recordings_are_offered():
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(remote_track("t1", "One", artists=(OTHER,)),),
    )
    document = a_report(
        album_dict(album, state="missing_album", association="conflicting")
    )

    view = selections.view(document)
    offer = view.offers[0]

    assert offer.eligible is False
    assert offer.tracks == ()
    assert "association" in offer.reason or "credits do not support" in offer.reason


def test_a_legitimate_collaboration_is_still_offered():
    album = remote_album(
        albumartist=f"{ARTIST}, {OTHER}",
        artist_ids=(ARTIST_ID, OTHER_ID),
        tracks=(remote_track("t1", "One", artists=(ARTIST, OTHER)),),
    )
    document = a_report(
        album_dict(album, state="missing_album", association="confirmed")
    )

    offer = selections.view(document).offers[0]

    assert offer.eligible is True


def test_discover_never_offers_a_release_whose_association_is_unverified():
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(remote_track("t1", "One", artists=(OTHER,)),),
    )
    entry = album_dict(album, state="missing_album", association="conflicting")
    document = a_report(entry)

    release = discover.discography(document)["releases"][0]

    assert release["association"] == "conflicting"
    assert release["eligible"] is False
    assert release["ready"] is False
    assert [track["eligible"] for track in release["tracks"]] == [False]


# -- a plan written before the rule does not get past the check ------------


def a_plan(album_id: str = "remote-album", *, tracks=()) -> dict:
    return {
        "schema_version": 1,
        "selection_id": PLAN,
        "scan_id": SCAN,
        "created_at": "2026-02-01T00:00:00Z",
        "source": SOURCE,
        "provenance": {
            "origin": "scan report",
            "command": "navidrome select",
            "interactive": False,
            "note": "proposed actions, not proof",
        },
        "releases": [
            {
                "source": SOURCE,
                "album_id": album_id,
                "title": "Their Album",
                "state": "missing_album",
            }
        ],
        "tracks": list(tracks),
        "totals": {"releases": 1, "tracks": len(tracks)},
        "notes": [],
    }


def test_a_bulk_proposal_leaves_a_conflicting_release_out():
    """`Download all missing` counts what it may fetch, and this is not it."""
    conflicting = album_dict(
        remote_album(album_id="conflict"),
        state="missing_album",
        association="conflicting",
    )
    missing = album_dict(remote_album(album_id="plain"), state="missing_album")
    document = a_report(conflicting, missing)

    view = discover.discography(document)
    totals = view["proposal"]["totals"]

    assert totals["releases"] == 1
    assert [release["id"] for release in view["releases"] if release["eligible"]] == [
        "plain"
    ]


def test_a_plan_against_a_report_that_records_the_conflict_is_refused():
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    document = a_report(
        album_dict(album, state="missing_album", association="conflicting")
    )

    validation = dl.validate(a_plan(), document)

    assert any("credits do not support" in problem for problem in validation.problems)
    assert validation.targets == ()


def test_a_plan_whose_recordings_belong_to_a_conflicting_release_is_refused():
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    entry = album_dict(album, state="partial_album", association="conflicting")
    document = a_report(entry)

    validation = dl.validate(
        a_plan(
            tracks=(
                {
                    "source": SOURCE,
                    "track_id": "remote-album-t1",
                    "album_id": "remote-album",
                    "title": "One",
                    "album_title": "Their Album",
                    "state": "missing",
                },
            )
        ),
        document,
    )

    assert any(
        "own credits do not support that" in problem for problem in validation.problems
    )


def test_an_older_report_is_caught_when_the_release_is_read_again(monkeypatch):
    """The report predates the rule; the service's answer does not."""
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    # A report written before associations were recorded: one stored entry.
    document = a_report(album_dict(album))

    validation = dl.validate(a_plan(), document)
    assert validation.problems == ()
    target = validation.targets[0]
    assert target.artist_id == ARTIST_ID

    async def read_album(client, source, album_id):
        return album

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=a_library(),
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 1, "verified": True},
        )
    )

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert check.cause == "association_conflict"
    assert "credits do not support" in check.detail


def test_a_recording_independently_here_is_still_reported_as_present(monkeypatch):
    """A wrong association does not override what the library verifiably has."""
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    document = a_report(album_dict(album))
    validation = dl.validate(a_plan(), document)
    index = a_library(local_track("lt1", "Their Album", artists=(OTHER,)))

    async def read_album(client, source, album_id):
        return album

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=index,
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 1, "verified": True},
        )
    )

    check = prepared.checks[0]
    assert check.state == dl.ALREADY_PRESENT
    assert check.present == ("remote-album-t1",)


# -- a recording chosen on its own, from a report that predates the rule -----


def a_track_validation(
    album: RemoteAlbum,
    *,
    tracks=("remote-album-t1",),
    artist_id: str = ARTIST_ID,
    artist_name: str = ARTIST,
):
    """A plan of recordings, against a report written before associations."""
    document = a_report(album_dict(album, state="partial_album"))
    document["artists"][0]["remote"] = {
        "id": artist_id,
        "name": artist_name,
        "album_count": 1,
    }
    plan = a_plan(tracks=())
    plan["releases"] = []
    plan["tracks"] = [
        {
            "source": SOURCE,
            "track_id": track_id,
            "album_id": album.id,
            "title": "One",
            "album_title": album.title,
            "state": "missing",
        }
        for track_id in tracks
    ]
    plan["totals"] = {"releases": 0, "tracks": len(tracks)}
    validation = dl.validate(plan, document)
    assert validation.problems == (), validation.problems
    return validation


async def a_check(
    validation, album, *, monkeypatch, index=None, reads=None, failing=False
):
    """Run the check, counting the reads of the parent release."""

    async def read_album(client, source, album_id):
        if reads is not None:
            reads.append(album_id)
        if failing:
            raise dl.CatalogError("the service timed out")
        return album

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    return await dl.revalidate(
        validation,
        index=index if index is not None else a_library(),
        client=object(),
        provider=True,
        destination=Path("/tmp/nowhere"),
        quality={"qobuz": 27},
        inventory={"releases": 1, "tracks": 1, "verified": True},
    )


def test_a_recording_of_a_conflicting_release_is_refused(monkeypatch):
    """The report predates associations; its parent release does not."""
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    validation = a_track_validation(album)

    async def read_album(client, source, album_id):
        return album

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=a_library(),
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 1, "verified": True},
        )
    )

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert check.cause == "association_conflict"
    assert prepared.ready == ()


def test_one_read_of_a_release_for_every_recording_of_it(monkeypatch):
    """Ten recordings of one release are one question about that release."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=tuple(
            remote_track(
                f"remote-album-t{number}", "One", artists=(OTHER,), number=number
            )
            for number in range(1, 4)
        ),
    )
    validation = a_track_validation(
        album, tracks=tuple(track.id for track in album.tracks)
    )
    reads: list[str] = []

    async def read_album(client, source, album_id):
        reads.append(album_id)
        return album

    async def read_track(client, source, track_id):
        return next(track for track in album.tracks if track.id == track_id)

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=a_library(),
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 3, "verified": True},
        )
    )

    assert reads == [album.id]
    assert [check.state for check in prepared.checks] == [dl.UNCERTAIN] * 3


def test_a_recording_of_a_legitimate_appearance_is_left_alone(monkeypatch):
    """A featured appearance is not a reason to refuse its recordings."""
    album = remote_album(
        albumartist=OTHER,
        artist_ids=(OTHER_ID,),
        tracks=(remote_track("remote-album-t1", "One", artists=(OTHER, GUEST)),),
    )
    validation = a_track_validation(album, artist_id=GUEST_ID, artist_name=GUEST)

    async def read_album(client, source, album_id):
        return album

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=a_library(),
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 1, "verified": True},
        )
    )

    assert prepared.checks[0].ready is True


def test_a_recording_the_library_has_is_present_even_under_a_bad_association(
    monkeypatch,
):
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    validation = a_track_validation(album)
    index = a_library(local_track("lt1", "Their Album", artists=(OTHER,)))

    async def read_album(client, source, album_id):
        return album

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=index,
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 1, "verified": True},
        )
    )

    check = prepared.checks[0]
    assert check.state == dl.ALREADY_PRESENT
    assert check.cause == "association_conflict"


def test_a_release_that_could_not_be_read_leaves_the_recording_as_it_was(
    monkeypatch,
):
    """A failed request is not an association: it is a failed request."""
    album = remote_album(albumartist=OTHER, artist_ids=(OTHER_ID,))
    validation = a_track_validation(album)

    async def read_album(client, source, album_id):
        raise dl.CatalogError("the service timed out")

    async def read_track(client, source, track_id):
        return album.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    prepared = asyncio.run(
        dl.revalidate(
            validation,
            index=a_library(),
            client=object(),
            provider=True,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 1, "tracks": 1, "verified": True},
        )
    )

    assert prepared.checks[0].ready is True
    assert any("could not be read" in note for note in prepared.notes)


# -- a caller that has the name and not the identifier ----------------------


def test_a_release_credited_by_name_is_not_a_contradiction_without_an_identifier():
    """A name to weigh and no identifier: nothing for the release to contradict.

    The production case: the comparison knew the artist's identifier, so it
    confirmed the release; the check knew only the name, and the release's own
    identifier — the artist's own id — was then read as somebody else's.
    """
    album = remote_album(albumartist=ARTIST, artist_ids=(ARTIST_ID,))

    found = cmp.association(album, artist_id="", names=(ARTIST,))

    assert found.state == cmp.CONFIRMED_ASSOCIATION
    assert "supplied no identifier" in found.evidence[0].detail


def test_the_same_release_is_confirmed_when_the_identifier_is_supplied():
    album = remote_album(albumartist=ARTIST, artist_ids=(ARTIST_ID,))

    assert (
        cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,)).state
        == cmp.CONFIRMED_ASSOCIATION
    )


def test_identifiers_that_exclude_the_artist_still_conflict():
    """Weighing them is the point of them: no credit is needed to decide."""
    album = remote_album(albumartist=None, artist_ids=(OTHER_ID,), tracks=())

    found = cmp.association(album, artist_id=ARTIST_ID, names=(ARTIST,))

    assert found.state == cmp.CONFLICTING_ASSOCIATION
    assert OTHER_ID in found.evidence[0].detail


def test_identifiers_a_caller_cannot_weigh_are_not_a_contradiction():
    """ "We have no id to compare with" is not "the release excludes us"."""
    album = remote_album(albumartist=None, artist_ids=(OTHER_ID,), tracks=())

    found = cmp.association(album, artist_id="", names=(ARTIST,))

    assert found.state == cmp.INSUFFICIENT_ASSOCIATION


def test_a_recording_target_carries_the_artist_the_report_recorded():
    """The check weighs the artist in the same units the comparison did."""
    album = remote_album(albumartist=ARTIST, artist_ids=(ARTIST_ID,))

    validation = a_track_validation(album)

    assert validation.targets[0].artist_id == ARTIST_ID
    assert validation.targets[0].artist == ARTIST


def test_the_artists_own_release_leaves_its_recording_ready(monkeypatch):
    """The production case: the comparison confirmed it, the check refused it.

    A recording chosen on its own is revalidated by reading its release again.
    That read found the artist's own identifier on the release, and the check
    had none to compare it with, so it called the association contradicted.
    """
    album = remote_album(albumartist=ARTIST, artist_ids=(ARTIST_ID,))
    validation = a_track_validation(album)

    prepared = asyncio.run(a_check(validation, album, monkeypatch=monkeypatch))

    check = prepared.checks[0]
    assert check.ready is True
    assert check.cause == ""
    assert prepared.ready


def test_a_report_of_an_unresolved_artist_does_not_invent_a_conflict(monkeypatch):
    """A report that never resolved the service's artist still weighs the name."""
    album = remote_album(albumartist=ARTIST, artist_ids=(ARTIST_ID,))
    validation = a_track_validation(album, artist_id="", artist_name=ARTIST)

    assert validation.targets[0].artist_id == ""
    prepared = asyncio.run(a_check(validation, album, monkeypatch=monkeypatch))

    assert prepared.checks[0].ready is True


def test_a_recording_the_library_gained_under_a_good_association_is_present(
    monkeypatch,
):
    """The association is not a substitute for reading the library again."""
    album = remote_album(albumartist=ARTIST, artist_ids=(ARTIST_ID,))
    validation = a_track_validation(album)
    index = a_library(local_track("lt1", album.tracks[0].title))

    prepared = asyncio.run(
        a_check(validation, album, monkeypatch=monkeypatch, index=index)
    )

    assert prepared.checks[0].state == dl.ALREADY_PRESENT
    assert prepared.ready == ()
