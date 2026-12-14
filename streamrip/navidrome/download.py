"""Downloading a validated selection through streamrip's own pipeline.

This module is the boundary between a selection plan and the downloader streamrip
already has. It never speaks HTTP, never picks a quality of its own, never names a
file and never writes audio: it validates a plan, checks it against the library
and the service as they are now, and hands the survivors to `Main` — upstream's
login, pacing, retries, history, conversion, tagging and folder layout.

The three stages are separate on purpose, so the terminal and the future web
interface use the same ones and a test can stop at any of them:

    validate(plan, report)        no network: is this a plan we may act on?
    revalidate(...)               library and provider as they are now
    execute(prepared, pipeline)   the download itself, and what came of it

Why a pipeline object rather than `Main` directly: everything upstream is behind
one small interface (`resolve`, `rip`, `downloaded`, `failed`, `destination`),
implemented by `UpstreamPipeline` for real runs and by a stub in tests. Nothing
above that line knows about `Main`, `Pending`, `Downloadable` or sqlite, and no
test has to download anything to know what the module does.

What this module refuses, in words the caller can print:

* a plan that does not add up (schema, ids, provider, provenance, a release the
  source report did not establish as missing);
* a target the library already has, or may have — a recording added since the
  scan, one filed under another artist, an ambiguous code;
* a target whose release has changed under it since it was chosen;
* a target the service can no longer supply;
* a target nobody can check, because the whole library could not be verified.

A plan is a proposal. Nothing here trusts it as proof that content is still
missing, and nothing downloads on the strength of a scan identifier alone.
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
lazy from collections.abc import Callable, Sequence

from .. import db
from ..media import pending_item
from ..rip.main import Main
from ..verify import FILES
from . import report as reports
from . import selection as selections
from .catalog import CatalogError, check_source, read_album, read_track
from .lock import LOCK_NAME, ExecutionLock, LockError
from .models import RemoteTrack, TrackState
from .normalize import same_text
lazy from ..client import Client
lazy from .compare import (
    CONFLICTING_ASSOCIATION,
    LibraryIndex,
    association,
    recording_facts,
)

logger = logging.getLogger("streamrip")

EXECUTIONS_DIR = "navidrome/executions"
CHECKS_DIR = "navidrome/checks"
#: How many stored checks are kept. One file per selection, and the newest are
#: the ones that describe the tab: a selection nobody has looked at in a hundred
#: checks is a verdict about a library that has moved on. Documented in
#: docs/navidrome.md, and enforced here rather than hoped for.
CHECK_RETENTION = 50

SCHEMA_VERSION = 1
#: The shape of an execution id: the same as a scan's, and the only shape read
#: or written here.
NAME = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{6}\.json$")

#: What a plan may ask for: one release, or one recording of one.
RELEASE = "release"
TRACK = "track"

#: Outcomes. `READY` is not one: it is a check with nothing against it.
READY = ""
DOWNLOADED = "downloaded"
ALREADY_PRESENT = "already_present"
SKIPPED_BY_HISTORY = "skipped_by_history"
UNAVAILABLE = "unavailable"
UNCERTAIN = "uncertain"
UNSUPPORTED = "unsupported"
FAILED = "failed"
CANCELLED = "cancelled"
NOT_ATTEMPTED = "not_attempted"

#: The outcomes that finished what they set out to do.
SETTLED = frozenset({DOWNLOADED, ALREADY_PRESENT, SKIPPED_BY_HISTORY})
#: The outcomes a new execution may pick up again.
RETRYABLE = frozenset({FAILED, NOT_ATTEMPTED, CANCELLED})

#: The release states a plan may propose, and the track state.
MISSING_RELEASE = "missing_album"
MISSING_TRACK = "missing"

#: Folders a download must never be pointed at, whatever the config says: the
#: checkout, and any configuration directory (where the databases and the
#: provider logins live). The configured lists add to these.
_CONFIG_DIR = Path("~/.config").expanduser()
_CHECKOUT = Path(__file__).resolve().parents[2]

#: What a target says when it was left for a later run: the only detail that
#: makes a `not_attempted` one the caller's own limit rather than a failure.
BEYOND_LIMIT = "beyond the limit for this run"

#: Why a recording could not be told apart from one the library holds, in the
#: terms of the evidence that was actually short: a conflict of codes is one
#: sentence, a title nobody could check is another. The first says two
#: recordings may be one; the second says nothing was known about either.
CAUSE_DETAILS = {
    "isrc_conflict": (
        "a same-titled recording of the same artist is in the library under a "
        "different code: the two cannot be told apart"
    ),
    "credits_missing": (
        "the release's recordings came without artist credits, so a same-titled "
        "recording in the library cannot be told apart from it"
    ),
    "duration_missing": (
        "the release's recordings came without lengths, so a same-titled recording "
        "in the library cannot be told apart from it"
    ),
    "insufficient_metadata": (
        "nothing but the titles of this release's recordings is known, so a "
        "same-titled recording in the library cannot be told apart from it"
    ),
    "provider_failed": "the service could not be asked: nothing was learnt about it",
    "association_conflict": (
        "the service lists it under this artist, and the release's own credits "
        "do not support that"
    ),
}


class DownloadError(Exception):
    """A download that cannot be attempted, in words that say why."""


# -- upstream's download history, read only ---------------------------------


@dataclass(slots=True)
class History:
    """What streamrip has already downloaded, in upstream's own history.

    A recording downloaded by streamrip is not in Navidrome until Navidrome
    imports it, so this is a separate fact from library ownership and is shown
    as such. Nothing here writes: the tables are upstream's, opened where
    upstream keeps them, and the pipeline is still the only thing that decides
    what to skip.
    """

    downloads: object
    #: The failed-downloads table. `failures`, not `failed`: the question this
    #: class answers is `failed(...)`, and a field may not take its name.
    failures: object
    _known: dict[tuple[str, str], bool] = field(default_factory=dict, repr=False)
    _failures: dict[tuple[str, str], bool] = field(default_factory=dict, repr=False)

    def downloaded(self, source: str, track_id: str) -> bool:
        """Whether upstream's history holds this recording."""
        if not track_id:
            return False
        key = (source, track_id)
        if key not in self._known:
            try:
                self._known[key] = bool(
                    self.downloads.contains(id=db.download_key(source, track_id))
                )
            except Exception as e:  # a history we cannot read answers nothing
                logger.debug("download history unreadable: %s", e)
                self._known[key] = False
        return self._known[key]

    def failed(self, source: str, track_id: str) -> bool:
        """Whether upstream recorded a failed download of it."""
        if not track_id:
            return False
        key = (source, track_id)
        if key not in self._failures:
            try:
                self._failures[key] = bool(
                    self.failures.contains(
                        source=source, media_type="track", id=track_id
                    )
                )
            except Exception as e:
                logger.debug("failed-download history unreadable: %s", e)
                self._failures[key] = False
        return self._failures[key]


def history_for(config) -> History | None:
    """The download history of this configuration, or None when it has none.

    Nothing is created here: a database that does not exist is no history, not
    an empty one, and the tables are only ever asked questions. Upstream's
    tables create themselves when opened, so neither is opened unless its file
    is there — the failed-downloads one was, and a preview left a database in
    the configuration directory of a machine that had none.
    """
    paths = getattr(getattr(config, "session", None), "database", None)
    if paths is None:
        return None
    downloads_path = str(getattr(paths, "downloads_path", "") or "")
    failed_path = str(getattr(paths, "failed_downloads_path", "") or "")
    if not downloads_path or not Path(downloads_path).exists():
        # No file is no history. Opening upstream's table would create an empty
        # one, which is a write, and this reads.
        return None
    try:
        downloads = db.Downloads(downloads_path)
        failures = (
            db.Failed(failed_path)
            if failed_path and Path(failed_path).exists()
            else db.Dummy()  # no table is no failure recorded, and no file made
        )
    except Exception as e:
        logger.debug("no download history to read: %s", e)
        return None
    return History(downloads=downloads, failures=failures)


# -- what a plan is made of ------------------------------------------------


@dataclass(slots=True, frozen=True)
class ReportedTrack:
    """One recording a release holds, as the report (or the service) stated it.

    The comparison weighed a recording's title, code, artists and length; a
    check that is handed only the first two is not weighing the same evidence,
    and can turn a recording the comparison found absent into a conflict it
    cannot settle. Everything known is carried, and what was never known stays
    empty rather than being guessed at.
    """

    id: str
    title: str | None = None
    isrc: str | None = None
    artists: tuple[str, ...] = ()
    duration_ms: int | None = None

    def remote(self, source: str, album_id: str) -> RemoteTrack:
        """The recording, as the library index looks one up."""
        return RemoteTrack(
            source=source,
            id=self.id,
            album_id=album_id,
            title=self.title or "",
            artists=self.artists,
            duration_ms=self.duration_ms,
            isrc=self.isrc,
        )


