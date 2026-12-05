"""Discovery: one artist, their releases, and what to download of them.

This is the business half of the workflow the interface shows first — search an
artist, compare their discography against the library, look at the releases,
take what is missing — and nothing else. It reads a stored report and says what
it means, which releases and recordings may be proposed, and what a bulk
proposal would contain. It has no Click, no Rich, no Flask, no provider client
and no download, so the terminal, the browser and any later interface call the
same functions and cannot disagree.

The rules it keeps, in the same spirit as `selection` and `download`:

* **A report is the only input.** Every answer here comes from a stored
  document, so a discography can be browsed a month later, after the cache
  expired, without asking a provider or a Navidrome server anything.
* **Provider identifiers decide, never titles.** A release is its provider's
  album id, a recording its provider's track id. Nothing is looked up again by
  name, and a recording choice is never quietly widened into its release.
* **Only what is established may be proposed.** A release the library is short
  of, or a recording of it that is missing. Uncertain, unavailable and never
  inspected content is shown with the reason and kept out of every proposal.
* **Eligibility is not decided here.** Which release or recording may be chosen
  is `selection._offer`'s decision, reused as it stands: read a `View` and turn
  it into rows. This module adds presentation (human labels, per-release
  counts) and the one thing a report alone cannot tell a caller: what "download
  everything missing" would actually contain, without proposing the same
  recordings twice.
"""

import logging
from dataclasses import dataclass

from . import report as reports
from . import selection as selections
from .models import AlbumState, TrackState
from .normalize import name_key, recording_tags, title_key

logger = logging.getLogger("streamrip")

#: What a release state means, in words a listener reads.
ALBUM_LABELS = {
    AlbumState.COMPLETE.value: "In your library",
    AlbumState.EQUIVALENT_EDITION.value: "Recordings already in your library",
    AlbumState.MISSING_ALBUM.value: "Missing",
    AlbumState.PARTIAL_ALBUM.value: "Partly in your library",
    AlbumState.ADDITIONAL_TRACKS.value: "Your copy is shorter",
    AlbumState.UNCERTAIN_MATCH.value: "Needs review",
    AlbumState.UNAVAILABLE.value: "Not on the service",
    AlbumState.SCAN_ERROR.value: "Could not be read",
}

#: And what a recording state means. `confirmed` and `missing` are the two the
#: comparison can state; the rest say what stopped it.
TRACK_LABELS = {
    TrackState.CONFIRMED.value: "in your library",
    TrackState.MISSING.value: "missing",
    TrackState.AMBIGUOUS.value: "needs review",
    TrackState.UNKNOWN.value: "needs review",
    TrackState.UNAVAILABLE.value: "not on the service",
}

#: The states that hold something the library is short of — the ones a
#: "download what is missing" action can propose.
SHORT_STATES = (*reports.SHORT_STATES, AlbumState.EQUIVALENT_EDITION.value)

#: The states in which the release itself is not established: what its own
#: recordings look like against one candidate local release is not evidence
#: enough to offer them. They are shown, with their reasons, and never proposed.
UNSETTLED = (
    AlbumState.UNCERTAIN_MATCH.value,
    AlbumState.UNAVAILABLE.value,
    AlbumState.SCAN_ERROR.value,
)

#: What streamrip itself has done with a release, as opposed to what the
#: library holds. The two are independent: a file streamrip downloaded is not in
#: Navidrome until Navidrome imports it, and a release in Navidrome was not
#: necessarily downloaded by streamrip.
DOWNLOAD_LABELS = {
    "in_history": "In download history",
    "partial_history": "Partly in download history",
    "downloaded": "Downloaded, not in Navidrome yet",
    "failed": "Download failed",
    "cancelled": "Download cancelled",
    "in_library": "In your library",
    "none": "",
    "unknown": "",
}

#: The execution outcomes that mean something to the interface, in its words.
_RUN_STATES = {
    "skipped_by_history": "in_history",
    "downloaded": "downloaded",
    "already_present": "in_library",
    "failed": "failed",
    "cancelled": "cancelled",
    "unavailable": "unavailable",
    "unsupported": "unsupported",
    "uncertain": "unknown",
    "not_attempted": "pending",
}

#: The states in which the library has every recording of a release: either as
#: the release itself, or as its recordings under another edition. Nothing of
#: such a release is pending import, whatever streamrip did in the past.
_PRESENT_IN_LIBRARY = (
    AlbumState.COMPLETE.value,
    AlbumState.EQUIVALENT_EDITION.value,
)

#: What the last check of a selection said about a target, and which of those
#: answers stop a download. A check is the freshest thing anyone knows about a
#: selection — the library read again, the service asked again — so a target it
#: refused is shown as it now is, not as the comparison found it: a recording
#: the comparison called absent and the check calls a conflict is one to look
#: at, and offering it again invites the same refusal.
CHECK_READY = frozenset({"", "ready", "skipped_by_history"})

