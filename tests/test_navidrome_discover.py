"""What a stored report means, as the discovery half of the tab reads it.

`streamrip/navidrome/discover.py` decides nothing about matching: it reads a
report the comparison wrote and says what it found, what may be chosen, and what
"download everything missing" would contain. These tests are about that reading
— labels, empty reasons, eligibility, deduplication, and the refusals — with
reports built here rather than by a scan, so nothing is requested and nothing is
compared twice.
"""

import pytest

from streamrip.navidrome import discover
from streamrip.navidrome import selection as selections

ARTIST = "1234567"
SOURCE = "qobuz"


def a_track(
    track_id: str,
    title: str,
    *,
    state: str = "missing",
    isrc: str | None = None,
    duration_ms: int = 200_000,
    number: int = 1,
    disc: int = 1,
) -> dict:
    return {
        "id": track_id,
        "title": title,
        "state": state,
        "local_id": None if state == "missing" else f"local-{track_id}",
        "disc_number": disc,
        "track_number": number,
        "isrc": isrc,
        "duration_ms": duration_ms,
        "available": True,
        "duration_delta_ms": None,
        "evidence": [],
    }


def an_album(
    album_id: str,
    title: str,
    *,
    state: str = "missing_album",
    year: int = 2021,
    types=("single",),
    tracks=None,
    inspected: bool = True,
    available=True,
    edition=None,
    image=None,
    reason="",
) -> dict:
    # A release the library has holds recordings it has; one it lacks holds
    # recordings it lacks. The fixture follows the state unless told otherwise.
    default = "confirmed" if state in {"complete", "equivalent_edition"} else "missing"
    tracks = (
        tracks
        if tracks is not None
        else [a_track(f"{album_id}-t1", f"{title} A", state=default)]
    )
    return {
        "state": state,
        "id": album_id,
        "title": title,
        "release_types": list(types),
        "year": year,
        "edition": edition,
        "upc": None,
        "available": available,
        "local_id": None if state != "complete" else f"local-{album_id}",
        "tracks_inspected": inspected,
        "same_local_album_as": None,
        "confirmed": sum(1 for track in tracks if track["state"] == "confirmed"),
        "missing": [t["id"] for t in tracks if t["state"] == "missing"],
        "unresolved": [
            t["id"] for t in tracks if t["state"] in {"ambiguous", "unknown"}
        ],
        "local_only": [],
        "reasons": [reason] if reason else [],
        "evidence": [],
        "image": image,
        "tracks": tracks,
    }


def a_report(
    *,
    albums=None,
    remote=("1234567", "Sample Artist", 3),
    local=("ar-1", "Sample Artist"),
    notes=(),
    failures=(),
    filtered=0,
    source=SOURCE,
    status="complete",
) -> dict:
    albums = albums if albums is not None else [an_album("al-1", "Missing Ones")]
    missing_title = "Missing Ones"
    return {
        "schema_version": 2,
        "scan_id": "20260101T000000Z-abcdef",
        "started_at": "2026-01-01T00:00:00Z",
        "finished_at": "2026-01-01T00:01:00Z",
        "elapsed_seconds": 60.0,
        "mode": "artists",
        "source": source,
        "status": status,
        "policy": {
            "albums": True,
            "singles": True,
            "eps": True,
            "live": True,
            "remixes": True,
            "compilations": False,
        },
        "coverage": {"library": "verified", "absence_basis": "library", "remote": {}},
        "counts": {"artists": 1, "releases": len(albums), "missing_recordings": 1},
        "library": {"artists": 1, "releases": 10, "tracks": 100},
        "cache": {},
        "requests": {},
        "timings": {},
        "notes": list(notes),
        "failures": list(failures),
        "artists": [
            {
                "remote": (
                    None
                    if remote is None
                    else {"id": remote[0], "name": remote[1], "album_count": remote[2]}
                ),
                "local": (
                    None if local is None else {"id": local[0], "name": local[1]}
                ),
                "coverage": "complete" if remote else "failed",
                "absence_basis": "library",
                "filtered": filtered,
                "notes": list(notes),
                "failures": list(failures),
                "states": {},
                "missing_recordings": (
                    [
                        {
                            "title": missing_title,
                            "isrc": None,
                            "releases": [
                                {
                                    "source": source,
                                    "id": albums[0]["id"],
                                    "title": albums[0]["title"],
                                }
                            ],
                        }
                    ]
                    if albums
                    else []
                ),
                "albums": albums,
            }
        ],
    }


# -- who the report is about --------------------------------------------------


def test_an_artist_is_found_by_the_services_id_or_the_librarys():
    document = a_report()

    assert discover.find(document, artist_id=ARTIST).name == "Sample Artist"
    assert discover.find(document, artist_id="ar-1").name == "Sample Artist"
    assert discover.find(document, artist_id="nobody") is None


def test_a_report_of_an_unresolved_name_still_names_the_library_artist():
    """`Aiobahn +81` was compared and never resolved: it is still that artist."""
    document = a_report(remote=None, notes=("2 artist(s) could be this name",))

    artist = discover.find(document, artist_id="ar-1")

    assert artist is not None
    assert artist.resolved is False
    assert artist.local_name == "Sample Artist"


# -- what the page shows ------------------------------------------------------


def test_every_state_of_a_release_has_words_of_its_own():
    states = [
        (f"al-{index}", state)
        for index, state in enumerate(
            [
                "complete",
                "equivalent_edition",
                "missing_album",
                "partial_album",
                "additional_tracks",
                "uncertain_match",
                "unavailable",
                "scan_error",
            ]
        )
    ]
    document = a_report(
        albums=[an_album(key, f"R{key}", state=state) for key, state in states]
    )

    view = discover.discography(document)

    labels = {release["state"]: release["label"] for release in view["releases"]}
    assert labels["complete"] == "In your library"
    assert labels["equivalent_edition"] == "Recordings already in your library"
    assert labels["missing_album"] == "Missing"
    assert labels["partial_album"] == "Partly in your library"
    assert labels["additional_tracks"] == "Your copy is shorter"
    assert labels["uncertain_match"] == "Needs review"
    assert labels["unavailable"] == "Not on the service"
    assert labels["scan_error"] == "Could not be read"


