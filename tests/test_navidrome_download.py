"""Downloading a selection: validation, revalidation, execution, records.

Nothing here reaches a provider, a Navidrome server or an audio file. The
pipeline is a stub that records what it was asked for, the library is built by
hand, and the provider's word is a function of the test's own — so what is
checked is the module's decisions, and that the identifiers streamrip receives
are the plan's own.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from streamrip.navidrome import download as dl
from streamrip.navidrome import report as reports
from streamrip.navidrome.compare import LibraryIndex
from streamrip.navidrome.models import (
    AlbumRecord,
    LibraryCoverage,
    TrackRecord,
)

SCAN = "20260101T000000Z-aaaaaa"
PLAN = "20260201T000000Z-bbbbbb"
EXECUTION = "20260301T000000Z-cccccc"


# -- builders --------------------------------------------------------------


def track(track_id: str, title: str, state: str = "missing", isrc=None) -> dict:
    return {
        "id": track_id,
        "title": title,
        "state": state,
        "isrc": isrc,
        "evidence": [],
    }


def album(
    album_id: str = "al-1",
    title: str = "Album",
    state: str = "missing_album",
    *,
    tracks=(),
    inspected: bool = True,
) -> dict:
    return {
        "state": state,
        "id": album_id,
        "title": title,
        "release_types": ["album"],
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
        "reasons": [],
        "evidence": [],
        "tracks": list(tracks),
    }


def a_report(*albums, schema: int = reports.SCHEMA_VERSION) -> dict:
    albums = albums or (
        album("al-1", "Album One", tracks=(track("t1", "One"), track("t2", "Two"))),
        album("al-2", "Album Two", tracks=(track("t3", "Three"),)),
        album("al-9", "Owned", "complete", tracks=(track("t9", "Nine", "confirmed"),)),
    )
    document = {
        "schema_version": schema,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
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
                "remote": {"id": "r1", "name": "Artist", "album_count": len(albums)},
                "local": {"id": "l1", "name": "Artist"},
                "coverage": "complete",
                "absence_basis": "library",
                "filtered": 0,
                "notes": [],
                "failures": [],
                "states": {},
                "missing_recordings": [],
                "albums": list(albums),
            }
        ],
    }
    if schema == 1:  # no per-track evidence was stored
        for entry in document["artists"]:
            for item in entry["albums"]:
                item.pop("tracks", None)
    return document


def a_plan(
    *,
    releases=(("al-1", "Album One"),),
    tracks=(),
    source: str = "qobuz",
    scan_id: str = SCAN,
    selection_id: str = PLAN,
    provenance: dict | None = None,
    schema: int = 1,
) -> dict:
    return {
        "schema_version": schema,
        "selection_id": selection_id,
        "scan_id": scan_id,
        "created_at": "2026-02-01T00:00:00Z",
        "source": source,
        "provenance": provenance
        if provenance is not None
        else {
            "origin": "scan report",
            "command": "navidrome select",
            "interactive": False,
            "note": "proposed actions, not proof",
        },
        "releases": [
            {
                "source": source,
                "album_id": album_id,
                "title": title,
                "state": "missing_album",
            }
            for album_id, title in releases
        ],
        "tracks": [
            {
                "source": source,
                "track_id": track_id,
                "album_id": album_id,
                "title": title,
                "album_title": album_title,
                "state": "missing",
            }
            for track_id, album_id, title, album_title in tracks
        ],
        "totals": {"releases": len(releases), "tracks": len(tracks)},
        "notes": [],
    }


def local_track(
    track_id: str, title: str, *, isrc=None, artists=("Artist",)
) -> TrackRecord:
    return TrackRecord(
        id=track_id,
        title=title,
        artists=artists,
        album_artists=artists,
        album_id="local-1",
        disc_number=1,
        track_number=1,
        duration_ms=200_000,
        isrc=(isrc,) if isrc else (),
    )


def a_library(
    *tracks, coverage: LibraryCoverage = LibraryCoverage.VERIFIED
) -> LibraryIndex:
    """The whole library, holding the tracks given (and nothing else)."""
    held = AlbumRecord(
        id="local-1",
        title="Some Other Album",
        albumartist="Other",
        artist_ids=("other",),
        year=2019,
        tracks=tuple(tracks),
        track_count=len(tracks) or None,
    )
    return LibraryIndex.build((held,), coverage=coverage)


class Resolved:
    def __init__(self, media, track_ids=(), skipped=0):
        self.media = media
        self.track_ids = tuple(track_ids)
        self.skipped = skipped


class StubPipeline:
    """Upstream's pipeline, recording what it was asked for instead of asking.

    `unavailable` are items the provider will not serve, `boom` ones whose
    resolution fails, `unsupported` ones upstream has no handler for, and
    `fail_tracks` recordings whose download fails.
    """

    def __init__(
        self,
        *,
        unavailable=(),
        boom=(),
        unsupported=(),
        fail_tracks=(),
        history=(),
        raise_on_rip: Exception | None = None,
    ):
        self.unavailable = set(unavailable)
        self.boom = set(boom)
        self.unsupported = set(unsupported)
        self.fail_tracks = set(fail_tracks)
        self.history = set(history)
        self.failed_ids: set[str] = set()
        self.raise_on_rip = raise_on_rip
        self.resolved: list[tuple[str, str, str]] = []
        self.ripped: list[tuple] = []

    async def resolve(self, source: str, media_type: str, item_id: str):
        self.resolved.append((source, media_type, item_id))
        if item_id in self.unsupported:
            raise NotImplementedError(media_type)
        if item_id in self.boom:
            raise RuntimeError("the provider timed out")
        if item_id in self.unavailable:
            return None
        if media_type == "album":
            return Resolved(object(), (f"{item_id}-1", f"{item_id}-2"))
        return Resolved(object(), (item_id,))

    async def rip(self, items) -> None:
        if self.raise_on_rip is not None:
            raise self.raise_on_rip
        for item in items:
            self.ripped.append(item.track_ids)
            for track_id in item.track_ids:
                if track_id in self.fail_tracks:
                    self.failed_ids.add(track_id)
                else:
                    self.history.add(track_id)

    def downloaded(self, source: str, track_id: str) -> bool:
        return track_id in self.history

    def failed(self, source: str, track_id: str) -> bool:
        return track_id in self.failed_ids


async def prepared_for(
    plan=None,
    report=None,
    *,
    index=None,
    client=None,
    provider=False,
    destination=Path("/tmp/streamrip-downloads"),
):
    a_plan_ = plan if plan is not None else a_plan()
    a_report_ = report if report is not None else a_report()
    validation = dl.validate(a_plan_, a_report_)
    assert validation.problems == (), validation.problems
    return await dl.revalidate(
        validation,
        index=index if index is not None else a_library(),
        client=client,
        provider=provider,
        destination=destination,
        quality={"qobuz": 27},
        inventory={"releases": 1, "tracks": 1, "verified": True},
    )


# -- is this a plan we may act on? -----------------------------------------


def test_a_plan_is_read_against_the_report_it_names():
    validation = dl.validate(a_plan(), a_report())

    assert validation.problems == ()
    assert validation.usable is True
    assert validation.selection_id == PLAN
    assert validation.scan_id == SCAN
    assert validation.source == "qobuz"
    assert [target.key for target in validation.targets] == [("release", "al-1")]


def test_a_plan_of_releases_and_recordings_keeps_both():
    validation = dl.validate(
        a_plan(
            releases=(("al-1", "Album One"),),
            tracks=(("t3", "al-2", "Three", "Album Two"),),
        ),
        a_report(),
    )

    assert [target.kind for target in validation.targets] == ["release", "track"]
    track_target = validation.targets[1]
    assert track_target.id == "t3"
    assert track_target.album_id == "al-2"
    assert track_target.title == "Three"


def test_the_report_supplies_what_a_plan_does_not_carry():
    validation = dl.validate(a_plan(), a_report())
    release = validation.targets[0]

    assert release.artist == "Artist"
    assert [item.id for item in release.reported] == ["t1", "t2"]
    assert release.classification == "missing_album"


def test_a_plan_with_a_schema_of_its_own_is_refused():
    plan = a_plan(schema=99)
    plan["totals"] = {"releases": 1, "tracks": 0}

    validation = dl.validate(plan, a_report())

    assert any("schema_version" in problem for problem in validation.problems)


def test_a_plan_whose_id_is_not_one_is_refused():
    validation = dl.validate(a_plan(selection_id="../../etc/passwd"), a_report())

    assert any("selection_id" in problem for problem in validation.problems)


def test_a_provider_this_build_cannot_download_from_is_refused():
    validation = dl.validate(a_plan(source="deezer"), a_report())

    assert any("single page" in problem for problem in validation.problems)


def test_a_plan_that_does_not_say_where_it_came_from_is_refused():
    validation = dl.validate(a_plan(provenance={}), a_report())

    assert any("what it came from" in problem for problem in validation.problems)


def test_a_plan_for_another_scan_is_refused():
    validation = dl.validate(a_plan(scan_id="20250101T000000Z-ffffff"), a_report())

    assert any("names the scan" in problem for problem in validation.problems)


def test_a_plan_for_another_provider_is_refused():
    document = a_report()
    document["source"] = "tidal"

    validation = dl.validate(a_plan(), document)

    assert any("and its report for" in problem for problem in validation.problems)


def test_a_release_the_report_did_not_call_missing_is_refused():
    validation = dl.validate(a_plan(releases=(("al-9", "Owned"),)), a_report())

    assert any("not a missing release" in problem for problem in validation.problems)


def test_a_release_the_report_does_not_list_is_refused():
    validation = dl.validate(a_plan(releases=(("al-404", "Nowhere"),)), a_report())

    assert any(
        "does not list the release" in problem for problem in validation.problems
    )


def test_a_release_whose_tracks_were_never_inspected_is_refused():
    report = a_report(album("al-1", "Album One", inspected=False, tracks=()))

    validation = dl.validate(a_plan(), report)

    assert any("never inspected" in problem for problem in validation.problems)


def test_a_recording_the_report_calls_confirmed_is_refused():
    validation = dl.validate(
        a_plan(releases=(), tracks=(("t9", "al-9", "Nine", "Owned"),)), a_report()
    )

    assert any("not a missing recording" in problem for problem in validation.problems)


def test_a_recording_the_report_does_not_list_is_refused():
    validation = dl.validate(
        a_plan(releases=(), tracks=(("t-404", "al-1", "Nowhere", "Album One"),)),
        a_report(),
    )

    assert any(
        "does not list the recording" in problem for problem in validation.problems
    )


def test_an_entry_naming_another_provider_is_refused():
    plan = a_plan()
    plan["releases"][0]["source"] = "tidal"

    validation = dl.validate(plan, a_report())

    assert any("names another provider" in problem for problem in validation.problems)


def test_an_empty_plan_is_refused():
    validation = dl.validate(a_plan(releases=()), a_report())

    assert any("nothing to download" in problem for problem in validation.problems)


def test_a_plan_that_lists_one_target_twice_keeps_it_once():
    validation = dl.validate(
        a_plan(releases=(("al-1", "Album One"), ("al-1", "Album One"))), a_report()
    )

    assert len(validation.targets) == 1


def test_a_version_one_report_makes_every_target_fully_revalidated():
    report = a_report(schema=1)
    report["artists"][0]["albums"][0]["missing"] = ["t1", "t2"]

    validation = dl.validate(
        a_plan(releases=(), tracks=(("t1", "al-1", "One", "Album One"),)), report
    )

    # Nothing per-tracked is claimed from a schema 1 report: the note says so,
    # and revalidation reads the library rather than the old evidence.
    assert validation.targets
    assert any("revalidated in full" in note for note in validation.notes)


def test_a_report_from_a_newer_streamrip_is_refused():
    validation = dl.validate(a_plan(), {"schema_version": 99})

    assert any("newer streamrip" in problem for problem in validation.problems)


def test_no_plan_at_all_is_refused():
    assert dl.validate({}, None).problems


# -- the library and the service, as they are now -------------------------


async def test_a_target_the_library_lacks_is_ready():
    prepared = await prepared_for()

    assert len(prepared.ready) == 1
    assert prepared.refused == ()


async def test_without_a_library_nothing_is_ready():
    validation = dl.validate(a_plan(), a_report())

    prepared = await dl.revalidate(validation, index=None)

    assert prepared.ready == ()
    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "library was not read" in prepared.checks[0].detail


async def test_an_unverified_library_refuses_everything():
    prepared = await prepared_for(index=a_library(coverage=LibraryCoverage.INCOMPLETE))

    assert prepared.ready == ()
    assert "could not be verified" in prepared.refused[0].detail


async def test_a_release_the_library_now_has_is_already_present():
    prepared = await prepared_for(
        index=a_library(
            local_track("lt1", "One", isrc="USAAA0000001"),
            local_track("lt2", "Two", isrc="USAAA0000002"),
        ),
        report=a_report(
            album(
                "al-1",
                "Album One",
                tracks=(
                    track("t1", "One", isrc="USAAA0000001"),
                    track("t2", "Two", isrc="USAAA0000002"),
                ),
            )
        ),
    )

    assert prepared.checks[0].state == dl.ALREADY_PRESENT


async def test_a_recording_filed_under_another_artist_counts_as_present():
    """The collaboration case: the library has it, under somebody else."""
    prepared = await prepared_for(
        plan=a_plan(releases=(), tracks=(("t3", "al-2", "Three", "Album Two"),)),
        index=a_library(local_track("lt3", "Three", artists=("Other", "Artist"))),
    )

    assert prepared.checks[0].state == dl.ALREADY_PRESENT


async def test_a_partly_present_release_is_refused_with_the_rest_named():
    prepared = await prepared_for(
        index=a_library(local_track("lt1", "One", isrc="USAAA0000001")),
        report=a_report(
            album(
                "al-1",
                "Album One",
                tracks=(
                    track("t1", "One", isrc="USAAA0000001"),
                    track("t2", "Two", isrc="USAAA0000002"),
                ),
            )
        ),
    )

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert check.present == ("t1",)
    assert check.missing == ("t2",)
    assert "select the rest with a new selection" in check.detail


async def test_a_conflicting_code_is_uncertain_rather_than_present_or_missing():
    prepared = await prepared_for(
        index=a_library(local_track("lt1", "One", isrc="USAAA0000999")),
        report=a_report(
            album(
                "al-1", "Album One", tracks=(track("t1", "One", isrc="USAAA0000001"),)
            )
        ),
    )

    assert prepared.checks[0].state == dl.UNCERTAIN
    # This report holds a code and a title but no credits and no length, so the
    # refusal says what was short rather than claiming a conflict of codes it
    # could not have weighed.
    assert prepared.checks[0].cause == "insufficient_metadata"
    assert "titles" in prepared.checks[0].detail
    assert "different code" not in prepared.checks[0].detail


async def test_one_local_recording_is_not_two_remote_ones():
    """Two entries of one title, one file: the library has one of them."""
    prepared = await prepared_for(
        index=a_library(local_track("lt1", "Same")),
        report=a_report(
            album(
                "al-1",
                "Album One",
                tracks=(track("t1", "Same"), track("t2", "Same")),
            )
        ),
    )

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert check.present == ("t1",)
    assert check.missing == ("t2",)


async def test_a_recording_the_service_cannot_supply_is_unavailable():
    class Client:
        contacted = []

        async def get_metadata(self, item_id, media_type):
            self.contacted.append((media_type, item_id))
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": False,
                "tracks_count": 2,
            }

    prepared = await prepared_for(client=Client(), provider=True)

    assert prepared.checks[0].state == dl.UNAVAILABLE


async def test_a_release_the_service_calls_something_else_is_refused():
    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "A Different Album",
                "streamable": True,
                "tracks": [],
            }

    prepared = await prepared_for(client=Client(), provider=True)

    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "now calls it" in prepared.checks[0].detail


async def test_a_release_that_changed_its_contents_is_refused():
    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": True,
                "tracks_count": 5,
                "tracks": [
                    {"id": f"{item_id}-{n}", "title": f"Song {n}"} for n in range(1, 6)
                ],
            }

    prepared = await prepared_for(client=Client(), provider=True)

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert "contents changed" in check.detail


async def test_a_release_whose_stated_count_agrees_needs_no_track_list():
    """Qobuz sends ids, not tracks: its stated count is what is compared."""

    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": True,
                "tracks_count": 2,
                "tracks": [],
            }

    prepared = await prepared_for(client=Client(), provider=True)

    assert prepared.checks[0].state == dl.READY


async def test_a_release_that_states_fewer_tracks_than_it_says_is_refused():
    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": True,
                "tracks_count": 4,
                "tracks": [{"id": "x1", "title": "One"}],
            }

    prepared = await prepared_for(client=Client(), provider=True)

    assert prepared.checks[0].state == dl.UNCERTAIN


async def test_a_service_that_cannot_be_asked_is_not_downloaded():
    class Client:
        async def get_metadata(self, item_id, media_type):
            raise RuntimeError("connection refused")

    prepared = await prepared_for(client=Client(), provider=True)

    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "could not be asked" in prepared.checks[0].detail


async def test_a_recording_target_the_service_cannot_supply_is_unavailable():
    """The track-shaped answer, as opposed to the release-shaped one above."""

    class Client:
        async def get_metadata(self, item_id, media_type):
            return {"id": item_id, "title": "Three", "streamable": False}

    prepared = await prepared_for(
        plan=a_plan(releases=(), tracks=(("t3", "al-2", "Three", "Album Two"),)),
        client=Client(),
        provider=True,
    )

    assert prepared.checks[0].state == dl.UNAVAILABLE


# -- the preview -----------------------------------------------------------


async def test_a_preview_says_what_would_happen_and_fetches_nothing():
    prepared = await prepared_for(index=a_library(coverage=LibraryCoverage.INCOMPLETE))

    view = dl.preview(prepared)

    assert view["selection_id"] == PLAN
    assert view["source"] == "qobuz"
    assert view["totals"] == {
        "targets": 1,
        "executable": 0,
        "skipped": 0,
        "refused": 1,
        "run": 0,
        "deferred": 0,
    }
    assert view["counts"] == {dl.UNCERTAIN: 1}
    assert view["quality"] == {"qobuz": 27}
    assert view["destination"] == "/tmp/streamrip-downloads"
    assert view["provider_checked"] is False
    assert json.loads(json.dumps(view))["targets"][0]["state"] == dl.UNCERTAIN


async def test_a_preview_of_a_ready_target_says_ready():
    view = dl.preview(await prepared_for())

    assert view["counts"] == {"ready": 1}
    assert view["totals"]["executable"] == 1


async def test_a_preview_names_each_recording_by_its_own_title():
    """Eight recordings of one release are eight names, not one album title.

    The confirmation listed every recording target under the release's own
    title, so eight refused recordings read as eight copies of the same album
    and a refusal said nothing about which recording it was about. The plan and
    the report both know the titles; they are carried through.
    """
    plan = a_plan(
        releases=(),
        tracks=(
            ("t1", "al-1", "One", "Album One"),
            ("t2", "al-1", "Two", "Album One"),
        ),
    )
    report = a_report(
        album(
            "al-1",
            "Album One",
            "partial_album",
            tracks=(track("t1", "One"), track("t2", "Two"), track("t3", "Three")),
        )
    )

    view = dl.preview(await prepared_for(plan=plan, report=report))

    assert [target["id"] for target in view["targets"]] == ["t1", "t2"]
    assert [target["title"] for target in view["targets"]] == ["One", "Two"]
    assert [target["album_title"] for target in view["targets"]] == [
        "Album One",
        "Album One",
    ]
    # And it survives the serialization the page reads.
    shown = json.loads(json.dumps(view))["targets"]
    assert [(target["title"], target["album_title"]) for target in shown] == [
        ("One", "Album One"),
        ("Two", "Album One"),
    ]


# -- the download itself ---------------------------------------------------


async def a_record(prepared=None, pipeline=None, **kwargs):
    prepared = prepared if prepared is not None else await prepared_for()
    pipeline = pipeline if pipeline is not None else StubPipeline()
    return await dl.execute(prepared, pipeline, **kwargs), pipeline


async def test_a_release_is_handed_to_upstream_as_a_release():
    record, pipeline = await a_record()

    assert pipeline.resolved == [("qobuz", "album", "al-1")]
    assert record["targets"][0]["state"] == dl.DOWNLOADED
    assert record["status"] == "complete"


async def test_a_recording_is_handed_to_upstream_as_a_recording():
    prepared = await prepared_for(
        plan=a_plan(releases=(), tracks=(("t3", "al-2", "Three", "Album Two"),))
    )

    record, pipeline = await a_record(prepared)

    assert pipeline.resolved == [("qobuz", "track", "t3")]
    assert record["targets"][0]["kind"] == "track"
    assert record["targets"][0]["state"] == dl.DOWNLOADED


async def test_a_refused_target_is_never_asked_for():
    prepared = await prepared_for(index=a_library(coverage=LibraryCoverage.INCOMPLETE))

    record, pipeline = await a_record(prepared)

    assert pipeline.resolved == []
    assert record["targets"][0]["state"] == dl.UNCERTAIN
    assert record["status"] == "failed"


async def test_a_target_streamrip_already_downloaded_is_skipped():
    record, pipeline = await a_record(
        pipeline=StubPipeline(history={"al-1-1", "al-1-2"})
    )

    assert pipeline.ripped == []
    assert record["targets"][0]["state"] == dl.SKIPPED_BY_HISTORY


async def test_a_target_the_provider_will_not_serve_is_unavailable():
    record, _pipeline = await a_record(pipeline=StubPipeline(unavailable={"al-1"}))

    assert record["targets"][0]["state"] == dl.UNAVAILABLE


async def test_a_target_upstream_has_no_handler_for_is_unsupported():
    record, _pipeline = await a_record(pipeline=StubPipeline(unsupported={"al-1"}))

    assert record["targets"][0]["state"] == dl.UNSUPPORTED


async def test_a_resolution_that_fails_costs_only_that_target():
    prepared = await prepared_for(
        plan=a_plan(
            releases=(("al-1", "Album One"), ("al-2", "Album Two")),
            tracks=(("t4", "al-3", "Four", "Album Three"),),
        ),
        report=a_report(
            album("al-1", "Album One", tracks=(track("t1", "One"),)),
            album("al-2", "Album Two", tracks=(track("t3", "Three"),)),
            album("al-3", "Album Three", tracks=(track("t4", "Four"),)),
        ),
    )

    record, _pipeline = await a_record(prepared, pipeline=StubPipeline(boom={"al-1"}))

    states = {target["id"]: target["state"] for target in record["targets"]}
    assert states == {"al-1": dl.FAILED, "al-2": dl.DOWNLOADED, "t4": dl.DOWNLOADED}
    assert record["status"] == "partial"


async def test_a_download_that_fails_is_failed_and_not_downloaded():
    record, _pipeline = await a_record(pipeline=StubPipeline(fail_tracks={"al-1-1"}))

    assert record["targets"][0]["state"] == dl.FAILED
    assert record["status"] == "failed"


async def test_a_pipeline_that_stops_marks_what_it_was_given():
    record, _pipeline = await a_record(
        pipeline=StubPipeline(raise_on_rip=RuntimeError("the disk is full"))
    )

    assert record["targets"][0]["state"] == dl.FAILED
    assert record["status"] == "failed"


async def test_cancellation_before_anything_runs_downloads_nothing():
    cancel = asyncio.Event()
    cancel.set()

    record, pipeline = await a_record(cancel=cancel)

    assert pipeline.resolved == []
    assert record["targets"][0]["state"] == dl.CANCELLED
    assert record["status"] == "cancelled"


async def test_cancellation_during_the_download_keeps_what_was_done():
    record, _pipeline = await a_record(
        pipeline=StubPipeline(raise_on_rip=asyncio.CancelledError())
    )

    assert record["status"] == "cancelled"
    assert record["targets"][0]["state"] == dl.CANCELLED


async def test_cancellation_keeps_what_it_finished_and_calls_no_rest_failed():
    """A release half downloaded when the server stops.

    What arrived is kept and said so per recording; what never started is
    `not_attempted`, not a failure, and the target is cancelled rather than
    failed: the run did not break, it was stopped.
    """
    pipeline = StubPipeline(history={"al-1-1"}, raise_on_rip=asyncio.CancelledError())

    record, _pipeline = await a_record(pipeline=pipeline)

    target = record["targets"][0]
    assert record["status"] == "cancelled"
    assert target["state"] == dl.CANCELLED
    assert target["detail"] == "1 of 2 track(s) downloaded; the run was cancelled"
    assert [(track["id"], track["state"]) for track in target["tracks"]] == [
        ("al-1-1", dl.DOWNLOADED),
        ("al-1-2", dl.NOT_ATTEMPTED),
    ]


async def test_a_limit_leaves_the_rest_unattempted():
    prepared = await prepared_for(
        plan=a_plan(
            releases=(("al-1", "Album One"), ("al-2", "Album Two")),
        ),
        report=a_report(
            album("al-1", "Album One", tracks=(track("t1", "One"),)),
            album("al-2", "Album Two", tracks=(track("t2", "Two"),)),
        ),
    )

    record, pipeline = await a_record(prepared, limit=1)

    assert pipeline.resolved == [("qobuz", "album", "al-1")]
    states = {target["id"]: target["state"] for target in record["targets"]}
    assert states == {"al-1": dl.DOWNLOADED, "al-2": dl.NOT_ATTEMPTED}
    assert record["status"] == "partial"


class ReportedIds(StubPipeline):
    """A pipeline whose releases resolve to the identifiers the report gave."""

    def __init__(self, ids: dict[str, tuple[str, ...]], **kwargs):
        super().__init__(**kwargs)
        self.ids = ids

    async def resolve(self, source: str, media_type: str, item_id: str):
        self.resolved.append((source, media_type, item_id))
        return Resolved(object(), self.ids.get(item_id, ()))


async def test_a_limit_is_spent_on_what_history_leaves_to_do():
    """A limit counts downloads, not targets looked at.

    The preview applies the cap to what streamrip's history has not got, and the
    execution applied it to everything: a limit of one could spend its slot on
    the release the pipeline then skipped, and download nothing, after the
    confirmation had said one would be fetched.
    """
    prepared = await prepared_for(
        plan=a_plan(
            releases=(("al-1", "Album One"), ("al-2", "Album Two")),
        ),
        report=a_report(
            album("al-1", "Album One", tracks=(track("t1", "One"),)),
            album("al-2", "Album Two", tracks=(track("t2", "Two"),)),
        ),
    )
    prepared.history = a_history(downloaded=["t1"])

    view = dl.preview(prepared, limit=1)
    assert view["totals"]["executable"] == 1
    assert view["totals"]["run"] == 1
    assert view["totals"]["deferred"] == 0

    pipeline = ReportedIds({"al-1": ("t1",), "al-2": ("t2",)}, history=("t1",))
    record = await dl.execute(prepared, pipeline, limit=1)

    assert pipeline.resolved == [("qobuz", "album", "al-2")]
    states = {target["id"]: target["state"] for target in record["targets"]}
    assert states == {"al-1": dl.SKIPPED_BY_HISTORY, "al-2": dl.DOWNLOADED}
    assert record["totals"]["run"] == view["totals"]["run"] == 1
    assert record["totals"]["executable"] == view["totals"]["executable"] == 1
    assert record["totals"]["skipped"] == view["totals"]["skipped"] == 1


async def test_a_record_does_not_claim_navidrome_has_it():
    record, _pipeline = await a_record()

    assert any("not what the library holds" in note for note in record["notes"])
    assert record["revalidation"]["library"]["verified"] is True


async def test_a_record_carries_no_credentials():
    record, _pipeline = await a_record()
    text = json.dumps(record, ensure_ascii=False).casefold()

    assert "password" not in text
    assert "token" not in text
    assert "http" not in text


async def test_a_record_is_json():
    record, _pipeline = await a_record()
    assert json.loads(json.dumps(record))["execution_id"] == record["execution_id"]


# -- execution records -----------------------------------------------------


def a_record_document(**overrides) -> dict:
    record = {
        "schema_version": dl.SCHEMA_VERSION,
        "execution_id": EXECUTION,
        "selection_id": PLAN,
        "scan_id": SCAN,
        "source": "qobuz",
        "started_at": "2026-03-01T00:00:00Z",
        "status": "partial",
        "destination": "/tmp/streamrip-downloads",
        "counts": {dl.DOWNLOADED: 1, dl.FAILED: 1},
        "totals": {"targets": 2, "executable": 2},
        "notes": [],
        "targets": [
            {
                "kind": "release",
                "source": "qobuz",
                "id": "al-1",
                "album_id": "al-1",
                "title": "Album One",
                "classification": "missing_album",
                "state": dl.DOWNLOADED,
            },
            {
                "kind": "track",
                "source": "qobuz",
                "id": "t3",
                "album_id": "al-2",
                "title": "Three",
                "album_title": "Album Two",
                "classification": "missing",
                "state": dl.FAILED,
            },
        ],
    }
    record.update(overrides)
    return record


def test_a_record_is_written_atomically(tmp_path):
    path = dl.write(tmp_path, a_record_document())

    assert path.is_file()
    assert path.parent.name == "executions"
    assert not list(path.parent.glob("*.tmp"))
    assert json.loads(path.read_text(encoding="utf-8"))["execution_id"] == EXECUTION


def test_records_are_listed_newest_first_and_only_ours(tmp_path):
    for execution_id in (EXECUTION, "20250101T000000Z-dddddd"):
        dl.write(tmp_path, a_record_document(execution_id=execution_id))
    (dl.executions_dir(tmp_path) / "notes.txt").write_text("mine", encoding="utf-8")

    found = dl.list_records(tmp_path)

    assert [info.execution_id for info in found] == [
        EXECUTION,
        "20250101T000000Z-dddddd",
    ]
    assert found[0].downloaded == 1
    assert found[0].targets == 2


def test_a_written_record_reads_back_with_its_summary(tmp_path):
    dl.write(tmp_path, a_record_document())

    record = dl.read(tmp_path, EXECUTION)
    facts = dl.summary(record)

    assert facts["status"] == "partial"
    assert facts["counts"] == {dl.DOWNLOADED: 1, dl.FAILED: 1}
    assert facts["selection_id"] == PLAN


def test_an_execution_id_that_is_a_path_is_refused(tmp_path):
    with pytest.raises(dl.DownloadError, match="not an execution id"):
        dl.read(tmp_path, "../../etc/passwd")
    with pytest.raises(dl.DownloadError, match="not an execution id"):
        dl.write(tmp_path, a_record_document(execution_id="../escape"))


def test_a_record_that_is_not_there_says_so(tmp_path):
    with pytest.raises(dl.DownloadError, match="no execution"):
        dl.read(tmp_path, EXECUTION)


# -- retry and resumption --------------------------------------------------


def test_a_retry_proposes_only_what_did_not_get_through():
    plan = dl.retry_plan(a_record_document(), created_at=1_700_000_000.0)

    assert [release["album_id"] for release in plan["releases"]] == []
    assert [track["track_id"] for track in plan["tracks"]] == ["t3"]
    assert plan["totals"] == {"releases": 0, "tracks": 1}
    assert plan["scan_id"] == SCAN
    assert "execution " in plan["provenance"]["origin"]


def test_a_retry_keeps_the_classification_the_report_gave():
    record = a_record_document()
    record["targets"][1]["state"] = dl.CANCELLED

    plan = dl.retry_plan(record, created_at=1_700_000_000.0)

    assert plan["tracks"][0]["state"] == "missing"
    assert plan["tracks"][0]["album_id"] == "al-2"


def test_a_retry_names_itself_and_validates_against_the_same_report():
    record = a_record_document()
    record["targets"][0]["state"] = dl.NOT_ATTEMPTED

    plan = dl.retry_plan(record, created_at=1_700_000_000.0)
    validation = dl.validate(plan, a_report())

    assert plan["selection_id"] != record["selection_id"]
    assert dl.selections.NAME.match(f"{plan['selection_id']}.json")
    assert validation.problems == ()
    assert [target.id for target in validation.targets] == ["al-1", "t3"]


def test_a_retry_of_a_settled_execution_proposes_nothing():
    record = a_record_document()
    for target in record["targets"]:
        target["state"] = dl.DOWNLOADED

    plan = dl.retry_plan(record, created_at=1_700_000_000.0)

    assert plan["releases"] == []
    assert plan["tracks"] == []


# -- where files may go ----------------------------------------------------


def test_the_configured_destination_is_accepted(tmp_path):
    sandbox = tmp_path / "Sandbox" / "Downloads"

    destination = dl.check_destination(sandbox, config_directory=tmp_path / "config")

    assert destination.path == sandbox.resolve()


def test_a_relative_destination_is_refused():
    with pytest.raises(dl.DownloadError, match="relative"):
        dl.check_destination("Downloads", config_directory=Path("/tmp/config"))


def test_an_empty_destination_is_refused():
    with pytest.raises(dl.DownloadError, match="no download folder"):
        dl.check_destination("", config_directory=Path("/tmp/config"))


def test_a_destination_inside_the_configuration_is_refused(tmp_path):
    with pytest.raises(dl.DownloadError, match="configuration directory"):
        dl.check_destination(tmp_path, config_directory=tmp_path)


def test_a_configuration_directory_behind_a_link_still_refuses(tmp_path):
    """`--config-path` may be a link or a relative path; the folder is the same.

    The destination was resolved before it was compared and the configuration
    directory was not, so a link between the two let the guard pass.
    """
    real = tmp_path / "real-config"
    real.mkdir()
    link = tmp_path / "config"
    link.symlink_to(real, target_is_directory=True)

    with pytest.raises(dl.DownloadError, match="configuration directory"):
        dl.check_destination(real / "media", config_directory=link)


def test_a_destination_inside_any_streamrip_configuration_is_refused(
    tmp_path, monkeypatch
):
    """The real home is not touched: a made-up one stands in for it."""
    configs = tmp_path / "config"
    production = configs / "streamrip-navidrome"
    production.mkdir(parents=True)
    monkeypatch.setattr(dl, "_CONFIG_DIR", configs)

    with pytest.raises(dl.DownloadError, match="streamrip configuration"):
        dl.check_destination(production, config_directory=tmp_path / "elsewhere")


def test_a_destination_inside_the_checkout_is_refused():
    with pytest.raises(dl.DownloadError, match="checkout"):
        dl.check_destination(
            Path(__file__).parent, config_directory=Path("/tmp/config")
        )


def test_the_home_folder_and_the_root_are_refused():
    with pytest.raises(dl.DownloadError, match="home folder"):
        dl.check_destination(Path.home(), config_directory=Path("/tmp/config"))
    with pytest.raises(dl.DownloadError, match="not a place for files"):
        dl.check_destination("/", config_directory=Path("/tmp/config"))


def test_a_protected_folder_is_refused(tmp_path):
    library = tmp_path / "Music"
    library.mkdir()

    with pytest.raises(dl.DownloadError, match="protected folder"):
        dl.check_destination(
            library / "Artist",
            config_directory=tmp_path / "config",
            protected=(library,),
        )


def test_a_symlink_is_resolved_before_the_check(tmp_path):
    library = tmp_path / "Music"
    library.mkdir()
    link = tmp_path / "downloads"
    link.symlink_to(library)

    with pytest.raises(dl.DownloadError, match="protected folder"):
        dl.check_destination(
            link, config_directory=tmp_path / "config", protected=(library,)
        )


def test_an_allowed_root_bounds_the_destination(tmp_path):
    sandbox = tmp_path / "Sandbox"
    (sandbox / "Downloads").mkdir(parents=True)
    elsewhere = tmp_path / "Elsewhere"
    elsewhere.mkdir()

    assert (
        dl.check_destination(
            sandbox / "Downloads",
            config_directory=tmp_path / "config",
            allowed=(sandbox,),
        ).path
        == (sandbox / "Downloads").resolve()
    )
    with pytest.raises(dl.DownloadError, match="not inside any of the folders"):
        dl.check_destination(
            elsewhere, config_directory=tmp_path / "config", allowed=(sandbox,)
        )


# -- overlap, editions, and other ways a plan can be read ------------------


def test_a_recording_covered_by_a_selected_release_is_not_listed_twice():
    validation = dl.validate(
        a_plan(
            releases=(("al-1", "Album One"),),
            tracks=(("t1", "al-1", "One", "Album One"),),
        ),
        a_report(),
    )

    assert validation.problems == ()
    assert [target.kind for target in validation.targets] == ["release"]
    assert any("covered by a selected release" in note for note in validation.notes)


def test_an_additional_track_of_an_expanded_release_is_a_target_of_its_own():
    """An edition the library partly has: only the extra recording is chosen."""
    report = a_report(
        album(
            "al-5",
            "Deluxe",
            "additional_tracks",
            tracks=(track("t5", "Bonus"), track("t6", "Owned", "confirmed")),
        )
    )

    validation = dl.validate(
        a_plan(releases=(), tracks=(("t5", "al-5", "Bonus", "Deluxe"),)), report
    )

    assert validation.problems == ()
    assert [target.id for target in validation.targets] == ["t5"]


def test_nothing_in_the_download_service_imports_a_web_framework():
    source = Path(dl.__file__).read_text(encoding="utf-8").casefold()

    assert "import flask" not in source
    assert "from flask" not in source
    assert "import click" not in source
    # Nothing of the terminal layer: its commands, or its click group.
    assert "from ..rip.cli" not in source
    assert "from ..rip.options" not in source


def test_upstream_is_reached_only_through_the_pipeline_adapter():
    source = Path(dl.__file__).read_text(encoding="utf-8")

    # One import of Main, and one place that builds one: the adapter's own
    # context manager. Nothing above that line knows what upstream is made of.
    assert source.count("from ..rip.main import Main") == 1
    assert source.count("Main(self._config") == 1
    assert source.index("Main(self._config") > source.index("class UpstreamPipeline")


# -- the adapter itself, without a download --------------------------------
#
# `UpstreamPipeline` is the only class that knows what upstream is made of, so
# it is exercised for the parts that need no `Main`: which ids an item will be
# recorded under, and where its answers come from.


class FakePendingTrack:
    def __init__(self, track_id):
        self.id = track_id


class FakeMeta:
    id = "t3"


class FakeSingle:
    id = "t3"
    meta = FakeMeta()


def test_an_album_is_recorded_under_its_pending_tracks():
    album = type(
        "Album", (), {"tracks": [FakePendingTrack("a1"), FakePendingTrack("a2")]}
    )()

    assert dl._track_ids(album) == ("a1", "a2")


def test_a_single_is_recorded_under_its_own_id():
    assert dl._track_ids(FakeSingle()) == ("t3",)


def test_an_item_with_nothing_to_do_is_history():
    assert (
        dl._in_history(StubPipeline(), "qobuz", Resolved(object(), (), skipped=4))
        is True
    )
    assert dl._in_history(StubPipeline(), "qobuz", Resolved(object(), ())) is False


def test_the_adapter_refuses_to_work_before_it_is_open():
    pipeline = dl.UpstreamPipeline(config=None)

    with pytest.raises(dl.DownloadError, match="not open"):
        pipeline._require()


class FakeFailedTable:
    @staticmethod
    def contains(**items):
        return items["id"] == "t2"


class FakeDatabase:
    failed = FakeFailedTable()

    def downloaded(self, source, track_id):
        return (source, track_id) == ("qobuz", "t1")


def test_the_adapter_asks_the_database_who_is_downloaded():
    class FakeMain:
        database = FakeDatabase()

    pipeline = dl.UpstreamPipeline(config=None)
    pipeline._main = FakeMain()

    assert pipeline.downloaded("qobuz", "t1") is True
    assert pipeline.downloaded("qobuz", "t9") is False
    assert pipeline.failed("qobuz", "t2") is True
    assert pipeline.failed("qobuz", "t3") is False


# -- a release is the one that was chosen, in its own identifiers -----------


def _client(*track_ids: str, title: str = "Album One"):
    """A service that answers a release with these recordings."""

    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": title,
                "streamable": True,
                "tracks_count": len(track_ids),
                "tracks": [
                    {"id": track_id, "title": f"Song {n}"}
                    for n, track_id in enumerate(track_ids, 1)
                ],
            }

    return Client()


async def test_a_release_that_lost_a_recording_keeps_its_count_and_is_refused():
    """Two tracks then, two now, and not the same two: not the same release."""
    prepared = await prepared_for(client=_client("t1", "t9"), provider=True)

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert "no longer holds 1 of the 2 recording(s)" in check.detail


async def test_a_release_that_gained_a_recording_is_refused():
    prepared = await prepared_for(client=_client("t1", "t2", "t3"), provider=True)

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert "now holds 1 recording(s) it did not hold" in check.detail


async def test_a_release_whose_recordings_are_the_same_is_ready():
    """The titles may be said differently; the identifiers decide."""
    prepared = await prepared_for(client=_client("t1", "t2"), provider=True)

    check = prepared.checks[0]
    assert check.state == dl.READY
    assert check.detail == ""


async def test_a_release_without_identifiers_falls_back_to_the_stated_count():
    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": True,
                "tracks_count": 2,
                "tracks": [],
            }

    prepared = await prepared_for(client=Client(), provider=True)

    assert prepared.checks[0].state == dl.READY


# -- what came of each recording of a release -------------------------------


async def test_a_release_records_what_came_of_each_of_its_recordings():
    pipeline = StubPipeline(fail_tracks={"al-1-2"})

    record, _pipeline = await a_record(pipeline=pipeline)

    target = record["targets"][0]
    assert target["state"] == dl.FAILED
    assert target["detail"] == "1 of 2 track(s) downloaded; the rest failed"
    assert [(track["id"], track["state"]) for track in target["tracks"]] == [
        ("al-1-1", dl.DOWNLOADED),
        ("al-1-2", dl.FAILED),
    ]
    assert target["tracks"][0]["title"] is None  # a recording the report did not name


async def test_a_recording_upstream_says_nothing_about_is_not_claimed():
    class Pipeline(StubPipeline):
        async def rip(self, items):
            self.ripped.append(tuple(item.track_ids for item in items))
            # It records neither a download nor a failure.

    pipeline = Pipeline()

    record, _pipeline = await a_record(pipeline=pipeline)

    target = record["targets"][0]
    assert target["state"] == dl.NOT_ATTEMPTED
    assert [track["state"] for track in target["tracks"]] == [
        dl.NOT_ATTEMPTED,
        dl.NOT_ATTEMPTED,
    ]


# -- a run that stopped at its own limit ------------------------------------


def a_pair():
    """A plan with two releases in it, and the report that supports them."""
    report = a_report(
        album(
            "al-1",
            "Album One",
            tracks=(track("t1", "One"), track("t2", "Two")),
        ),
        album("al-2", "Album Two", tracks=(track("t3", "Three"),)),
    )
    plan = a_plan(
        releases=(("al-1", "Album One"), ("al-2", "Album Two")),
    )
    return plan, report


async def prepared_pair():
    plan, report = a_pair()
    return await prepared_for(plan=plan, report=report)


async def test_a_limit_is_a_limit_and_not_a_failure():
    prepared = await prepared_pair()

    record, _pipeline = await a_record(prepared, limit=1)
    facts = dl.summary(record)

    assert record["status"] == "partial"
    assert record["totals"] == {
        "targets": 2,
        "executable": 2,
        "skipped": 0,
        "run": 1,
        "deferred": 1,
    }
    assert facts["deferred"] == 1
    assert facts["failed"] == 0
    assert facts["limited"] is True
    assert [target["state"] for target in record["targets"]] == [
        dl.DOWNLOADED,
        dl.NOT_ATTEMPTED,
    ]
    assert record["targets"][1]["detail"] == dl.BEYOND_LIMIT


async def test_a_run_that_failed_is_not_called_limited():
    prepared = await prepared_pair()

    record, _pipeline = await a_record(
        prepared, limit=1, pipeline=StubPipeline(fail_tracks={"al-1-1", "al-1-2"})
    )
    facts = dl.summary(record)

    assert facts["failed"] == 1
    assert facts["limited"] is False


def test_a_record_from_before_the_totals_reads_as_limited():
    """A record written by an older version says it in its targets, not its totals."""
    record = a_record_document(
        totals={"targets": 2, "executable": 2},
        counts={dl.DOWNLOADED: 1, dl.NOT_ATTEMPTED: 1},
        targets=[
            {
                "kind": "release",
                "source": "qobuz",
                "id": "al-1",
                "album_id": "al-1",
                "title": "Album One",
                "classification": "missing_album",
                "state": dl.DOWNLOADED,
                "detail": "2 track(s) downloaded",
            },
            {
                "kind": "release",
                "source": "qobuz",
                "id": "al-2",
                "album_id": "al-2",
                "title": "Album Two",
                "classification": "missing_album",
                "state": dl.NOT_ATTEMPTED,
                "detail": dl.BEYOND_LIMIT,
            },
        ],
    )

    facts = dl.summary(record)

    assert facts["deferred"] == 1
    assert facts["limited"] is True


async def test_a_preview_of_a_limited_run_says_what_it_will_fetch():
    """The page and the terminal are told what the limit will fetch, not the total."""
    view = dl.preview(await prepared_pair(), limit=1)

    assert view["totals"] == {
        "targets": 2,
        "executable": 2,
        "skipped": 0,
        "refused": 0,
        "run": 1,
        "deferred": 1,
    }
    assert [target["deferred"] for target in view["targets"]] == [False, True]


def test_the_quality_of_the_plan_is_the_one_provider_s_quality():
    class Session:
        qobuz = SimpleNamespace(quality=3)
        tidal = SimpleNamespace(quality=2)

    found = dl.quality_for(SimpleNamespace(session=Session()), "qobuz")

    assert found == {"source": "qobuz", "level": 3, "label": "FLAC up to 24-bit/96 kHz"}


# -- streamrip's own history, beside library ownership ------------------------


class HistoryTable:
    """Upstream's table, as `contains` is asked: by download key, or by columns."""

    def __init__(self, keys=(), rows=()):
        self.keys = set(keys)
        self.rows = set(rows)

    def contains(self, **where):
        if "id" in where and len(where) == 1:
            return where["id"] in self.keys
        return (
            where.get("source"),
            where.get("media_type"),
            where.get("id"),
        ) in self.rows


