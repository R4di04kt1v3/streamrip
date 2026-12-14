"""Scan reports: one historical JSON document per scan, under the config directory.

A report is a snapshot, not a verdict the next run trusts: comparisons are always
recomputed from the cache and the library. It exists so a scan can be read a
month later, and so two scans can be compared.

Version 2 added each release's per-track evidence, so a report stays readable
after the cache that produced it has expired or been deleted. Version 1 documents
are still read: their track ids are turned into entries marked as carrying no
evidence (`normalize`), which is what they are — the ids were recorded, the
evidence was not.

Reports are written atomically (a temporary file renamed into place), and only
files this module wrote are ever pruned: the directory may hold anything else.
Nothing here changes a stored report: filtering and comparing return new
documents.
"""

import copy
import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
lazy from collections.abc import Iterable, Sequence

from .normalize import name_key, recording_tags
lazy from .models import ArtistComparison

logger = logging.getLogger("streamrip")

#: The version this module writes.
SCHEMA_VERSION = 2
#: The versions it can read: 1 has album evidence and track ids, 2 adds each
#: track's evidence.
READABLE = (1, 2)
REPORTS_DIR = "navidrome/reports"

#: `<UTC timestamp>-<random suffix>.json`: the shape this module writes, and the
#: only shape retention will delete.
NAME = re.compile(r"^(?P<stamp>\d{8}T\d{6}Z)-(?P<suffix>[0-9a-f]{6})\.json$")


class ReportError(Exception):
    """A report that could not be written or read."""


def reports_dir(directory: Path) -> Path:
    return Path(directory) / REPORTS_DIR


def new_scan_id(now: float, suffix: str) -> str:
    """A sortable id for one scan: its UTC start and a random suffix."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    return f"{stamp}-{suffix}"


def build(
    *,
    scan_id: str,
    started_at: float,
    finished_at: float,
    mode: str,
    source: str,
    status: str,
    policy: dict,
    library_coverage: str,
    absence_basis: str,
    artists: Sequence[ArtistComparison],
    failures: Iterable,
    notes: Iterable[str],
    library: dict | None = None,
    cache: dict,
    requests: dict,
    timings: dict,
    counts: dict,
) -> dict:
    """The document one scan writes: what it read, how, and what it found."""
    return {
        "schema_version": SCHEMA_VERSION,
        "scan_id": scan_id,
        "started_at": _iso(started_at),
        "finished_at": _iso(finished_at),
        "elapsed_seconds": round(finished_at - started_at, 3),
        "mode": mode,
        "source": source,
        "status": status,
        "policy": policy,
        "coverage": {
            "library": library_coverage,
            "absence_basis": absence_basis,
            "remote": _remote_coverage(artists),
        },
        "counts": counts,
        # What the library itself held, when the scan read it: the size a
        # dashboard shows, as of this scan, instead of a number nobody recorded.
        "library": dict(library or {}),
        "cache": cache,
        "requests": requests,
        "timings": timings,
        "notes": list(notes),
        "failures": [
            {
                "kind": getattr(failure, "kind", ""),
                "entity": getattr(failure, "entity", ""),
                "detail": getattr(failure, "detail", ""),
                "artist": getattr(failure, "artist", None),
            }
            for failure in failures
        ],
        "artists": [_artist(comparison) for comparison in artists],
    }


def iso(moment: float) -> str:
    """One moment, as this module writes it."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def _iso(moment: float) -> str:
    return iso(moment)