def test_a_discography_is_ordered_newest_first_and_the_same_every_time():
    document = a_report(
        albums=[
            an_album("al-a", "Older", year=2019),
            an_album("al-b", "Newer", year=2024),
            an_album("al-c", "Same year, after it by title", year=2024),
            an_album("al-d", "No date at all", year=None),
        ]
    )

    first = discover.discography(document)
    again = discover.discography(document)

    assert [release["title"] for release in first["releases"]] == [
        "Newer",
        "Same year, after it by title",
        "Older",
        "No date at all",
    ]
    assert first == again


def test_the_counts_say_what_is_missing_and_what_is_not_inspected():
    document = a_report(
        albums=[
            an_album("al-1", "Here", state="complete"),
            an_album("al-2", "Recordings here", state="equivalent_edition"),
            an_album("al-3", "Missing", state="missing_album"),
            an_album(
                "al-4",
                "Partly",
                state="partial_album",
                tracks=[
                    a_track("al-4-t1", "Kept", state="confirmed"),
                    a_track("al-4-t2", "Gone", number=2),
                ],
            ),
            an_album(
                "al-5",
                "Never read",
                state="uncertain_match",
                inspected=False,
                tracks=[],
            ),
        ]
    )

    counts = discover.discography(document)["counts"]

    assert counts["releases"] == 5
    assert counts["complete"] == 1
    assert counts["equivalent"] == 1
    assert counts["missing"] == 1
    assert counts["partial"] == 1
    assert counts["uncertain"] == 1
    assert counts["missing_tracks"] == 2  # al-3's one and al-4's one
    assert counts["not_inspected"] == 1
    assert counts["missing_recordings"] == 1  # as the report deduplicated them


def test_what_may_be_chosen_is_what_the_report_established():
    document = a_report(
        albums=[
            an_album("al-1", "Here", state="complete"),
            an_album("al-2", "Recordings here", state="equivalent_edition"),
            an_album("al-3", "Missing", state="missing_album"),
            an_album(
                "al-4",
                "Partly",
                state="partial_album",
                tracks=[
                    a_track("al-4-t1", "Kept", state="confirmed"),
                    a_track("al-4-t2", "Gone", number=2),
                ],
            ),
            an_album("al-5", "Review", state="uncertain_match"),
            an_album("al-6", "Unavailable", state="unavailable"),
            an_album("al-7", "Never read", state="missing_album", inspected=False),
        ]
    )

    releases = {
        release["id"]: release for release in discover.discography(document)["releases"]
    }

    assert releases["al-3"]["eligible"] is True
    # A partly owned release offers its missing recordings, never itself.
    assert releases["al-4"]["eligible"] is False
    assert releases["al-4"]["track_ids"] == ["al-4-t2"]
    assert [track["eligible"] for track in releases["al-4"]["tracks"]] == [False, True]
    for refused in ("al-1", "al-2", "al-5", "al-6", "al-7"):
        assert releases[refused]["eligible"] is False, refused
    assert "never inspected" in releases["al-7"]["reason"]


def test_a_release_carries_the_reports_own_reasons():
    document = a_report(
        albums=[an_album("al-1", "Contradicted", reason="its UPC is another release's")]
    )

    release = discover.discography(document)["releases"][0]

    assert release["reason"] == "its UPC is another release's"


# -- why a discography is empty -----------------------------------------------


def test_an_unresolved_artist_says_so_rather_than_naming_zero_releases():
    document = a_report(remote=None, albums=[], notes=("2 artists could be this one",))

    view = discover.discography(document)

    assert view["counts"]["releases"] == 0
    assert "several names could be this one" in view["empty_because"]
    assert view["artist"]["resolved"] is False


def test_a_catalog_the_service_lists_and_the_scan_did_not_read_says_so():
    """`album_count` 3 with no release read is a short read, not an empty catalog."""
    document = a_report(remote=(ARTIST, "Sample Artist", 3), albums=[])

    worded = discover.discography(document)["empty_because"]

    assert "3 release(s)" in worded
    assert "incomplete" in worded


def test_a_genuinely_empty_catalog_is_not_a_failure():
    document = a_report(remote=(ARTIST, "Sample Artist", 0), albums=[])

    assert discover.discography(document)["empty_because"] == (
        "the service lists no releases for this artist"
    )


def test_a_policy_that_filtered_everything_out_is_named():
    document = a_report(remote=(ARTIST, "Sample Artist", 4), albums=[], filtered=4)

    assert "release-type policy" in discover.discography(document)["empty_because"]


def test_a_failed_read_is_a_failure_and_says_so():
    document = a_report(
        albums=[],
        failures=({"kind": "catalog", "entity": ARTIST, "detail": "503"},),
    )

    assert "could not be read" in discover.discography(document)["empty_because"]


def test_a_discography_with_releases_has_no_excuse_to_offer():
    assert discover.discography(a_report())["empty_because"] == ""


# -- what "download everything missing" contains ------------------------------


