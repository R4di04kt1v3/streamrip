"""One rule for one recording: the comparison and the check must agree.

The defect these tests reproduce: a release the comparison had established as
absent was refused by the download check, which looked every recording up with
its title and its code alone. Every same-titled recording in the library then
became a conflict — another artist's song of the same name, a live version from
2011 — and a recording nobody had was reported as "in the library under a
different code".

The rule is one rule, so it is tested at the one point both paths go through
(`LibraryIndex.look`) and at both of its callers: the comparison
(`compare_artist`) and the check (`revalidate`). What the check may not do is
weigh less evidence than the comparison did, and what it may not stop doing is
re-weighing: a library that gained the recording is still caught.

Every fixture is synthetic. The shapes are the production case's: a library with
three same-titled recordings on different releases, and a selection proposing
one more.
"""

import asyncio
from pathlib import Path

import pytest

from streamrip.navidrome import compare as cmp
from streamrip.navidrome import download as dl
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

SCAN = "20260101T000000Z-aaaaaa"
PLAN = "20260201T000000Z-bbbbbb"
CHECK = "20260301T000000Z-cccccc"

TITLE = "Finished"
ARTIST = "Lantern Keep"  # the artist the selection is about
OTHER = "Harbour Lights"  # somebody else's song of the same name
THIRD = "Wayfarer"  # the artist the release under test is credited to

#: One provider identifier per fixture artist, so a release's own identifiers
#: agree with the artist whose catalog lists it — which is what a real provider
#: states, and what the association rule reads first.
ARTIST_IDS = {ARTIST: "q-artist", THIRD: "q-third", OTHER: "q-other"}

#: The library's codes, and the release's own. They are shaped like ISRCs
#: (country, registrant, year, designation) without naming anybody's recording.
THEIRS = "QZAAA2500001"
ARTISTS_CODE = "QZAAA2500002"
RELEASE_CODE = "QZBBB2500003"

LENGTH = 288_000


# -- builders --------------------------------------------------------------


def local_track(
    track_id: str,
    title: str = TITLE,
    *,
    artist: str = ARTIST,
    duration_ms: int = LENGTH,
    isrc: str | None = None,
    album_id: str = "local-album",
) -> TrackRecord:
    return TrackRecord(
        id=track_id,
        title=title,
        artists=(artist,),
        album_artists=(artist,),
        album_id=album_id,
        disc_number=1,
        track_number=1,
        duration_ms=duration_ms,
        isrc=(isrc,) if isrc else (),
    )


def local_album(album_id: str, title: str, *, artist: str, tracks=()) -> AlbumRecord:
    return AlbumRecord(
        id=album_id,
        title=title,
        albumartist=artist,
        artist_ids=(ARTIST_IDS.get(artist, "q-other"),),
        year=2020,
        track_count=len(tracks) or None,
        tracks=tuple(tracks),
    )


def their_single() -> AlbumRecord:
    """Another artist's song, with the same title and a different length."""
    return local_album(
        "local-other",
        "Mirror Hours",
        artist=OTHER,
        tracks=(
            local_track(
                "local-other-1", artist=OTHER, duration_ms=203_000, isrc=THEIRS
            ),
        ),
    )


def the_artists_single() -> AlbumRecord:
    """The artist's own earlier single: same title, same length, another code."""
    return local_album(
        "local-own",
        TITLE,
        artist=ARTIST,
        tracks=(local_track("local-own-1", isrc=ARTISTS_CODE, album_id="local-own"),),
    )


def library(*albums, coverage: LibraryCoverage = LibraryCoverage.VERIFIED):
    return cmp.LibraryIndex.build(
        albums or (their_single(), the_artists_single()), coverage=coverage
    )