def _remote_coverage(artists: Sequence[ArtistComparison]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for comparison in artists:
        counts[comparison.coverage.value] = counts.get(comparison.coverage.value, 0) + 1
    return counts


def _artist(comparison: ArtistComparison) -> dict:
    return {
        "remote": (
            None
            if comparison.remote is None
            else {
                "id": comparison.remote.id,
                "name": comparison.remote.name,
                "album_count": comparison.remote.album_count,
                # Where its picture is, when the service named one: the pages
                # show it without asking the service again.
                "image": comparison.remote.image,
            }
        ),
        "local": (
            None
            if comparison.local is None
            else {"id": comparison.local.id, "name": comparison.local.name}
        ),
        "coverage": comparison.coverage.value,
        "absence_basis": comparison.absence_basis.value,
        "filtered": len(comparison.filtered),
        "notes": list(comparison.notes),
        "failures": [
            {
                "kind": failure.kind.value,
                "entity": failure.entity,
                "detail": failure.detail,
            }
            for failure in comparison.failures
        ],
        "states": {
            state.value: count
            for state, count in sorted(
                comparison.state_counts.items(), key=lambda item: item[0].value
            )
        },
        "missing_recordings": [
            {
                "title": recording.title,
                "isrc": recording.isrc,
                "releases": [
                    {"source": source, "id": release_id, "title": title}
                    for source, release_id, title in recording.releases
                ],
            }
            for recording in comparison.missing_recordings
        ],
        "albums": [_album(album) for album in comparison.albums],
    }


def _album(album) -> dict:
    return {
        "state": album.state.value,
        "id": album.remote.id,
        "title": album.remote.title,
        "release_types": list(album.remote.release_types),
        "year": album.remote.year,
        "edition": album.remote.version,
        "upc": album.remote.upc,
        "available": album.remote.available,
        "image": album.remote.image,
        "local_id": album.local.id if album.local else None,
        "tracks_inspected": album.tracks_inspected,
        "same_local_album_as": album.same_local_album_as,
        "confirmed": len(album.confirmed_tracks),
        "missing": [track.remote.id for track in album.missing_tracks],
        "unresolved": [track.remote.id for track in album.unresolved_tracks],
        "local_only": [track.id for track in album.local_only],
        "reasons": list(album.reasons),
        # What the release's own identifiers and credits said about belonging to
        # the artist whose catalog listed it: `confirmed`, `conflicting`, or
        # `insufficient` when it stated nothing that settles it.
        "association": album.association,
        "evidence": [
            {"kind": item.kind, "weight": item.weight, "detail": item.detail}
            for item in album.evidence
        ],
        # Each track's own verdict and evidence, so the report can be inspected
        # after the cache that produced it is gone.
        "tracks": [_track(track) for track in album.tracks],
    }


def _track(track) -> dict:
    return {
        "id": track.remote.id,
        "title": track.remote.title,
        "state": track.state.value,
        "local_id": track.local.id if track.local else None,
        "disc_number": track.remote.disc_number,
        "track_number": track.remote.track_number,
        "isrc": track.remote.isrc,
        # The service's own credit for this recording. Later checks weigh it:
        # a same-title recording in the library is only a conflict when the
        # credits agree, and a report that dropped them made every later check
        # guess about a fact the comparison already had.
        "artists": list(track.remote.artists),
        "duration_ms": track.remote.duration_ms,
        "available": track.remote.available,
        "duration_delta_ms": track.duration_delta_ms,
        "evidence": [
            {"kind": item.kind, "weight": item.weight, "detail": item.detail}
            for item in track.evidence
        ],
    }


def write(directory: Path, document: dict) -> Path:
    """Write one report atomically, under `navidrome/reports/`.

    The id names the file, so it is checked to be one before it is used: a
    document whose `scan_id` is a path would write outside the reports folder,
    which is the one thing the readers and the pruning rely on not happening.
    """
    scan_id = str(document.get("scan_id") or "")
    if not NAME.match(f"{scan_id}.json"):
        raise ReportError(f"{scan_id!r} is not a scan id")
    target = reports_dir(directory)
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ReportError(f"cannot create {target}: {e}") from e
    path = target / f"{scan_id}.json"
    # A name of its own: two writers of the same document -- the CLI and the
    # browser rechecking one selection -- would otherwise open, truncate and
    # move the same temporary file, and one would land the other's half.
    fd, name = tempfile.mkstemp(dir=target, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)  # Windows moves no file that is still open
    temporary = Path(name)
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    except OSError as e:
        temporary.unlink(missing_ok=True)
        raise ReportError(f"cannot write {path}: {e}") from e
    return path


@dataclass(slots=True)
class ReportInfo:
    """What a report file says about itself, cheaply."""

    path: Path
    scan_id: str
    started_at: str = ""
    mode: str = ""
    source: str = ""
    status: str = ""
    schema: int = 0
    artists: int = 0
    missing_recordings: int = 0


def list_reports(directory: Path) -> list[ReportInfo]:
    """Every report this module wrote, newest first."""
    found: list[ReportInfo] = []
    target = reports_dir(directory)
    if not target.is_dir():
        return found
    for path in sorted(target.iterdir(), reverse=True):
        if not NAME.match(path.name):
            continue  # not ours: never read, never deleted
        info = ReportInfo(path=path, scan_id=path.stem)
        try:
            with path.open(encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as e:
            logger.debug("unreadable report %s: %s", path.name, e)
            found.append(info)
            continue
        info.started_at = str(data.get("started_at") or "")
        info.mode = str(data.get("mode") or "")
        info.source = str(data.get("source") or "")
        info.status = str(data.get("status") or "")
        info.schema = int(data.get("schema_version") or 1)
        info.artists = len(data.get("artists") or [])
        info.missing_recordings = int(
            (data.get("counts") or {}).get("missing_recordings", 0) or 0
        )
        found.append(info)
    return found


def read(directory: Path, scan_id: str) -> dict:
    """One report, by id. Only files this module wrote are read."""
    if not NAME.match(f"{scan_id}.json"):
        raise ReportError(f"{scan_id!r} is not a scan id")
    path = reports_dir(directory) / f"{scan_id}.json"
    try:
        with path.open(encoding="utf-8") as handle:
            document = json.load(handle)
    except OSError as e:
        raise ReportError(f"no report {scan_id} at {path}") from e
    except ValueError as e:
        raise ReportError(f"report {scan_id} is not valid JSON: {e}") from e
    if not isinstance(document, dict):
        raise ReportError(f"report {scan_id} is not a report")
    return document


# -- reading an older report -----------------------------------------------


def schema_of(document: dict) -> int:
    """Which schema wrote this document, checked against what is readable."""
    raw = document.get("schema_version", 1)
    try:
        version = int(raw)
    except TypeError, ValueError:
        raise ReportError(f"the report's schema_version is {raw!r}") from None
    if version not in READABLE:
        if version > SCHEMA_VERSION:
            raise ReportError(
                f"the report was written by a newer streamrip (schema {version}); "
                f"this one reads up to {SCHEMA_VERSION}"
            )
        raise ReportError(f"the report's schema {version} cannot be read")
    return version


def normalize(document: dict) -> dict:
    """A current-shaped copy of one document, whatever version wrote it.

    A version 1 report recorded each release's missing and unresolved track
    *ids* and its album evidence, but not each track's evidence. Those ids become
    entries marked `evidence_complete: False`: the id is real, the evidence was
    never stored, and nothing invents it.
    """
    version = schema_of(document)
    if version == SCHEMA_VERSION:
        # Nothing to upgrade, and a copy of the top level is enough: the readers
        # copy whatever they change (see `filter_report`, which deep-copies the
        # entries it keeps). This used to deep-copy a whole-library report on
        # every call, and the interface calls it once per artist drawn.
        return dict(document)
    upgraded = copy.deepcopy(document)
    for artist in upgraded.get("artists") or []:
        for album in artist.get("albums") or []:
            if album.get("tracks"):
                continue
            album["tracks"] = _tracks_from_ids(album)
            album["evidence_complete"] = False
    upgraded["schema_version"] = SCHEMA_VERSION
    upgraded["upgraded_from"] = version
    return upgraded


def _tracks_from_ids(album: dict) -> list[dict]:
    """The track entries a version 1 report's id lists amount to."""
    found: list[dict] = []
    for state, key in (("missing", "missing"), ("unknown", "unresolved")):
        found.extend(
            {
                "id": str(track_id),
                "title": None,
                "state": state,
                "local_id": None,
                "evidence": [],
                "evidence_complete": False,
            }
            for track_id in album.get(key) or []
        )
    return found


# -- summaries, filters, differences ---------------------------------------

#: Album states that mean the library is short of something the release has.
SHORT_STATES = ("missing_album", "partial_album", "additional_tracks")


def summary(document: dict) -> dict:
    """What one report says, without its releases."""
    current = normalize(document)
    counts = _recount(current)
    return {
        "scan_id": current.get("scan_id"),
        "schema_version": current.get("schema_version"),
        "upgraded_from": current.get("upgraded_from"),
        "status": current.get("status"),
        "mode": current.get("mode"),
        "source": current.get("source"),
        "started_at": current.get("started_at"),
        "elapsed_seconds": current.get("elapsed_seconds"),
        "coverage": current.get("coverage") or {},
        "policy": current.get("policy") or {},
        "counts": counts,
        "library": current.get("library") or {},
        "cache": current.get("cache") or {},
        "requests": current.get("requests") or {},
        "notes": list(current.get("notes") or []),
        "failures": list(current.get("failures") or []),
    }


def filter_report(
    document: dict,
    *,
    artist: str | None = None,
    album_state: str | None = None,
    track_state: str | None = None,
    release_type: str | None = None,
    missing_only: bool = False,
    uncertain_only: bool = False,
    unavailable_only: bool = False,
    failures_only: bool = False,
) -> dict:
    """A filtered copy of one report. The stored report is never touched.

    An artist-level `missing_recordings` list is the artist's, deduplicated
    across that artist's releases: filtering their releases leaves it as it was,
    because a recording is not owned by one release.
    """
    filtered = normalize(document)
    wanted = name_key(artist) if artist else None
    kind = (release_type or "").casefold() or None
    track_wanted = (track_state or "").casefold() or None
    kept_artists: list[dict] = []
    narrowing = any(
        (
            album_state,
            track_wanted,
            kind,
            missing_only,
            uncertain_only,
            unavailable_only,
        )
    )

    for entry in filtered.get("artists") or []:
        if wanted is not None and not _artist_matches(entry, wanted):
            continue
        albums = [
            album
            for album in entry.get("albums") or []
            if _album_wanted(
                album,
                album_state=album_state,
                track_state=track_wanted,
                release_type=kind,
                missing_only=missing_only,
                uncertain_only=uncertain_only,
                unavailable_only=unavailable_only,
            )
        ]
        if track_wanted is not None:
            albums = [_only_tracks(album, track_wanted) for album in albums]
        if narrowing and not albums and not (failures_only and entry.get("failures")):
            continue
        if failures_only and not (entry.get("failures") or []):
            continue
        kept = copy.deepcopy(entry)
        kept["albums"] = copy.deepcopy(albums)
        if narrowing:
            # A recording belongs to the releases that hold it: a view that
            # dropped those releases must not carry their recordings, or a
            # filtered report would offer targets the filter excluded.
            kept_ids = {album.get("id") for album in albums}
            kept["missing_recordings"] = _recordings_of(entry, kept_ids)
        kept_artists.append(kept)

    filtered["artists"] = kept_artists
    if failures_only:
        filtered["failures"] = list(filtered.get("failures") or [])
    filtered["counts"] = _recount(filtered)
    filtered["filter"] = {
        "artist": artist,
        "album_state": album_state,
        "track_state": track_state,
        "release_type": release_type,
        "missing_only": missing_only,
        "uncertain_only": uncertain_only,
        "unavailable_only": unavailable_only,
        "failures_only": failures_only,
    }
    return filtered


def _recordings_of(entry: dict, album_ids: set) -> list[dict]:
    """One artist's missing recordings, narrowed to the releases still shown."""
    kept: list[dict] = []
    for recording in entry.get("missing_recordings") or []:
        releases = recording.get("releases") or []
        if not releases or any(
            release.get("id") in album_ids for release in releases if release
        ):
            kept.append(recording)
    return kept


def _artist_matches(entry: dict, wanted: str) -> bool:
    names = [
        (entry.get("remote") or {}).get("name"),
        (entry.get("local") or {}).get("name"),
    ]
    return any(name_key(name) == wanted for name in names if name)


def _album_wanted(
    album: dict,
    *,
    album_state: str | None,
    track_state: str | None,
    release_type: str | None,
    missing_only: bool,
    uncertain_only: bool,
    unavailable_only: bool,
) -> bool:
    state = str(album.get("state") or "")
    tracks = album.get("tracks") or []
    if album_state is not None and state != album_state:
        return False
    if release_type is not None and release_type not in {
        str(item).casefold() for item in album.get("release_types") or []
    }:
        return False
    if track_state is not None and not any(
        str(track.get("state") or "").casefold() == track_state for track in tracks
    ):
        return False
    if missing_only and not (
        state in SHORT_STATES or any(str(t.get("state")) == "missing" for t in tracks)
    ):
        return False
    if uncertain_only and state != "uncertain_match":
        return False
    if unavailable_only:
        return state == "unavailable" or any(
            str(t.get("state")) == "unavailable" for t in tracks
        )
    return True


def _only_tracks(album: dict, track_state: str) -> dict:
    kept = copy.deepcopy(album)
    kept["tracks"] = [
        track
        for track in album.get("tracks") or []
        if str(track.get("state") or "").casefold() == track_state
    ]
    return kept


def _recount(document: dict) -> dict:
    """The counts a (possibly filtered) document's own contents support."""
    states: dict[str, int] = {}
    missing = 0
    unread = 0
    for entry in document.get("artists") or []:
        for album in entry.get("albums") or []:
            state = str(album.get("state") or "")
            states[state] = states.get(state, 0) + 1
            if album.get("tracks_inspected") is False:
                unread += 1
        missing += len(entry.get("missing_recordings") or [])
    counts = dict(document.get("counts") or {})
    counts.update(
        {
            "artists": len(document.get("artists") or []),
            "releases": sum(
                len(entry.get("albums") or [])
                for entry in document.get("artists") or []
            ),
            "states": states,
            "missing_recordings": missing,
            "releases_not_inspected": unread,
            "failures": len(document.get("failures") or [])
            + sum(
                len(entry.get("failures") or [])
                for entry in document.get("artists") or []
            ),
        }
    )
    return counts


def diff(before: dict, after: dict) -> dict:
    """What changed between two reports, and how far the change can be believed.

    Two scans are only comparable when they asked the same question of the same
    service with the same policy and both finished: otherwise a release one lists
    and the other does not may be outside its catalog, or simply unread.
    """
    old, new = normalize(before), normalize(after)
    reasons = _incompatibilities(old, new)
    old_albums, new_albums = _albums(old), _albums(new)
    state_changes = [
        {
            "id": album_id,
            "title": (new_albums[album_id] or {}).get("title"),
            "before": (old_albums[album_id] or {}).get("state"),
            "after": (new_albums[album_id] or {}).get("state"),
        }
        for album_id in sorted(set(old_albums) & set(new_albums))
        if (old_albums[album_id] or {}).get("state")
        != (new_albums[album_id] or {}).get("state")
    ]
    availability_changes = [
        {
            "id": album_id,
            "title": (new_albums[album_id] or {}).get("title"),
            "before": (old_albums[album_id] or {}).get("available"),
            "after": (new_albums[album_id] or {}).get("available"),
        }
        for album_id in sorted(set(old_albums) & set(new_albums))
        if "available" in (old_albums[album_id] or {})
        and (old_albums[album_id] or {}).get("available")
        != (new_albums[album_id] or {}).get("available")
    ]
    old_missing, new_missing = _recordings(old), _recordings(new)
    notes: list[str] = []
    if old.get("upgraded_from") or new.get("upgraded_from"):
        notes.append(
            "one of the reports was written before per-track evidence was stored: "
            "its track results are ids without their reasons"
        )
    return {
        "before": old.get("scan_id"),
        "after": new.get("scan_id"),
        "comparable": not reasons,
        "reasons": reasons,
        "notes": notes,
        "new_releases": [
            {
                "id": album_id,
                "title": new_albums[album_id].get("title"),
                "state": new_albums[album_id].get("state"),
            }
            for album_id in sorted(set(new_albums) - set(old_albums))
        ],
        "releases_no_longer_listed": [
            {
                "id": album_id,
                "title": old_albums[album_id].get("title"),
                "state": old_albums[album_id].get("state"),
            }
            for album_id in sorted(set(old_albums) - set(new_albums))
        ],
        "newly_missing_recordings": [
            new_missing[key] for key in sorted(set(new_missing) - set(old_missing))
        ],
        "recordings_now_present": [
            old_missing[key] for key in sorted(set(old_missing) - set(new_missing))
        ],
        "state_changes": state_changes,
        "availability_changes": availability_changes,
        "unresolved": [
            recording
            for key, recording in sorted(new_missing.items())
            if key in old_missing
        ],
        "changes_are_unverified": bool(reasons),
    }


def _incompatibilities(old: dict, new: dict) -> list[str]:
    reasons: list[str] = []
    for field, label in (
        ("source", "provider"),
        ("mode", "scan mode"),
        ("policy", "release policy"),
    ):
        if old.get(field) != new.get(field):
            reasons.append(
                f"the two scans used a different {label} "
                f"({old.get(field)!r} / {new.get(field)!r})"
            )
    for document, which in ((old, "before"), (new, "after")):
        status = str(document.get("status") or "")
        if status != "complete":
            reasons.append(
                f"the {which} scan is {status or 'of unknown status'}: what it does "
                "not list may be unread rather than absent"
            )
    old_artists, new_artists = _artist_keys(old), _artist_keys(new)
    if old_artists != new_artists:
        only_new = len(new_artists - old_artists)
        only_old = len(old_artists - new_artists)
        reasons.append(
            "the two scans compared different artists "
            f"({only_new} only in the newer, {only_old} only in the older): a "
            "difference between them is not a difference in the library"
        )
    coverage = (old.get("coverage") or {}, new.get("coverage") or {})
    if coverage[0].get("absence_basis") != coverage[1].get("absence_basis"):
        reasons.append(
            "the two scans established absence differently "
            f"({coverage[0].get('absence_basis')!r} / "
            f"{coverage[1].get('absence_basis')!r})"
        )
    return reasons


def _artist_keys(document: dict) -> set[str]:
    """Which artists a document speaks for: its own ids, or their names."""
    keys: set[str] = set()
    for entry in document.get("artists") or []:
        remote = entry.get("remote") or {}
        local = entry.get("local") or {}
        key = (
            str(remote.get("id") or local.get("id") or "")
            or name_key(remote.get("name") or local.get("name"))
            or ""
        )
        if key:
            keys.add(key)
    return keys


def _albums(document: dict) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for entry in document.get("artists") or []:
        for album in entry.get("albums") or []:
            if album.get("id"):
                found[str(album["id"])] = album
    return found


def _recordings(document: dict) -> dict[str, dict]:
    """Every missing recording of a document, keyed by code or by folded title."""
    found: dict[str, dict] = {}
    for entry in document.get("artists") or []:
        artist = (entry.get("remote") or {}).get("name") or (
            entry.get("local") or {}
        ).get("name")
        for recording in entry.get("missing_recordings") or []:
            title = recording.get("title")
            # Without a code, the artist and the version the title names are
            # part of what makes it this recording: two artists' "Intro" are
            # two recordings, and a live take is not the studio one.
            key = recording.get("isrc") or "|".join(
                (
                    name_key(title),
                    name_key(artist),
                    ",".join(sorted(recording_tags(title))),
                )
            )
            if not key.strip("|"):
                continue
            found.setdefault(
                key,
                {
                    "title": title,
                    "isrc": recording.get("isrc"),
                    "releases": recording.get("releases") or [],
                    "artist": artist,
                },
            )
    return found


def prune(directory: Path, *, retention_days: int, now: float) -> list[Path]:
    """Delete reports older than `retention_days`. Nothing else is touched."""
    if retention_days < 0:
        return []
    cutoff = now - retention_days * 86400
    removed: list[Path] = []
    target = reports_dir(directory)
    if not target.is_dir():
        return removed
    for path in target.iterdir():
        match = NAME.match(path.name)
        if not match:
            continue
        try:
            stamp = (
                time.mktime(time.strptime(match["stamp"], "%Y%m%dT%H%M%SZ"))
                - time.timezone
            )
            if stamp >= cutoff:
                continue
            path.unlink()
            removed.append(path)
        except (OSError, ValueError) as e:
            logger.debug("could not prune %s: %s", path.name, e)
    return removed