#: How a refused target is shown when the check, not the comparison, refused it.
CHECK_LABELS = {
    "uncertain": "Needs review",
    "already_present": "In your library now",
    "unavailable": "The service cannot supply it",
    "unsupported": "Unsupported",
    "failed": "The check failed",
}

#: Why a discography came back with nothing to show, when it did.
EMPTY_MEANINGS = {
    "unresolved": (
        "the service was not asked which artist this is: several names could be "
        "this one, and none was chosen"
    ),
    "no_releases": "the service lists no releases for this artist",
    "filtered": "every release of this artist is filtered out by the release-type policy",
    "failed": "the artist's catalog could not be read",
    "no_artist": "the report names no artist",
}


@dataclass(slots=True, frozen=True)
class Artist:
    """One artist of a report: what the comparison knew of them."""

    source: str
    artist_id: str
    name: str
    remote_name: str | None = None
    remote_id: str | None = None
    local_id: str | None = None
    local_name: str | None = None
    image: str | None = None
    album_count: int | None = None
    coverage: str = ""
    absence_basis: str = ""
    filtered: int = 0
    notes: tuple[str, ...] = ()
    failures: tuple[dict, ...] = ()
    states: dict[str, int] | None = None

    @property
    def resolved(self) -> bool:
        """Whether the service was actually asked and answered with an artist."""
        return bool(self.remote_id)

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.artist_id)


def artists(document: dict) -> list[Artist]:
    """Every artist of one report, in the order the report lists them."""
    current = reports.normalize(document)
    source = str(current.get("source") or "")
    found: list[Artist] = []
    for entry in current.get("artists") or []:
        remote = entry.get("remote") or {}
        local = entry.get("local") or {}
        name = remote.get("name") or local.get("name") or ""
        found.append(
            Artist(
                source=source,
                artist_id=str(remote.get("id") or local.get("id") or ""),
                name=str(name),
                remote_name=remote.get("name"),
                remote_id=(str(remote["id"]) if remote.get("id") else None),
                local_id=(str(local["id"]) if local.get("id") else None),
                local_name=local.get("name"),
                image=remote.get("image"),
                album_count=_int((remote or {}).get("album_count")),
                coverage=str(entry.get("coverage") or ""),
                absence_basis=str(entry.get("absence_basis") or ""),
                filtered=_int(entry.get("filtered")) or 0,
                notes=tuple(str(note) for note in entry.get("notes") or ()),
                failures=tuple(
                    failure
                    for failure in entry.get("failures") or ()
                    if isinstance(failure, dict)
                ),
                states={
                    str(key): int(value)
                    for key, value in (entry.get("states") or {}).items()
                },
            )
        )
    return found


def find(
    document: dict, *, artist_id: str | None = None, source: str | None = None
) -> Artist | None:
    """The artist a caller means: by provider id, else the report's only one."""
    found = artists(document)
    if source:
        found = [artist for artist in found if artist.source == source]
    if artist_id:
        for artist in found:
            if artist.artist_id == artist_id:
                return artist
        # A report of an unresolved name records the library's id, not the
        # service's: both are identities of the same artist, in their own
        # namespaces, so either may be what the caller has.
        for artist in found:
            if artist.local_id == artist_id:
                return artist
        return None
    return found[0] if found else None


def why_empty(artist: Artist | None, *, releases: int) -> str:
    """Why a discography holds no releases, in one sentence. Empty when it does.

    Only what the report says: an artist the service never resolved, a catalog
    it read and found empty, a policy that filtered everything out, a read that
    failed. The counters alone cannot tell these apart, and this does not guess.
    """
    if releases:
        return ""
    if artist is None:
        return EMPTY_MEANINGS["no_artist"]
    if artist.failures:
        return EMPTY_MEANINGS["failed"]
    if not artist.resolved:
        return EMPTY_MEANINGS["unresolved"]
    if artist.filtered:
        return EMPTY_MEANINGS["filtered"]
    if artist.album_count and artist.album_count > 0:
        # The service says it has releases and none came back: a short read, not
        # an empty catalog.
        return (
            f"the service says this artist has {artist.album_count} release(s) "
            "and none of them was read: the catalog read was incomplete"
        )
    return EMPTY_MEANINGS["no_releases"]


# -- the discography ---------------------------------------------------------


