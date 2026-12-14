"""Choosing what to take from a scan report: a service, and a plan to persist.

This module is the business half of selection and nothing else: it reads a stored
report, says which releases and tracks may be chosen, keeps the choice, and
writes it as a versioned plan. It has no Click, no Rich, no Flask and no
download, so the terminal interface of this phase and the web interface of the
next one call exactly the same functions.

The rules it keeps:

* **A report is the only input.** Everything comes from the stored document, so
  a choice can be made a month later, after the cache expired, without asking a
  provider or a Navidrome server anything.
* **Provider identifiers, never titles.** A chosen album is its provider's album
  id; a chosen track is its provider's track id. Nothing is looked up again by
  name, and a track choice is never quietly upgraded to its album.
* **Only what is established may be chosen.** A release the library genuinely
  lacks, or a recording of it that is missing. Content that is uncertain,
  unavailable, or whose track list was never inspected is offered for review and
  refused for selection — a plan is a proposal, and a proposal to download blind
  is not one this module makes.
* **A plan is not proof.** It records what was missing when the scan ran; the
  phase that downloads re-checks the library and the provider first.
"""

import json
import logging
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import report as reports
from .models import AlbumState

logger = logging.getLogger("streamrip")

SCHEMA_VERSION = 1
SELECTIONS_DIR = "navidrome/selections"

#: The shape of a selection id, and the only shape read or deleted here.
NAME = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}\.json$")

#: The album states that hold content the library is short of.
SHORT = frozenset(
    {AlbumState.MISSING_ALBUM, AlbumState.PARTIAL_ALBUM, AlbumState.ADDITIONAL_TRACKS}
)
#: Why a release is not offered for selection, by state.
_WHY = {
    AlbumState.COMPLETE: "the library already has it",
    AlbumState.EQUIVALENT_EDITION: "the library already has its recordings",
    AlbumState.UNCERTAIN_MATCH: "not established either way: review it first",
    AlbumState.UNAVAILABLE: "the provider cannot supply it",
    AlbumState.SCAN_ERROR: "its data could not be read well enough to compare",
}


class SelectionError(Exception):
    """A selection or a plan that cannot be used, saying why."""


@dataclass(slots=True, frozen=True)
class TrackChoice:
    """One track a plan may carry: a provider id, and what was known of it."""

    source: str
    track_id: str
    album_id: str
    title: str | None = None
    state: str = ""
    album_title: str | None = None


@dataclass(slots=True, frozen=True)
class Offer:
    """One release of a report: what may be chosen from it, and why not."""

    source: str
    album_id: str
    title: str
    artist: str | None = None
    state: str = ""
    release_types: tuple[str, ...] = ()
    tracks_inspected: bool = True
    #: Whether the whole release may be proposed for download.
    eligible: bool = False
    #: Why the release itself is not offered (empty when it is).
    reason: str = ""
    #: Tracks that may be proposed on their own.
    tracks: tuple[TrackChoice, ...] = ()
    #: Tracks the report could not settle: shown, never chosen.
    uncertain_tracks: tuple[TrackChoice, ...] = ()


@dataclass(slots=True, frozen=True)
class View:
    """One report, as the offers it makes and the notes it came with."""

    scan_id: str
    source: str
    offers: tuple[Offer, ...] = ()
    notes: tuple[str, ...] = ()
    status: str = ""

    @property
    def selectable_releases(self) -> tuple[Offer, ...]:
        return tuple(offer for offer in self.offers if offer.eligible)

    def by_id(self, album_id: str) -> Offer | None:
        return next(
            (offer for offer in self.offers if offer.album_id == album_id), None
        )

    def release_ids(self) -> tuple[str, ...]:
        return tuple(offer.album_id for offer in self.offers)


def view(document: dict) -> View:
    """One report document, as the choices it offers. No request is made."""
    current = reports.normalize(document)
    offers: list[Offer] = []
    for entry in current.get("artists") or []:
        artist = (entry.get("remote") or {}).get("name") or (
            entry.get("local") or {}
        ).get("name")
        offers.extend(
            _offer(album, current.get("source"), artist)
            for album in entry.get("albums") or []
        )
    return View(
        scan_id=str(current.get("scan_id") or ""),
        source=str(current.get("source") or ""),
        offers=tuple(offers),
        notes=tuple(current.get("notes") or ()),
        status=str(current.get("status") or ""),
    )