def release(
    *,
    artist: str = THIRD,
    isrc: str | None = RELEASE_CODE,
    duration_ms: int | None = LENGTH,
    title: str = TITLE,
    album_id: str = "remote-1",
    track_id: str = "remote-t1",
) -> RemoteAlbum:
    return RemoteAlbum(
        source="qobuz",
        id=album_id,
        title=title,
        albumartist=artist,
        artist_ids=(ARTIST_IDS.get(artist, "q-other"),),
        year=2026,
        upc="0000000000001",
        track_count=1,
        release_types=("single",),
        tracks=(
            RemoteTrack(
                source="qobuz",
                id=track_id,
                album_id=album_id,
                title=title,
                artists=(artist,),
                disc_number=1,
                track_number=1,
                duration_ms=duration_ms,
                isrc=isrc,
            ),
        ),
    )


def with_album(remote: RemoteAlbum, *, credited: bool = True) -> RemoteAlbum:
    """The same release, with its credits and length dropped from the answer."""
    if credited:
        return remote
    return RemoteAlbum(
        source=remote.source,
        id=remote.id,
        title=remote.title,
        albumartist=remote.albumartist,
        artist_ids=remote.artist_ids,
        year=remote.year,
        upc=remote.upc,
        track_count=remote.track_count,
        release_types=remote.release_types,
        tracks=(
            RemoteTrack(
                source=remote.source,
                id=remote.tracks[0].id,
                album_id=remote.id,
                title=remote.tracks[0].title,
                isrc=remote.tracks[0].isrc,
            ),
        ),
    )


def compared(remote: RemoteAlbum, index=None, *, local=None) -> AlbumState:
    """What the comparison says of one release, against the whole library."""
    catalog = Catalog(
        source="qobuz",
        artist=RemoteArtist(
            source="qobuz",
            id=ARTIST_IDS.get(remote.albumartist, "q-other"),
            name=remote.albumartist,
        ),
        albums=(remote,),
        coverage=Coverage.COMPLETE,
    )
    local_artist = local or ArtistRecord(
        id=f"id-{ARTIST}", name=ARTIST, album_count=1, albums=(the_artists_single(),)
    )
    result = cmp.compare_artist(
        catalog,
        local_artist,
        absence_basis=AbsenceBasis.LIBRARY,
        library_coverage=LibraryCoverage.VERIFIED,
        library=index if index is not None else library(),
    )
    return result.albums[0]


def a_report_track(remote: RemoteAlbum, *, credits: bool = True) -> dict:
    track = remote.tracks[0]
    return {
        "id": track.id,
        "title": track.title,
        "state": "missing",
        "local_id": None,
        "disc_number": 1,
        "track_number": 1,
        "isrc": track.isrc,
        "artists": list(track.artists) if credits else [],
        "duration_ms": track.duration_ms if credits else None,
        "available": True,
        "duration_delta_ms": None,
        "evidence": [],
    }


def a_report(remote: RemoteAlbum, *, credits: bool = True) -> dict:
    """One stored comparison: this release missing from the library."""
    track = a_report_track(remote, credits=credits)
    album = {
        "state": "missing_album",
        "id": remote.id,
        "title": remote.title,
        "release_types": ["single"],
        "year": remote.year,
        "edition": None,
        "upc": remote.upc,
        "available": True,
        "image": None,
        "local_id": None,
        "tracks_inspected": True,
        "same_local_album_as": None,
        "confirmed": 0,
        "missing": [track["id"]],
        "unresolved": [],
        "local_only": [],
        "reasons": ["no recording of this release is anywhere in the library"],
        "evidence": [],
        "tracks": [track],
    }
    return {
        "schema_version": reports.SCHEMA_VERSION,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "mode": "artists",
        "source": "qobuz",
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
                    "id": ARTIST_IDS.get(remote.albumartist, "q-other"),
                    "name": remote.albumartist,
                    "album_count": 1,
                },
                "local": {"id": f"id-{ARTIST}", "name": ARTIST},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {},
                "missing_recordings": [],
                "albums": [album],
            }
        ],
    }


def a_plan(remote: RemoteAlbum) -> dict:
    return {
        "schema_version": 1,
        "selection_id": PLAN,
        "scan_id": SCAN,
        "created_at": "2026-02-01T00:00:00Z",
        "source": "qobuz",
        "provenance": {
            "origin": "scan report",
            "command": "navidrome select",
            "interactive": False,
            "note": "proposed actions, not proof",
        },
        "releases": [
            {
                "source": "qobuz",
                "album_id": remote.id,
                "title": remote.title,
                "state": "missing_album",
            }
        ],
        "tracks": [],
        "totals": {"releases": 1, "tracks": 0},
        "notes": [],
    }