def discography(
    document: dict,
    *,
    artist_id: str | None = None,
    source: str | None = None,
    history=None,
    runs: dict | None = None,
    checks: dict | None = None,
) -> dict:
    """One artist's releases, as the interface shows them. No request is made.

    Every release carries its own verdict in words, what it may be chosen for,
    its recordings, and — separately, because it is a different fact — what
    streamrip has already done with it. `history` is streamrip's own download
    history (anything answering ``downloaded(source, track_id)``), and `runs`
    maps ``(kind, id)`` to the outcome of the last execution that touched it.
    Neither changes a library verdict: a downloaded recording is not in
    Navidrome, and this says so.

    `checks` maps ``(source, kind, id)`` to what the last check of a selection
    found — the library read again, the service asked again. It does not revise
    the comparison either: it is shown beside it, as the newer of the two, and
    it is what decides whether a target may still be offered. The comparison's
    own words are kept as it wrote them.

    Two things stop a check from being the newer word: it was made *before* the
    comparison being read (then the comparison is what is newer, and the check
    describes a library that has since been read again), and it refused because
    a request failed rather than because of anything the library or the service
    hold. Neither is an identity decision, so neither is shown as one.
    """
    current = reports.normalize(document)
    compared_at = current.get("finished_at") or current.get("started_at")
    artist = find(current, artist_id=artist_id, source=source)
    view = selections.view(current)
    offers = {offer.album_id: offer for offer in view.offers}
    entries = [
        entry
        for entry in current.get("artists") or []
        if _entry_matches(entry, artist, source)
    ]
    releases = [
        _release(
            album,
            offers.get(str(album.get("id") or "")),
            view.source,
            history=history,
            runs=runs or {},
            checks=checks or {},
            compared_at=compared_at,
        )
        for entry in entries
        for album in entry.get("albums") or []
    ]
    # Reading a report costs nothing, but a caller still deserves one answer:
    # the releases are ordered newest first, then by title, then by id, so the
    # same document always gives the same order.
    releases.sort(key=_release_order)
    counts = _counts(releases, entries)
    return {
        "scan_id": current.get("scan_id"),
        "scan_status": current.get("status"),
        "source": view.source or (artist.source if artist else ""),
        "compared_at": current.get("finished_at") or current.get("started_at"),
        "schema_version": current.get("schema_version"),
        "upgraded_from": current.get("upgraded_from"),
        "coverage": current.get("coverage") or {},
        "policy": current.get("policy") or {},
        "artist": _artist_facts(artist, counts),
        "counts": counts,
        "releases": releases,
        "empty_because": why_empty(artist, releases=len(releases)),
        "notes": list(view.notes),
        "missing_recordings": _missing_recordings(entries),
        "proposal": proposal(
            current,
            artist_id=artist.artist_id if artist else None,
            history=history,
        ),
    }


def _entry_matches(entry: dict, artist: Artist | None, source: str | None) -> bool:
    if artist is None:
        return True  # nothing named: the whole report (a library scan)
    remote = entry.get("remote") or {}
    local = entry.get("local") or {}
    if remote.get("id") and str(remote["id"]) == artist.artist_id:
        return True
    return bool(
        not remote.get("id")
        and local.get("id")
        and str(local["id"]) == artist.artist_id
    )


def _artist_facts(artist: Artist | None, counts: dict) -> dict:
    """The header: who this is, and what the comparison established."""
    if artist is None:
        return {
            "name": "",
            "id": "",
            "local_id": None,
            "image": None,
            "resolved": False,
        }
    return {
        "id": artist.artist_id,
        "remote_id": artist.remote_id,
        "local_id": artist.local_id,
        "name": artist.name,
        "remote_name": artist.remote_name,
        "local_name": artist.local_name,
        "image": artist.image,
        "album_count": artist.album_count,
        "coverage": artist.coverage,
        "absence_basis": artist.absence_basis,
        "resolved": artist.resolved,
        "in_library": bool(artist.local_id),
        "filtered": artist.filtered,
        "states": dict(artist.states or {}),
        "notes": list(artist.notes),
        "failures": [dict(failure) for failure in artist.failures],
        "counts": counts,
    }