def a_history(downloaded=(), failed=(), source: str = "qobuz") -> dl.History:
    """The history the pipeline would read, without a database file."""
    return dl.History(
        downloads=HistoryTable(
            keys={dl.db.download_key(source, track_id) for track_id in downloaded}
        ),
        failures=HistoryTable(
            rows={(source, "track", track_id) for track_id in failed}
        ),
    )


def test_a_target_upstream_history_has_is_not_promised():
    """The real case: preview offered a release the pipeline would then skip."""
    prepared = asyncio.run(prepared_for())
    prepared.history = a_history(downloaded=["t1", "t2"])

    view = dl.preview(prepared)

    assert view["totals"] == {
        "targets": 1,
        "executable": 0,
        "refused": 0,
        "skipped": 1,
        "run": 0,
        "deferred": 0,
    }
    assert view["counts"][dl.SKIPPED_BY_HISTORY] == 1
    target = view["targets"][0]
    assert target["state"] == "skipped_by_history"
    assert target["detail"] == "streamrip's download history already has it"
    assert target["history"] == {"state": "all", "downloaded": 2, "tracks": 2}


def test_a_release_only_partly_in_history_is_still_executable():
    prepared = asyncio.run(prepared_for())
    prepared.history = a_history(downloaded=["t1"])

    view = dl.preview(prepared)

    assert view["totals"]["executable"] == 1
    assert view["totals"]["skipped"] == 0
    assert view["targets"][0]["history"] == {
        "state": "some",
        "downloaded": 1,
        "tracks": 2,
    }