@dataclass(slots=True, frozen=True)
class Target:
    """One thing a plan proposes to download: a release or a recording."""

    kind: str
    source: str
    id: str
    album_id: str = ""
    title: str | None = None
    album_title: str | None = None
    artist: str | None = None
    #: The provider's identifier for that artist, when the report knew it: what
    #: the release's own identifiers are compared against.
    artist_id: str = ""
    #: The state the report gave it when it was chosen.
    classification: str = ""
    #: The recordings it holds, as the report knew them.
    reported: tuple[ReportedTrack, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind, self.id)

    @property
    def media_type(self) -> str:
        """What upstream calls this kind of item."""
        return "album" if self.kind == RELEASE else "track"


@dataclass(slots=True)
class Validation:
    """A plan that has been read, and what is wrong with it (nothing: usable)."""

    selection_id: str = ""
    scan_id: str = ""
    source: str = ""
    plan: dict = field(default_factory=dict)
    targets: tuple[Target, ...] = ()
    problems: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def usable(self) -> bool:
        return not self.problems and bool(self.targets)


@dataclass(slots=True, frozen=True)
class Check:
    """What revalidation decided about one target.

    ``state`` empty means nothing stands in its way; otherwise it is the outcome
    the target already has — the library has it, the service cannot supply it,
    the evidence is not good enough — and ``detail`` says which in words.
    """

    target: Target
    state: str = READY
    detail: str = ""
    #: Recordings of it the library was found to have, and to lack.
    present: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    #: The local recordings a refusal rests on: their ids, titles, credits,
    #: codes, lengths and releases. A refusal nobody can inspect is a verdict
    #: without evidence.
    conflicts: tuple[dict, ...] = ()
    #: Why it was refused, in one word, so a page can say what is actually the
    #: matter: ``isrc_conflict``, ``credits_missing``, ``duration_missing``,
    #: ``insufficient_metadata``, ``provider_failed``. Empty when the state says
    #: it better than a word can.
    cause: str = ""
    #: A refusal that came from a request that failed rather than from anything
    #: the library or the service hold. Nothing was learnt, so nothing about it
    #: is worth keeping: a timeout is not a recording's identity.
    transient: bool = False

    @property
    def ready(self) -> bool:
        return not self.state


@dataclass(slots=True)
class Prepared:
    """Everything a preview shows and an execution needs, worked out once."""

    validation: Validation
    checks: tuple[Check, ...] = ()
    destination: Path | None = None
    quality: dict = field(default_factory=dict)
    inventory: dict = field(default_factory=dict)
    provider_checked: bool = False
    #: streamrip's own download history, as it was when this was checked, so a
    #: preview can say what the pipeline will skip before anybody confirms it.
    history: History | None = None
    notes: tuple[str, ...] = ()

    @property
    def ready(self) -> tuple[Check, ...]:
        return tuple(check for check in self.checks if check.ready)

    @property
    def refused(self) -> tuple[Check, ...]:
        return tuple(check for check in self.checks if not check.ready)


# -- is this a plan we may act on? -----------------------------------------


def validate(plan: dict, report: dict | None) -> Validation:
    """Read a plan against the report it came from. No network, no download.

    Everything that can be settled from the two documents is settled here: the
    selection's own shape, that it names one provider this build can download
    from, that it says where it came from, that the report is the one it names,
    and that every release it proposes is one the report actually established as
    missing. A release's *contents* are not checked here — that needs the library
    and the service as they are now (`revalidate`).
    """
    if not isinstance(plan, dict):
        return Validation(problems=("the selection is not an object",))

    problems: list[str] = list(selections.problems(plan))
    notes: list[str] = []
    selection_id = str(plan.get("selection_id") or "")
    scan_id = str(plan.get("scan_id") or "")
    source = str(plan.get("source") or "").strip().lower()

    try:
        source = check_source(source)
    except CatalogError as e:
        problems.append(str(e))

    provenance = plan.get("provenance")
    if not isinstance(provenance, dict) or not str(provenance.get("origin") or ""):
        problems.append(
            "the plan does not say what it came from: write it with "
            "`navidrome select`, or derive it with `navidrome execution retry`"
        )

    albums, tracks, artists, artist_ids = _report_index(report, problems)
    if isinstance(report, dict):
        if str(report.get("scan_id") or "") != scan_id:
            problems.append(
                f"the selection names the scan {scan_id}, and its report is "
                f"{report.get('scan_id')!r}"
            )
        if str(report.get("source") or "").strip().lower() != source:
            problems.append(
                f"the selection is for {source} and its report for "
                f"{report.get('source')!r}"
            )
        try:
            if reports.schema_of(report) < reports.SCHEMA_VERSION:
                notes.append(
                    "the report was written before per-track evidence was "
                    "stored: every target is revalidated in full"
                )
        except reports.ReportError as e:
            problems.append(str(e))

    targets: list[Target] = []
    for entry in plan.get("releases") or []:
        if not isinstance(entry, dict):
            continue
        album_id = str(entry.get("album_id") or "")
        if str(entry.get("source") or "").strip().lower() != source:
            problems.append(f"the release {album_id} names another provider")
            continue
        album = albums.get(album_id)
        if album is None:
            problems.append(
                f"the report does not list the release {album_id}: it cannot say "
                "why this release was chosen"
            )
            continue
        if str(album.get("association") or "") == "conflicting":
            problems.append(
                f"the release {album_id} is listed under this artist by the "
                "service, and its own credits do not support that: it was never "
                "established as missing, so a new selection is needed"
            )
            continue
        state = str(album.get("state") or "")
        if state != MISSING_RELEASE:
            problems.append(
                f"the release {album_id} is {state or 'of unknown state'} in the "
                "report, not a missing release: make a new selection"
            )
            continue
        if album.get("tracks_inspected") is False:
            problems.append(
                f"the release {album_id} was never inspected track by track: its "
                "contents are not known well enough to download it as a whole"
            )
            continue
        targets.append(
            Target(
                kind=RELEASE,
                source=source,
                id=album_id,
                album_id=album_id,
                title=entry.get("title") or album.get("title"),
                album_title=entry.get("title") or album.get("title"),
                artist=artists.get(album_id),
                artist_id=artist_ids.get(album_id, ""),
                classification=state,
                reported=_reported_tracks(album),
            )
        )

    for entry in plan.get("tracks") or []:
        if not isinstance(entry, dict):
            continue
        track_id = str(entry.get("track_id") or "")
        album_id = str(entry.get("album_id") or "")
        if str(entry.get("source") or "").strip().lower() != source:
            problems.append(f"the recording {track_id} names another provider")
            continue
        album = albums.get(album_id) if album_id else None
        if (
            isinstance(album, dict)
            and str(album.get("association") or "") == "conflicting"
        ):
            # A recording of a release the service lists under this artist and the
            # release attributes to somebody else is refused for the same reason
            # the release is: the association is what is unverified.
            problems.append(
                f"the recording {track_id} belongs to the release {album_id}, which "
                "the service lists under this artist while its own credits do not "
                "support that: a new selection is needed"
            )
            continue
        known = tracks.get(track_id)
        if known is None:
            problems.append(
                f"the report does not list the recording {track_id}: it cannot say "
                "why this recording was chosen"
            )
            continue
        if str(known.get("state") or "") != MISSING_TRACK:
            problems.append(
                f"the recording {track_id} is {known.get('state')!r} in the report, "
                "not a missing recording: make a new selection"
            )
            continue
        targets.append(
            Target(
                kind=TRACK,
                source=source,
                id=track_id,
                album_id=album_id,
                title=known.get("title") or entry.get("title"),
                album_title=entry.get("album_title"),
                artist=artists.get(album_id),
                # The artist's own identifier, so a recording is weighed with
                # the same evidence as the release it is on: without it, the
                # release's identifiers have nothing to be compared with, and a
                # name match could not be told from a same-name one.
                artist_id=artist_ids.get(album_id, ""),
                classification=MISSING_TRACK,
                reported=(
                    ReportedTrack(
                        id=track_id,
                        title=known.get("title") or entry.get("title"),
                        isrc=known.get("isrc"),
                        # A recording chosen on its own is weighed with the same
                        # evidence as one inside a release: its credits and its
                        # length, when the report kept them.
                        artists=_credits(known.get("artists")),
                        duration_ms=_milliseconds(known.get("duration_ms")),
                    ),
                ),
            )
        )

    unique: list[Target] = []
    seen: set[tuple[str, str]] = set()
    for target in targets:
        if target.key in seen:
            continue
        seen.add(target.key)
        unique.append(target)

    # A release covers its own recordings: a plan that names both is the release
    # plus a duplicate, and a plan is a list of things to fetch once.
    selected = {target.id for target in unique if target.kind == RELEASE}
    if selected:
        covered = [
            target
            for target in unique
            if target.kind == TRACK and target.album_id in selected
        ]
        if covered:
            unique = [target for target in unique if target not in covered]
            notes.append(
                f"{len(covered)} recording(s) are covered by a selected release and "
                "are not listed again"
            )

    if not unique and not problems:
        problems.append("the selection holds nothing to download")
    return Validation(
        selection_id=selection_id,
        scan_id=scan_id,
        source=source,
        plan=plan,
        targets=tuple(unique),
        problems=tuple(dict.fromkeys(problems)),
        notes=tuple(notes),
    )