NO_LIBRARY = "not read"


def served_with(remote: RemoteAlbum, *, artists=True, duration=True) -> RemoteAlbum:
    """The same release, answered with some of its evidence left out."""
    track = remote.tracks[0]
    return RemoteAlbum(
        source=remote.source,
        id=remote.id,
        title=remote.title,
        albumartist=remote.albumartist,
        artist_ids=remote.artist_ids,
        year=remote.year,
        upc=remote.upc,
        track_count=remote.track_count,
        release_types=remote.release_types,
        tracks=(
            RemoteTrack(
                source=track.source,
                id=track.id,
                album_id=remote.id,
                title=track.title,
                artists=track.artists if artists else (),
                disc_number=track.disc_number,
                track_number=track.track_number,
                duration_ms=track.duration_ms if duration else None,
                isrc=track.isrc,
            ),
        ),
    )


def run(
    remote: RemoteAlbum,
    *,
    monkeypatch,
    index=NO_LIBRARY,
    report: dict | None = None,
    served: RemoteAlbum | None = None,
    provider: bool = True,
    failing: bool = False,
):
    """The check of one selection, as the page and the terminal run it.

    `served` is what the service answers when it is asked again (the same
    release, unless a test says otherwise), `provider=False` is a check that
    cannot ask it, and `index=NO_LIBRARY` is a check of a run that did not read
    the library at all. Nothing here reaches a service: the two reads the check
    makes are this function's own.
    """
    validation = dl.validate(
        a_plan(remote), report if report is not None else a_report(remote)
    )
    assert validation.problems == (), validation.problems
    answered = served if served is not None else remote

    async def read_album(client, source, album_id):
        if failing:
            raise dl.CatalogError("the service timed out")
        return answered

    async def read_track(client, source, track_id):
        if failing:
            raise dl.CatalogError("the service timed out")
        return answered.tracks[0]

    monkeypatch.setattr(dl, "read_album", read_album)
    monkeypatch.setattr(dl, "read_track", read_track)
    return asyncio.run(
        dl.revalidate(
            validation,
            index=library() if index == NO_LIBRARY else index,
            client=object() if provider else None,
            provider=provider,
            destination=Path("/tmp/nowhere"),
            quality={"qobuz": 27},
            inventory={"releases": 3, "tracks": 3, "verified": True},
        )
    )


# -- the one rule ----------------------------------------------------------


def test_a_same_titled_recording_by_another_artist_is_not_a_conflict():
    """The 2003 song called "Finished" is a different song, and never said so."""
    found = library().look(release().tracks[0])

    assert found.state is TrackState.MISSING
    assert found.conflicts == ()


def test_a_same_titled_recording_by_the_same_artist_with_another_code_conflicts():
    found = library().look(
        release(artist=ARTIST, duration_ms=LENGTH, isrc=RELEASE_CODE).tracks[0]
    )

    assert found.state is TrackState.AMBIGUOUS
    assert [track.id for track in found.conflicts] == ["local-own-1"]
    assert found.conflicts[0].isrc == (ARTISTS_CODE,)


def test_a_length_further_apart_than_rounding_explains_is_not_a_conflict():
    """The same title, the same artist, and eight minutes apart: another version."""
    found = library().look(
        release(artist=ARTIST, duration_ms=8 * 60_000, isrc=RELEASE_CODE).tracks[0]
    )

    assert found.state is TrackState.MISSING


# -- the comparison and the check, on the same inputs ----------------------


def test_the_comparison_and_the_check_agree_on_an_absent_recording(monkeypatch):
    remote = release()
    described = compared(remote)
    prepared = run(remote, monkeypatch=monkeypatch)

    assert described.state is AlbumState.MISSING_ALBUM
    assert described.tracks[0].state is TrackState.MISSING
    assert [check.ready for check in prepared.checks] == [True]
    assert prepared.checks[0].conflicts == ()