def test_the_bulk_proposal_takes_the_releases_and_the_missing_recordings():
    document = a_report(
        albums=[
            an_album("al-1", "Missing Ones"),
            an_album("al-2", "Here", state="complete"),
            an_album(
                "al-3",
                "Partly",
                state="partial_album",
                tracks=[
                    a_track("al-3-t1", "Kept", state="confirmed"),
                    a_track("al-3-t2", "Gone", number=2, isrc="JPZZ00000002"),
                ],
            ),
            an_album("al-4", "Review", state="uncertain_match"),
        ]
    )

    found = discover.proposal(document)

    assert [release["id"] for release in found["releases"]] == ["al-1"]
    assert [track["id"] for track in found["tracks"]] == ["al-3-t2"]
    assert found["totals"]["releases"] == 1
    assert found["totals"]["tracks"] == 1
    assert found["totals"]["recordings"] == 2


def test_two_editions_of_one_release_are_not_both_proposed():
    """A deluxe edition and its standard issue are the same recordings."""
    document = a_report(
        albums=[
            an_album(
                "al-standard",
                "Same Album",
                tracks=[a_track("s-1", "One"), a_track("s-2", "Two", number=2)],
            ),
            an_album(
                "al-deluxe",
                "Same Album",
                edition="Deluxe Edition",
                tracks=[
                    a_track("d-1", "One"),
                    a_track("d-2", "Two", number=2),
                    a_track("d-3", "Bonus", number=3),
                    a_track("d-4", "Bonus Two", number=4),
                ],
            ),
        ]
    )

    found = discover.proposal(document)

    # The most complete edition is proposed; the other is named as skipped.
    assert [release["id"] for release in found["releases"]] == ["al-deluxe"]
    assert [entry["id"] for entry in found["skipped"]] == ["al-standard"]
    assert "another edition" in found["skipped"][0]["why"]


def test_a_recording_the_proposed_release_covers_is_not_proposed_twice():
    document = a_report(
        albums=[
            an_album(
                "al-album",
                "The Album",
                tracks=[a_track("a-1", "The Song", isrc="JPZZ00000001")],
            ),
            an_album(
                "al-single",
                "The Song",
                tracks=[
                    a_track("s-1", "The Song", isrc="JPZZ00000001", state="missing")
                ],
                state="partial_album",
            ),
        ]
    )
    # The single is not a whole release to propose: make it partial with its one
    # recording missing, which is what an already-owned single looks like.
    document["artists"][0]["albums"][1]["state"] = "additional_tracks"

    found = discover.proposal(document)

    assert [release["id"] for release in found["releases"]] == ["al-album"]
    assert found["tracks"] == []
    assert any(
        entry["id"] == "s-1" and "same recording" in entry["why"]
        for entry in found["skipped"]
    )


def test_a_title_only_match_does_not_merge_two_recordings():
    """Two recordings that share a title may differ: only an ISRC merges them."""
    document = a_report(
        albums=[
            an_album(
                "al-album",
                "The Album",
                tracks=[a_track("a-1", "The Song", isrc=None)],
            ),
            an_album(
                "al-single",
                "Other Release",
                state="additional_tracks",
                tracks=[a_track("s-1", "The Song", isrc=None)],
            ),
        ]
    )

    found = discover.proposal(document)

    assert [track["id"] for track in found["tracks"]] == ["s-1"]


def test_punctuation_variants_of_one_title_are_one_release():
    document = a_report(
        albums=[
            an_album("al-1", "FORBIDDEN-PIZZA!", tracks=[a_track("f-1", "One")]),
            an_album("al-2", "Forbidden Pizza", tracks=[a_track("g-1", "One")]),
        ]
    )

    found = discover.proposal(document)

    assert len(found["releases"]) + len(found["skipped"]) == 2
    assert len(found["releases"]) == 1


def test_japanese_titles_are_kept_as_they_are():
    document = a_report(
        albums=[
            an_album("al-1", "テト31世 (Instrumental Version)"),
            an_album("al-2", "花鏑[HANAKABURA]", year=2020),
        ]
    )

    titles = [
        release["title"] for release in discover.discography(document)["releases"]
    ]

    assert "テト31世 (Instrumental Version)" in titles
    assert "花鏑[HANAKABURA]" in titles


def test_the_proposal_says_what_it_covers_and_what_it_leaves_out():
    document = a_report(
        albums=[
            an_album("al-1", "Same", tracks=[a_track("x-1", "One")]),
            an_album("al-2", "Same", tracks=[a_track("y-1", "One")]),
        ]
    )

    found = discover.proposal(document)

    assert "whole discography" in found["scope"]
    assert found["totals"]["skipped"] == 1


def test_nothing_missing_means_an_empty_proposal_with_a_reason():
    document = a_report(albums=[an_album("al-1", "Here", state="complete")])

    found = discover.proposal(document)

    assert found["releases"] == []
    assert found["tracks"] == []
    assert "established as missing" in found["empty_because"]


# -- turning a proposal into a plan ------------------------------------------


def test_a_bulk_choice_is_a_plan_of_the_deduplicated_proposal():
    document = a_report(
        albums=[
            an_album("al-1", "Same", tracks=[a_track("x-1", "One")]),
            an_album("al-2", "Same", tracks=[a_track("y-1", "One")]),
            an_album(
                "al-3",
                "Partly",
                state="partial_album",
                tracks=[a_track("z-1", "Gone")],
            ),
        ]
    )

    choice = discover.choose(document, everything=True)
    plan = choice.plan()

    assert plan["totals"] == {"releases": 1, "tracks": 1}
    assert [entry["album_id"] for entry in plan["releases"]] == ["al-1"]
    assert [entry["track_id"] for entry in plan["tracks"]] == ["z-1"]
    assert any("whole discography" in note for note in plan["notes"])


def test_a_release_choice_is_that_release_and_only_it():
    document = a_report()

    plan = discover.choose(document, release_ids=["al-1"]).plan()

    assert [entry["album_id"] for entry in plan["releases"]] == ["al-1"]
    assert plan["tracks"] == []