def test_without_a_readable_history_nothing_is_claimed():
    view = dl.preview(asyncio.run(prepared_for()))

    assert view["totals"]["executable"] == 1
    assert view["totals"]["skipped"] == 0
    assert view["targets"][0]["history"]["state"] == "unknown"


def test_a_history_of_another_provider_is_not_this_one():
    prepared = asyncio.run(prepared_for())
    prepared.history = a_history(downloaded=["t1", "t2"], source="tidal")

    assert dl.preview(prepared)["totals"]["executable"] == 1


def test_a_record_of_a_skipped_target_counts_it_as_skipped():
    prepared = asyncio.run(prepared_for())
    prepared.history = a_history(downloaded=["t1", "t2"])

    # Upstream's history is keyed by the ids the pipeline resolves, not by the
    # report's: the stub resolves an album to "<album>-<n>".
    pipeline = StubPipeline(history=("al-1-1", "al-1-2"))
    record = asyncio.run(dl.execute(prepared, pipeline))

    assert record["counts"][dl.SKIPPED_BY_HISTORY] == 1
    assert record["totals"]["executable"] == 0
    assert record["totals"]["skipped"] == 1
    facts = dl.summary(record)
    assert facts["skipped"] == 1
    assert facts["failed"] == 0
    assert facts["limited"] is False


