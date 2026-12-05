"""The selection service: what a report offers, what a plan may carry, and paths.

Everything here works on documents and a temporary directory: no terminal, no
provider, no Navidrome, and nothing that downloads.
"""

import json
from pathlib import Path

import pytest

from streamrip.navidrome import report as reports
from streamrip.navidrome import selection as selections

SCAN = "20260101T000000Z-aaaaaa"
SELECTION = "20260201T000000Z-bbbbbb"


# -- builders --------------------------------------------------------------


def track(track_id: str, title: str, state: str = "missing") -> dict:
    return {
        "id": track_id,
        "title": title,
        "state": state,
        "local_id": None,
        "isrc": None,
        "evidence": [],
    }


def album(
    album_id: str = "al-1",
    title: str = "Album",
    state: str = "missing_album",
    *,
    tracks=(),
    inspected: bool = True,
    release_types=("album",),
) -> dict:
    return {
        "state": state,
        "id": album_id,
        "title": title,
        "release_types": list(release_types),
        "year": 2001,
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


def document(*albums, name="Artist", source="qobuz") -> dict:
    return {
        "schema_version": reports.SCHEMA_VERSION,
        "scan_id": SCAN,
        "started_at": "2026-01-01T00:00:00Z",
        "mode": "artists",
        "source": source,
        "status": "complete",
        "policy": {"compilations": False},
        "coverage": {"library": "verified", "absence_basis": "library", "remote": {}},
        "counts": {},
        "cache": {},
        "requests": {},
        "timings": {},
        "notes": ["a note"],
        "failures": [],
        "artists": [
            {
                "remote": {"id": "r1", "name": name, "album_count": len(albums)},
                "local": {"id": "l1", "name": name},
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


def a_view():
    return selections.view(
        document(
            album(
                "al-1",
                "Gone",
                "missing_album",
                tracks=[track("t1", "One"), track("t2", "Two")],
            ),
            album(
                "al-2",
                "Partly",
                "partial_album",
                tracks=[track("t3", "Three"), track("t4", "Four", "confirmed")],
            ),
            album(
                "al-3", "Owned", "complete", tracks=[track("t5", "Five", "confirmed")]
            ),
            album(
                "al-4",
                "Edition",
                "equivalent_edition",
                tracks=[track("t6", "Six", "confirmed")],
            ),
            album(
                "al-5",
                "Maybe",
                "uncertain_match",
                tracks=[track("t7", "Seven", "unknown")],
            ),
            album(
                "al-6",
                "Away",
                "unavailable",
                tracks=[track("t8", "Eight", "unavailable")],
            ),
            album(
                "al-7", "Broken", "scan_error", tracks=[track("t9", "Nine", "unknown")]
            ),
            album("al-8", "Blind", "missing_album", inspected=False),
        )
    )


# -- what a report offers --------------------------------------------------


def test_a_missing_release_is_offered_whole():
    offer = a_view().by_id("al-1")

    assert offer.eligible is True
    assert offer.reason == ""
    assert [item.track_id for item in offer.tracks] == ["t1", "t2"]


def test_a_partly_missing_release_offers_only_its_missing_tracks():
    offer = a_view().by_id("al-2")

    assert offer.eligible is False
    assert [item.track_id for item in offer.tracks] == ["t3"]
    assert offer.reason


def test_a_release_the_library_has_is_not_offered():
    view = a_view()

    for album_id in ("al-3", "al-4"):
        offer = view.by_id(album_id)
        assert offer.eligible is False
        assert "already has" in offer.reason


def test_uncertain_and_unavailable_releases_are_reviewable_not_selectable():
    view = a_view()

    for album_id in ("al-5", "al-6", "al-7"):
        assert view.by_id(album_id).eligible is False
        assert view.by_id(album_id).reason
    assert [item.track_id for item in view.by_id("al-5").uncertain_tracks] == ["t7"]


def test_a_release_whose_tracks_were_never_inspected_is_not_offered():
    offer = a_view().by_id("al-8")

    assert offer.eligible is False
    assert "never inspected" in offer.reason
    assert offer.tracks == ()


def test_selectable_releases_are_only_the_established_ones():
    assert [offer.album_id for offer in a_view().selectable_releases] == ["al-1"]


def test_a_version_one_report_offers_its_ids():
    """No titles, no evidence — but the ids are real, so they can be chosen."""
    old = document(album("al-1", "Gone", "missing_album"))
    for entry in old["artists"]:
        for album_ in entry["albums"]:
            del album_["tracks"]
    old["schema_version"] = 1
    old["artists"][0]["albums"][0]["missing"] = ["t1", "t2"]

    offer = selections.view(old).by_id("al-1")

    assert [item.track_id for item in offer.tracks] == ["t1", "t2"]
    assert all(item.title is None for item in offer.tracks)


# -- choosing --------------------------------------------------------------


def test_a_release_can_be_chosen():
    view = a_view()
    chosen = selections.Selection(view=view, created_at=0.0)

    assert chosen.add_release("al-1") is True
    assert [offer.album_id for offer in chosen.releases] == ["al-1"]
    assert chosen.empty is False


def test_an_offer_that_is_not_established_cannot_be_chosen():
    chosen = selections.Selection(view=a_view(), created_at=0.0)

    for album_id in ("al-2", "al-3", "al-5", "al-6", "al-8"):
        assert chosen.add_release(album_id) is False
    assert chosen.add_release("nonsense") is False
    assert chosen.empty is True


def test_one_track_of_a_partly_missing_release_can_be_chosen():
    chosen = selections.Selection(view=a_view(), created_at=0.0)

    assert chosen.add_track("t3") is True
    assert [item.track_id for item in chosen.tracks] == ["t3"]


def test_a_track_the_report_does_not_call_missing_cannot_be_chosen():
    chosen = selections.Selection(view=a_view(), created_at=0.0)

    for track_id in ("t4", "t5", "t7", "nonsense"):
        assert chosen.add_track(track_id) is False
    assert chosen.empty is True


def test_choosing_a_release_drops_its_tracks_from_the_plan():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.add_track("t1")
    chosen.add_track("t3")

    chosen.add_release("al-1")

    assert [item.track_id for item in chosen.tracks] == ["t3"]
    assert [offer.album_id for offer in chosen.releases] == ["al-1"]


def test_choosing_the_same_target_twice_is_choosing_it_once():
    chosen = selections.Selection(view=a_view(), created_at=0.0)

    chosen.add_release("al-1")
    chosen.add_release("al-1")
    chosen.add_track("t3")
    chosen.add_track("t3")

    assert len(chosen.releases) == 1
    assert len(chosen.tracks) == 1


def test_a_target_can_be_deselected():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.add_release("al-1")
    chosen.add_track("t3")

    assert chosen.discard_release("al-1") is True
    assert chosen.discard_track("t3") is True
    assert chosen.discard_track("t3") is False
    assert chosen.empty is True


def test_selecting_everything_eligible_takes_releases_and_missing_tracks():
    chosen = selections.Selection(view=a_view(), created_at=0.0)

    taken = chosen.select_all_eligible()

    assert [offer.album_id for offer in chosen.releases] == ["al-1"]
    assert [item.track_id for item in chosen.tracks] == ["t3"]
    assert taken == 2


def test_nothing_uncertain_is_taken_by_selecting_everything_eligible():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.select_all_eligible()

    ids = {offer.album_id for offer in chosen.releases} | {
        item.track_id for item in chosen.tracks
    }
    assert ids == {"al-1", "t3"}


def test_a_view_filtered_by_artist_is_what_is_offered():
    document_ = document(
        album("al-1", "Gone", "missing_album", tracks=[track("t1", "One")])
    )
    narrowed = reports.filter_report(document_, artist="Artist")

    assert len(selections.view(narrowed).offers) == 1


# -- the plan --------------------------------------------------------------


def test_a_plan_records_the_ids_and_where_it_came_from():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.add_release("al-1")
    chosen.add_track("t3")

    plan = chosen.plan()

    assert plan["schema_version"] == selections.SCHEMA_VERSION
    assert plan["scan_id"] == SCAN
    assert plan["source"] == "qobuz"
    assert [release["album_id"] for release in plan["releases"]] == ["al-1"]
    assert [item["track_id"] for item in plan["tracks"]] == ["t3"]
    assert plan["tracks"][0]["album_id"] == "al-2"
    assert plan["totals"] == {"releases": 1, "tracks": 1}
    assert "not proof" in plan["provenance"]["note"]
    assert selections.problems(plan) == []


def test_a_plan_is_valid_json_and_carries_no_credentials():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.select_all_eligible()
    text = json.dumps(chosen.plan(), ensure_ascii=False)

    assert "password" not in text.casefold()
    assert "token" not in text.casefold()
    assert "http" not in text.casefold()
    assert json.loads(text)["totals"]["releases"] == 1


def test_japanese_titles_survive_into_the_plan():
    view = selections.view(
        document(
            album(
                "al-1", "サンプル", "missing_album", tracks=[track("t1", "そばにいる")]
            )
        )
    )
    chosen = selections.Selection(view=view, created_at=0.0)
    chosen.add_release("al-1")

    plan = chosen.plan()

    assert plan["releases"][0]["title"] == "サンプル"
    # The release covers its tracks, so the recording is carried once — as the
    # release it belongs to, with the id the provider issued for it.
    assert plan["tracks"] == []
    chosen.discard_release("al-1")
    chosen.add_track("t1")
    assert chosen.plan()["tracks"][0]["title"] == "そばにいる"


def test_a_plan_keeps_each_track_with_its_release():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.add_track("t3")

    plan = chosen.plan()

    assert plan["tracks"][0]["album_id"] == "al-2"
    assert plan["tracks"][0]["album_title"] == "Partly"


def test_two_recordings_of_one_release_are_two_things_to_fetch():
    """A partly-held release is chosen a recording at a time, and that is valid."""
    plan = {
        "schema_version": 1,
        "selection_id": "20260101T000000Z-aaaaaa",
        "scan_id": "20260101T000000Z-bbbbbb",
        "source": "qobuz",
        "provenance": {"origin": "scan report"},
        "releases": [],
        "tracks": [
            {
                "source": "qobuz",
                "track_id": "t1",
                "album_id": "al-1",
                "state": "missing",
            },
            {
                "source": "qobuz",
                "track_id": "t2",
                "album_id": "al-1",
                "state": "missing",
            },
        ],
        "totals": {"releases": 0, "tracks": 2},
    }

    assert selections.problems(plan) == []


def test_the_same_recording_twice_is_still_listed_twice():
    plan = {
        "schema_version": 1,
        "selection_id": "20260101T000000Z-aaaaaa",
        "scan_id": "20260101T000000Z-bbbbbb",
        "source": "qobuz",
        "provenance": {"origin": "scan report"},
        "releases": [],
        "tracks": [
            {
                "source": "qobuz",
                "track_id": "t1",
                "album_id": "al-1",
                "state": "missing",
            },
            {
                "source": "qobuz",
                "track_id": "t1",
                "album_id": "al-1",
                "state": "missing",
            },
        ],
        "totals": {"releases": 0, "tracks": 2},
    }

    assert selections.problems(plan) == ["tracks t1 is listed twice"]


def test_the_plan_id_looks_like_a_scan_id():
    chosen = selections.Selection(view=a_view(), created_at=1_700_000_000.0)
    assert selections.NAME.match(f"{chosen.plan()['selection_id']}.json")


# -- persistence -----------------------------------------------------------


def test_a_plan_is_written_atomically(tmp_path):
    chosen = selections.Selection(view=a_view(), created_at=1_700_000_000.0)
    chosen.add_release("al-1")

    path = selections.write(tmp_path, chosen.plan())

    assert path.is_file()
    assert path.parent.name == "selections"
    assert not list(path.parent.glob("*.tmp"))
    assert json.loads(path.read_text(encoding="utf-8"))["totals"]["releases"] == 1


def test_a_written_plan_reads_back(tmp_path):
    chosen = selections.Selection(view=a_view(), created_at=1_700_000_000.0)
    chosen.add_release("al-1")
    path = selections.write(tmp_path, chosen.plan())

    back = selections.read(tmp_path, path.stem)

    assert back["selection_id"] == path.stem
    assert selections.summary(back)["releases"] == 1
    assert selections.summary(back)["problems"] == []


def test_a_selection_id_that_is_a_path_is_refused(tmp_path):
    with pytest.raises(selections.SelectionError, match="not a selection id"):
        selections.read(tmp_path, "../../etc/passwd")


def test_writing_a_plan_with_an_impossible_id_is_refused(tmp_path):
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    plan = chosen.plan()
    plan["selection_id"] = "../escape"

    with pytest.raises(selections.SelectionError, match="not a selection id"):
        selections.write(tmp_path, plan)


def test_plans_are_listed_newest_first_and_only_ours(tmp_path):
    for selection_id in (SELECTION, "20250101T000000Z-cccccc"):
        chosen = selections.Selection(view=a_view(), created_at=0.0)
        plan = chosen.plan()
        plan["selection_id"] = selection_id
        selections.write(tmp_path, plan)
    (selections.selections_dir(tmp_path) / "notes.txt").write_text(
        "mine", encoding="utf-8"
    )

    found = selections.list_plans(tmp_path)

    assert [info.selection_id for info in found] == [
        SELECTION,
        "20250101T000000Z-cccccc",
    ]
    assert found[0].releases == 0


def test_a_plan_with_a_duplicate_target_is_reported_as_a_problem():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    plan = chosen.plan()
    plan["releases"] = [
        {"source": "qobuz", "album_id": "al-1", "title": "Gone"},
        {"source": "qobuz", "album_id": "al-1", "title": "Gone"},
    ]
    plan["totals"] = {"releases": 2, "tracks": 0}

    found = selections.problems(plan)

    assert any("listed twice" in problem for problem in found)


def test_a_plan_without_a_provider_or_with_wrong_totals_is_reported():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    chosen.add_release("al-1")
    plan = chosen.plan()
    plan["totals"]["releases"] = 7
    plan["source"] = ""

    found = selections.problems(plan)

    assert any("no provider" in problem for problem in found)
    assert any("total does not match" in problem for problem in found)


def test_a_track_without_a_release_is_reported():
    chosen = selections.Selection(view=a_view(), created_at=0.0)
    plan = chosen.plan()
    plan["tracks"] = [{"source": "qobuz", "track_id": "t1", "title": "One"}]
    plan["totals"] = {"releases": 0, "tracks": 1}

    assert any("names no release" in problem for problem in selections.problems(plan))


def test_nothing_in_the_service_downloads_anything():
    """The selection service must not reach the download pipeline at all."""
    source = Path(selections.__file__).read_text(encoding="utf-8")

    assert "from ..client import" not in source
    assert "from ..rip" not in source
    assert "downloader" not in source.casefold()
    assert "import click" not in source
    assert "import flask" not in source.casefold()
    assert "from flask" not in source.casefold()


@pytest.mark.parametrize(
    "document",
    [
        {"schema_version": {}, "selection_id": SELECTION, "source": "qobuz"},
        {
            "schema_version": 1,
            "selection_id": SELECTION,
            "source": "qobuz",
            "releases": 5,
        },
        {
            "schema_version": 1,
            "selection_id": SELECTION,
            "source": "qobuz",
            "tracks": {},
        },
        {
            "schema_version": 1,
            "selection_id": SELECTION,
            "source": "qobuz",
            "releases": [],
            "tracks": [],
            "totals": {"releases": "x"},
        },
        {
            "schema_version": 1,
            "selection_id": SELECTION,
            "source": "qobuz",
            "totals": [1, 2],
        },
    ],
)
def test_a_plan_that_is_not_shaped_like_one_is_refused_not_a_crash(document):
    """`problems` promises reasons; it used to raise on a file holding anything else."""
    found = selections.problems(document)

    assert found
    assert all(isinstance(reason, str) for reason in found)


def test_a_recording_of_a_chosen_release_is_not_chosen_again():
    """`add_release` dropped covered tracks; `add_track` added one back.

    The plan's totals are what a confirmation reads, so a plan may not say one
    release and one of its own recordings.
    """
    chosen = selections.Selection(view=a_view(), created_at=0.0)

    assert chosen.add_release("al-1") is True
    covered = chosen.releases[0].tracks[0].track_id
    assert chosen.add_track(covered) is False
    plan = chosen.plan()
    assert plan["totals"] == {**plan["totals"], "releases": 1, "tracks": 0}
