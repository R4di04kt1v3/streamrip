"""Report reading, filtering and comparing: offline, on documents in a temp dir.

The documents here are built by hand, so what a filter or a difference does is
tested against a shape rather than against a scan: no Navidrome, no provider, no
network, and the clock is the test's own.
"""

import json
from pathlib import Path

import pytest

from streamrip.navidrome import report as reports

SCAN = "20260101T000000Z-aaaaaa"
OTHER = "20260201T000000Z-bbbbbb"


# -- builders --------------------------------------------------------------


def track(
    track_id: str,
    title: str,
    state: str = "confirmed",
    *,
    isrc: str | None = None,
    evidence=None,
) -> dict:
    return {
        "id": track_id,
        "title": title,
        "state": state,
        "local_id": "lt1" if state == "confirmed" else None,
        "isrc": isrc,
        "evidence": evidence or [],
    }


def album(
    album_id: str = "al-1",
    title: str = "Album",
    state: str = "missing_album",
    *,
    tracks=(),
    release_types=("album",),
    available=None,
    inspected=True,
    upc: str | None = None,
) -> dict:
    tracks = list(tracks)
    return {
        "state": state,
        "id": album_id,
        "title": title,
        "release_types": list(release_types),
        "year": 2001,
        "edition": None,
        "upc": upc,
        "available": available,
        "local_id": None,
        "tracks_inspected": inspected,
        "same_local_album_as": None,
        "confirmed": sum(1 for item in tracks if item["state"] == "confirmed"),
        "missing": [item["id"] for item in tracks if item["state"] == "missing"],
        "unresolved": [
            item["id"] for item in tracks if item["state"] in {"ambiguous", "unknown"}
        ],
        "local_only": [],
        "reasons": ["no release of this artist in the library has this title"],
        "evidence": [
            {"kind": "title", "weight": "conflicting", "detail": "titles alike 0.10"}
        ],
        "tracks": tracks,
    }


def artist(
    name: str = "Artist",
    *,
    albums=(),
    missing_recordings=(),
    failures=(),
    remote_id: str = "remote-1",
    local_id: str = "ar-1",
) -> dict:
    return {
        "remote": {"id": remote_id, "name": name, "album_count": len(albums)},
        "local": {"id": local_id, "name": name},
        "coverage": "complete",
        "absence_basis": "library",
        "filtered": 0,
        "notes": [],
        "failures": list(failures),
        "states": {},
        "missing_recordings": list(missing_recordings),
        "albums": list(albums),
    }


def document(
    *,
    scan_id: str = SCAN,
    artists=None,
    source: str = "qobuz",
    mode: str = "artists",
    status: str = "complete",
    policy=None,
    absence_basis: str = "library",
    schema: int = reports.SCHEMA_VERSION,
    notes=(),
    failures=(),
    counts=None,
) -> dict:
    artists = [artist()] if artists is None else list(artists)
    return {
        "schema_version": schema,
        "scan_id": scan_id,
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:00:10Z",
        "elapsed_seconds": 10.0,
        "mode": mode,
        "source": source,
        "status": status,
        "policy": policy or {"compilations": False},
        "coverage": {
            "library": "verified",
            "absence_basis": absence_basis,
            "remote": {"complete": len(artists)},
        },
        "counts": counts or {},
        "cache": {"hits": 1, "misses": 2, "enabled": True},
        "requests": {"provider_operations": 3},
        "timings": {"inventory_seconds": 0.1},
        "notes": list(notes),
        "failures": list(failures),
        "artists": artists,
    }


def v1_document() -> dict:
    """A document as version 1 wrote one: track ids, album evidence, no tracks."""
    document_ = document(
        artists=[
            artist(
                albums=[
                    {
                        "state": "missing_album",
                        "id": "al-1",
                        "title": "Album",
                        "release_types": ["album"],
                        "year": 2001,
                        "edition": None,
                        "upc": "123",
                        "local_id": None,
                        "tracks_inspected": True,
                        "same_local_album_as": None,
                        "confirmed": 0,
                        "missing": ["t1", "t2"],
                        "unresolved": ["t3"],
                        "local_only": [],
                        "reasons": ["no release of this artist has this title"],
                        "evidence": [
                            {
                                "kind": "title",
                                "weight": "strong",
                                "detail": "same title",
                            }
                        ],
                    }
                ]
            )
        ]
    )
    document_["schema_version"] = 1
    return document_