def test_a_recording_choice_is_that_recording_not_its_album():
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Partly",
                state="partial_album",
                tracks=[
                    a_track("al-1-t1", "Kept", state="confirmed"),
                    a_track("al-1-t2", "Gone", number=2),
                ],
            )
        ]
    )

    plan = discover.choose(document, track_ids=["al-1-t2"]).plan()

    assert plan["releases"] == []
    assert [entry["track_id"] for entry in plan["tracks"]] == ["al-1-t2"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"release_ids": ["al-1"]}, "not established as missing"),
        ({"release_ids": ["al-nope"]}, "holds no release"),
        ({"track_ids": ["nothing"]}, "no missing recording"),
    ],
)
def test_what_is_not_established_is_refused_in_words(kwargs, message):
    document = a_report(albums=[an_album("al-1", "Here", state="complete")])

    with pytest.raises(selections.SelectionError) as raised:
        discover.choose(document, **kwargs)

    assert message in str(raised.value)


def test_an_uninspected_release_is_not_chosen_whole():
    document = a_report(
        albums=[an_album("al-1", "Never read", inspected=False, state="missing_album")]
    )

    with pytest.raises(selections.SelectionError) as raised:
        discover.choose(document, release_ids=["al-1"])

    assert "never inspected" in str(raised.value)


def test_nothing_to_choose_is_an_empty_selection_the_caller_must_refuse():
    document = a_report(albums=[an_album("al-1", "Here", state="complete")])

    assert discover.choose(document, everything=True).empty is True


def test_a_recording_of_an_unsettled_release_is_shown_and_not_offered():
    """Its own verdict cannot be trusted when the release's identity is not."""
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Review",
                state="uncertain_match",
                tracks=[a_track("al-1-t1", "Maybe Gone")],
            )
        ]
    )

    view = discover.discography(document)
    release = view["releases"][0]

    assert release["tracks"][0]["state"] == "missing"
    assert release["tracks"][0]["eligible"] is False
    assert view["proposal"]["tracks"] == []
    with pytest.raises(selections.SelectionError) as raised:
        discover.choose(document, track_ids=["al-1-t1"])
    assert "is not established" in str(raised.value)


def test_an_unavailable_release_offers_nothing_even_if_its_tracks_look_missing():
    document = a_report(albums=[an_album("al-1", "Gone", state="unavailable")])

    view = discover.discography(document)

    assert view["releases"][0]["eligible"] is False
    assert view["proposal"]["releases"] == []
    assert view["proposal"]["tracks"] == []


# -- editions, by evidence ----------------------------------------------------


def test_same_title_with_different_recordings_is_two_releases():
    """A re-recording is not an edition of the one it shares a title with."""
    document = a_report(
        albums=[
            an_album(
                "al-2019",
                "Same Name",
                tracks=[a_track("a-1", "One", isrc="JPZZ00000001")],
            ),
            an_album(
                "al-2024",
                "Same Name",
                year=2024,
                tracks=[a_track("b-1", "One", isrc="JPZZ00000002")],
            ),
        ]
    )

    found = discover.proposal(document)

    assert [release["id"] for release in found["releases"]] == ["al-2019", "al-2024"]
    assert found["skipped"] == []


def test_same_title_and_titles_but_a_different_take_is_two_releases():
    """No codes to compare: a live take and a studio one are not one release."""
    document = a_report(
        albums=[
            an_album("al-studio", "Same Name", tracks=[a_track("a-1", "One")]),
            an_album(
                "al-live",
                "Same Name",
                tracks=[a_track("b-1", "One (Live)")],
            ),
        ]
    )

    found = discover.proposal(document)

    assert len(found["releases"]) == 2
    assert found["skipped"] == []


def test_a_rerecording_longer_by_a_few_seconds_is_a_different_recording():
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Same Name",
                tracks=[a_track("a-1", "One", duration_ms=200_000)],
            ),
            an_album(
                "al-2",
                "Same Name",
                tracks=[a_track("b-1", "One", duration_ms=206_000)],
            ),
        ]
    )

    assert len(discover.proposal(document)["releases"]) == 2


def test_an_edition_is_one_release_when_the_recordings_agree():
    """The deluxe is the standard plus bonus tracks: one release, the larger."""
    document = a_report(
        albums=[
            an_album(
                "al-standard",
                "Same Name",
                tracks=[
                    a_track("s-1", "One", isrc="JPZZ00000001"),
                    a_track("s-2", "Two", isrc="JPZZ00000002", number=2),
                ],
            ),
            an_album(
                "al-deluxe",
                "Same Name",
                edition="Deluxe",
                tracks=[
                    a_track("d-1", "One", isrc="JPZZ00000001"),
                    a_track("d-2", "Two", isrc="JPZZ00000002", number=2),
                    a_track("d-3", "Bonus", isrc="JPZZ00000003", number=3),
                ],
            ),
        ]
    )

    found = discover.proposal(document)

    assert [release["id"] for release in found["releases"]] == ["al-deluxe"]
    assert [entry["id"] for entry in found["skipped"]] == ["al-standard"]
    assert "same recordings" in found["skipped"][0]["why"]


def test_editions_without_codes_match_on_title_and_time():
    document = a_report(
        albums=[
            an_album(
                "al-standard",
                "Same Name",
                tracks=[a_track("s-1", "One", duration_ms=200_000)],
            ),
            an_album(
                "al-deluxe",
                "Same Name",
                tracks=[
                    a_track("d-1", "One", duration_ms=200_400),
                    a_track("d-2", "Extra", duration_ms=100_000, number=2),
                ],
            ),
        ]
    )

    assert [release["id"] for release in discover.proposal(document)["releases"]] == [
        "al-deluxe"
    ]


# -- what streamrip already downloaded ---------------------------------------