def _release(
    album: dict,
    offer,
    source: str,
    *,
    history=None,
    runs: dict | None = None,
    checks: dict | None = None,
    compared_at: str | None = None,
) -> dict:
    """One release row: its verdict, what may be chosen of it, its recordings.

    Its `state` is what the *library* holds — never what streamrip downloaded.
    `download` is the other fact: upstream's history, and the last execution
    that touched it. `check` is the newest word on whether it may be fetched:
    empty when it has never been checked, or when the check is older than the
    comparison on screen.
    """
    state = str(album.get("state") or "")
    album_id = str(album.get("id") or "")
    check = _check_facts(checks, source, "release", album_id, compared_at=compared_at)
    # A release its own credits do not place with this artist is not offered,
    # and neither are its recordings: the doubt is about all of it.
    unverified = str(album.get("association") or "") == "conflicting"
    settled = state not in UNSETTLED
    tracks = list(album.get("tracks") or [])
    missing = {
        str(track.get("id") or "")
        for track in tracks
        if _track_state(track) == "missing"
    }
    uncertain = {
        str(track.get("id") or "")
        for track in tracks
        if _track_state(track) in {"ambiguous", "unknown", "unavailable"}
    }
    eligible = bool(offer.eligible) if offer is not None else False
    eligible = eligible and not unverified
    return {
        "id": album_id,
        "title": str(album.get("title") or ""),
        "state": state,
        "label": ALBUM_LABELS.get(
            state, state.replace("_", " ") if state else "unknown"
        ),
        # The catalog's membership is the provider's; this is what the release
        # itself said about it. Empty for a report written before it was read.
        "association": str(album.get("association") or ""),
        "reason": _reason(album, offer),
        "year": _int(album.get("year")),
        "date": album.get("release_date"),
        "types": [str(kind) for kind in album.get("release_types") or ()],
        "edition": album.get("edition"),
        "upc": album.get("upc"),
        "image": album.get("image"),
        "available": album.get("available"),
        "local_id": album.get("local_id"),
        "same_local_album_as": album.get("same_local_album_as"),
        "track_count": len(tracks) or _int(album.get("confirmed")) or None,
        "inspected": album.get("tracks_inspected") is not False,
        "confirmed": _int(album.get("confirmed")) or 0,
        "missing": len(missing),
        "uncertain": len(uncertain),
        # What may be chosen: the whole release, or its missing recordings. A
        # refusal is a statement about a moment, so it never takes the choice
        # away — it says the choice will be checked again, and `ready` is what
        # a download button may rest on.
        "eligible": eligible,
        "ready": eligible and not _refused(check),
        "check": check,
        "needs_review": str(check.get("state") or "") == "uncertain"
        and not check.get("transient"),
        "track_ids": sorted(track for track in missing if track),
        "uncertain_track_ids": sorted(track for track in uncertain if track),
        "evidence": [
            item for item in album.get("evidence") or () if isinstance(item, dict)
        ],
        "tracks": [
            _track(
                track,
                source,
                settled=settled,
                history=history,
                runs=runs,
                checks=checks,
                compared_at=compared_at,
                unverified=unverified,
            )
            for track in tracks
        ],
        "short": state in reports.SHORT_STATES,
        "source": source,
        "download": _download_state(
            album, source, state=state, history=history, runs=runs or {}
        ),
    }


def _download_state(
    album: dict, source: str, *, state: str, history, runs: dict
) -> dict:
    """What streamrip has done with one release, reconciled with the library.

    The library verdict is `state`, and the facts behind it are untouched here.
    What this answers is the *presentation* question beside it: is this release
    still something streamrip downloaded and Navidrome has not imported?

    The latest successful comparison decides that. When it says every recording
    is in the library — `complete`, or `equivalent_edition` for recordings present
    elsewhere — then nothing about this release is pending import any more, and a
    label saying it was would contradict the line above it. So the label is
    withheld there, while the history itself stays in `history`/
    `tracks_in_history` for the detailed record. A release whose identity the
    comparison could not settle (`uncertain_match`, `unavailable`, `scan_error`)
    keeps its history and is given no claim either way: *downloaded but not
    imported* is an absence claim, and those states do not license one.

    For a release the library is genuinely short of — missing, partly present,
    or present with fewer recordings — the download state is what it was: a run
    that downloaded it, history alone, a failure, or nothing.
    """
    reported = [track for track in album.get("tracks") or () if track.get("id")]
    track_ids = [str(track["id"]) for track in reported]
    # What is still absent decides what a pending-import label may say. For a
    # release the library is partly short of, its confirmed recordings are *in*
    # the library: only the missing ones can be awaiting import.
    absent = [
        str(track["id"])
        for track in reported
        if _track_state(track) == TrackState.MISSING.value
    ]
    relevant = (
        absent
        if state in {AlbumState.PARTIAL_ALBUM.value, AlbumState.ADDITIONAL_TRACKS.value}
        else track_ids
    )
    found = 0
    if history is not None and relevant:
        found = sum(1 for track_id in relevant if history.downloaded(source, track_id))
    by_history = (
        "all" if relevant and found == len(relevant) else "some" if found else "none"
    )
    run = runs.get(("release", str(album.get("id") or ""))) or {}
    ran = str(run.get("state") or "")
    if state in _PRESENT_IN_LIBRARY:
        # The comparison found every recording: nothing is awaiting import, and
        # a pending-import label would contradict "already in your library".
        download, claim = "in_library", False
    elif state in UNSETTLED:
        # Not established either way: history is kept, no claim is made.
        download, claim = "unknown", False
    else:
        # What a run said outranks an inference from history, and a completed
        # run that downloaded the release says more than history alone.
        if ran in _RUN_STATES:
            download = _RUN_STATES[ran]
        elif by_history == "all":
            download = "in_history"
        elif by_history == "some":
            download = "partial_history"
        else:
            download = "none"
        claim = download not in {"none", "in_library", "unknown"} and bool(relevant)
        if download == "in_library" or not relevant:
            claim = False
    return {
        "state": download,
        "label": DOWNLOAD_LABELS.get(download, "") if claim else "",
        # Kept whether or not it is shown: the detailed record still says what
        # streamrip did with this release, and when.
        "claim": claim,
        "history": by_history,
        "tracks_in_history": found,
        "tracks": len(track_ids),
        # A label of history is evidence about the past, not about the disk: the
        # file may be gone, and nothing here claims otherwise.
        "verified_on_disk": False,
        "run": {
            key: value
            for key, value in run.items()
            if key in {"state", "when", "execution_id", "detail"}
        },
    }