def a_recording(title: str, isrc: str | None = None) -> dict:
    return {
        "title": title,
        "isrc": isrc,
        "releases": [{"source": "qobuz", "id": "al-1", "title": "Album"}],
    }


# -- schema versions -------------------------------------------------------


def test_a_version_one_report_is_read_with_its_ids_and_without_evidence():
    upgraded = reports.normalize(v1_document())

    assert upgraded["schema_version"] == reports.SCHEMA_VERSION
    assert upgraded["upgraded_from"] == 1
    album_ = upgraded["artists"][0]["albums"][0]
    assert [item["id"] for item in album_["tracks"]] == ["t1", "t2", "t3"]
    assert [item["state"] for item in album_["tracks"]] == [
        "missing",
        "missing",
        "unknown",
    ]
    assert all(item["evidence"] == [] for item in album_["tracks"])
    assert album_["evidence_complete"] is False
    # The album's own evidence was stored and is kept as it was.
    assert album_["evidence"][0]["detail"] == "same title"


def test_a_current_report_normalizes_to_itself():
    document_ = document(artists=[artist(albums=[album(tracks=[track("t1", "Song")])])])
    assert reports.normalize(document_) == document_


def test_a_newer_schema_is_refused_rather_than_misread():
    with pytest.raises(reports.ReportError, match="newer streamrip"):
        reports.schema_of({"schema_version": 99})


def test_a_schema_that_is_not_a_number_is_refused():
    with pytest.raises(reports.ReportError, match="schema_version"):
        reports.schema_of({"schema_version": "one"})


# -- summaries -------------------------------------------------------------


def test_a_summary_counts_what_the_document_holds():
    facts = reports.summary(
        document(
            artists=[
                artist(
                    albums=[
                        album(
                            "al-1",
                            "One",
                            "missing_album",
                            tracks=[track("t1", "A", "missing")],
                        ),
                        album("al-2", "Two", "complete", tracks=[track("t2", "B")]),
                    ],
                    missing_recordings=[a_recording("A", "USAAA0000001")],
                )
            ]
        )
    )

    assert facts["scan_id"] == SCAN
    assert facts["counts"]["artists"] == 1
    assert facts["counts"]["releases"] == 2
    assert facts["counts"]["states"] == {"missing_album": 1, "complete": 1}
    assert facts["counts"]["missing_recordings"] == 1
    assert facts["status"] == "complete"


# -- filtering -------------------------------------------------------------


def three_artists() -> dict:
    return document(
        artists=[
            artist(
                "First",
                remote_id="r1",
                local_id="l1",
                albums=[
                    album(
                        "al-1",
                        "Gone",
                        "missing_album",
                        tracks=[track("t1", "A", "missing")],
                    ),
                    album("al-2", "Here", "complete", tracks=[track("t2", "B")]),
                ],
            ),
            artist(
                "Second",
                remote_id="r2",
                local_id="l2",
                albums=[
                    album(
                        "al-3",
                        "Maybe",
                        "uncertain_match",
                        tracks=[track("t3", "C", "unknown")],
                    ),
                    album(
                        "al-4",
                        "Single",
                        "additional_tracks",
                        release_types=["single"],
                        tracks=[track("t4", "D", "missing"), track("t5", "E")],
                    ),
                ],
            ),
            artist(
                "Third",
                remote_id="r3",
                local_id="l3",
                albums=[
                    album("al-5", "Away", "unavailable", available=False),
                ],
            ),
        ]
    )


def test_filtering_by_artist_keeps_only_that_artist():
    filtered = reports.filter_report(three_artists(), artist="second")

    assert [entry["remote"]["name"] for entry in filtered["artists"]] == ["Second"]
    assert filtered["counts"]["releases"] == 2


def test_filtering_by_a_japanese_name_uses_the_original_characters():
    document_ = document(artists=[artist("サンプル", remote_id="r9")])

    assert reports.filter_report(document_, artist="サンプル")["counts"]["artists"] == 1
    assert (
        reports.filter_report(document_, artist="Sample Artist")["counts"]["artists"]
        == 0
    )