def test_the_comparison_and_the_check_agree_on_a_conflicting_code(monkeypatch):
    remote = release(artist=ARTIST)
    described = compared(remote)
    prepared = run(remote, monkeypatch=monkeypatch)
    check = prepared.checks[0]

    assert described.state is AlbumState.UNCERTAIN_MATCH
    assert described.tracks[0].state is TrackState.AMBIGUOUS
    assert check.state == dl.UNCERTAIN
    assert [conflict["id"] for conflict in check.conflicts] == ["local-own-1"]
    # Both sides of the conflict, so a person can judge it: the recording, its
    # release, its code and its length, beside the release's own.
    conflict = check.conflicts[0]
    assert conflict["isrc"] == [ARTISTS_CODE]
    assert conflict["duration_ms"] == LENGTH
    assert conflict["album_id"] == "local-own"
    assert conflict["remote_id"] == "remote-t1"
    assert conflict["remote_isrc"] == RELEASE_CODE
    assert conflict["remote_duration_ms"] == LENGTH


def test_a_check_that_cannot_ask_the_service_weighs_what_the_report_holds(
    monkeypatch,
):
    """Without a service read, the report's own credits still settle it."""
    remote = release()
    prepared = run(remote, monkeypatch=monkeypatch, provider=False)

    assert [check.ready for check in prepared.checks] == [True]


def test_a_report_written_before_credits_were_stored_never_claims_absence(
    monkeypatch,
):
    """An old report, an old answer: the check refuses rather than guesses.

    Nothing about the release's recordings is known but their titles and codes,
    so a same-titled recording in the library cannot be told apart from it. That
    is a refusal with the evidence it lacks, not a claim that the recording is
    absent — and not a claim that it is present either.
    """
    remote = release()
    prepared = run(
        remote,
        monkeypatch=monkeypatch,
        report=a_report(remote, credits=False),
        served=with_album(remote, credited=False),
        provider=False,
    )
    check = prepared.checks[0]

    assert check.state == dl.UNCERTAIN
    assert check.conflicts
    # What the check did not know is shown as not known: the release's side of
    # the conflict carries no length and no credits, because it had none.
    assert check.conflicts[0]["remote_duration_ms"] is None
    assert check.conflicts[0]["remote_artists"] == []


# -- what a check still catches -------------------------------------------


def test_a_recording_the_library_gained_since_the_comparison_is_already_present(
    monkeypatch,
):
    """Fresh revalidation is the point: a report is a proposal, not proof."""
    remote = release()
    gained = library(
        their_single(),
        the_artists_single(),
        local_album(
            "local-new",
            TITLE,
            artist=THIRD,
            tracks=(local_track("local-new-1", artist=THIRD, isrc=RELEASE_CODE),),
        ),
    )
    prepared = run(remote, index=gained, monkeypatch=monkeypatch)

    assert prepared.checks[0].state == dl.ALREADY_PRESENT
    assert prepared.ready == ()


def test_a_release_that_changed_under_the_selection_is_refused(monkeypatch):
    remote = release()
    changed = release(track_id="remote-t2")
    prepared = run(remote, monkeypatch=monkeypatch, served=changed)

    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "contents changed" in prepared.checks[0].detail


def test_a_library_that_was_not_read_can_confirm_nothing(monkeypatch):
    prepared = run(release(), index=None, monkeypatch=monkeypatch, provider=False)

    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "was not read" in prepared.checks[0].detail


def test_a_library_that_could_not_be_verified_licenses_no_absence(monkeypatch):
    unverified = library(coverage=LibraryCoverage.ARTIST_ASSOCIATIONS)
    prepared = run(release(), index=unverified, monkeypatch=monkeypatch)

    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "could not be verified" in prepared.checks[0].detail


# -- the preview of a selection nobody may download ------------------------


