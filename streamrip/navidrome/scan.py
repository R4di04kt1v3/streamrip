"""Scanning: every artist, the starred ones, or the ones named — one at a time.

A scan is the inventory and the catalog side by side, artist by artist, with the
results kept in memory only. What it writes is a report (a snapshot) and what it
fills is the cache (metadata and identities); neither is a verdict the next run
trusts.

Design rules this module keeps:

* **One artist at a time by default.** `artist_concurrency` exists because a
  library of hundreds of artists is otherwise a long sequential read; it stays
  at 1 unless the configuration says otherwise, and the album and track reads
  inside an artist were always bounded (`catalog.ALBUM_CONCURRENCY`,
  `catalog.TRACK_CONCURRENCY`). No concurrency here bypasses upstream pacing.
* **Isolation.** One artist's failure is recorded and the scan goes on.
* **Budget.** An optional track-read budget is spent on provider reads only;
  cached tracks cost nothing. Spending it stops the per-track reads and leaves
  those releases *not inspected*, never missing.
* **Identity is cached separately** from the discography, so a warm scan does not
  pay for one search per artist.
* **Absence needs the library.** When the whole library was read, an artist's
  own records are supplemented by a library-wide index: a collaboration filed
  under somebody else is then answered by the library, not guessed at.
* **Cancellation.** Ctrl-C stops the scan, keeps what was committed to the cache,
  and writes a partial report marked `cancelled`.
"""

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field, replace
from itertools import starmap
lazy from collections.abc import Callable
lazy from pathlib import Path

from . import catalog as cat
from . import report as reports
from .compare import LibraryIndex, Policy, compare_artist
from .inventory import all_artists, manual_artists, starred_artists
from .models import (
    AbsenceBasis,
    ArtistComparison,
    ArtistRecord,
    Coverage,
    Failure,
    FailureKind,
    Inventory,
    LibraryCoverage,
    Lookup,
    LookupStatus,
    Mode,
    RemoteArtist,
)
lazy from ..client import Client

logger = logging.getLogger("streamrip")

#: Scan modes, as the CLI names them.
ALL = "all"
STARRED = "starred"
ARTISTS = "artists"


@dataclass(slots=True)
class ScanRequest:
    """What to scan, and how."""

    mode: str
    source: str
    names: tuple[str, ...] = ()
    ids: tuple[str, ...] = ()
    #: Provider artist ids given outright: the artist need not be in the library.
    remote_ids: tuple[str, ...] = ()
    refresh: bool = False
    max_track_reads: int | None = None
    #: Cap on how many artists are read from the library (None: all of them).
    limit: int | None = None
    #: Read the whole library even when the mode would not, so absence can be
    #: answered across artists. Implied by --all, which reads it anyway.
    verify_library: bool = False
    artist_concurrency: int = 1
    policy: Policy = field(default_factory=Policy)


@dataclass(slots=True)
class ScanProgress:
    """One progress line's worth of state."""

    artists_done: int = 0
    artists_total: int | None = None
    current: str = ""
    releases: int = 0
    tracks: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    provider_calls: int = 0
    failures: int = 0
    elapsed: float = 0.0


@dataclass(slots=True)
class ScanResult:
    """Everything one scan produced, ready for a report."""

    request: ScanRequest
    status: str
    started_at: float
    finished_at: float
    artists: list[ArtistComparison] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    inventory: Inventory | None = None
    library: LibraryIndex | None = None
    absence_basis: AbsenceBasis = AbsenceBasis.NONE
    library_coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS
    remote_failures: int = 0
    cache: dict = field(default_factory=dict)
    requests: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)

    @property
    def elapsed(self) -> float:
        return self.finished_at - self.started_at

    @property
    def counts(self) -> dict:
        states: dict[str, int] = {}
        missing = 0
        for comparison in self.artists:
            for state, count in comparison.state_counts.items():
                states[state.value] = states.get(state.value, 0) + count
            missing += len(comparison.missing_recordings)
        unread = sum(
            1
            for comparison in self.artists
            for album in comparison.albums
            if not album.tracks_inspected
        )
        return {
            "artists": len(self.artists),
            "releases": sum(len(c.albums) for c in self.artists),
            "states": states,
            "missing_recordings": missing,
            "releases_not_inspected": unread,
            "failures": len(self.failures) + sum(len(c.failures) for c in self.artists),
        }