def test_filtering_by_album_state():
    filtered = reports.filter_report(three_artists(), album_state="missing_album")

    assert [
        album_["id"] for entry in filtered["artists"] for album_ in entry["albums"]
    ] == ["al-1"]


def test_filtering_by_track_state_keeps_only_those_tracks():
    filtered = reports.filter_report(three_artists(), track_state="unknown")

    albums = [album_ for entry in filtered["artists"] for album_ in entry["albums"]]
    assert [album_["id"] for album_ in albums] == ["al-3"]
    assert [item["id"] for item in albums[0]["tracks"]] == ["t3"]


def test_filtering_by_release_type():
    filtered = reports.filter_report(three_artists(), release_type="single")

    albums = [album_ for entry in filtered["artists"] for album_ in entry["albums"]]
    assert [album_["id"] for album_ in albums] == ["al-4"]


def test_missing_only_keeps_what_the_library_is_short_of():
    filtered = reports.filter_report(three_artists(), missing_only=True)

    albums = [album_ for entry in filtered["artists"] for album_ in entry["albums"]]
    assert [album_["id"] for album_ in albums] == ["al-1", "al-4"]


def test_uncertain_and_unavailable_filters():
    uncertain = reports.filter_report(three_artists(), uncertain_only=True)
    unavailable = reports.filter_report(three_artists(), unavailable_only=True)

    assert [
        album_["id"] for entry in uncertain["artists"] for album_ in entry["albums"]
    ] == ["al-3"]
    assert [
        album_["id"] for entry in unavailable["artists"] for album_ in entry["albums"]
    ] == ["al-5"]


def test_failures_only_keeps_artists_with_failures():
    document_ = document(
        artists=[
            artist("Fine", remote_id="r1"),
            artist(
                "Broken",
                remote_id="r2",
                failures=[
                    {"kind": "album", "entity": "qobuz:al-9", "detail": "timeout"}
                ],
            ),
        ]
    )

    filtered = reports.filter_report(document_, failures_only=True)

    assert [entry["remote"]["name"] for entry in filtered["artists"]] == ["Broken"]


def test_filtering_never_touches_the_stored_document():
    original = three_artists()
    snapshot = json.dumps(original, sort_keys=True)

    reports.filter_report(original, artist="First", missing_only=True)

    assert json.dumps(original, sort_keys=True) == snapshot


def test_filtering_recomputes_the_counts_and_records_the_filter():
    filtered = reports.filter_report(three_artists(), artist="Second")

    assert filtered["counts"]["releases"] == 2
    assert filtered["counts"]["artists"] == 1
    assert filtered["filter"]["artist"] == "Second"
    assert filtered["filter"]["missing_only"] is False


def test_a_filtered_document_is_still_valid_json():
    text = json.dumps(reports.filter_report(three_artists(), missing_only=True))
    assert json.loads(text)["counts"]["releases"] == 2


# -- differences -----------------------------------------------------------


def test_two_runs_of_the_same_scan_show_no_change():
    change = reports.diff(three_artists(), three_artists())

    assert change["comparable"] is True
    assert change["new_releases"] == []
    assert change["newly_missing_recordings"] == []
    assert change["changes_are_unverified"] is False


def test_a_recording_that_became_missing_is_named():
    before = document(artists=[artist(albums=[album(tracks=[track("t1", "A")])])])
    after = document(
        artists=[
            artist(
                albums=[
                    album(tracks=[track("t1", "A", "missing", isrc="USAAA0000001")])
                ],
                missing_recordings=[a_recording("A", "USAAA0000001")],
            )
        ]
    )

    change = reports.diff(before, after)

    assert [item["isrc"] for item in change["newly_missing_recordings"]] == [
        "USAAA0000001"
    ]
    assert change["recordings_now_present"] == []


def test_a_recording_that_became_present_is_named():
    before = document(
        artists=[
            artist(
                albums=[album(tracks=[track("t1", "A", "missing")])],
                missing_recordings=[a_recording("A", "USAAA0000001")],
            )
        ]
    )
    after = document(artists=[artist(albums=[album(tracks=[track("t1", "A")])])])

    change = reports.diff(before, after)

    assert [item["isrc"] for item in change["recordings_now_present"]] == [
        "USAAA0000001"
    ]
    assert change["newly_missing_recordings"] == []