def test_a_target_history_holds_is_skipped_not_deferred():
    """Past the limit and in history are two different things.

    A target the pipeline will skip is not "left for a later run": the
    confirmation counted it as such, and offered it as work still to do.
    """
    prepared = asyncio.run(prepared_for())
    prepared.history = a_history(downloaded=["t1", "t2"])

    view = dl.preview(prepared, limit=1)

    assert view["targets"][0]["state"] == "skipped_by_history"
    assert view["targets"][0]["deferred"] is False
    assert view["totals"]["deferred"] == 0
    assert view["totals"]["skipped"] == 1


def test_only_what_the_limit_leaves_out_is_deferred():
    prepared = asyncio.run(
        prepared_for(
            plan=a_plan(releases=(("al-1", "Album One"), ("al-2", "Album Two"))),
            report=a_report(
                album("al-1", "Album One", tracks=(track("t1", "One"),)),
                album("al-2", "Album Two", tracks=(track("t2", "Two"),)),
            ),
        )
    )

    view = dl.preview(prepared, limit=1)

    assert [target["deferred"] for target in view["targets"]] == [False, True]
    assert view["totals"]["deferred"] == 1
    assert view["totals"]["run"] == 1


def test_a_failed_download_in_history_is_a_separate_fact():
    history = a_history(failed=["t2"])

    assert history.failed("qobuz", "t2") is True
    assert history.failed("qobuz", "t1") is False
    assert history.downloaded("qobuz", "t2") is False