def _report_index(
    report: dict | None, problems: list[str]
) -> tuple[dict[str, dict], dict[str, dict], dict[str, str], dict[str, str]]:
    """The report's releases and recordings by id, with the artist of each.

    Two maps for the artist: the name it is shown by, and the provider's own
    identifier — the second is what a release's identifiers are compared against
    when the catalog's association is weighed.
    """
    albums: dict[str, dict] = {}
    tracks: dict[str, dict] = {}
    artists: dict[str, str] = {}
    artist_ids: dict[str, str] = {}
    if not isinstance(report, dict):
        problems.append("the selection's report could not be read")
        return albums, tracks, artists, artist_ids
    try:
        current = reports.normalize(report)
    except reports.ReportError as e:
        problems.append(str(e))
        return albums, tracks, artists, artist_ids
    for entry in current.get("artists") or []:
        remote = entry.get("remote") or {}
        name = remote.get("name") or (entry.get("local") or {}).get("name")
        remote_id = str(remote.get("id") or "")
        for album in entry.get("albums") or []:
            album_id = str(album.get("id") or "")
            if not album_id:
                continue
            albums[album_id] = album
            artists[album_id] = name
            artist_ids[album_id] = remote_id
            for track in album.get("tracks") or []:
                if isinstance(track, dict) and track.get("id"):
                    tracks[str(track["id"])] = track
    return albums, tracks, artists, artist_ids


def _reported_tracks(album: dict) -> tuple[ReportedTrack, ...]:
    return tuple(
        ReportedTrack(
            id=str(track["id"]),
            title=track.get("title"),
            isrc=track.get("isrc"),
            artists=_credits(track.get("artists")),
            duration_ms=_milliseconds(track.get("duration_ms")),
        )
        for track in album.get("tracks") or []
        if isinstance(track, dict) and track.get("id")
    )


def _credits(value: object) -> tuple[str, ...]:
    """The artists a document states, and nothing if it states none.

    A report written before the comparison stored them has no `artists` on its
    recordings: that is missing evidence, not an empty credit list, and the two
    must not read the same (an empty list would confirm a same-title recording
    by anybody).
    """
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(item) for item in value if isinstance(item, str) and item)


def _milliseconds(value: object) -> int | None:
    """A duration a document states, in whole milliseconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if value > 0 else None


# -- the library and the service, as they are now -------------------------


async def revalidate(
    validation: Validation,
    *,
    index: LibraryIndex | None = None,
    client: Client | None = None,
    provider: bool = False,
    destination: Path | None = None,
    quality: dict | None = None,
    inventory: dict | None = None,
    history: History | None = None,
    now: Callable[[], float] = time.time,
) -> Prepared:
    """Check every target against the library, and optionally the service.

    `index` is the whole library, read afresh for this execution. Without one
    that can be trusted, nothing is downloaded: a recording the library lacks is
    only evidence when the library was actually read. With `provider`, each
    target is also read from the service, which is what execution always does —
    a plan is not proof that the release is still there, unchanged.
    """
    # One verdict per parent release, for the whole batch: a selection of ten
    # recordings of one release asks about that release once.
    parents: dict[str, str] = {}
    notes: list[str] = list(validation.notes)
    checks = [
        await _check(
            target,
            index=index,
            client=client,
            provider=provider,
            parents=parents,
            notes=notes,
        )
        for target in validation.targets
    ]
    prepared = Prepared(
        validation=validation,
        checks=tuple(checks),
        destination=destination,
        quality=dict(quality or {}),
        inventory=dict(inventory or {}),
        provider_checked=provider,
        history=history,
        notes=tuple(notes),
    )
    logger.debug(
        "revalidated %s target(s): %s ready",
        len(checks),
        len(prepared.ready),
    )
    return prepared


async def _check(
    target: Target,
    *,
    index: LibraryIndex | None,
    client: Client | None,
    provider: bool,
    parents: dict[str, str] | None = None,
    notes: list[str] | None = None,
) -> Check:
    """One target: the service first (when asked), then the library."""
    reported = target.reported
    if provider and client is not None:
        state, detail, reported, transient, found = await _provider_facts(
            target, client, reported
        )
        if state and found == CONFLICTING_ASSOCIATION and index is not None:
            # The association is not supported, but the recordings may still be
            # here: that is a fact about the library, and it is kept.
            presence = _presence(target, reported, index)
            if presence.present and not (presence.missing or presence.unsettled):
                return Check(
                    target=target,
                    state=ALREADY_PRESENT,
                    detail="the library has it now",
                    cause="association_conflict",
                    present=tuple(presence.present),
                )
            return Check(
                target=target,
                state=UNCERTAIN,
                detail=detail,
                cause="association_conflict",
                present=tuple(presence.present),
                missing=tuple(presence.missing),
                conflicts=tuple(presence.conflicts),
            )
        if state:
            return Check(
                target=target,
                state=state,
                detail=detail,
                cause="provider_failed" if transient else "",
                transient=transient,
            )
        if target.kind == TRACK and client is not None and target.album_id:
            # A recording chosen on its own inherits its release's association,
            # and a report written before associations were recorded says
            # nothing about it: read the release and weigh it here, once per
            # release for the whole batch.
            reached = await _parent_association(
                target, client, parents if parents is not None else {}, notes
            )
            if reached == CONFLICTING_ASSOCIATION:
                presence = _presence(target, reported, index) if index else None
                if (
                    presence is not None
                    and presence.present
                    and not (presence.missing or presence.unsettled)
                ):
                    return Check(
                        target=target,
                        state=ALREADY_PRESENT,
                        detail="the library has it now",
                        cause="association_conflict",
                        present=tuple(presence.present),
                    )
                return Check(
                    target=target,
                    state=UNCERTAIN,
                    detail=CAUSE_DETAILS["association_conflict"],
                    cause="association_conflict",
                    present=tuple(presence.present) if presence else (),
                    missing=tuple(presence.missing) if presence else (),
                    conflicts=tuple(presence.conflicts) if presence else (),
                )

    if index is None:
        return Check(
            target=target,
            state=UNCERTAIN,
            detail=(
                "the library was not read for this run, so nothing can be said "
                "about what it holds"
            ),
        )
    if not index.trusted:
        return Check(
            target=target,
            state=UNCERTAIN,
            detail=(
                "the whole library could not be verified (incomplete album index "
                "or short track lists): absence cannot be established"
            ),
        )

    if not reported:
        # Nothing to check the library against — not one recording of this
        # release is known, so neither its absence nor its contents can be
        # established. The service read above (when there was one) is the only
        # way to obtain them, and it did not supply any.
        return Check(
            target=target,
            state=UNCERTAIN,
            detail=(
                "the report holds no recordings of this release, and the service "
                "gave none now: its contents cannot be checked, so a new "
                "comparison is needed before downloading it"
            ),
        )

    presence = _presence(target, reported, index)
    if presence.unsettled:
        cause = presence.causes[0] if presence.causes else "isrc_conflict"
        return Check(
            target=target,
            state=UNCERTAIN,
            detail=CAUSE_DETAILS.get(cause, CAUSE_DETAILS["isrc_conflict"]),
            present=tuple(presence.present),
            missing=tuple(presence.missing),
            conflicts=tuple(presence.conflicts),
            cause=cause,
        )
    if presence.untitled:
        return Check(
            target=target,
            state=UNCERTAIN,
            detail=(
                "neither the report nor the service gave a title for every "
                "recording of it, so the library cannot be checked"
            ),
        )
    if presence.present and presence.missing:
        return Check(
            target=target,
            state=UNCERTAIN,
            detail=(
                f"the library now has {len(presence.present)} of "
                f"{len(presence.present) + len(presence.missing)} recording(s) it "
                "did not have when this was chosen: select the rest with a new "
                "selection rather than downloading the whole release"
            ),
            present=tuple(presence.present),
            missing=tuple(presence.missing),
        )
    if presence.present:
        return Check(
            target=target,
            state=ALREADY_PRESENT,
            detail="the library has it now",
        )
    return Check(target=target)


@dataclass(slots=True)
class _Presence:
    """What the library holds of one target's recordings."""

    present: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    unsettled: list[str] = field(default_factory=list)
    untitled: list[str] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    #: Why each unsettled recording could not be settled, in the order the
    #: recordings were looked at.
    causes: list[str] = field(default_factory=list)