def _offer(album: dict, source: str | None, artist: str | None) -> Offer:
    """One release of a report: eligible, or eligible in its missing tracks."""
    state = str(album.get("state") or "")
    title = str(album.get("title") or "")
    album_id = str(album.get("id") or "")
    inspected = album.get("tracks_inspected") is not False
    known = str(source or "")
    tracks: list[TrackChoice] = []
    uncertain: list[TrackChoice] = []
    for track in album.get("tracks") or []:
        choice = TrackChoice(
            source=str(track.get("source") or known),
            track_id=str(track.get("id") or ""),
            album_id=album_id,
            title=track.get("title"),
            state=str(track.get("state") or ""),
            album_title=title,
        )
        if not choice.track_id:
            continue
        if choice.state == "missing":
            tracks.append(choice)
        elif choice.state in {"ambiguous", "unknown", "unavailable"}:
            uncertain.append(choice)

    eligible = state == AlbumState.MISSING_ALBUM.value and inspected and bool(album_id)
    reason = ""
    if not eligible:
        reason = _WHY.get(_state(state), "not established as missing: review it first")
        if state == AlbumState.MISSING_ALBUM.value and not inspected:
            reason = "its tracks were never inspected: review it before choosing it"
    if str(album.get("association") or "") == "conflicting":
        # The release's own credits do not support the catalog's association, so
        # neither it nor its recordings are offered: what is unverified is
        # whether any of it is this artist's at all.
        eligible = False
        tracks = []
        reason = (
            "the service lists it under this artist, and the release's own "
            "credits do not support that: review it before choosing it"
        )
    return Offer(
        source=known,
        album_id=album_id,
        title=title,
        artist=artist,
        state=state,
        release_types=tuple(str(kind) for kind in album.get("release_types") or ()),
        tracks_inspected=inspected,
        eligible=eligible,
        reason=reason,
        tracks=tuple(tracks) if inspected else (),
        uncertain_tracks=tuple(uncertain),
    )


def _state(value: str) -> AlbumState | None:
    try:
        return AlbumState(value)
    except ValueError:
        return None


@dataclass(slots=True)
class Selection:
    """A choice being made: releases, track by track, and where it came from."""

    view: View
    created_at: float = field(default_factory=time.time)
    plan_id: str = ""
    interactive: bool = True
    _releases: dict[str, Offer] = field(default_factory=dict, repr=False)
    _tracks: dict[str, TrackChoice] = field(default_factory=dict, repr=False)
    _notes: list[str] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        if not self.plan_id:
            self.plan_id = reports.new_scan_id(self.created_at, secrets.token_hex(3))

    # -- choosing ----------------------------------------------------------

    def add_release(self, album_id: str) -> bool:
        """Propose a whole release. False when it is not established as missing."""
        offer = self.view.by_id(album_id)
        if offer is None or not offer.eligible:
            return False
        self._releases[offer.album_id] = offer
        # The release covers its tracks: keeping both would count them twice.
        for track in offer.tracks:
            self._tracks.pop(track.track_id, None)
        return True

    def add_track(self, track_id: str) -> bool:
        """Propose one recording. False when it is not a missing track of a release.

        A recording of a release already chosen whole is not chosen again: the
        release covers it, and the plan is a list of things to fetch once. It was
        the asymmetry — `add_release` dropped the tracks its release covered,
        `add_track` added one back — that let a plan's own totals say more than
        it proposed, and the totals are what a confirmation reads.
        """
        if track_id in self._tracks:
            return True
        for offer in self.view.offers:
            for track in offer.tracks:
                if track.track_id != track_id:
                    continue
                if offer.album_id in self._releases:
                    return False
                self._tracks[track_id] = track
                return True
        return False

    def discard_release(self, album_id: str) -> bool:
        return self._releases.pop(album_id, None) is not None

    def discard_track(self, track_id: str) -> bool:
        return self._tracks.pop(track_id, None) is not None

    def clear(self) -> None:
        self._releases.clear()
        self._tracks.clear()

    def select_all_eligible(self) -> int:
        """Every release established as missing, and the missing tracks of the rest."""
        chosen = 0
        for offer in self.view.offers:
            if offer.eligible:
                # The release covers its own tracks: choosing both would count
                # them twice, and a plan is a list of things to fetch.
                if self.add_release(offer.album_id):
                    chosen += 1
                continue
            for track in offer.tracks:
                if track.track_id in self._tracks:
                    continue
                if self.add_track(track.track_id):
                    chosen += 1
        return chosen

    # -- what is chosen ----------------------------------------------------

    @property
    def releases(self) -> tuple[Offer, ...]:
        return tuple(self._releases[key] for key in sorted(self._releases))

    @property
    def tracks(self) -> tuple[TrackChoice, ...]:
        return tuple(self._tracks[key] for key in sorted(self._tracks))

    @property
    def empty(self) -> bool:
        return not self._releases and not self._tracks

    @property
    def notes(self) -> tuple[str, ...]:
        return tuple(self._notes)

    def note(self, text: str) -> None:
        if text not in self._notes:
            self._notes.append(text)

    # -- the plan ----------------------------------------------------------

    def plan(self) -> dict:
        """This selection as a versioned document, ready to persist."""
        return plan_document(
            plan_id=self.plan_id,
            created_at=self.created_at,
            scan_id=self.view.scan_id,
            source=self.view.source,
            releases=self.releases,
            tracks=self.tracks,
            interactive=self.interactive,
            notes=self._notes,
        )