class FakeHistory:
    """Upstream's history, as the interface asks it."""

    def __init__(self, downloaded=(), failed=(), source: str = "qobuz"):
        self.downloaded_ids = set(downloaded)
        self.failed_ids = set(failed)
        self.source = source

    def downloaded(self, source: str, track_id: str) -> bool:
        return source == self.source and track_id in self.downloaded_ids

    def failed(self, source: str, track_id: str) -> bool:
        return source == self.source and track_id in self.failed_ids


def test_a_release_streamrip_downloaded_is_still_missing_from_the_library():
    """The two facts are separate, and the library verdict is not rewritten."""
    document = a_report(
        albums=[an_album("al-1", "Downloaded", tracks=[a_track("t-1", "One")])]
    )
    history = FakeHistory(downloaded=["t-1"])

    view = discover.discography(document, history=history)
    release = view["releases"][0]

    assert release["state"] == "missing_album"  # the library, unchanged
    assert release["label"] == "Missing"
    assert release["download"]["state"] == "in_history"
    assert release["download"]["label"] == "In download history"
    assert release["download"]["history"] == "all"
    assert release["download"]["verified_on_disk"] is False
    assert release["tracks"][0]["download"]["in_history"] is True


def test_a_release_only_partly_downloaded_says_so():
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Half",
                tracks=[a_track("t-1", "One"), a_track("t-2", "Two", number=2)],
            )
        ]
    )

    release = discover.discography(document, history=FakeHistory(downloaded=["t-1"]))[
        "releases"
    ][0]

    assert release["download"]["state"] == "partial_history"
    assert release["download"]["tracks_in_history"] == 1
    assert release["download"]["tracks"] == 2
    assert release["state"] == "missing_album"


def test_the_last_run_says_more_than_history_alone():
    document = a_report(
        albums=[an_album("al-1", "Downloaded", tracks=[a_track("t-1", "One")])]
    )
    runs = {
        ("release", "al-1"): {
            "state": "downloaded",
            "when": "2026-12-04T08:35:11Z",
            "execution_id": "20260101T030000Z-abcdef",
        }
    }

    release = discover.discography(document, runs=runs)["releases"][0]

    assert release["download"]["state"] == "downloaded"
    assert release["download"]["label"] == "Downloaded, not in Navidrome yet"
    assert release["download"]["run"]["execution_id"] == "20260101T030000Z-abcdef"


def test_a_run_that_was_skipped_by_history_is_named_as_that():
    document = a_report(
        albums=[an_album("al-1", "Skipped", tracks=[a_track("t-1", "One")])]
    )

    release = discover.discography(
        document, runs={("release", "al-1"): {"state": "skipped_by_history"}}
    )["releases"][0]

    assert release["download"]["state"] == "in_history"


def test_a_failed_run_is_named_as_a_failure():
    document = a_report(
        albums=[an_album("al-1", "Broken", tracks=[a_track("t-1", "One")])]
    )

    release = discover.discography(
        document,
        runs={
            ("release", "al-1"): {"state": "failed"},
            ("track", "t-1"): {"state": "failed"},
        },
    )["releases"][0]

    assert release["download"]["state"] == "failed"
    assert release["tracks"][0]["download"]["state"] == "failed"


def test_a_release_in_the_library_says_so_on_its_own():
    document = a_report(albums=[an_album("al-1", "Here", state="complete")])

    release = discover.discography(document)["releases"][0]

    assert release["download"]["state"] == "in_library"
    assert release["download"]["history"] == "none"


def test_the_bulk_proposal_leaves_out_what_history_already_has():
    document = a_report(
        albums=[
            an_album(
                "al-done",
                "Already Downloaded",
                tracks=[a_track("d-1", "One")],
            ),
            an_album(
                "al-todo",
                "Still Missing",
                tracks=[a_track("n-1", "Two")],
            ),
            an_album(
                "al-partly",
                "Partly Downloaded",
                state="partial_album",
                tracks=[
                    a_track("p-1", "Kept", state="confirmed"),
                    a_track("p-2", "Also Gone", number=2),
                ],
            ),
        ]
    )

    found = discover.proposal(document, history=FakeHistory(downloaded=["d-1", "p-2"]))

    assert [release["id"] for release in found["releases"]] == ["al-todo"]
    assert found["tracks"] == []
    assert found["totals"]["skipped_history"] == 2
    reasons = {entry["id"]: entry["why"] for entry in found["skipped"]}
    assert "download history" in reasons["al-done"]
    assert "download history" in reasons["p-2"]


def test_the_proposal_without_history_is_what_it_was():
    document = a_report(
        albums=[an_album("al-1", "Missing", tracks=[a_track("t-1", "One")])]
    )

    found = discover.proposal(document)

    assert found["totals"]["releases"] == 1
    assert found["totals"]["skipped_history"] == 0


# -- the library verdict decides what a download label may claim --------------


def a_release(state: str, tracks, *, edition=None, confirmed=None) -> dict:
    """One release of one artist, as a comparison wrote it."""
    album = an_album("al-1", "Russian Cover", state=state, tracks=tracks)
    album["edition"] = edition
    album["confirmed"] = (
        confirmed
        if confirmed is not None
        else sum(1 for track in tracks if track["state"] == "confirmed")
    )
    return album


def labels_of(document, *, history=None, runs=None) -> dict:
    """The pair a card would show: the library's label, and the download's."""
    release = discover.discography(document, history=history, runs=runs)["releases"][0]
    return {
        "state": release["state"],
        "library": release["label"],
        "download_state": release["download"]["state"],
        "download": release["download"]["label"],
        "claim": release["download"]["claim"],
        "history": release["download"]["history"],
        "tracks": [
            (track["state"], track["download"]["label"], track["download"]["claim"])
            for track in release["tracks"]
        ],
    }