@dataclass(slots=True, frozen=True)
class _Target:
    """One artist to compare: a library one, or a service one the library lacks."""

    name: str
    local: ArtistRecord | None = None
    #: A provider id given outright: no search is made for it.
    remote: RemoteArtist | None = None
    #: "library", "remote-only" (named, absent locally) or "user" (an id given).
    origin: str = "library"

    @property
    def key(self) -> str:
        return (self.remote.id if self.remote else "") or (
            self.local.id if self.local else self.name
        )


def policy_from_config(scan_config) -> Policy:
    """The comparison policy the configuration asks for."""
    return Policy(
        albums=scan_config.include_albums,
        singles=scan_config.include_singles,
        eps=scan_config.include_eps,
        live=scan_config.include_live,
        remixes=scan_config.include_remixes,
        compilations=scan_config.include_compilations,
    )


async def run(
    client: Client,
    navidrome,
    request: ScanRequest,
    *,
    cache=None,
    scope: str = "",
    report: Callable[[ScanProgress], None] | None = None,
    now: Callable[[], float] = time.time,
    cancel: asyncio.Event | None = None,
) -> ScanResult:
    """Run one scan. Never raises for a per-artist problem; `cancelled` if stopped."""
    started = now()
    result = ScanResult(
        request=request, status="running", started_at=started, finished_at=started
    )
    progress = ScanProgress()
    budget = cat.TrackBudget(remaining=request.max_track_reads)
    stats = cat.CatalogStats()

    inventory_started = now()
    inventory = await _inventory(navidrome, request)
    result.inventory = inventory
    result.timings["inventory_seconds"] = round(now() - inventory_started, 3)
    result.failures.extend(inventory.failures)
    if inventory.coverage is Coverage.FAILED:
        result.status = "failed"
        result.notes.append("the local library could not be read")
        result.finished_at = now()
        return result

    library_started = now()
    library = await _library(inventory, navidrome, request, result)
    result.library = library
    result.timings["library_index_seconds"] = round(now() - library_started, 3)
    result.library_coverage = _library_coverage(inventory, library)
    result.absence_basis = _absence_basis(inventory, library)

    targets = _targets(inventory, request)
    if request.limit is not None:
        targets = targets[: request.limit]
    progress.artists_total = len(targets)

    semaphore = asyncio.Semaphore(max(1, request.artist_concurrency))
    slots: list[ArtistComparison | None] = [None] * len(targets)
    comparison_seconds = 0.0
    cancelled = False

    async def one(at: int, target: _Target) -> None:
        """Compare one target, recording whatever happens to it."""
        nonlocal comparison_seconds, cancelled
        if cancel is not None and cancel.is_set():
            cancelled = True
            return
        async with semaphore:
            if cancel is not None and cancel.is_set():
                cancelled = True
                return
            progress.current = target.name or target.key
            comparison_started = now()
            try:
                comparison = await _compare_one(
                    client,
                    request,
                    target,
                    inventory=inventory,
                    library=library,
                    basis=result.absence_basis,
                    coverage=result.library_coverage,
                    cache=cache,
                    scope=scope,
                    budget=budget,
                    stats=stats,
                )
            except asyncio.CancelledError:
                # Ctrl-C: keep what is done, say so, and let the caller finish up.
                cancelled = True
                raise
            except Exception as e:  # one artist's failure costs only that artist
                result.failures.append(
                    Failure(
                        kind=FailureKind.ARTIST,
                        entity=target.key,
                        detail=f"{type(e).__name__}: {e}",
                    )
                )
                progress.failures += 1
                progress.artists_done += 1
                return
            comparison_seconds += now() - comparison_started
            slots[at] = comparison
            progress.artists_done += 1
            progress.releases += len(comparison.albums)
            progress.tracks += sum(len(album.tracks) for album in comparison.albums)
            progress.cache_hits = stats.cache_hits
            progress.cache_misses = stats.cache_misses
            progress.provider_calls = stats.provider_calls
            progress.elapsed = now() - started
            if report is not None:
                report(progress)

    try:
        await asyncio.gather(*starmap(one, enumerate(targets)))
    except asyncio.CancelledError:
        cancelled = True

    result.artists = [comparison for comparison in slots if comparison is not None]
    result.timings["comparison_seconds"] = round(comparison_seconds, 3)
    result.remote_failures = sum(len(c.failures) for c in result.artists)
    result.failures.extend(
        failure for comparison in result.artists for failure in comparison.failures
    )
    result.notes.append(f"local absence basis: {result.absence_basis.value}")
    if library is not None and not library.trusted:
        result.notes.append(
            "the whole library was read but not verified: a recording it does not "
            "hold is not reported as absent from the library"
        )
    if budget.exhausted:
        result.notes.append(
            "the track-read budget ran out: some releases were not inspected "
            "track by track (they are reported as such, never as missing tracks)"
        )
    result.cache = {
        "hits": stats.cache_hits,
        "misses": stats.cache_misses,
        "enabled": cache is not None,
    }
    result.requests = {
        "provider_operations": stats.provider_calls,
        "track_reads": stats.track_reads,
        "budget_spent": budget.spent,
        "budget": request.max_track_reads,
        # Measured calls through the upstream client, counted per operation; no
        # attempt is made to claim a number of HTTP requests.
        "measured": "provider operations (one getMetadata or search each)",
    }
    result.timings.update(stats.as_dict()["seconds"])
    result.finished_at = now()
    if cancelled:
        result.status = "cancelled"
    elif result.failures or inventory.coverage is Coverage.PARTIAL:
        result.status = "partial"
    else:
        result.status = "complete"
    return result