def _track(
    track: dict,
    source: str,
    *,
    settled: bool = True,
    history=None,
    runs: dict | None = None,
    checks: dict | None = None,
    compared_at: str | None = None,
    unverified: bool = False,
) -> dict:
    state = _track_state(track)
    track_id = str(track.get("id") or "")
    check = _check_facts(checks, source, "track", track_id, compared_at=compared_at)
    # A recording of a release whose association is unverified inherits it: the
    # recording is only as trustworthy as the release it was listed under.
    eligible = state == "missing" and settled and not unverified
    return {
        "id": track_id,
        "title": track.get("title"),
        "state": state,
        "label": TRACK_LABELS.get(state, state or "unknown"),
        "number": _int(track.get("track_number")),
        "disc": _int(track.get("disc_number")),
        "duration_ms": _int(track.get("duration_ms")),
        "isrc": track.get("isrc"),
        "available": track.get("available"),
        "local_id": track.get("local_id"),
        # A missing recording of an inspected, settled release is the one thing
        # that may be fetched on its own. A recording of a release whose own
        # identity is unsettled inherits that doubt: it is shown, and refused.
        # A recording the last check refused is checked again before it is
        # fetched, not hidden: see the release row above. One whose release's
        # association is unverified is not offered at all.
        "eligible": eligible,
        "ready": eligible and not _refused(check),
        "check": check,
        "needs_review": str(check.get("state") or "") == "uncertain"
        and not check.get("transient"),
        "evidence": [
            item for item in track.get("evidence") or () if isinstance(item, dict)
        ],
        "source": source,
        "download": _track_download(track, source, history, runs or {}),
    }


def _track_download(track: dict, source: str, history, runs: dict) -> dict:
    """What streamrip has done with one recording, reconciled with the library.

    A recording the comparison confirmed is in the library: it is not awaiting
    import, so no pending label is offered for it. A recording the comparison
    could not settle keeps its facts and makes no claim. A missing one says what
    streamrip did with it — that is the point of the whole field.
    """
    track_id = str(track.get("id") or "")
    state = _track_state(track)
    in_history = bool(
        history is not None and track_id and history.downloaded(source, track_id)
    )
    run = runs.get(("track", track_id)) or {}
    ran = str(run.get("state") or "")
    # The library verdict for this recording decides whether a pending-import
    # label may be shown at all: confirmed means it is there, unsettled means
    # nothing may be claimed.
    if state == TrackState.CONFIRMED.value:
        download, claim = "in_library", False
    elif state in {
        TrackState.AMBIGUOUS.value,
        TrackState.UNKNOWN.value,
        TrackState.UNAVAILABLE.value,
    }:
        download, claim = "unknown", False
    elif ran in _RUN_STATES:
        download = _RUN_STATES[ran]
        claim = download not in {"in_library", "unknown"}
    elif in_history:
        download, claim = "in_history", True
    else:
        download, claim = "none", False
    return {
        "state": download,
        "label": DOWNLOAD_LABELS.get(download, "") if claim else "",
        "claim": claim,
        "in_history": in_history,
        "failed": bool(
            history is not None and track_id and history.failed(source, track_id)
        ),
        "verified_on_disk": False,
    }


def _track_state(track: dict) -> str:
    return str(track.get("state") or "")


#: What a target's check says when there is none: nothing, said in full. Every
#: field the interface reads is present, `conflicts` included, so a page never
#: has to guess whether an absent key means "never checked" or a shape it does
#: not know — and a list that is empty is a list, not an undefined value one
#: `.length` away from a card that will not open.
NO_CHECK = {
    "state": "",
    "label": "",
    "detail": "",
    "checked_at": None,
    "selection_id": None,
    "cause": "",
    "transient": False,
    "conflicts": [],
}


def _no_check() -> dict:
    """A fresh copy of `NO_CHECK`: the list it holds is never shared."""
    return {**NO_CHECK, "conflicts": []}


def _check_facts(
    checks: dict | None,
    source: str,
    kind: str,
    identifier: str,
    *,
    compared_at: str | None = None,
) -> dict:
    """What the last check said about one target, in the words this module shows.

    Empty when it was never checked, and empty when the check is older than the
    comparison being read: that comparison read the library again afterwards, so
    the check describes a library that has since been re-read. Everything kept
    is a fact the check recorded — its own state and detail, when it was made,
    why it refused, and the local recordings a conflict rests on — and nothing
    is inferred from it. A check that refused because a request failed is
    carried as a note, never as a verdict: a timeout is not an identity.
    """
    if not checks or not identifier:
        return _no_check()
    found = checks.get((source, kind, identifier))
    if not isinstance(found, dict):
        return _no_check()
    state = str(found.get("state") or "")
    when = found.get("checked_at")
    if compared_at and when and str(when) <= str(compared_at):
        return _no_check()
    transient = found.get("transient") is True
    conflicts = [
        dict(item) for item in found.get("conflicts") or () if isinstance(item, dict)
    ]
    return {
        "state": state,
        "label": ""
        if state in CHECK_READY or transient
        else CHECK_LABELS.get(state, state),
        "detail": str(found.get("detail") or ""),
        "checked_at": when,
        "selection_id": found.get("selection_id"),
        "cause": str(found.get("cause") or ""),
        "transient": transient,
        "conflicts": conflicts,
    }