def _presence(
    target: Target, reported: Sequence[ReportedTrack], index: LibraryIndex
) -> _Presence:
    """Look every recording of the target up in the whole library.

    One local recording answers for one remote one, unless two remote entries
    carry the same code: then they are one recording listed twice.

    Each recording is looked up with everything that is known about it — its
    title, its code, its credits and its length — because that is what the
    comparison weighed. Handing the index a title and a code alone made every
    same-titled recording of the library a conflict, whatever its artist and
    whatever its length: a recording the comparison had established as absent
    (another artist's song of the same name) was refused here as unaccountable.
    """
    found = _Presence()
    taken: set[str] = set()
    by_code: dict[str, str] = {}
    for track in reported:
        if not track.title:
            found.untitled.append(track.id)
            continue
        code = (track.isrc or "").replace("-", "").upper()
        remote = track.remote(target.source, target.album_id or target.id)
        exclude = taken - {by_code[code]} if code in by_code else taken
        match = index.look(remote, exclude=set(exclude))
        if match.track is not None:
            found.present.append(track.id)
            taken.add(match.track.id)
            if code:
                by_code[code] = match.track.id
        elif match.state is TrackState.AMBIGUOUS:
            found.unsettled.append(track.id)
            found.causes.append(_cause_of(track))
            for conflict in match.conflicts:
                facts = recording_facts(conflict)
                facts["remote_id"] = track.id
                facts["remote_title"] = track.title
                facts["remote_isrc"] = track.isrc
                facts["remote_duration_ms"] = track.duration_ms
                facts["remote_artists"] = list(track.artists)
                found.conflicts.append(facts)
        else:
            found.missing.append(track.id)
    return found


def _cause_of(track: ReportedTrack) -> str:
    """What was missing, of the evidence a conflict would have to be settled on.

    The conflict itself is a fact — the library has a same-titled recording
    carrying another code — but *why* it could not be settled is what a reader
    needs: two codes that disagree is not the same problem as credits that were
    never sent. The most restrictive gap is the one named.
    """
    if not track.artists and not track.duration_ms:
        return "insufficient_metadata"
    if not track.artists:
        return "credits_missing"
    if not track.duration_ms:
        return "duration_missing"
    return "isrc_conflict"


async def _parent_association(
    target: Target,
    client: Client,
    parents: dict[str, str],
    notes: list[str] | None = None,
) -> str:
    """Whether the release this recording is on involves the artist, once.

    The answer is kept for the batch, so a selection of several recordings of
    one release asks the service about it once. A request that fails is not an
    answer: the recording is then weighed on its own evidence, as it would have
    been before, and the run says so.
    """
    album_id = target.album_id
    if album_id in parents:
        return parents[album_id]
    try:
        album = await read_album(client, target.source, album_id)
    except CatalogError as e:
        logger.debug("the release %s could not be read: %s", album_id, e)
        if notes is not None:
            note = (
                f"the release {album_id} could not be read, so the recordings "
                "chosen from it were checked without it"
            )
            if note not in notes:
                notes.append(note)
        parents[album_id] = ""
        return ""
    found = association(
        album,
        artist_id=target.artist_id,
        names=(target.artist,) if target.artist else (),
    )
    parents[album_id] = found.state
    return found.state


async def _provider_facts(
    target: Target, client: Client, reported: Sequence[ReportedTrack]
) -> tuple[str, str, tuple[ReportedTrack, ...], bool, str]:
    """The service's current word on a target.

    In order: the state, its detail, its recordings, whether the refusal was a
    failed request, and what the release says about belonging to the artist whose
    catalog listed it (``""`` when the target is a single recording, which has no
    catalog membership of its own).

    `transient` is true only when the service could not be asked: that is a
    failed request, not a fact about the release, and it must not outlive the
    run that made it.
    """
    try:
        if target.kind == RELEASE:
            album = await read_album(client, target.source, target.id)
            # What the release itself says about belonging to the artist whose
            # catalog listed it, on the service's own answer: a selection made
            # before this rule existed is checked against it too.
            found = association(
                album,
                artist_id=target.artist_id,
                names=(target.artist,) if target.artist else (),
            )
            if found.state == CONFLICTING_ASSOCIATION:
                return (
                    UNCERTAIN,
                    (
                        f"the service lists it under {target.artist or 'this artist'}, "
                        "and the release's own credits do not support that: the "
                        "association is unverified"
                    ),
                    reported,
                    False,
                    CONFLICTING_ASSOCIATION,
                )
            if album.available is False:
                return (
                    UNAVAILABLE,
                    "the service cannot supply it now",
                    reported,
                    False,
                    "",
                )
            if (
                target.title
                and album.title
                and not same_text(album.title, target.title)
            ):
                return (
                    UNCERTAIN,
                    (
                        f"the service now calls it {album.title!r}: its identity "
                        "changed, so a new selection is needed"
                    ),
                    reported,
                    False,
                    "",
                )
            # The service may name its recordings without describing them (an
            # album answer with track ids only): what the report already knew
            # stands in, so the library can still be looked at by title.
            known = {track.id: track for track in reported if track.id}
            current = tuple(
                ReportedTrack(
                    track.id,
                    track.title or getattr(known.get(track.id), "title", None),
                    track.isrc or getattr(known.get(track.id), "isrc", None),
                    track.artists or getattr(known.get(track.id), "artists", ()),
                    _milliseconds(track.duration_ms)
                    or getattr(known.get(track.id), "duration_ms", None),
                )
                for track in album.tracks
                if track.id
            )
            # What the release holds now: its own track list when the service
            # sends one with the release (Tidal, Spotify), else the number it
            # states. A release whose contents changed under a selection is not
            # downloaded on the strength of the old one. The identifiers decide
            # it when both sides have them: a title and a count that still add up
            # are not the same release.
            changed = _contents_changed(reported, current)
            if changed:
                return UNCERTAIN, changed, reported, False, ""
            stated = len(current) or album.track_count
            if reported and stated and stated != len(reported):
                return (
                    UNCERTAIN,
                    (
                        f"it holds {stated} track(s) now and {len(reported)} when "
                        "it was chosen: its contents changed, so a new selection "
                        "is needed"
                    ),
                    reported,
                    False,
                    "",
                )
            if current and album.track_count and len(current) < album.track_count:
                # A short track list is a short answer, not a short release.
                return (
                    UNCERTAIN,
                    "the service returned fewer tracks than it says the release holds",
                    reported,
                    False,
                    "",
                )
            return READY, "", current or tuple(reported), False, found.state
        track = await read_track(client, target.source, target.id)
        if track.available is False:
            return UNAVAILABLE, "the service cannot supply it now", reported, False, ""
        if target.title and track.title and not same_text(track.title, target.title):
            return (
                UNCERTAIN,
                f"the service now calls it {track.title!r}: its identity changed",
                reported,
                False,
                "",
            )
        return (
            READY,
            "",
            (
                ReportedTrack(
                    track.id, track.title, track.isrc, track.artists, track.duration_ms
                ),
            ),
            False,
            "",
        )
    except CatalogError as e:
        return UNCERTAIN, f"the service could not be asked: {e}", reported, True, ""


def _contents_changed(
    reported: Sequence[ReportedTrack], current: Sequence[ReportedTrack]
) -> str:
    """Whether the service's release is still the one that was chosen, in ids.

    Its own track identifiers are the only evidence that settles this: a
    release whose title, count or track titles still look the same is not proof
    that the recordings under it are the same ones. Empty when both sides have
    no ids to compare, which leaves the caller with the stated count.
    """
    was = {track.id for track in reported if track.id}
    now = {track.id for track in current if track.id}
    if not was or not now or was == now:
        return ""
    gone = len(was - now)
    if gone:
        return (
            f"it no longer holds {gone} of the {len(was)} recording(s) it held "
            "when it was chosen: its contents changed, so a new selection is needed"
        )
    return (
        f"it now holds {len(now - was)} recording(s) it did not hold when it was "
        "chosen: its contents changed, so a new selection is needed"
    )