def test_the_history_is_read_from_upstream_s_own_tables(tmp_path):
    """No second history: the file upstream writes, asked questions."""
    from streamrip import db

    path = tmp_path / "downloads.db"
    db.Downloads(str(path)).add(
        (db.download_key("qobuz", "t1"), str(tmp_path / "x.flac"))
    )
    config = SimpleNamespace(
        session=SimpleNamespace(
            database=SimpleNamespace(
                downloads_path=str(path),
                failed_downloads_path=str(tmp_path / "failed.db"),
            )
        )
    )

    history = dl.history_for(config)

    assert history is not None
    assert history.downloaded("qobuz", "t1") is True
    assert history.downloaded("qobuz", "t2") is False
    assert history.downloaded("tidal", "t1") is False  # ids are per source
    assert history.failed("qobuz", "t1") is False  # nothing recorded as failed


def test_a_history_file_that_is_not_there_is_no_history(tmp_path):
    config = SimpleNamespace(
        session=SimpleNamespace(
            database=SimpleNamespace(
                downloads_path=str(tmp_path / "nothing.db"),
                failed_downloads_path="",
            )
        )
    )

    assert dl.history_for(config) is None
    assert not (tmp_path / "nothing.db").exists()  # and it is not created


def test_reading_the_history_makes_no_database(tmp_path):
    """A preview reads the history; it does not bring one into being.

    Upstream's tables create themselves when opened, and the failed-downloads
    table was opened whatever it was: reading a selection's history wrote a
    database into the configuration directory of a machine that had none.
    """
    from streamrip import db

    path = tmp_path / "downloads.db"
    db.Downloads(str(path)).add(
        (db.download_key("qobuz", "t1"), str(tmp_path / "x.flac"))
    )
    failures = tmp_path / "failed.db"
    config = SimpleNamespace(
        session=SimpleNamespace(
            database=SimpleNamespace(
                downloads_path=str(path),
                failed_downloads_path=str(failures),
            )
        )
    )

    history = dl.history_for(config)

    assert history is not None
    assert history.downloaded("qobuz", "t1") is True
    assert history.failed("qobuz", "t1") is False  # no table: no failure recorded
    assert not failures.exists()