async def _inventory(navidrome, request: ScanRequest) -> Inventory:
    """The library, read once: what the whole scan is scoped to."""
    if request.mode == ALL:
        return await all_artists(navidrome, verify_albums=True)
    if request.mode == STARRED:
        return await starred_artists(navidrome)
    return await manual_artists(navidrome, ids=request.ids, names=request.names)


async def _library(
    inventory: Inventory, navidrome, request: ScanRequest, result: ScanResult
) -> LibraryIndex | None:
    """The whole library indexed, when this scan can have it at a sane cost.

    `--all` has already read it. Anything else reads it only when asked with
    `--verify-library`: one pass of the library, once per scan, never per
    missing track.
    """
    if request.mode == ALL:
        return LibraryIndex.from_inventory(inventory)
    if not request.verify_library:
        return None
    whole = await all_artists(navidrome, verify_albums=True)
    if whole.coverage is Coverage.FAILED:
        result.failures.extend(whole.failures)
        result.notes.append(
            "the whole library was asked for but could not be read: no absence "
            "is claimed across artists"
        )
        return None
    result.notes.append(
        f"the whole library was read for absence checks: {whole.album_count} "
        f"release(s), {whole.track_count} track(s)"
    )
    return LibraryIndex.from_inventory(whole)


@dataclass(slots=True)
class StoredScan:
    """What one scan became: the result, its report, and where it was written."""

    result: ScanResult
    document: dict
    path: Path | None = None
    #: Why the report could not be written, when it could not: the scan itself
    #: still happened, and its document is still here.
    error: str = ""


def policy_json(policy: Policy) -> dict:
    """A comparison policy as a report records it."""
    return {
        "albums": policy.albums,
        "singles": policy.singles,
        "eps": policy.eps,
        "live": policy.live,
        "remixes": policy.remixes,
        "compilations": policy.compilations,
    }