def preview(
    prepared: Prepared,
    *,
    limit: int | None = None,
    history: History | None = None,
    now: Callable[[], float] = time.time,
) -> dict:
    """What would happen, as a document. Nothing is fetched or written here.

    `limit` is the run's own cap, applied here as `execute` applies it, so what
    the page or the terminal says will be fetched is what will be fetched: the
    targets past it are shown as deferred, not as a promise.

    `history` is streamrip's own download history (default: the one this run
    was checked with). A target its history already holds every recording of is
    what the pipeline will skip, deterministically and without asking the
    service: it is counted as `skipped`, not as executable, and said as such —
    a preview that promises work the run will not do is a false preview. It was
    one: preview said "1 of 1 can be downloaded" for a release the history had,
    and the run that followed correctly skipped it.
    """
    history = history if history is not None else prepared.history
    history_state = {
        check.target.key: _history_of(check, history) for check in prepared.checks
    }
    counts: dict[str, int] = {}
    for check in prepared.checks:
        state = check.state or (
            SKIPPED_BY_HISTORY
            if history_state[check.target.key]["state"] == "all"
            else "ready"
        )
        counts[state] = counts.get(state, 0) + 1
    # What the run will actually ask for: not refused, and not already in
    # streamrip's history, which the pipeline skips without a request.
    fetchable = [
        check
        for check in prepared.ready
        if history_state[check.target.key]["state"] != "all"
    ]
    skipped = len(prepared.ready) - len(fetchable)
    running = fetchable if limit is None else fetchable[:limit]
    beyond = fetchable[len(running) :]
    deferred = {check.target.key for check in beyond}
    return {
        "schema_version": SCHEMA_VERSION,
        "selection_id": prepared.validation.selection_id,
        "scan_id": prepared.validation.scan_id,
        "source": prepared.validation.source,
        # When this was checked, so a page can say how fresh the verdict is and
        # a stored check can be placed beside the report it revised.
        "checked_at": reports.iso(now()),
        "provider_checked": prepared.provider_checked,
        "destination": str(prepared.destination) if prepared.destination else None,
        "quality": prepared.quality,
        "inventory": prepared.inventory,
        "totals": {
            "targets": len(prepared.checks),
            # Executable is what a confirmed run would fetch: a target whose
            # history the pipeline already has is never part of that count.
            "executable": len(fetchable),
            "refused": len(prepared.refused),
            "skipped": skipped,
            "run": len(running),
            "deferred": len(beyond),
        },
        "counts": counts,
        "targets": [
            _target_preview(
                check,
                # Past the limit of this run, and nothing else: a target the
                # history already holds is skipped, not left for a later one.
                deferred=check.target.key in deferred,
                history=history_state[check.target.key],
            )
            for check in prepared.checks
        ],
        "notes": list(prepared.notes),
    }


def _history_of(check: Check, history: History | None) -> dict:
    """What upstream's history holds of one target, and whether it is all of it."""
    if history is None:
        return {"state": "unknown", "downloaded": 0, "tracks": 0}
    track_ids = [track.id for track in check.target.reported if track.id]
    if not track_ids:
        # A release the report held no identifiers for cannot be claimed either
        # way: the pipeline will resolve it and decide for itself.
        return {"state": "unknown", "downloaded": 0, "tracks": 0}
    found = sum(
        1 for track_id in track_ids if history.downloaded(check.target.source, track_id)
    )
    return {
        "state": "all" if found == len(track_ids) else "some" if found else "none",
        "downloaded": found,
        "tracks": len(track_ids),
    }


def _target_preview(
    check: Check, *, deferred: bool = False, history: dict | None = None
) -> dict:
    return {
        "kind": check.target.kind,
        "source": check.target.source,
        "id": check.target.id,
        "album_id": check.target.album_id,
        "title": check.target.title,
        "album_title": check.target.album_title,
        "classification": check.target.classification,
        "state": check.state
        or ("skipped_by_history" if (history or {}).get("state") == "all" else "ready"),
        "detail": check.detail
        or (
            "streamrip's download history already has it"
            if (history or {}).get("state") == "all"
            else ""
        ),
        # Upstream's own history: a fact of its own, beside library ownership.
        "history": dict(history or {"state": "unknown"}),
        "present": list(check.present),
        "missing": list(check.missing),
        # What a refusal rests on, when it rests on a local recording: the
        # recording's own facts, and the remote one they were weighed against.
        "conflicts": [dict(conflict) for conflict in check.conflicts],
        # Why it was refused, and whether that was a failed request rather than
        # anything the library or the service hold.
        "cause": check.cause,
        "transient": check.transient,
        # Ready, but past this run's limit: not fetched now, and not refused.
        "deferred": deferred,
    }


# -- the download itself ---------------------------------------------------


async def execute(
    prepared: Prepared,
    pipeline,
    *,
    limit: int | None = None,
    now: Callable[[], float] = time.time,
    cancel: asyncio.Event | None = None,
    progress: Callable[[int, int, Target], None] | None = None,
    directory: Path | None = None,
) -> dict:
    """Download one selection, under this configuration's execution lock.

    Two runs — the browser and a shell, or two shells — would fetch the same
    recordings into the same folders and race on streamrip's own databases. The
    lock is the kernel's (`lock.ExecutionLock`, an `flock`), so it is dropped
    when the run ends however it ends, a crash included. Callers that already
    hold it, and unit tests, pass no `directory` and are not locked twice.
    """
    if directory is None:
        return await _execute(
            prepared,
            pipeline,
            limit=limit,
            now=now,
            cancel=cancel,
            progress=progress,
        )
    with ExecutionLock(executions_dir(directory) / LOCK_NAME):
        return await _execute(
            prepared,
            pipeline,
            limit=limit,
            now=now,
            cancel=cancel,
            progress=progress,
        )


async def _execute(
    prepared: Prepared,
    pipeline,
    *,
    limit: int | None = None,
    now: Callable[[], float] = time.time,
    cancel: asyncio.Event | None = None,
    progress: Callable[[int, int, Target], None] | None = None,
) -> dict:
    """Download the targets that survived revalidation, through `pipeline`.

    Every target ends with one outcome, and the outcome is what upstream's own
    history says afterwards — never that it was queued or resolved. A failure
    costs only its own target. Cancellation keeps what was done and marks the
    rest, and nothing is reported as in Navidrome: that would take another
    inventory. `cancel` is only ever tested (`is_set`), so a `threading.Event`
    from a web request works as well as an `asyncio.Event`.
    """
    started = now()
    execution_id = reports.new_scan_id(started, secrets.token_hex(3))
    ready = list(prepared.ready)
    # What the preview already knew without asking the service: a target whose
    # recordings upstream's history all holds is skipped by the pipeline, so it
    # must not take one of a limited run's slots. It did: a limit of one landed
    # on a release the history had, downloaded nothing, and the confirmation had
    # said one would be fetched.
    known = [
        check
        for check in ready
        if prepared.history is not None
        and _history_of(check, prepared.history)["state"] == "all"
    ]
    if known:
        held = {check.target.key for check in known}
        ready = [check for check in ready if check.target.key not in held]
    # Asked for after the history is taken out: a run whose every target its
    # history holds has nothing to fetch, so it needs no pipeline.
    if ready and pipeline is None:
        raise DownloadError("no download pipeline was given, and there is work to do")
    to_run = ready[:limit] if limit is not None else ready
    beyond = ready[len(to_run) :]

    outcomes: dict[tuple[str, str], dict] = {}
    for check in prepared.refused:
        outcomes[check.target.key] = _outcome(check.target, check.state, check.detail)
    for check in known:
        outcomes[check.target.key] = _outcome(
            check.target,
            SKIPPED_BY_HISTORY,
            "streamrip's download history already has it",
        )
    for check in beyond:
        outcomes[check.target.key] = _outcome(check.target, NOT_ATTEMPTED, BEYOND_LIMIT)

    resolved: list[tuple[Check, object]] = []
    cancelled = False
    for position, check in enumerate(to_run, 1):
        if progress is not None:
            # What is being asked for now, of how many: the page's own count.
            progress(position, len(to_run), check.target)
        if cancel is not None and cancel.is_set():
            cancelled = True
            outcomes[check.target.key] = _outcome(
                check.target, CANCELLED, "cancelled before it was asked for"
            )
            continue
        try:
            item = await pipeline.resolve(
                check.target.source, check.target.media_type, check.target.id
            )
        except NotImplementedError:
            outcomes[check.target.key] = _outcome(
                check.target,
                UNSUPPORTED,
                f"streamrip cannot download a {check.target.media_type} of "
                f"{check.target.source} on its own",
            )
            continue
        except Exception as e:  # one target's failure costs only that target
            outcomes[check.target.key] = _outcome(
                check.target, FAILED, f"{type(e).__name__}: {e}"
            )
            continue
        if item is None:
            # Upstream answers `None` for a release it could not resolve as well
            # as for one it will not serve, and revalidation has just seen it
            # listed: either way this run did not settle it, and the record says
            # so rather than claiming the service refused.
            outcomes[check.target.key] = _outcome(
                check.target,
                UNAVAILABLE,
                "the provider did not resolve it: gone, or the request failed "
                "(see the log above); compare again before retrying",
            )
            continue
        resolved.append((check, item))

    todo: list[tuple[Check, object]] = []
    for check, item in resolved:
        if _in_history(pipeline, check.target.source, item):
            outcomes[check.target.key] = _outcome(
                check.target,
                SKIPPED_BY_HISTORY,
                "streamrip's download history already has it",
            )
            continue
        todo.append((check, item))

    if todo:
        try:
            await pipeline.rip([item for _, item in todo])
        except asyncio.CancelledError:
            cancelled = True
            for check, item in todo:
                outcomes.setdefault(
                    check.target.key,
                    _after_stopping(pipeline, check, item, cancelled=True),
                )
        except Exception as e:  # the pipeline itself gave up
            logger.debug("the download pipeline stopped: %s", e)
            for check, item in todo:
                outcomes[check.target.key] = _after_stopping(
                    pipeline, check, item, cancelled=False, why=f"{type(e).__name__}"
                )
        else:
            # What upstream's own history says became of each one: never that
            # it was queued, and never that Navidrome now has it.
            for check, item in todo:
                outcomes[check.target.key] = _after_rip(pipeline, check, item)

    ordered = [
        outcomes.get(check.target.key) or _outcome(check.target, NOT_ATTEMPTED, "")
        for check in prepared.checks
    ]
    counts: dict[str, int] = {}
    for target in ordered:
        counts[target["state"]] = counts.get(target["state"], 0) + 1
    # A target upstream's history already had is not something this run could
    # fetch, so it is neither executable nor deferred: it is counted as skipped,
    # which is what the record has just said of it.
    skipped = counts.get(SKIPPED_BY_HISTORY, 0)
    executable = len(prepared.ready) - skipped
    status = _status(ordered, cancelled)
    finished_at = now()
    return {
        "schema_version": SCHEMA_VERSION,
        "execution_id": execution_id,
        "selection_id": prepared.validation.selection_id,
        "scan_id": prepared.validation.scan_id,
        "source": prepared.validation.source,
        "started_at": reports.iso(started),
        "finished_at": reports.iso(finished_at),
        "elapsed_seconds": round(finished_at - started, 3),
        "destination": str(prepared.destination) if prepared.destination else None,
        "status": status,
        "provider_checked": prepared.provider_checked,
        "targets": ordered,
        "counts": counts,
        "totals": {
            "targets": len(ordered),
            "executable": max(executable, 0),
            "skipped": skipped,
            # What this run set out to do, and what it left for a later one: a
            # run that stopped at its own limit is not a run that failed.
            "run": len(to_run),
            "deferred": len(beyond),
        },
        "revalidation": {
            "library": prepared.inventory,
            "provider_checked": prepared.provider_checked,
            "refused": len(prepared.refused),
        },
        "notes": [
            *prepared.notes,
            (
                "a target is only in Navidrome once a later inventory says so: "
                "this record says what streamrip downloaded, not what the "
                "library holds"
            ),
        ],
    }