def _refused(check: dict) -> bool:
    """Whether a check stops a download, as opposed to merely noting something.

    A failed request does not: nothing was learnt about the recording. Nor does
    a check that let the target through.
    """
    if not check or check.get("transient"):
        return False
    return str(check.get("state") or "") not in CHECK_READY


def _reason(album: dict, offer) -> str:
    """Why this release is or is not offered, in its own words where it has them.

    The report's own reasons come first (they name the evidence); `selection`'s
    explanation is the fallback for a state that needs none.
    """
    stated = [str(reason) for reason in album.get("reasons") or () if str(reason)]
    if stated:
        return "; ".join(stated)
    return offer.reason if offer is not None else ""


def _release_order(release: dict) -> tuple:
    year = release.get("year")
    # Newest first; a release with no date sorts after the dated ones, by title.
    return (
        (-year if isinstance(year, int) else 10_000),
        name_key(release.get("title") or ""),
        release.get("id") or "",
    )


def _counts(releases: list[dict], entries: list[dict]) -> dict:
    states: dict[str, int] = {}
    for release in releases:
        state = release.get("state") or "unknown"
        states[state] = states.get(state, 0) + 1
    return {
        "releases": len(releases),
        "states": states,
        "complete": states.get(AlbumState.COMPLETE.value, 0),
        "equivalent": states.get(AlbumState.EQUIVALENT_EDITION.value, 0),
        "missing": states.get(AlbumState.MISSING_ALBUM.value, 0),
        "partial": states.get(AlbumState.PARTIAL_ALBUM.value, 0)
        + states.get(AlbumState.ADDITIONAL_TRACKS.value, 0),
        "uncertain": states.get(AlbumState.UNCERTAIN_MATCH.value, 0),
        "unavailable": states.get(AlbumState.UNAVAILABLE.value, 0),
        "errors": states.get(AlbumState.SCAN_ERROR.value, 0),
        "inspected": sum(1 for release in releases if release.get("inspected")),
        "not_inspected": sum(1 for release in releases if not release.get("inspected")),
        "missing_tracks": sum(release.get("missing", 0) for release in releases),
        "uncertain_tracks": sum(release.get("uncertain", 0) for release in releases),
        "missing_recordings": sum(
            len(entry.get("missing_recordings") or ()) for entry in entries
        ),
    }


def _missing_recordings(entries: list[dict]) -> list[dict]:
    """The recordings the report could not find anywhere, deduplicated by it."""
    return [
        {
            "title": recording.get("title"),
            "isrc": recording.get("isrc"),
            "releases": [
                release
                for release in recording.get("releases") or ()
                if isinstance(release, dict)
            ],
        }
        for entry in entries
        for recording in entry.get("missing_recordings") or ()
        if isinstance(recording, dict)
    ]


# -- what "download everything missing" means --------------------------------