def test_punctuation_variants_of_one_recording_are_one_recording():
    before = document(
        artists=[
            artist(
                albums=[album(tracks=[track("t1", "FORBIDDEN-PIZZA!", "missing")])],
                missing_recordings=[a_recording("FORBIDDEN-PIZZA!")],
            )
        ]
    )
    after = document(
        artists=[
            artist(
                albums=[album(tracks=[track("t1", "Forbidden Pizza!", "missing")])],
                missing_recordings=[a_recording("Forbidden Pizza!")],
            )
        ]
    )

    change = reports.diff(before, after)

    assert change["newly_missing_recordings"] == []
    assert change["recordings_now_present"] == []


def test_a_new_release_and_a_release_no_longer_listed():
    before = document(artists=[artist(albums=[album("al-1", "One")])])
    after = document(artists=[artist(albums=[album("al-2", "Two")])])

    change = reports.diff(before, after)

    assert [item["id"] for item in change["new_releases"]] == ["al-2"]
    assert [item["id"] for item in change["releases_no_longer_listed"]] == ["al-1"]


def test_a_change_of_state_is_reported_with_both_states():
    before = document(
        artists=[artist(albums=[album("al-1", "One", "uncertain_match")])]
    )
    after = document(artists=[artist(albums=[album("al-1", "One", "missing_album")])])

    change = reports.diff(before, after)

    assert change["state_changes"] == [
        {
            "id": "al-1",
            "title": "One",
            "before": "uncertain_match",
            "after": "missing_album",
        }
    ]


def test_a_change_of_availability_is_reported():
    before = document(artists=[artist(albums=[album("al-1", "One", available=True)])])
    after = document(artists=[artist(albums=[album("al-1", "One", available=False)])])

    change = reports.diff(before, after)

    assert change["availability_changes"] == [
        {"id": "al-1", "title": "One", "before": True, "after": False}
    ]


def test_a_different_provider_makes_the_comparison_unverified():
    before = document()
    after = document(source="tidal")

    change = reports.diff(before, after)

    assert change["comparable"] is False
    assert change["changes_are_unverified"] is True
    assert any("provider" in reason for reason in change["reasons"])


def test_a_different_scan_mode_makes_the_comparison_unverified():
    change = reports.diff(document(mode="artists"), document(mode="all"))

    assert change["comparable"] is False
    assert any("scan mode" in reason for reason in change["reasons"])


def test_a_different_policy_makes_the_comparison_unverified():
    change = reports.diff(
        document(policy={"compilations": False}),
        document(policy={"compilations": True}),
    )

    assert change["comparable"] is False
    assert any("release policy" in reason for reason in change["reasons"])


def test_a_scan_that_did_not_finish_makes_the_comparison_unverified():
    change = reports.diff(document(), document(status="cancelled"))

    assert change["comparable"] is False
    assert any("cancelled" in reason for reason in change["reasons"])


def test_two_different_artists_are_not_comparable():
    before = document(artists=[artist("One", remote_id="r1")])
    after = document(artists=[artist("Two", remote_id="r2")])

    change = reports.diff(before, after)

    assert change["comparable"] is False
    assert any("different artists" in reason for reason in change["reasons"])


def test_a_different_absence_basis_is_reported():
    before = document(absence_basis="library", artists=[artist("One", remote_id="r1")])
    after = document(absence_basis="artist", artists=[artist("One", remote_id="r1")])

    change = reports.diff(before, after)

    assert any("absence differently" in reason for reason in change["reasons"])


def test_comparing_an_older_report_says_its_evidence_is_thin():
    before = v1_document()
    after = reports.normalize(v1_document())

    change = reports.diff(before, after)

    assert change["comparable"] is True
    assert any("per-track evidence" in note for note in change["notes"])


def test_a_difference_is_valid_json():
    change = reports.diff(v1_document(), v1_document())
    assert json.loads(json.dumps(change))["comparable"] is True


# -- reading from disk -----------------------------------------------------


def test_a_report_id_that_is_a_path_is_refused(tmp_path):
    with pytest.raises(reports.ReportError, match="not a scan id"):
        reports.read(tmp_path, "../../etc/passwd")