def _outcome(target: Target, state: str, detail: str) -> dict:
    return {
        "kind": target.kind,
        "source": target.source,
        "id": target.id,
        "album_id": target.album_id,
        "title": target.title,
        "album_title": target.album_title,
        "artist": target.artist,
        "classification": target.classification,
        "state": state,
        "detail": detail,
    }


def _in_history(pipeline, source: str, item) -> bool:
    """Whether upstream already has everything this item would download."""
    track_ids = tuple(getattr(item, "track_ids", ()) or ())
    if track_ids:
        return all(pipeline.downloaded(source, track_id) for track_id in track_ids)
    # An album whose every track was already in history resolves with nothing
    # left to download: upstream counted the skips.
    return bool(getattr(item, "skipped", 0) or 0)


def _after_rip(pipeline, check: Check, item) -> dict:
    """What upstream's history says became of one resolved target."""
    track_ids = tuple(getattr(item, "track_ids", ()) or ())
    if not track_ids:
        return _outcome(
            check.target,
            NOT_ATTEMPTED,
            "streamrip had nothing left to download for it",
        )
    return _after_tracks(pipeline, check, track_ids)


def _after_stopping(
    pipeline,
    check: Check,
    item,
    *,
    cancelled: bool,
    why: str = "",
) -> dict:
    """What history can still say of a target when the run itself stopped.

    Upstream isolates per-item failures, so reaching this means the pipeline gave
    up as a whole (or the run was cancelled). Whatever it had already recorded as
    downloaded is kept — a run must not report a target it fetched as failed
    because a later one broke — and only what history cannot speak for is called
    cancelled or failed.
    """
    track_ids = tuple(getattr(item, "track_ids", ()) or ())
    finished = [
        track_id
        for track_id in track_ids
        if pipeline.downloaded(check.target.source, track_id)
    ]
    if finished:
        outcome = _after_tracks(pipeline, check, track_ids)
        if cancelled:
            # What was fetched is kept. What was not was stopped, not failed:
            # the record may not call a recording failed because the server was
            # asked to close, and the per-recording lines say what each one was.
            outcome["state"] = CANCELLED
            outcome["detail"] = (
                f"{len(finished)} of {len(track_ids)} track(s) downloaded; "
                "the run was cancelled"
            )
        return outcome
    if cancelled:
        return _outcome(check.target, CANCELLED, "cancelled while it was downloading")
    return _outcome(
        check.target,
        FAILED,
        f"the pipeline stopped: {why}" if why else "the pipeline stopped",
    )


def _after_tracks(pipeline, check: Check, track_ids: Sequence[str]) -> dict:
    """One target's outcome, with a line per recording its history can speak for."""
    source = check.target.source
    done = [track_id for track_id in track_ids if pipeline.downloaded(source, track_id)]
    failed = [track_id for track_id in track_ids if pipeline.failed(source, track_id)]
    outcome = _outcome(
        check.target,
        DOWNLOADED
        if len(done) == len(track_ids)
        else FAILED
        if done or failed
        else NOT_ATTEMPTED,
        "",
    )
    outcome["tracks"] = _track_outcomes(pipeline, check, track_ids)
    if len(done) == len(track_ids):
        outcome["detail"] = f"{len(done)} track(s) downloaded"
    elif done:
        outcome["detail"] = (
            f"{len(done)} of {len(track_ids)} track(s) downloaded; the rest failed"
        )
    elif failed:
        outcome["detail"] = f"{len(failed)} track(s) failed; see `repair`"
    else:
        outcome["detail"] = (
            "streamrip did not record downloading it, and recorded no failure either"
        )
    return outcome


def _track_outcomes(pipeline, check: Check, track_ids: Sequence[str]) -> list[dict]:
    """Each recording of a target, as upstream's own history has it.

    What history cannot speak for stays `not_attempted`: a track it neither
    recorded as downloaded nor as failed is not reported as either.
    """
    source = check.target.source
    titles = {track.id: track.title for track in check.target.reported if track.id}
    found: list[dict] = []
    for track_id in track_ids:
        if pipeline.downloaded(source, track_id):
            state = DOWNLOADED
        elif pipeline.failed(source, track_id):
            state = FAILED
        else:
            state = NOT_ATTEMPTED
        found.append(
            {
                "source": source,
                "id": track_id,
                "title": titles.get(track_id),
                "state": state,
            }
        )
    return found


def _status(outcomes: Sequence[dict], cancelled: bool) -> str:
    """How the run as a whole went."""
    states = [target["state"] for target in outcomes]
    if not states:
        return "nothing_to_do"
    if cancelled:
        return "cancelled"
    if all(state in SETTLED for state in states):
        return "complete"
    if any(state in SETTLED for state in states):
        return "partial"
    return "failed"


# -- stored checks ---------------------------------------------------------
#
# A preview is the freshest thing anyone knows about a selection: the library
# read again, the service asked again, every target weighed again. Until it was
# stored, that knowledge died with the job that produced it, and Discover went
# on showing the comparison's older verdict — a release offered for download
# that the check had just refused. One file per selection, replaced on every
# check: what is read back is always the newest word on that selection.


def checks_dir(directory: Path) -> Path:
    return Path(directory) / CHECKS_DIR