def test_zero_eligible_targets_are_counted_and_named(monkeypatch):
    prepared = run(release(artist=ARTIST), monkeypatch=monkeypatch)
    view = dl.preview(prepared)

    assert view["totals"] == {
        "targets": 1,
        "executable": 0,
        "refused": 1,
        "skipped": 0,
        "run": 0,
        "deferred": 0,
    }
    target = view["targets"][0]
    assert target["state"] == dl.UNCERTAIN
    assert target["conflicts"][0]["remote_isrc"] == RELEASE_CODE
    assert view["checked_at"].endswith("Z")


# -- the stored check ------------------------------------------------------


def test_a_check_is_stored_read_back_and_replaced(tmp_path):
    first = {"selection_id": PLAN, "targets": [{"kind": "release", "id": "remote-1"}]}
    path = dl.write_check(tmp_path, first)

    assert path == tmp_path / dl.CHECKS_DIR / f"{PLAN}.json"
    assert dl.read_check(tmp_path, PLAN) == first
    assert dl.list_checks(tmp_path) == [first]

    second = {"selection_id": PLAN, "targets": [{"kind": "release", "id": "remote-2"}]}
    dl.write_check(tmp_path, second)

    assert dl.read_check(tmp_path, PLAN) == second
    assert dl.list_checks(tmp_path) == [second]


def test_a_check_of_an_id_that_is_not_one_is_refused(tmp_path):
    with pytest.raises(dl.DownloadError):
        dl.write_check(tmp_path, {"selection_id": "../../etc/passwd"})
    with pytest.raises(dl.DownloadError):
        dl.read_check(tmp_path, "../../etc/passwd")
    assert dl.list_checks(tmp_path) == []


def test_the_newest_check_comes_first(tmp_path):
    older = {"selection_id": "20260101T000000Z-aaaaaa"}
    newer = {"selection_id": "20261231T235959Z-bbbbbb"}
    dl.write_check(tmp_path, newer)
    dl.write_check(tmp_path, older)

    assert [item["selection_id"] for item in dl.list_checks(tmp_path)] == [
        newer["selection_id"],
        older["selection_id"],
    ]


def test_a_stored_check_is_not_a_report_and_carries_no_verdict_of_its_own(tmp_path):
    """What is stored is the check's own facts, keyed by the selection it was for."""
    prepared = asyncio.run(
        dl.revalidate(
            dl.Validation(
                selection_id=CHECK,
                scan_id=SCAN,
                source="qobuz",
                targets=(
                    dl.Target(
                        kind=dl.RELEASE,
                        source="qobuz",
                        id="remote-1",
                        album_id="remote-1",
                        title=TITLE,
                        classification="missing_album",
                        # What a report now records of a recording: its code,
                        # its credit and its length, beside its title.
                        reported=(
                            dl.ReportedTrack(
                                "remote-t1", TITLE, RELEASE_CODE, (THIRD,), LENGTH
                            ),
                        ),
                    ),
                ),
            ),
            index=library(),
            destination=Path("/tmp/nowhere"),
        )
    )
    view = dl.preview(prepared)
    dl.write_check(tmp_path, view)
    stored = dl.read_check(tmp_path, CHECK)

    assert stored["selection_id"] == CHECK
    assert stored["scan_id"] == SCAN
    assert stored["targets"][0]["state"] == "ready"
    assert "schema_version" in stored


# -- why a refusal happened, in the terms of what was actually short ---------


def test_a_code_conflict_is_named_as_one(monkeypatch):
    prepared = run(release(artist=ARTIST), monkeypatch=monkeypatch)
    check = prepared.checks[0]

    assert check.cause == "isrc_conflict"
    assert "different code" in check.detail


def test_missing_credits_are_not_called_a_code_conflict(monkeypatch):
    """Nothing was known about the credits, so nothing is claimed about codes."""
    remote = release()
    prepared = run(
        remote,
        monkeypatch=monkeypatch,
        report=a_report(remote, credits=False),
        served=with_album(remote, credited=False),
        provider=False,
    )
    check = prepared.checks[0]

    assert check.cause == "insufficient_metadata"
    assert "different code" not in check.detail
    assert "titles" in check.detail


def test_missing_lengths_are_named_as_that(monkeypatch):
    remote = release(artist=ARTIST, duration_ms=None)
    prepared = run(
        remote,
        monkeypatch=monkeypatch,
        report=a_report(remote),
        served=served_with(remote, duration=False),
    )

    assert prepared.checks[0].cause == "duration_missing"
    assert "lengths" in prepared.checks[0].detail