def test_a_missing_release_that_was_downloaded_says_pending_import():
    """1. Downloaded, not yet imported: both facts, and no contradiction."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    found = labels_of(document, runs={("release", "al-1"): {"state": "downloaded"}})

    assert found["state"] == "missing_album"
    assert found["library"] == "Missing"
    assert found["download"] == "Downloaded, not in Navidrome yet"
    assert found["claim"] is True


def test_a_later_comparison_that_finds_the_release_silences_the_import_label():
    """2. The same release, imported: the library's word is the only one."""
    document = a_report(
        albums=[a_release("complete", [a_track("t-1", "One", state="confirmed")])]
    )

    found = labels_of(
        document,
        history=FakeHistory(downloaded=["t-1"]),
        runs={("release", "al-1"): {"state": "downloaded"}},
    )

    assert found["library"] == "In your library"
    assert found["download"] == ""  # nothing is pending import any more
    assert found["download_state"] == "in_library"
    assert found["claim"] is False
    assert found["history"] == "all"  # the fact is kept, only not claimed
    assert found["tracks"][0][1:] == ("", False)


def test_recordings_present_elsewhere_silence_it_too():
    """3. The reported case: `equivalent_edition` plus a downloaded release."""
    document = a_report(
        albums=[
            a_release("equivalent_edition", [a_track("t-1", "One", state="confirmed")])
        ]
    )

    found = labels_of(
        document,
        history=FakeHistory(downloaded=["t-1"]),
        runs={("release", "al-1"): {"state": "downloaded"}},
    )

    assert found["library"] == "Recordings already in your library"
    assert found["download"] == ""
    assert found["claim"] is False
    # And the artist summary counts it as an equivalent edition, not as missing.
    view = discover.discography(document)
    assert view["counts"]["equivalent"] == 1
    assert view["counts"]["missing"] == 0


def test_a_partly_imported_release_keeps_the_label_for_what_is_absent():
    """4. Confirmed recordings are in the library; only the missing ones wait."""
    document = a_report(
        albums=[
            a_release(
                "partial_album",
                [
                    a_track("t-1", "One", state="confirmed"),
                    a_track("t-2", "Two", number=2),
                ],
            )
        ]
    )

    found = labels_of(document, history=FakeHistory(downloaded=["t-1", "t-2"]))

    assert found["state"] == "partial_album"
    assert found["download"] == "In download history"
    assert found["history"] == "all"
    # The recording the library has makes no claim; the absent one does.
    assert found["tracks"] == [
        ("confirmed", "", False),
        ("missing", "In download history", True),
    ]


def test_history_alone_claims_nothing_about_the_disk():
    """5. A recording in history is evidence about the past, and says so."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(document, history=FakeHistory(downloaded=["t-1"]))[
        "releases"
    ][0]

    assert release["download"]["label"] == "In download history"
    assert release["download"]["verified_on_disk"] is False


def test_a_failed_comparison_does_not_change_what_the_last_one_said():
    """6. The view comes from the last *successful* comparison, untouched."""
    document = a_report(
        albums=[
            a_release("equivalent_edition", [a_track("t-1", "One", state="confirmed")])
        ]
    )
    before = labels_of(
        document,
        history=FakeHistory(downloaded=["t-1"]),
        runs={("release", "al-1"): {"state": "downloaded"}},
    )
    # A comparison that fails writes a report of what it could read: this one
    # records no release at all, and the page keeps the comparison it had.
    failed = a_report(albums=[])
    failed["status"] = "failed"
    failed["artists"][0]["failures"] = [
        {"kind": "catalog", "entity": "r1", "detail": "503"}
    ]

    after = labels_of(
        document,
        history=FakeHistory(downloaded=["t-1"]),
        runs={("release", "al-1"): {"state": "downloaded"}},
    )

    assert before == after
    assert discover.discography(failed)["releases"] == []
    assert "could not be read" in discover.discography(failed)["empty_because"]


def test_a_recording_that_leaves_the_library_again_is_reported_as_missing():
    """7. Imported once, then gone: the comparison's word wins again."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    found = labels_of(
        document,
        history=FakeHistory(downloaded=["t-1"]),
        runs={("release", "al-1"): {"state": "downloaded"}},
    )

    assert found["library"] == "Missing"
    assert found["download"] == "Downloaded, not in Navidrome yet"


def test_an_unsettled_release_claims_nothing_either_way():
    """`uncertain_match` keeps its doubt: history is kept, no absence is claimed."""
    document = a_report(albums=[a_release("uncertain_match", [a_track("t-1", "One")])])

    found = labels_of(
        document,
        history=FakeHistory(downloaded=["t-1"]),
        runs={("release", "al-1"): {"state": "downloaded"}},
    )

    assert found["library"] == "Needs review"
    assert found["download"] == ""
    assert found["claim"] is False
    assert found["history"] == "all"


def test_no_release_ever_carries_both_an_ownership_and_a_pending_label():
    """The invariant, over every state a comparison can produce."""
    for state in (
        "complete",
        "equivalent_edition",
        "missing_album",
        "partial_album",
        "additional_tracks",
        "uncertain_match",
        "unavailable",
        "scan_error",
    ):
        tracks = [a_track("t-1", "One", state="confirmed")]
        if state in {"missing_album", "partial_album", "additional_tracks"}:
            tracks = [a_track("t-1", "One"), a_track("t-2", "Two", number=2)]
            if state != "missing_album":
                tracks[0]["state"] = "confirmed"
        document = a_report(albums=[a_release(state, tracks)])
        found = labels_of(
            document,
            history=FakeHistory(downloaded=[track["id"] for track in tracks]),
            runs={("release", "al-1"): {"state": "downloaded"}},
        )

        present = found["state"] in {"complete", "equivalent_edition"}
        if present:
            assert found["download"] == "", state
            assert all(label == "" for _, label, _ in found["tracks"]), state
        if found["state"] in {"uncertain_match", "unavailable", "scan_error"}:
            assert found["download"] == "", state
        if found["download"]:
            assert found["state"] in {
                "missing_album",
                "partial_album",
                "additional_tracks",
            }, state