# -- what the release holds now, and what the run may claim about it ---------


async def test_a_release_the_report_never_inspected_is_not_downloaded_blind():
    """Not one recording known, and no service read: nothing can be checked."""
    prepared = await prepared_for(
        plan=a_plan(),
        report=a_report(album("al-1", "Album One", tracks=())),
    )

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert "no recordings of this release" in check.detail
    assert prepared.ready == ()


async def test_a_release_whose_service_answer_has_no_titles_is_refused():
    """Obtained, then validated: ids without titles cannot be checked at all.

    A Qobuz album answer lists its recordings by identifier only, so a release
    the report never inspected still has nothing to look up in the library. It is
    refused with that reason instead of being fetched whole on the report's word.
    """

    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": True,
                "tracks_count": 2,
                "tracks": [
                    {"id": "new-1", "title": "One"},
                    {"id": "new-2", "title": "Two"},
                ],
            }

    prepared = await prepared_for(
        plan=a_plan(),
        report=a_report(album("al-1", "Album One", tracks=())),
        client=Client(),
        provider=True,
    )

    check = prepared.checks[0]
    assert check.state == dl.UNCERTAIN
    assert "gave a title for every recording" in check.detail
    assert prepared.ready == ()


async def test_a_service_that_lists_nothing_leaves_the_release_unchecked():
    class Client:
        async def get_metadata(self, item_id, media_type):
            return {
                "id": item_id,
                "title": "Album One",
                "streamable": True,
                "tracks_count": None,
                "tracks": [],
            }

    prepared = await prepared_for(
        plan=a_plan(),
        report=a_report(album("al-1", "Album One", tracks=())),
        client=Client(),
        provider=True,
    )

    assert prepared.checks[0].state == dl.UNCERTAIN
    assert "no recordings of this release" in prepared.checks[0].detail