def test_missing_credits_alone_are_named_as_that(monkeypatch):
    remote = release(artist=ARTIST)
    report = a_report(remote)
    report["artists"][0]["albums"][0]["tracks"][0]["artists"] = []
    prepared = run(
        remote,
        monkeypatch=monkeypatch,
        report=report,
        served=served_with(remote, artists=False),
    )

    assert prepared.checks[0].cause == "credits_missing"
    assert "credits" in prepared.checks[0].detail


def test_a_failed_request_is_transient_and_not_a_recording_verdict(monkeypatch):
    """A timeout is not an identity: it says nothing about the recording."""
    remote = release()
    prepared = run(remote, monkeypatch=monkeypatch, failing=True)
    check = prepared.checks[0]

    assert check.state == dl.UNCERTAIN
    assert check.transient is True
    assert check.cause == "provider_failed"
    view = dl.preview(prepared)
    assert view["targets"][0]["transient"] is True


def test_an_unverified_library_says_so_and_not_that_a_code_conflicts(monkeypatch):
    unverified = library(coverage=LibraryCoverage.ARTIST_ASSOCIATIONS)
    prepared = run(release(), index=unverified, monkeypatch=monkeypatch)
    check = prepared.checks[0]

    assert check.cause == ""
    assert check.conflicts == ()
    assert "could not be verified" in check.detail


# -- a refusal is an observation, not a verdict for good --------------------


def test_a_refused_recording_becomes_eligible_once_the_library_agrees(
    monkeypatch,
):
    """The library's recording is the same recording now: nothing conflicts."""
    refused = run(release(artist=ARTIST), monkeypatch=monkeypatch)
    assert refused.checks[0].state == dl.UNCERTAIN

    agreed = library(
        their_single(),
        local_album(
            "local-own",
            TITLE,
            artist=ARTIST,
            tracks=(
                local_track("local-own-1", isrc=RELEASE_CODE, album_id="local-own"),
            ),
        ),
    )
    now = run(release(artist=ARTIST), index=agreed, monkeypatch=monkeypatch)

    assert now.checks[0].state == dl.ALREADY_PRESENT


def test_a_recording_the_library_no_longer_has_becomes_missing_again(monkeypatch):
    """The other direction: a recording removed from the library is absent again."""
    with_it = library(
        their_single(),
        the_artists_single(),
        local_album(
            "local-gone",
            TITLE,
            artist=THIRD,
            tracks=(local_track("local-gone-1", artist=THIRD, isrc=RELEASE_CODE),),
        ),
    )
    first = run(release(), index=with_it, monkeypatch=monkeypatch)
    assert first.checks[0].state == dl.ALREADY_PRESENT

    after_removal = run(release(), monkeypatch=monkeypatch)

    assert after_removal.checks[0].state == dl.READY


def test_the_library_gaining_a_recording_after_the_comparison_changes_the_verdict(
    monkeypatch,
):
    """Report says missing; the library now has it; the check says so."""
    remote = release()
    assert compared(remote).state is AlbumState.MISSING_ALBUM

    gained = library(
        their_single(),
        the_artists_single(),
        local_album(
            "local-new",
            TITLE,
            artist=THIRD,
            tracks=(local_track("local-new-1", artist=THIRD, isrc=RELEASE_CODE),),
        ),
    )
    prepared = run(remote, index=gained, monkeypatch=monkeypatch)

    assert prepared.checks[0].state == dl.ALREADY_PRESENT


# -- bounded, atomic, and harmless when broken ------------------------------


def test_only_the_newest_checks_are_kept(tmp_path):
    kept = dl.CHECK_RETENTION
    for index in range(kept + 5):
        dl.write_check(
            tmp_path,
            {"selection_id": f"20260101T0000{index:02d}Z-aaaaaa", "targets": []},
        )

    stored = dl.list_checks(tmp_path)

    assert len(stored) == kept
    assert stored[0]["selection_id"] == f"20260101T0000{kept + 4:02d}Z-aaaaaa"
    assert all(item["selection_id"] != "20260101T000000Z-aaaaaa" for item in stored)