# -- what the last check of a selection found --------------------------------
#
# A check is the freshest thing anyone knows about a selection: the library read
# again, the service asked again. It is not a new comparison, and it does not
# rewrite the old one — it is shown beside it, and it decides whether a target
# may still be offered.


def a_check(
    state: str,
    *,
    detail: str = "",
    conflicts=(),
    checked_at: str = "2026-03-01T00:00:00Z",
) -> dict:
    return {
        "state": state,
        "detail": detail,
        "checked_at": checked_at,
        "selection_id": "20260301T000000Z-cccccc",
        "conflicts": list(conflicts),
    }


def a_conflict(remote_id: str = "t-1") -> dict:
    return {
        "id": "local-9",
        "title": "One",
        "artists": ["Sample Artist"],
        "album_id": "local-album",
        "isrc": ["QZAAA2500002"],
        "duration_ms": 200_000,
        "remote_id": remote_id,
        "remote_title": "One",
        "remote_isrc": "QZBBB2500003",
        "remote_duration_ms": 200_000,
        "remote_artists": ["Sample Artist"],
    }


def test_a_refused_release_is_shown_as_needing_review():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document,
        checks={
            (SOURCE, "release", "al-1"): a_check("uncertain", conflicts=[a_conflict()])
        },
    )["releases"][0]

    # The comparison's own verdict is untouched: it said missing, and it still
    # says missing. What changed is whether this release may be fetched.
    assert release["state"] == "missing_album"
    assert release["label"] == "Missing"
    assert release["needs_review"] is True
    assert release["check"]["state"] == "uncertain"
    assert release["check"]["label"] == "Needs review"
    assert release["eligible"] is True  # the offer is untouched
    assert release["ready"] is False  # and a download would be refused again
    # The conflict is shown with the facts it rests on, both sides of them.
    conflict = release["check"]["conflicts"][0]
    assert conflict["id"] == "local-9"
    assert conflict["album_id"] == "local-album"
    assert conflict["isrc"] == ["QZAAA2500002"]
    assert conflict["remote_isrc"] == "QZBBB2500003"
    assert conflict["duration_ms"] == conflict["remote_duration_ms"] == 200_000


def test_a_refused_recording_is_not_offered_on_its_own():
    document = a_report(
        albums=[
            a_release(
                "partial_album",
                [a_track("t-1", "One", state="confirmed"), a_track("t-2", "Two")],
            )
        ]
    )

    release = discover.discography(
        document,
        checks={
            (SOURCE, "track", "t-2"): a_check(
                "uncertain", conflicts=[a_conflict("t-2")]
            )
        },
    )["releases"][0]
    track = next(item for item in release["tracks"] if item["id"] == "t-2")

    assert track["state"] == "missing"
    assert track["eligible"] is True
    assert track["ready"] is False
    assert track["needs_review"] is True
    assert track["check"]["conflicts"][0]["remote_id"] == "t-2"
    # The recordings the library does hold are unaffected by it.
    assert release["tracks"][0]["check"] == discover.NO_CHECK
    assert release["tracks"][0]["needs_review"] is False


def test_a_recordings_own_review_does_not_hide_the_release():
    """A recording the check refused does not rewrite the release's verdict."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document, checks={(SOURCE, "track", "t-1"): a_check("uncertain")}
    )["releases"][0]

    # The release itself was never checked: what the comparison said of it
    # stands, and its recording carries the newer word.
    assert release["ready"] is True
    assert release["needs_review"] is False
    assert release["tracks"][0]["ready"] is False
    assert release["tracks"][0]["needs_review"] is True


def test_a_check_that_let_it_through_changes_nothing():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document, checks={(SOURCE, "release", "al-1"): a_check("ready")}
    )["releases"][0]

    assert release["ready"] is True
    assert release["needs_review"] is False
    assert release["check"]["label"] == ""
    assert release["check"]["checked_at"] == "2026-03-01T00:00:00Z"


def test_a_recording_the_library_gained_since_the_comparison_is_named_as_that():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document, checks={(SOURCE, "release", "al-1"): a_check("already_present")}
    )["releases"][0]

    assert release["ready"] is False
    assert release["check"]["label"] == "In your library now"


def test_a_release_never_checked_carries_no_check():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(document)["releases"][0]

    assert release["check"] == discover.NO_CHECK
    assert release["needs_review"] is False
    assert release["ready"] is True


def test_a_checks_markup_is_shown_as_text_not_run():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])
    check = a_check("uncertain", detail="<script>alert(1)</script>")

    release = discover.discography(
        document, checks={(SOURCE, "release", "al-1"): check}
    )["releases"][0]

    # It is data: whatever escaping is done is done by whoever renders it.
    assert release["check"]["detail"] == "<script>alert(1)</script>"


# -- a check is an observation at a moment, and only of its own target ------


def test_a_check_made_before_the_comparison_is_not_the_newer_word():
    """The comparison read the library again afterwards: it is what is newer."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document,
        checks={
            (SOURCE, "release", "al-1"): a_check(
                "uncertain", checked_at="2025-12-31T23:59:59Z"
            )
        },
    )["releases"][0]

    assert release["check"] == discover.NO_CHECK
    assert release["ready"] is True


def test_a_check_made_after_the_comparison_is_the_newer_word():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document,
        checks={
            (SOURCE, "release", "al-1"): a_check(
                "uncertain", checked_at="2026-01-01T00:01:01Z"
            )
        },
    )["releases"][0]

    assert release["needs_review"] is True
    assert release["ready"] is False