def test_reading_a_report_that_is_not_there_says_so(tmp_path):
    with pytest.raises(reports.ReportError, match="no report"):
        reports.read(tmp_path, SCAN)


def test_a_version_one_report_on_disk_is_read_and_filtered(tmp_path):
    path = reports.reports_dir(tmp_path) / f"{SCAN}.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(v1_document()), encoding="utf-8")

    document_ = reports.read(tmp_path, SCAN)
    filtered = reports.filter_report(document_, missing_only=True)

    assert reports.schema_of(document_) == 1
    assert filtered["counts"]["releases"] == 1
    # The ids are the report's; the states are what its id lists said.
    tracks = filtered["artists"][0]["albums"][0]["tracks"]
    assert [item["id"] for item in tracks] == ["t1", "t2", "t3"]
    assert [item["state"] for item in tracks] == ["missing", "missing", "unknown"]


def test_a_scan_id_that_is_a_path_writes_nothing(tmp_path):
    """The id names the file, so it is checked to be one.

    `write` was the one writer that took the document's own word for it, while
    `read` and the pruning both require the name's shape.
    """
    target = tmp_path / "config"
    target.mkdir()
    document_ = document()
    document_["scan_id"] = "../escaped"

    with pytest.raises(reports.ReportError, match="scan id"):
        reports.write(target, document_)

    assert not (tmp_path / "escaped.json").exists()
    assert list(reports.reports_dir(target).glob("*.json")) == []


def test_listing_reports_carries_their_schema(tmp_path):
    reports.write(tmp_path, document(scan_id=SCAN))
    old = v1_document()
    old["scan_id"] = OTHER
    (reports.reports_dir(tmp_path) / f"{OTHER}.json").write_text(
        json.dumps(old), encoding="utf-8"
    )

    found = {info.scan_id: info.schema for info in reports.list_reports(tmp_path)}

    assert found == {SCAN: reports.SCHEMA_VERSION, OTHER: 1}


def test_a_report_is_written_with_each_track_and_its_evidence(tmp_path):
    """The point of schema 2: the report survives the cache that produced it."""
    from streamrip.navidrome.models import (
        AlbumComparison,
        AlbumState,
        ArtistComparison,
        Evidence,
        RemoteAlbum,
        RemoteArtist,
        RemoteTrack,
        TrackComparison,
        TrackState,
    )

    remote = RemoteTrack(source="qobuz", id="t1", album_id="al-1", title="Song")
    comparison = AlbumComparison(
        remote=RemoteAlbum(source="qobuz", id="al-1", title="Album"),
        state=AlbumState.MISSING_ALBUM,
        tracks=(
            TrackComparison(
                remote=remote,
                state=TrackState.MISSING,
                evidence=(
                    Evidence("absence", "strong", "no recording of it anywhere"),
                ),
            ),
        ),
    )
    document_ = reports.build(
        scan_id=SCAN,
        started_at=0.0,
        finished_at=1.0,
        mode="artists",
        source="qobuz",
        status="complete",
        policy={},
        library_coverage="verified",
        absence_basis="library",
        artists=(
            ArtistComparison(
                remote=RemoteArtist("qobuz", "r1", "A"), albums=(comparison,)
            ),
        ),
        failures=(),
        notes=(),
        cache={},
        requests={},
        timings={},
        counts={},
    )
    path = reports.write(tmp_path, document_)

    stored = json.loads(path.read_text(encoding="utf-8"))
    entry = stored["artists"][0]["albums"][0]["tracks"][0]
    assert entry["id"] == "t1"
    assert entry["state"] == "missing"
    assert entry["evidence"][0]["detail"] == "no recording of it anywhere"
    assert stored["schema_version"] == reports.SCHEMA_VERSION


def test_filtering_by_artist_accepts_the_stored_name(tmp_path):
    reports.write(
        tmp_path,
        document(
            artists=[
                artist("First", remote_id="r1", local_id="l1"),
                artist("Second", remote_id="r2", local_id="l2"),
            ]
        ),
    )
    document_ = reports.read(tmp_path, SCAN)

    assert len(reports.filter_report(document_, artist="Second")["artists"]) == 1


def test_report_paths_are_the_configuration_directory(tmp_path):
    assert reports.reports_dir(tmp_path) == Path(tmp_path) / "navidrome" / "reports"