def plan_document(
    *,
    plan_id: str,
    created_at: float,
    scan_id: str,
    source: str,
    releases,
    tracks,
    interactive: bool = True,
    notes=(),
) -> dict:
    """The persisted shape of a selection: ids, names, and what it rests on."""
    return {
        "schema_version": SCHEMA_VERSION,
        "selection_id": plan_id,
        "scan_id": scan_id,
        "created_at": reports.iso(created_at),
        "source": source,
        "provenance": {
            "origin": "scan report",
            "command": "navidrome select",
            "interactive": interactive,
            "note": (
                "proposed actions, not proof: what was missing when the scan ran "
                "may be present now, and nothing here is downloaded"
            ),
        },
        "releases": [
            {
                "source": offer.source or source,
                "album_id": offer.album_id,
                "title": offer.title,
                "artist": offer.artist,
                "state": offer.state,
                "release_types": list(offer.release_types),
            }
            for offer in releases
        ],
        "tracks": [
            {
                "source": track.source or source,
                "track_id": track.track_id,
                "album_id": track.album_id,
                "title": track.title,
                "album_title": track.album_title,
                "state": track.state,
            }
            for track in tracks
        ],
        "totals": {"releases": len(releases), "tracks": len(tracks)},
        "notes": list(notes),
    }


# -- persistence -----------------------------------------------------------


def selections_dir(directory: Path) -> Path:
    return Path(directory) / SELECTIONS_DIR