# -- a request that failed is not a release the provider dropped ------------


async def test_a_resolution_that_fails_is_a_failure_not_a_refusal():
    """`None` is the service saying no; a raised error is this run's problem."""
    prepared = await prepared_for()

    record, _pipeline = await a_record(prepared, pipeline=StubPipeline(boom={"al-1"}))

    assert record["targets"][0]["state"] == dl.FAILED
    assert dl.FAILED in dl.RETRYABLE


async def test_a_target_the_service_will_not_serve_says_it_did_not_resolve_it():
    prepared = await prepared_for()

    record, _pipeline = await a_record(
        prepared, pipeline=StubPipeline(unavailable={"al-1"})
    )

    assert record["targets"][0]["state"] == dl.UNAVAILABLE
    assert "did not resolve it" in record["targets"][0]["detail"]


# -- a pipeline that stops keeps what it did --------------------------------


class HalfwayPipeline(StubPipeline):
    """Records one target as downloaded, then gives up on the run."""

    async def rip(self, items) -> None:
        for item in items:
            for track_id in item.track_ids:
                self.history.add(track_id)
        raise RuntimeError("the disk went away")


async def test_a_pipeline_that_stops_keeps_what_it_downloaded():
    prepared = await prepared_for(
        plan=a_plan(releases=(("al-1", "Album One"), ("al-2", "Album Two"))),
        report=a_report(
            album("al-1", "Album One", tracks=(track("t1", "One"),)),
            album("al-2", "Album Two", tracks=(track("t2", "Two"),)),
        ),
    )
    pipeline = HalfwayPipeline()

    record = await dl.execute(prepared, pipeline)

    states = {target["id"]: target["state"] for target in record["targets"]}
    # Both were recorded as downloaded before the pipeline gave up, and history
    # is the evidence: a run must not call fetched content failed.
    assert states == {"al-1": dl.DOWNLOADED, "al-2": dl.DOWNLOADED}
    assert record["counts"].get(dl.FAILED, 0) == 0