async def scan_and_store(
    client: Client,
    navidrome,
    request: ScanRequest,
    *,
    directory: Path,
    settings,
    cache=None,
    scope: str = "",
    report: Callable[[ScanProgress], None] | None = None,
    now: Callable[[], float] = time.time,
    cancel: asyncio.Event | None = None,
) -> StoredScan:
    """Run one scan, turn it into a report, and keep that report.

    The one place that goes from a request to a stored document, so the command
    line and the web interface cannot drift apart: both build a `ScanRequest`,
    call this, and show what came back.

    A scan that ends failed is still returned, with its report when one could be
    written: the caller decides what to say about it. Nothing is downloaded, and
    the cache is the caller's (this function neither opens nor closes it).
    """
    result = await run(
        client,
        navidrome,
        request,
        cache=cache,
        scope=scope,
        report=report,
        now=now,
        cancel=cancel,
    )
    document = reports.build(
        scan_id=reports.new_scan_id(result.started_at, secrets.token_hex(3)),
        started_at=result.started_at,
        finished_at=result.finished_at,
        mode=request.mode,
        source=request.source,
        status=result.status,
        policy=policy_json(request.policy),
        library_coverage=result.library_coverage.value,
        absence_basis=result.absence_basis.value,
        artists=result.artists,
        failures=result.failures,
        notes=result.notes,
        library=_library_facts(result.inventory, result.library),
        cache=result.cache,
        requests=result.requests,
        timings=result.timings,
        counts=result.counts,
    )
    stored = StoredScan(result=result, document=document)
    if not settings.reports.enabled:
        return stored
    try:
        stored.path = reports.write(directory, document)
        reports.prune(
            directory,
            retention_days=settings.reports.retention_days,
            now=now(),
        )
    except reports.ReportError as e:
        stored.error = str(e)
        logger.warning("the scan report could not be written: %s", e)
    return stored


def _library_facts(inventory, library: LibraryIndex | None = None) -> dict:
    """What the library held, as the scan that read it saw it.

    When the whole library was read for absence checks, this is *that* read —
    its release and track counts and how far its coverage reaches — not the
    artist-scoped inventory a comparison of one artist also builds. The artist
    count is only known when the inventory itself was the whole library; a scan
    of one artist does not pretend otherwise.
    """
    if inventory is None:
        return {}
    whole = library is not None and bool(library.albums)
    return {
        "artists": len(inventory.artists) if inventory.mode is Mode.ALL else None,
        "releases": len(library.albums) if whole else inventory.album_count,
        "tracks": library.tracks if whole else inventory.track_count,
        "coverage": inventory.coverage.value,
        "library_coverage": (
            library.coverage.value if whole else inventory.library_coverage.value
        ),
        "orphan_releases": len(inventory.orphan_albums),
    }


def _library_coverage(
    inventory: Inventory, library: LibraryIndex | None
) -> LibraryCoverage:
    """How far this scan's sight reaches: past the artist, or not."""
    if library is None:
        return inventory.library_coverage
    return LibraryCoverage.VERIFIED if library.trusted else LibraryCoverage.INCOMPLETE


def _targets(inventory: Inventory, request: ScanRequest) -> list[_Target]:
    """The artists this scan compares, in a stable order.

    For a whole-library or starred scan it is the library's own artists. For a
    manual one it is what each lookup produced: the artist found, an artist the
    library does not have (compared as remote-only), or — when a provider id was
    given outright — that id, with the library side resolved by name if it can
    be. An ambiguous or failed lookup becomes no target: the scan says what
    happened and does not guess.
    """
    if request.mode in {ALL, STARRED}:
        return [_Target(name=artist.name, local=artist) for artist in inventory.artists]

    # `manual_artists` appends a record for every lookup that found one, in the
    # order it made the lookups: that is what pairs a record with its lookup.
    records = list(inventory.artists)
    paired: list[tuple[Lookup, ArtistRecord | None]] = []
    for lookup in inventory.lookups:
        if lookup.status is LookupStatus.FOUND and records:
            paired.append((lookup, records.pop(0)))
        else:
            paired.append((lookup, None))

    targets: list[_Target] = []
    covered: set[str] = set()
    for at, remote_id in enumerate(request.remote_ids):
        name = request.names[at] if at < len(request.names) else ""
        covered.add(name)
        local = next(
            (
                record
                for lookup, record in paired
                if record is not None and name and lookup.query == name
            ),
            None,
        )
        targets.append(
            _Target(
                name=name or f"{request.source}:{remote_id}",
                local=local,
                remote=RemoteArtist(source=request.source, id=remote_id, name=name),
                origin="user",
            )
        )

    for lookup, record in paired:
        if lookup.query is not None and lookup.query in covered:
            continue  # already scanned through the id given for it
        if record is not None:
            targets.append(_Target(name=lookup.query or record.name, local=record))
        elif lookup.status is LookupStatus.ABSENT and lookup.query:
            targets.append(_Target(name=lookup.query, local=None, origin="remote-only"))

    seen: set[str] = set()
    unique: list[_Target] = []
    for target in targets:
        if target.key in seen:
            continue
        seen.add(target.key)
        unique.append(target)
    return unique