def write(directory: Path, plan: dict) -> Path:
    """Write one plan atomically, under `navidrome/selections/`."""
    selection_id = str(plan.get("selection_id") or "")
    if not NAME.match(f"{selection_id}.json"):
        raise SelectionError(f"{selection_id!r} is not a selection id")
    target = selections_dir(directory)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SelectionError(f"cannot create {target}: {e}") from e
    path = target / f"{selection_id}.json"
    # A name of its own: two writers of the same document -- the CLI and the
    # browser rechecking one selection -- would otherwise open, truncate and
    # move the same temporary file, and one would land the other's half.
    fd, name = tempfile.mkstemp(dir=target, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)  # Windows moves no file that is still open
    temporary = Path(name)
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(plan, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except OSError as e:
        temporary.unlink(missing_ok=True)
        raise SelectionError(f"cannot write {path}: {e}") from e
    return path


@dataclass(slots=True)
class PlanInfo:
    """What a plan file says about itself, cheaply."""

    path: Path
    selection_id: str
    scan_id: str = ""
    created_at: str = ""
    source: str = ""
    releases: int = 0
    tracks: int = 0


def list_plans(directory: Path) -> list[PlanInfo]:
    """Every plan this module wrote, newest first."""
    found: list[PlanInfo] = []
    target = selections_dir(directory)
    if not target.is_dir():
        return found
    for path in sorted(target.iterdir(), reverse=True):
        if not NAME.match(path.name):
            continue
        info = PlanInfo(path=path, selection_id=path.stem)
        try:
            with path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as e:
            logger.debug("unreadable selection %s: %s", path.name, e)
            found.append(info)
            continue
        if isinstance(data, dict):
            info.scan_id = str(data.get("scan_id") or "")
            info.created_at = str(data.get("created_at") or "")
            info.source = str(data.get("source") or "")
            totals = data.get("totals") or {}
            info.releases = int(totals.get("releases") or 0)
            info.tracks = int(totals.get("tracks") or 0)
        found.append(info)
    return found


def read(directory: Path, selection_id: str) -> dict:
    """One plan, by id. Only files this module wrote are read."""
    if not NAME.match(f"{selection_id}.json"):
        raise SelectionError(f"{selection_id!r} is not a selection id")
    path = selections_dir(directory) / f"{selection_id}.json"
    try:
        with path.open(encoding="utf-8") as handle:
            document = json.load(handle)
    except OSError as e:
        raise SelectionError(f"no selection {selection_id} at {path}") from e
    except ValueError as e:
        raise SelectionError(f"selection {selection_id} is not valid JSON: {e}") from e
    if not isinstance(document, dict):
        raise SelectionError(f"selection {selection_id} is not a plan")
    return document


def _number(value: object) -> int | None:
    """An integer a document claims, when it really claims one.

    A plan is a file, and a file may hold anything: `int("x")` used to raise out
    of a reader that promises a list of reasons instead.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def problems(plan: dict) -> list[str]:
    """What is wrong with a plan, as a list of reasons it cannot be used.

    Meant for the interface that reads a plan back — the terminal now, the web
    later — so both refuse the same documents for the same reasons.
    """
    found: list[str] = []
    if not isinstance(plan, dict):
        return ["the plan is not an object"]
    if _number(plan.get("schema_version")) != SCHEMA_VERSION:
        found.append(
            f"schema_version is {plan.get('schema_version')!r}, not {SCHEMA_VERSION}"
        )
    if not NAME.match(f"{plan.get('selection_id')}.json"):
        found.append(f"selection_id {plan.get('selection_id')!r} is not one")
    if not str(plan.get("source") or ""):
        found.append("the plan names no provider")
    for key in ("releases", "tracks"):
        entries = plan.get(key)
        if not isinstance(entries, list):
            found.append(f"{key} is not a list")
            continue
        seen: set[tuple[str, str]] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                found.append(f"a {key} entry is not an object")
                continue
            # A recording is identified by its own id, not by the release it is
            # on: two recordings of one release are two things to fetch, and a
            # plan naming both is the ordinary shape of a partly-held album.
            entity = (
                str(entry.get("track_id") or entry.get("album_id") or "")
                if key == "tracks"
                else str(entry.get("album_id") or "")
            )
            if not entity:
                found.append(f"a {key} entry has no id")
                continue
            key_pair = (str(entry.get("source") or ""), entity)
            if key_pair in seen:
                found.append(f"{key} {entity} is listed twice")
            seen.add(key_pair)
            if not str(entry.get("source") or ""):
                found.append(f"{key} {entity} names no provider")
            if key == "tracks" and not str(entry.get("album_id") or ""):
                found.append(f"track {entity} names no release")
    totals = plan.get("totals")
    totals = totals if isinstance(totals, dict) else {}
    listed = {
        key: len(plan[key]) if isinstance(plan.get(key), list) else None
        for key in ("releases", "tracks")
    }
    for key, count in (("releases", listed["releases"]), ("tracks", listed["tracks"])):
        if count is None:
            continue  # already refused above as "not a list"
        if _number(totals.get(key)) != count:
            found.append(f"the {key[:-1]} total does not match the {key[:-1]} list")
    return found


def summary(plan: dict) -> dict:
    """One plan as a line or two of facts, for a listing or a web view.

    `artists` and `titles` are what the plan proposes, by name: a listing that
    shows only identifiers asks its reader to open every file to know what it
    is. Both are read from the plan itself, and neither is ever used to decide
    what to download.
    """
    totals = plan.get("totals") or {}
    releases = [
        entry for entry in plan.get("releases") or () if isinstance(entry, dict)
    ]
    tracks = [entry for entry in plan.get("tracks") or () if isinstance(entry, dict)]
    artists = list(
        dict.fromkeys(str(entry["artist"]) for entry in releases if entry.get("artist"))
    )
    titles = list(
        dict.fromkeys(str(entry["title"]) for entry in releases if entry.get("title"))
    )
    if not releases:
        titles = list(
            dict.fromkeys(
                str(entry["album_title"] or entry["title"])
                for entry in tracks
                if entry.get("album_title") or entry.get("title")
            )
        )
    return {
        "selection_id": plan.get("selection_id"),
        "scan_id": plan.get("scan_id"),
        "created_at": plan.get("created_at"),
        "source": plan.get("source"),
        "releases": int(totals.get("releases") or 0),
        "tracks": int(totals.get("tracks") or 0),
        "artists": artists,
        "titles": titles,
        "interactive": bool((plan.get("provenance") or {}).get("interactive")),
        "problems": problems(plan),
    }


__all__ = [
    "Offer",
    "PlanInfo",
    "Selection",
    "SelectionError",
    "TrackChoice",
    "View",
    "list_plans",
    "plan_document",
    "problems",
    "read",
    "selections_dir",
    "summary",
    "view",
    "write",
]