def proposal(
    document: dict,
    *,
    artist_id: str | None = None,
    source: str | None = None,
    history=None,
) -> dict:
    """What a bulk download of this artist would propose, and what it leaves out.

    Whole releases the library is short of, and the missing recordings of the
    rest — deduplicated so a bulk action does not fetch the same thing twice:

    * Two releases with the same title are *candidates* for one edition, and
      only recording-level evidence decides: the recordings of one must be
      found in the other (`_same_edition`), by ISRC, else by title, version and
      duration together. A deluxe edition is its standard issue plus bonus
      tracks and is proposed once, the larger; a re-recording, a live version
      or a remix that happens to share a title is a different release and is
      proposed as itself. A title alone never discards a release.
    * A recording already covered by a proposed release is not proposed again
      on its own, matched by ISRC where the service gave one. Two recordings
      that merely share a title are not merged: they may genuinely differ.
    * A release whose recordings are all in the library elsewhere is not
      proposed at all, however it is classified.
    * A release every recording of which is already in streamrip's download
      history is not proposed either: the pipeline would skip it, so counting it
      as executable would overstate what the run will fetch. It is listed, with
      what its history says, and can still be seen as missing from Navidrome.

    Deterministic: the same document always gives the same proposal.
    """
    current = reports.normalize(document)
    view = selections.view(current)
    artist = find(current, artist_id=artist_id, source=source)
    wanted = {
        str(album.get("id") or ""): album
        for entry in current.get("artists") or []
        if _entry_matches(entry, artist, source)
        for album in entry.get("albums") or []
    }
    offers = [
        offer
        for offer in view.offers
        if offer.album_id in wanted
        and str(wanted[offer.album_id].get("state") or "") not in UNSETTLED
    ]
    chosen_offers = []
    skipped: list[dict] = []
    # Same title first: that is a candidate list, not a verdict.
    groups: dict[str, list] = {}
    for offer in offers:
        if not offer.eligible:
            continue
        groups.setdefault(name_key(offer.title) or offer.album_id, []).append(offer)

    for key in sorted(groups):
        editions = sorted(
            groups[key],
            key=lambda offer: (
                -len(offer.tracks),
                str(wanted.get(offer.album_id, {}).get("year") or 0),
                offer.album_id,
            ),
        )
        kept: list = []
        for offer in editions:
            same = next(
                (
                    other
                    for other in kept
                    if _same_edition(wanted[offer.album_id], wanted[other.album_id])
                ),
                None,
            )
            if same is None:
                kept.append(offer)
                continue
            skipped.append(
                {
                    "id": offer.album_id,
                    "title": offer.title,
                    "why": (
                        f"the same recordings as {same.title!r} ({same.album_id}), "
                        "in another edition"
                    ),
                }
            )
        chosen_offers.extend(kept)

    # A release whose every recording upstream already has is not executable.
    performed: list = []
    if history is not None:
        for offer in chosen_offers:
            album = wanted.get(offer.album_id) or {}
            track_ids = [
                str(track.get("id") or "")
                for track in album.get("tracks") or ()
                if track.get("id")
            ]
            if track_ids and all(
                history.downloaded(offer.source, track_id) for track_id in track_ids
            ):
                skipped.append(
                    {
                        "id": offer.album_id,
                        "title": offer.title,
                        "why": "streamrip's download history already has it",
                    }
                )
                continue
            performed.append(offer)
        chosen_offers = performed

    # Recordings the proposed releases cover, so a single is not fetched twice
    # when its album is already going to be.
    covered_codes: set[str] = set()
    covered_titles: set[str] = set()
    for offer in chosen_offers:
        album = wanted.get(offer.album_id) or {}
        for track in album.get("tracks") or []:
            if _track_state(track) != "missing":
                continue
            if code := _code(track.get("isrc")):
                covered_codes.add(code)
            covered_titles.add(name_key(str(track.get("title") or "")))

    track_offers = []
    for offer in offers:
        if offer.eligible:
            continue
        for track in offer.tracks:
            if history is not None and history.downloaded(offer.source, track.track_id):
                skipped.append(
                    {
                        "id": track.track_id,
                        "title": track.title,
                        "why": "streamrip's download history already has it",
                    }
                )
                continue
            album = wanted.get(offer.album_id) or {}
            record = next(
                (
                    item
                    for item in album.get("tracks") or []
                    if str(item.get("id") or "") == track.track_id
                ),
                {},
            )
            if (code := _code(record.get("isrc"))) and code in covered_codes:
                skipped.append(
                    {
                        "id": track.track_id,
                        "title": track.title,
                        "why": "the same recording as one of the releases above",
                    }
                )
                continue
            track_offers.append(track)

    releases = [
        {
            "id": offer.album_id,
            "title": offer.title,
            "tracks": len(offer.tracks),
        }
        for offer in sorted(chosen_offers, key=lambda offer: offer.album_id)
    ]
    tracks = [
        {
            "id": track.track_id,
            "title": track.title,
            "album_id": track.album_id,
            "album_title": track.album_title,
        }
        for track in sorted(track_offers, key=lambda track: track.track_id)
    ]
    return {
        "scope": "the whole discography compared, whatever the page is filtered to",
        "releases": releases,
        "tracks": tracks,
        "skipped": skipped,
        "totals": {
            "releases": len(releases),
            "tracks": len(tracks),
            "recordings": sum(release["tracks"] for release in releases) + len(tracks),
            "skipped": len(skipped),
            # Of those, how many the pipeline would skip as already downloaded:
            # the part of the proposal that is not executable.
            "skipped_history": sum(
                1
                for entry in skipped
                if "download history" in str(entry.get("why") or "")
            ),
        },
        "empty_because": (
            ""
            if releases or tracks
            else (
                "nothing of this artist's discography is established as missing: "
                "every release is in your library, its recordings are, or its "
                "state is not settled"
            )
        ),
    }


#: How far apart two durations may be and still be one recording, in
#: milliseconds. The same figure the comparison uses for strong evidence.
SAME_RECORDING_MS = 2500