def write_check(directory: Path, view: dict) -> Path:
    """Store one checked selection atomically, under `navidrome/checks/`."""
    selection_id = str(view.get("selection_id") or "")
    if not NAME.match(f"{selection_id}.json"):
        raise DownloadError(f"{selection_id!r} is not a selection id")
    target = checks_dir(directory)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise DownloadError(f"cannot create {target}: {e}") from e
    path = target / f"{selection_id}.json"
    # A name of its own: two writers of the same document -- the CLI and the
    # browser rechecking one selection -- would otherwise open, truncate and
    # move the same temporary file, and one would land the other's half.
    fd, name = tempfile.mkstemp(dir=target, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)  # Windows moves no file that is still open
    temporary = Path(name)
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(view, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except OSError as e:
        temporary.unlink(missing_ok=True)
        raise DownloadError(f"cannot write {path}: {e}") from e
    _prune_checks(target)
    return path


def _prune_checks(target: Path) -> None:
    """Keep the newest `CHECK_RETENTION` checks; older ones are observations, too.

    A locked or unreadable folder is not a reason to fail the check that was
    just written: what could be removed was removed, and the rest is what the
    next write will try again.
    """
    with contextlib.suppress(OSError):
        stored = sorted(
            (
                path
                for path in target.iterdir()
                if NAME.match(path.name) and path.name != ""
            ),
            reverse=True,
        )
        for path in stored[CHECK_RETENTION:]:
            with contextlib.suppress(OSError):
                path.unlink()


def list_checks(directory: Path) -> list[dict]:
    """Every stored check this module wrote, newest first.

    A check is a document about a selection, not about a run: nothing here
    fails because one of them is unreadable, and an unreadable one is skipped
    rather than guessed at. The order is the order they were made in — the
    `checked_at` each one carries — not the order their files were named in: a
    selection re-checked today is newer than one first made yesterday, whatever
    its file is called, and the newest word on a target is the one that counts.
    """
    found: list[tuple[str, dict]] = []
    target = checks_dir(directory)
    if not target.is_dir():
        return []
    for path in target.iterdir():
        if not NAME.match(path.name):
            continue
        try:
            with path.open(encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, ValueError) as e:
            logger.debug("unreadable check %s: %s", path.name, e)
            continue
        if not isinstance(document, dict):
            continue
        when = document.get("checked_at")
        found.append((str(when or path.stem), document))
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [document for _, document in found]


def read_check(directory: Path, selection_id: str) -> dict:
    """One stored check, by the selection it was made for."""
    if not NAME.match(f"{selection_id}.json"):
        raise DownloadError(f"{selection_id!r} is not a selection id")
    path = checks_dir(directory) / f"{selection_id}.json"
    try:
        with path.open(encoding="utf-8") as handle:
            document = json.load(handle)
    except OSError as e:
        raise DownloadError(f"no check of {selection_id} at {path}") from e
    except ValueError as e:
        raise DownloadError(
            f"the check of {selection_id} is not valid JSON: {e}"
        ) from e
    if not isinstance(document, dict):
        raise DownloadError(f"the check of {selection_id} is not a document")
    return document


# -- execution records -----------------------------------------------------


def executions_dir(directory: Path) -> Path:
    return Path(directory) / EXECUTIONS_DIR


def write(directory: Path, record: dict) -> Path:
    """Write one execution record atomically, under `navidrome/executions/`."""
    execution_id = str(record.get("execution_id") or "")
    if not NAME.match(f"{execution_id}.json"):
        raise DownloadError(f"{execution_id!r} is not an execution id")
    target = executions_dir(directory)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise DownloadError(f"cannot create {target}: {e}") from e
    path = target / f"{execution_id}.json"
    # A name of its own: two writers of the same document -- the CLI and the
    # browser rechecking one selection -- would otherwise open, truncate and
    # move the same temporary file, and one would land the other's half.
    fd, name = tempfile.mkstemp(dir=target, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)  # Windows moves no file that is still open
    temporary = Path(name)
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except OSError as e:
        temporary.unlink(missing_ok=True)
        raise DownloadError(f"cannot write {path}: {e}") from e
    return path


@dataclass(slots=True)
class ExecutionInfo:
    """What an execution record says about itself, cheaply."""

    path: Path
    execution_id: str
    selection_id: str = ""
    scan_id: str = ""
    source: str = ""
    status: str = ""
    started_at: str = ""
    downloaded: int = 0
    targets: int = 0


def list_records(directory: Path) -> list[ExecutionInfo]:
    """Every execution record this module wrote, newest first."""
    found: list[ExecutionInfo] = []
    target = executions_dir(directory)
    if not target.is_dir():
        return found
    for path in sorted(target.iterdir(), reverse=True):
        if not NAME.match(path.name):
            continue
        info = ExecutionInfo(path=path, execution_id=path.stem)
        try:
            with path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as e:
            logger.debug("unreadable execution %s: %s", path.name, e)
            found.append(info)
            continue
        if isinstance(data, dict):
            info.selection_id = str(data.get("selection_id") or "")
            info.scan_id = str(data.get("scan_id") or "")
            info.source = str(data.get("source") or "")
            info.status = str(data.get("status") or "")
            info.started_at = str(data.get("started_at") or "")
            counts = data.get("counts") or {}
            info.downloaded = int(counts.get(DOWNLOADED) or 0)
            info.targets = len(data.get("targets") or [])
        found.append(info)
    return found


def read(directory: Path, execution_id: str) -> dict:
    """One execution record, by id. Only files this module wrote are read."""
    if not NAME.match(f"{execution_id}.json"):
        raise DownloadError(f"{execution_id!r} is not an execution id")
    path = executions_dir(directory) / f"{execution_id}.json"
    try:
        with path.open(encoding="utf-8") as handle:
            document = json.load(handle)
    except OSError as e:
        raise DownloadError(f"no execution {execution_id} at {path}") from e
    except ValueError as e:
        raise DownloadError(f"execution {execution_id} is not valid JSON: {e}") from e
    if not isinstance(document, dict):
        raise DownloadError(f"execution {execution_id} is not an execution record")
    version = document.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise DownloadError(
            f"execution {execution_id} does not say which schema wrote it"
        )
    if version != SCHEMA_VERSION:
        # An older record is read by the code that wrote it; a newer one may mean
        # anything, and guessing at its fields is how a reader invents facts.
        raise DownloadError(
            f"execution {execution_id} was written by another streamrip "
            f"(schema {version}); this one reads schema {SCHEMA_VERSION}"
        )
    named = str(document.get("execution_id") or "")
    if named != execution_id:
        raise DownloadError(
            f"the record at {path} says it is {named or 'unnamed'}, not "
            f"{execution_id}: the file and its name disagree"
        )
    return document


def _count(value: object) -> int:
    """A number a record claims, or zero: a record is a file, and holds anything."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except TypeError, ValueError:
        return 0


def summary(record: dict) -> dict:
    """One execution record as a line or two of facts, for a listing or the web.

    `deferred` and `limited` tell a run that stopped at its own limit from one
    that lost targets: both end up `partial` in the record, and only one of them
    is a failure. A record written before those totals existed is read the same
    way, from the targets it left `not_attempted` beyond a limit.
    """
    counts = {
        str(key): _count(value) for key, value in (record.get("counts") or {}).items()
    }
    totals = record.get("totals") or {}
    totals = totals if isinstance(totals, dict) else {}
    deferred = _count(totals.get("deferred"))
    if not deferred:
        deferred = sum(
            1
            for target in record.get("targets") or []
            if isinstance(target, dict)
            and str(target.get("detail") or "").startswith(BEYOND_LIMIT)
        )
    executable = _count(totals.get("executable"))
    # A record from before the totals carries no count of the run: what it left
    # deferred says what it tried.
    run = _count(totals["run"]) if "run" in totals else max(executable - deferred, 0)
    failed = counts.get(FAILED, 0)
    skipped = counts.get(SKIPPED_BY_HISTORY, 0)
    return {
        "execution_id": record.get("execution_id"),
        "selection_id": record.get("selection_id"),
        "scan_id": record.get("scan_id"),
        "source": record.get("source"),
        "status": record.get("status"),
        "started_at": record.get("started_at"),
        "elapsed_seconds": record.get("elapsed_seconds"),
        "destination": record.get("destination"),
        "counts": counts,
        "totals": totals,
        "failed": failed,
        "deferred": deferred,
        "skipped": skipped,
        "run": run,
        "executable": executable,
        # A run that fetched what it set out to fetch, and left the rest for
        # another one on purpose.
        "limited": bool(deferred) and not failed,
    }


def inventory_facts(inventory, index) -> dict:
    """What a preview says about the library it checked against.

    The inventory is what was read; `index.trusted` is whether the whole
    library answered — the two are different claims, and a preview may only
    make the second one when the index was built from a complete read.
    """
    return {
        "releases": inventory.album_count,
        "tracks": inventory.track_count,
        "coverage": inventory.coverage.value,
        "library_coverage": inventory.library_coverage.value,
        "verified": index.trusted,
    }


def quality_for(config, source: str) -> dict:
    """The quality `source` will download at, in the words of `streamrip verify`.

    One provider, the one the plan names: what another source is configured to
    do has nothing to do with this download.
    """
    section = getattr(config.session, source, None)
    level = getattr(section, "quality", None)
    if level is None:
        return {}
    return {
        "source": source,
        "level": level,
        "label": FILES.get(source, {}).get(level, ""),
    }


def retry_plan(record: dict, *, created_at: float) -> dict:
    """A new selection of what one execution did not get through.

    Only what failed, was cancelled or was never attempted: a successful target
    is not proposed again, and nothing from the old record is trusted — the new
    plan goes through validation and revalidation like any other.
    """
    releases: list[dict] = []
    tracks: list[dict] = []
    for target in record.get("targets") or []:
        if not isinstance(target, dict) or target.get("state") not in RETRYABLE:
            continue
        if target.get("kind") == RELEASE:
            releases.append(
                {
                    "source": target.get("source"),
                    "album_id": target.get("id"),
                    "title": target.get("title"),
                    "artist": target.get("artist"),
                    "state": target.get("classification") or MISSING_RELEASE,
                    "release_types": [],
                }
            )
        else:
            tracks.append(
                {
                    "source": target.get("source"),
                    "track_id": target.get("id"),
                    "album_id": target.get("album_id"),
                    "title": target.get("title"),
                    "album_title": target.get("album_title"),
                    "state": target.get("classification") or MISSING_TRACK,
                }
            )
    return {
        "schema_version": selections.SCHEMA_VERSION,
        "selection_id": reports.new_scan_id(created_at, secrets.token_hex(3)),
        "scan_id": record.get("scan_id"),
        "created_at": reports.iso(created_at),
        "source": record.get("source"),
        "provenance": {
            "origin": f"execution {record.get('execution_id')}",
            "command": "navidrome execution retry",
            "interactive": True,
            "note": (
                "proposed actions, not proof: what failed or was not attempted in "
                "that execution, to be validated and revalidated again"
            ),
        },
        "releases": releases,
        "tracks": tracks,
        "totals": {"releases": len(releases), "tracks": len(tracks)},
        "notes": [
            (
                f"derived from execution {record.get('execution_id')} "
                f"({record.get('status')})"
            ),
        ],
    }


# -- where files may go ----------------------------------------------------


@dataclass(slots=True, frozen=True)
class Destination:
    """A folder a download may write to, and the one that was asked for."""

    path: Path
    asked: str


def check_destination(
    folder: str | Path,
    *,
    config_directory: Path,
    protected: Sequence[Path] = (),
    allowed: Sequence[Path] = (),
) -> Destination:
    """The folder a download would write to, or refusal saying why not.

    The built-in refusals are the accidents that actually happen: a relative
    path (which becomes wherever the command was run), the download database's
    own directory, the checkout, an empty or root path. `protected` and
    `allowed` add the folders the configuration names — a Navidrome library, a
    production download folder — after resolving symlinks (a link can be the
    only thing between two folders).
    """
    asked = str(folder).strip()
    if not asked:
        raise DownloadError(
            "no download folder is configured: set [downloads] folder in "
            "streamrip's config.toml"
        )
    path = Path(asked).expanduser()
    if not path.is_absolute():
        raise DownloadError(
            f"the download folder {asked!r} is relative: it would land wherever "
            "the command was run. Give an absolute path."
        )
    resolved = path.resolve()
    if resolved == Path(resolved.anchor):
        raise DownloadError(
            f"the download folder resolves to {resolved}: not a place for files"
        )
    if resolved == Path.home().resolve():
        raise DownloadError(
            f"the download folder resolves to the home folder ({resolved})"
        )
    # Both sides resolved: `resolved` is, and this root was passed in as it came
    # from `--config-path`, which may be relative or a symlink.
    settings_dir = Path(config_directory).expanduser().resolve()
    if _inside(resolved, settings_dir):
        raise DownloadError(
            f"the download folder {resolved} is inside the configuration "
            f"directory {settings_dir}: media does not belong with the "
            "databases and the provider logins"
        )
    for root in _config_dirs():
        if _inside(resolved, root):
            raise DownloadError(
                f"the download folder {resolved} is inside the streamrip "
                f"configuration {root}"
            )
    if _inside(resolved, _CHECKOUT):
        raise DownloadError(
            f"the download folder {resolved} is inside the streamrip checkout "
            f"({_CHECKOUT})"
        )
    for root in protected:
        if _inside(resolved, Path(root).expanduser().resolve()):
            raise DownloadError(
                f"the download folder {resolved} is inside the protected folder "
                f"{root}: nothing is written there"
            )
    if allowed and not any(
        _inside(resolved, Path(root).expanduser().resolve()) for root in allowed
    ):
        raise DownloadError(
            f"the download folder {resolved} is not inside any of the folders "
            f"this configuration allows ({', '.join(str(r) for r in allowed)})"
        )
    # What upstream creates *below* the root is not resolved by any of this: a
    # per-artist folder that is already a link elsewhere would be written
    # through. The folders that exist now are checked, one level, which is where
    # streamrip's own naming puts the artist; deeper paths are the user's, and
    # documented as such rather than claimed to be safe.
    if resolved.is_dir():
        for entry in _links_below(resolved):
            raise DownloadError(
                f"{entry} is a link to {entry.resolve()}, outside {resolved}: "
                "streamrip would write through it, so this folder is refused"
            )
    return Destination(path=resolved, asked=asked)


def _links_below(root: Path) -> list[Path]:
    """The entries directly under `root` that are links leading out of it."""
    found: list[Path] = []
    try:
        entries = list(root.iterdir())
    except OSError:  # unreadable: nothing can be said about it either way
        return found
    for entry in entries:
        try:
            if entry.is_symlink() and not _inside(entry.resolve(), root):
                found.append(entry)
        except OSError:  # a link that leads nowhere cannot be written through
            continue
    return found


def _inside(path: Path, root: Path) -> bool:
    """Whether `path` is `root` or below it, both already resolved."""
    try:
        return path == root or path.is_relative_to(root)
    except OSError, ValueError:  # pragma: no cover - odd filesystems
        return False


def _config_dirs() -> list[Path]:
    """Every streamrip configuration directory this machine has."""
    found: list[Path] = []
    if _CONFIG_DIR.is_dir():
        found.extend(
            entry.resolve()
            for entry in _CONFIG_DIR.iterdir()
            if entry.name.startswith("streamrip")
        )
    return found


# -- upstream's own pipeline, behind one interface -------------------------


class UpstreamPipeline:
    """streamrip's download pipeline: `Main`, pending items, history, pacing.

    The only class here that knows what upstream is made of. Everything it is
    asked for is a decision already made: which provider, which item, and that
    the identifiers are the provider's own.
    """

    def __init__(self, config, *, interactive: bool = True):
        self._config = config
        # A web request has no terminal to ask in: upstream's own flag, not one
        # of this module's.
        self._interactive = interactive
        self._main = None

    async def __aenter__(self):
        # Main makes the databases, the clients and the pacing; entering it
        # checks ffmpeg, which every conversion and tag needs.
        self._main = Main(self._config, interactive=self._interactive)
        await self._main.__aenter__()
        return self

    async def __aexit__(self, *_exc):
        if self._main is not None:
            await self._main.__aexit__()
            self._main = None

    @property
    def destination(self) -> Path:
        return Path(self._config.session.downloads.folder).expanduser()

    async def resolve(self, source: str, media_type: str, item_id: str):
        """Ask upstream for one item, without downloading it.

        `None` means upstream itself said no — a release it will not stream, or
        one whose metadata it could not build. A request that *failed* is raised
        instead, so the run records a failure a later one can retry rather than
        claiming the provider has dropped the item. Upstream's own
        `resolve_or_none` cannot tell the two apart: it turns every exception
        into the same `None`. A track that never resolved is still marked failed
        in upstream's database, as `resolve_or_none` did, so `repair` can find it.
        """
        main = self._require()
        client = await main.get_logged_in_client(source)
        pending = pending_item(media_type, item_id, client, main.config, main.database)
        try:
            media = await pending.resolve()
        except Exception:
            if getattr(pending, "is_track", False):
                pending.db.set_failed(pending.client.source, "track", pending.id)
            raise
        if media is None:
            return None
        return _Resolved(
            media=media,
            track_ids=_track_ids(media),
            skipped=int(getattr(media, "skipped_tracks", 0) or 0),
        )

    async def rip(self, items) -> None:
        """Download the resolved items, exactly as `streamrip rip` does."""
        main = self._require()
        main.media = [item.media for item in items]
        await main.rip()

    def downloaded(self, source: str, track_id: str) -> bool:
        return self._require().database.downloaded(source, track_id)

    def failed(self, source: str, track_id: str) -> bool:
        database = self._require().database
        return database.failed.contains(source=source, media_type="track", id=track_id)

    def _require(self):
        if self._main is None:
            raise DownloadError("the download pipeline is not open")
        return self._main


@dataclass(slots=True)
class _Resolved:
    """One item upstream resolved, and what its history will be written as."""

    media: object
    track_ids: tuple[str, ...] = ()
    skipped: int = 0


def _track_ids(media) -> tuple[str, ...]:
    """The recordings one resolved item will be recorded under in history."""
    tracks = getattr(media, "tracks", None)
    if isinstance(tracks, list):  # an Album: its pending tracks
        return tuple(
            str(getattr(track, "id", ""))
            for track in tracks
            if getattr(track, "id", "")
        )
    meta = getattr(media, "meta", None)
    item_id = getattr(media, "id", "") or getattr(meta, "id", "")
    return (str(item_id),) if item_id else ()


__all__ = [
    "ALREADY_PRESENT",
    "BEYOND_LIMIT",
    "CANCELLED",
    "DOWNLOADED",
    "FAILED",
    "NOT_ATTEMPTED",
    "RELEASE",
    "RETRYABLE",
    "SKIPPED_BY_HISTORY",
    "TRACK",
    "UNAVAILABLE",
    "UNCERTAIN",
    "UNSUPPORTED",
    "Check",
    "Destination",
    "DownloadError",
    "ExecutionInfo",
    "ExecutionLock",
    "History",
    "LockError",
    "Prepared",
    "ReportedTrack",
    "Target",
    "UpstreamPipeline",
    "Validation",
    "check_destination",
    "execute",
    "executions_dir",
    "history_for",
    "inventory_facts",
    "list_records",
    "preview",
    "quality_for",
    "read",
    "retry_plan",
    "revalidate",
    "summary",
    "validate",
    "write",
]