async def test_a_target_with_nothing_in_history_is_failed_when_the_pipeline_stops():
    prepared = await prepared_for()

    class Broken(StubPipeline):
        async def rip(self, items) -> None:
            raise RuntimeError("the pipeline stopped")

    record, _pipeline = await a_record(prepared, pipeline=Broken())

    assert record["targets"][0]["state"] == dl.FAILED
    assert "the pipeline stopped" in record["targets"][0]["detail"]


# -- records are files, and a file holds anything --------------------------


def a_stored_record(tmp_path: Path, **overrides) -> str:
    record = a_record_document(**overrides)
    path = dl.write(tmp_path, record)
    return path.stem


def test_a_record_from_another_schema_is_refused(tmp_path):
    execution = a_stored_record(tmp_path, schema_version=99)

    with pytest.raises(dl.DownloadError, match="schema 99"):
        dl.read(tmp_path, execution)


def test_a_record_whose_name_and_id_disagree_is_refused(tmp_path):
    execution = a_stored_record(tmp_path)
    path = dl.executions_dir(tmp_path) / f"{execution}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["execution_id"] = "20260101T000000Z-aaaaaa"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(dl.DownloadError, match="disagree"):
        dl.read(tmp_path, execution)


def test_a_record_that_does_not_say_its_schema_is_refused(tmp_path):
    execution = a_stored_record(tmp_path, schema_version="2")

    with pytest.raises(dl.DownloadError, match="which schema"):
        dl.read(tmp_path, execution)


def test_a_record_with_nonsense_counts_summarises_as_zero():
    facts = dl.summary({"counts": {"failed": "many", "downloaded": None}, "totals": []})

    assert facts["failed"] == 0
    assert facts["counts"]["downloaded"] == 0
    assert facts["deferred"] == 0


# -- folders below the destination -----------------------------------------


def test_a_link_below_the_destination_that_leads_out_of_it_is_refused(tmp_path):
    """The guard resolves the root; what upstream creates under it is checked too."""
    root = tmp_path / "downloads"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (root / "An Artist").symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(dl.DownloadError, match="write through it"):
        dl.check_destination(root, config_directory=tmp_path / "config")


def test_a_link_below_the_destination_that_stays_inside_is_fine(tmp_path):
    root = tmp_path / "downloads"
    root.mkdir()
    (root / "real").mkdir()
    (root / "An Artist").symlink_to(root / "real", target_is_directory=True)

    assert dl.check_destination(root, config_directory=tmp_path / "config").path == root