def test_a_check_that_cannot_be_written_leaves_the_last_one_intact(
    tmp_path, monkeypatch
):
    first = {"selection_id": PLAN, "targets": [{"kind": "release", "id": "remote-1"}]}
    dl.write_check(tmp_path, first)

    def boom(*_a, **_k):
        raise OSError("the disk is full")

    monkeypatch.setattr(dl.json, "dump", boom)
    with pytest.raises(dl.DownloadError):
        dl.write_check(tmp_path, {"selection_id": PLAN, "targets": []})

    assert dl.read_check(tmp_path, PLAN) == first
    assert list((tmp_path / dl.CHECKS_DIR).iterdir()) == [
        tmp_path / dl.CHECKS_DIR / f"{PLAN}.json"
    ]


def test_a_corrupt_check_file_is_skipped_not_raised(tmp_path):
    folder = tmp_path / dl.CHECKS_DIR
    folder.mkdir(parents=True)
    (folder / f"{PLAN}.json").write_text("{not json", encoding="utf-8")
    (folder / "20260201T000000Z-cccccc.json").write_text("[1, 2]", encoding="utf-8")
    dl.write_check(tmp_path, {"selection_id": CHECK, "targets": []})

    assert [item["selection_id"] for item in dl.list_checks(tmp_path)] == [CHECK]


def test_the_newest_check_is_the_one_made_last_not_the_one_named_last(tmp_path):
    """A selection re-checked today outranks one first made tomorrow."""
    dl.write_check(
        tmp_path,
        {
            "selection_id": "20260101T000000Z-aaaaaa",
            "checked_at": "2026-12-31T00:00:00Z",
        },
    )
    dl.write_check(
        tmp_path,
        {
            "selection_id": "20261231T000000Z-bbbbbb",
            "checked_at": "2026-01-01T00:00:00Z",
        },
    )

    assert [item["selection_id"] for item in dl.list_checks(tmp_path)] == [
        "20260101T000000Z-aaaaaa",
        "20261231T000000Z-bbbbbb",
    ]


# -- compatibility and isolation -------------------------------------------


def test_the_checks_folder_is_created_only_when_something_is_written(tmp_path):
    assert dl.list_checks(tmp_path) == []
    assert not (tmp_path / dl.CHECKS_DIR).exists()

    dl.write_check(tmp_path, {"selection_id": PLAN, "targets": []})

    assert (tmp_path / dl.CHECKS_DIR).is_dir()


def test_a_report_written_before_credits_were_kept_is_still_read_and_used(monkeypatch):
    """The previous build's report: no credits, no cause for a new format."""
    remote = release(artist=ARTIST)
    old = a_report(remote, credits=False)
    for track in old["artists"][0]["albums"][0]["tracks"]:
        assert "artists" in track  # the field exists, empty: what it always said
        assert track["artists"] == []

    validation = dl.validate(a_plan(remote), old)

    assert validation.problems == ()
    assert [target.key for target in validation.targets] == [("release", "remote-1")]


def test_a_report_written_by_this_build_reads_the_same_way(monkeypatch):
    remote = release()
    described = compared(remote)
    document = a_report(remote)

    assert document["schema_version"] == reports.SCHEMA_VERSION
    assert document["artists"][0]["albums"][0]["tracks"][0]["artists"] == [THIRD]
    assert described.state is AlbumState.MISSING_ALBUM


def test_a_stored_check_is_dated_and_says_what_it_checked(tmp_path, monkeypatch):
    prepared = run(release(), monkeypatch=monkeypatch)
    view = dl.preview(prepared)
    dl.write_check(tmp_path, view)

    stored = dl.read_check(tmp_path, view["selection_id"])

    assert stored["checked_at"].endswith("Z")
    assert stored["provider_checked"] is True
    assert stored["inventory"]["verified"] is True
    assert stored["targets"][0]["source"] == "qobuz"
    assert stored["targets"][0]["kind"] == "release"