def test_a_verdict_does_not_travel_to_another_provider():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document, checks={("tidal", "release", "al-1"): a_check("uncertain")}
    )["releases"][0]

    assert release["check"] == discover.NO_CHECK
    assert release["ready"] is True


def test_a_verdict_does_not_travel_to_another_release_or_recording():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])

    release = discover.discography(
        document,
        checks={
            (SOURCE, "release", "al-2"): a_check("uncertain"),
            (SOURCE, "track", "t-2"): a_check("uncertain"),
        },
    )["releases"][0]

    assert release["check"] == discover.NO_CHECK
    assert release["tracks"][0]["check"] == discover.NO_CHECK
    assert release["ready"] is True


def test_a_failed_request_is_a_note_and_never_a_refusal():
    """A timeout says nothing about the recording, so it decides nothing."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])
    check = a_check("uncertain", detail="the service could not be asked: timeout")
    check["transient"] = True
    check["cause"] = "provider_failed"

    release = discover.discography(
        document, checks={(SOURCE, "release", "al-1"): check}
    )["releases"][0]

    assert release["check"]["transient"] is True
    assert release["check"]["label"] == ""
    assert release["ready"] is True
    assert release["needs_review"] is False
    # What it did say is still shown: it explains the last run, not a verdict.
    assert "could not be asked" in release["check"]["detail"]


def test_a_refusal_is_named_after_the_evidence_that_was_short():
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])
    check = a_check("uncertain", detail="the release's recordings came without credits")
    check["cause"] = "credits_missing"

    release = discover.discography(
        document, checks={(SOURCE, "release", "al-1"): check}
    )["releases"][0]

    assert release["check"]["cause"] == "credits_missing"
    assert release["check"]["detail"].startswith("the release's recordings came")


# -- what a card can read without guessing ---------------------------------


def test_every_target_carries_a_conflicts_list_even_when_nothing_was_checked():
    """A card reads `.conflicts.length` on every release and every recording.

    It did, and a target whose check was `{}` threw inside the template: the
    Tracks button turned to "Hide" over an empty card. "Never checked" is an
    answer, and an empty list of conflicts is a list.
    """
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Partly Here",
                state="additional_tracks",
                tracks=[
                    a_track("t-1", "One", state="confirmed"),
                    a_track("t-2", "Two"),
                ],
            ),
            an_album(
                "al-2",
                "Owned",
                state="complete",
                tracks=[a_track("t-3", "Three", state="confirmed")],
            ),
        ]
    )

    view = discover.discography(document)

    by_id = {release["id"]: release for release in view["releases"]}
    assert set(by_id) == {"al-1", "al-2"}
    for release in by_id.values():
        assert release["check"] == discover.NO_CHECK
        assert release["check"]["conflicts"] == []
        assert release["tracks"]
        for track in release["tracks"]:
            assert track["check"] == discover.NO_CHECK
            assert track["check"]["conflicts"] == []


def test_a_check_older_than_the_comparison_is_an_answer_with_its_lists():
    """Superseded is still shaped like an answer: nothing was learnt *since*."""
    document = a_report(albums=[a_release("missing_album", [a_track("t-1", "One")])])
    stale = a_check(
        "uncertain", detail="an older run", checked_at="2025-12-01T00:00:00Z"
    )

    release = discover.discography(
        document, checks={(SOURCE, "release", "al-1"): stale}
    )["releases"][0]

    assert release["check"] == discover.NO_CHECK
    assert release["ready"] is True


def test_every_known_recording_is_listed_whatever_it_may_be_downloaded():
    """Visibility is not eligibility: here, absent, unsettled, unavailable."""
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Partly Here",
                state="additional_tracks",
                tracks=[
                    a_track("t-1", "Present One", state="confirmed"),
                    a_track("t-2", "Absent Two", state="missing"),
                    a_track("t-3", "Unsettled Three", state="ambiguous"),
                    a_track("t-4", "Gone Four", state="unavailable"),
                ],
            )
        ]
    )

    release = discover.discography(document)["releases"][0]

    assert [track["title"] for track in release["tracks"]] == [
        "Present One",
        "Absent Two",
        "Unsettled Three",
        "Gone Four",
    ]
    assert [track["eligible"] for track in release["tracks"]] == [
        False,
        True,
        False,
        False,
    ]


def test_a_refused_recording_keeps_its_name_and_its_place_in_the_list():
    """A refusal is shown beside the comparison, never instead of the row."""
    document = a_report(
        albums=[
            an_album(
                "al-1",
                "Partly Here",
                state="additional_tracks",
                tracks=[a_track("t-1", "Absent One"), a_track("t-2", "Absent Two")],
            )
        ]
    )

    release = discover.discography(
        document,
        checks={
            (SOURCE, "track", "t-1"): a_check("uncertain", conflicts=[a_conflict()])
        },
    )["releases"][0]

    assert [track["title"] for track in release["tracks"]] == [
        "Absent One",
        "Absent Two",
    ]
    refused = release["tracks"][0]
    assert refused["state"] == "missing"
    assert refused["label"] == "missing"
    assert refused["check"]["label"] == "Needs review"
    assert refused["ready"] is False
    # And the offerable one is still offerable.
    assert release["tracks"][1]["ready"] is True


def test_a_release_whose_recordings_were_never_read_lists_none_and_says_why():
    """An empty list with `inspected: false` is what the card explains from."""
    document = a_report(
        albums=[
            an_album(
                "al-1", "Unread", state="missing_album", tracks=[], inspected=False
            )
        ]
    )

    release = discover.discography(document)["releases"][0]

    assert release["tracks"] == []
    assert release["inspected"] is False
    assert release["track_count"] is None
    # And it is not offered as a whole either: nobody knows what it holds.
    assert release["ready"] is False