async def _compare_one(
    client: Client,
    request: ScanRequest,
    target: _Target,
    *,
    inventory: Inventory,
    library: LibraryIndex | None,
    basis: AbsenceBasis,
    coverage: LibraryCoverage,
    cache,
    scope: str,
    budget: cat.TrackBudget,
    stats: cat.CatalogStats,
) -> ArtistComparison:
    """Resolve this artist remotely, read the catalog, compare."""
    notes: list[str] = []
    remote = target.remote
    if remote is not None and target.name:
        # A mapping a person chose is recorded as theirs, so a later scan of that
        # name reuses it and says where it came from.
        cat.remember_identity(cache, scope, request.source, target.name, remote)
    if remote is None:
        resolution = await cat.resolve_artist(
            client,
            request.source,
            target.name,
            cache=cache,
            scope=scope,
            refresh=request.refresh,
            stats=stats,
        )
        if resolution.status is LookupStatus.FAILED:
            return ArtistComparison(
                remote=None,
                local=target.local,
                coverage=Coverage.FAILED,
                library_coverage=coverage,
                absence_basis=basis,
                notes=(f"the search failed: {resolution.detail}",),
            )
        if resolution.cached:
            notes.append("the artist's identity came from the cache")
        if resolution.origin == "user":
            notes.append("the artist's identity was chosen by the user")
        if resolution.status is LookupStatus.ABSENT:
            return ArtistComparison(
                remote=None,
                local=target.local,
                coverage=Coverage.COMPLETE,
                library_coverage=coverage,
                absence_basis=basis,
                notes=(*notes, f"no artist of this name on {request.source}"),
            )
        if resolution.artist is None:
            # Ambiguous: the candidates are named, and none is chosen.
            return ArtistComparison(
                remote=None,
                local=target.local,
                coverage=Coverage.COMPLETE,
                library_coverage=coverage,
                absence_basis=basis,
                notes=(
                    *notes,
                    (
                        f"{len(resolution.candidates)} artist(s) could be this "
                        f"name on {request.source}: none was chosen (give its id "
                        "with --remote-artist-id)"
                    ),
                ),
            )
        remote = resolution.artist

    if target.origin == "remote-only":
        notes.append(
            "the artist is not in the library: their releases are compared with "
            "what the library holds anywhere"
        )
    catalog = await cat.catalog_for_artist(
        client,
        request.source,
        remote,
        cache=cache,
        scope=scope,
        refresh=request.refresh,
        budget=budget,
        needs_tracks=None,
        stats=stats,
    )
    comparison = compare_artist(
        catalog,
        target.local,
        absence_basis=basis,
        library_coverage=coverage,
        orphans=inventory.orphan_albums,
        policy=request.policy,
        library=library,
    )
    if notes:
        comparison = replace(comparison, notes=(*comparison.notes, *notes))
    return comparison


def _absence_basis(
    inventory: Inventory, library: LibraryIndex | None = None
) -> AbsenceBasis:
    """What this scan may call absent: artist-scoped, or the verified library."""
    if library is not None and library.trusted:
        return AbsenceBasis.LIBRARY
    if inventory.library_coverage is LibraryCoverage.VERIFIED:
        return AbsenceBasis.LIBRARY
    if inventory.coverage is Coverage.COMPLETE and not inventory.failures:
        return AbsenceBasis.ARTIST
    return AbsenceBasis.NONE


__all__ = [
    "ALL",
    "ARTISTS",
    "STARRED",
    "ScanProgress",
    "ScanRequest",
    "ScanResult",
    "policy_from_config",
    "run",
]