def _same_edition(left: dict, right: dict) -> bool:
    """Whether two releases hold the same recordings, in different editions.

    Recording-level evidence only, and as conservative as the comparison:

    * every recording of the smaller must be found in the larger, by ISRC when
      both sides carry one, else by comparable title *and* version *and* a
      duration that agrees;
    * the larger may hold more (a deluxe edition's bonus tracks) — that is what
      makes it the edition of the other;
    * a title that only looks the same is not evidence: a re-recording, a live
      take or a remix differs in version or duration, and is a release of its
      own.
    """
    mine = [track for track in left.get("tracks") or () if _track_state(track)]
    theirs = [track for track in right.get("tracks") or () if _track_state(track)]
    if not mine or not theirs:
        return False
    small, large = (mine, theirs) if len(mine) <= len(theirs) else (theirs, mine)
    used: set[int] = set()
    for track in small:
        match = None
        for at, other in enumerate(large):
            if at in used or not _same_recording(track, other):
                continue
            match = at
            # A code that agrees settles it; anything else prefers the closest
            # duration, so a repeated title picks its own recording.
            if _code(track.get("isrc")) and _code(track.get("isrc")) == _code(
                other.get("isrc")
            ):
                break
        if match is None:
            return False
        used.add(match)
    return True


def _same_recording(left: dict, right: dict) -> bool:
    """Whether two tracks are the same recording, by code or by title and time."""
    left_code = _code(left.get("isrc"))
    right_code = _code(right.get("isrc"))
    if left_code and right_code:
        # Both said what they are: a disagreement is a different recording.
        return left_code == right_code
    if title_key(str(left.get("title") or "")) != title_key(
        str(right.get("title") or "")
    ):
        return False
    if recording_tags(str(left.get("title") or "")) != recording_tags(
        str(right.get("title") or "")
    ):
        return False  # a live take is not the studio recording
    left_ms = left.get("duration_ms")
    right_ms = right.get("duration_ms")
    if isinstance(left_ms, int) and isinstance(right_ms, int):
        return abs(left_ms - right_ms) <= SAME_RECORDING_MS
    # No durations to compare: the position and disc are what is left, and they
    # are weak — only an exact agreement counts.
    return (left.get("disc_number"), left.get("track_number")) == (
        right.get("disc_number"),
        right.get("track_number"),
    )


def _code(value: object) -> str:
    return str(value or "").replace("-", "").strip().upper()


# -- turning a choice into a plan --------------------------------------------


def choose(
    document: dict,
    *,
    release_ids=(),
    track_ids=(),
    everything: bool = False,
    artist_id: str | None = None,
    source: str | None = None,
) -> selections.Selection:
    """A selection of exactly what was asked for, or a refusal saying why not.

    The caller names provider ids that came from a report *this process read*;
    nothing is resolved again by title. A release or recording that is not
    established as missing is refused rather than downgraded, and `everything`
    means the deduplicated proposal above — never the report's raw contents.
    """
    current = reports.normalize(document)
    view = selections.view(current)
    choice = selections.Selection(view=view, interactive=True)
    if everything:
        wanted = proposal(current, artist_id=artist_id, source=source)
        for release in wanted["releases"]:
            if not choice.add_release(str(release["id"])):
                raise selections.SelectionError(
                    f"the release {release['title']!r} is not established as missing "
                    "in this report: compare the artist again"
                )
        for track in wanted["tracks"]:
            if not choice.add_track(str(track["id"])):
                raise selections.SelectionError(
                    f"the recording {track['title']!r} is no longer offered by this "
                    "report: compare the artist again"
                )
        for note in _proposal_notes(wanted):
            choice.note(note)
        return choice
    for album_id in release_ids:
        offer = view.by_id(str(album_id))
        if offer is None:
            raise selections.SelectionError(
                f"this report holds no release with id {album_id}"
            )
        if not choice.add_release(str(album_id)):
            raise selections.SelectionError(
                f"{offer.title!r} is not established as missing: {offer.reason}"
            )
    for track_id in track_ids:
        settled = _parent_of(view, str(track_id))
        if settled is False:
            raise selections.SelectionError(
                f"the release of the recording {track_id} is not established in this "
                "report: compare the artist again rather than taking one of its "
                "recordings on trust"
            )
        if not choice.add_track(str(track_id)):
            raise selections.SelectionError(
                f"this report offers no missing recording with id {track_id}"
            )
    return choice


def _parent_of(view: selections.View, track_id: str) -> bool | None:
    """Whether the release a recording belongs to is established. None: not found."""
    for offer in view.offers:
        if any(track.track_id == track_id for track in offer.tracks):
            return offer.state not in UNSETTLED
        if any(track.track_id == track_id for track in offer.uncertain_tracks):
            return False
    return None


def _proposal_notes(found: dict) -> list[str]:
    notes = [
        (
            "this selection is the whole discography's missing content, not the "
            "page's current filter"
        ),
    ]
    if found["skipped"]:
        notes.append(
            f"{len(found['skipped'])} item(s) were left out as the same release "
            "or the same recording"
        )
    return notes


def _int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except TypeError, ValueError:
        return None


__all__ = [
    "ALBUM_LABELS",
    "EMPTY_MEANINGS",
    "SHORT_STATES",
    "TRACK_LABELS",
    "Artist",
    "artists",
    "choose",
    "discography",
    "find",
    "proposal",
    "why_empty",
]
