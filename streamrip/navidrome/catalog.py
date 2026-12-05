"""A music service's catalog for one artist: an adapter over upstream clients.

Everything here goes through streamrip's own provider clients — their login,
their session, their pacing, their retries, their pagination. Nothing in this
module speaks HTTP, and nothing downloads: a catalog read is metadata only, so
none of the audio machinery (Soloist, YouTube Music, ffmpeg) is touched.

The adapter's job is narrow: ask an upstream client for an artist, their
releases, and each release's track list, and turn the answers into the small
records of `models.py`. Everything provider-specific is a mapping function here,
so a change upstream stays a change in one place.

Two things it deliberately does not do:

* it does not deduplicate releases. Upstream's `ArtistMetadata` drops a release
  listed twice (a clean and an explicit master, the same master at two quality
  tiers), which is right for downloading and wrong for comparison: a deluxe or
  regional edition has to reach the matcher intact. The release ids come from
  the same raw response, so nothing is lost and upstream behaviour is unchanged.
* it does not decide anything. An ambiguous name stays candidates; an absent
  artist stays absent; a failed request stays a failure. Comparing any of this
  with the library is a later phase.
"""

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass, replace
lazy from collections.abc import Callable

from ..client.audio_match import normalize_isrc
from ..metadata.util import (
    edition_of,
    get_album_track_ids,
    gtin13,
    plain_text,
    qobuz_artists,
    release_type,
    safe_get,
)
from .cache import ALBUM, ARTIST, IDENTITY, TRACK, Cache
from .inventory import name_key
from .models import (
    Catalog,
    Coverage,
    Failure,
    FailureKind,
    LookupStatus,
    RemoteAlbum,
    RemoteArtist,
    RemoteTrack,
)
lazy from ..client import CLIENTS, Client
lazy from ..metadata import AlbumMetadata

logger = logging.getLogger("streamrip")

#: The services whose upstream client can enumerate an artist's discography.
SUPPORTED = ("qobuz", "tidal", "spotify")

#: The ones it cannot, and why — the message a user gets instead of a guess.
UNSUPPORTED = {
    "deezer": (
        "Deezer: upstream reads an artist's releases from a single page with no "
        "paging (client/deezer.py, _get_artist), so a discography cannot be "
        "enumerated reliably. Deferred until upstream pages it."
    ),
    "soundcloud": (
        "SoundCloud: upstream has no artist discography at all (soundcloud.py "
        "reads tracks and playlists), so there is nothing to enumerate."
    ),
}

#: Releases read at a time. Lower than the library side on purpose: a service's
#: rate limit is the scarce thing here, not the disk.
ALBUM_CONCURRENCY = 3
#: Tracks read at a time when a service does not inline them with the release.
TRACK_CONCURRENCY = 4
#: Track reads gathered per batch, so a huge release cannot queue all at once.
TRACK_BATCH = 25
#: Artist search results looked at before a name is called unresolved.
SEARCH_LIMIT = 20


_TIDAL_IMAGE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")


class CatalogError(Exception):
    """A catalog that cannot be read, in words that say why."""


#: The configuration fields that define which catalog an account sees. They are
#: hashed into the cache scope, never stored: availability and catalog differ
#: between accounts and regions, and a record read in one is not evidence in
#: another.
_SCOPE_FIELDS = {
    "qobuz": ("user_id",),
    "tidal": ("user_id", "country_code"),
    "spotify": ("user_id", "client_id"),
}


def scope_for(source: str, config) -> str:
    """A stable, non-secret name for the catalog context of an account."""
    section = getattr(getattr(config, "session", None), source, None)
    values = [
        str(getattr(section, name, "") or "") for name in _SCOPE_FIELDS.get(source, ())
    ]
    digest = hashlib.sha256("|".join(values).encode()).hexdigest()[:12]
    return f"{source}:{digest}"


@dataclass(slots=True)
class TrackBudget:
    """How many track reads this run may still spend.

    Cached reads never cost anything: the budget counts provider requests, not
    records seen.
    """

    remaining: int | None = None
    spent: int = 0

    @property
    def exhausted(self) -> bool:
        return self.remaining is not None and self.remaining <= 0

    def take(self) -> bool:
        """Claim one provider read; False when the budget is spent."""
        if self.exhausted:
            return False
        if self.remaining is not None:
            self.remaining -= 1
        self.spent += 1
        return True


@dataclass(slots=True)
class CatalogStats:
    """What a catalog read cost: cache, provider and time."""

    cache_hits: int = 0
    cache_misses: int = 0
    provider_calls: int = 0
    track_reads: int = 0
    artist_seconds: float = 0.0
    album_seconds: float = 0.0
    track_seconds: float = 0.0
    budget_exhausted: bool = False

    def as_dict(self) -> dict:
        return {
            "cache_hits": self.cache_hits,
            "cache_misses": self.cache_misses,
            "provider_calls": self.provider_calls,
            "track_reads": self.track_reads,
            "seconds": {
                "artist": round(self.artist_seconds, 3),
                "album": round(self.album_seconds, 3),
                "track": round(self.track_seconds, 3),
            },
            "track_budget_exhausted": self.budget_exhausted,
        }


# -- providers --------------------------------------------------------------


def check_source(source: str) -> str:
    """The service's own name, or an error saying why it is not one of ours."""
    name = (source or "").strip().lower()
    if name in SUPPORTED:
        return name
    if name in UNSUPPORTED:
        raise CatalogError(UNSUPPORTED[name])
    raise CatalogError(
        f"{source!r} is not a music service streamrip reads; choose from "
        f"{', '.join(SUPPORTED)}."
    )


def client_for(source: str, config) -> Client:
    """The upstream client of a supported service, not logged in and not opened.

    The caller logs it in and closes it: this module owns no session, so a
    failure halfway leaves nothing open behind it.
    """
    name = check_source(source)
    return CLIENTS[name](config)


# -- artist discovery -------------------------------------------------------


@dataclass(slots=True, frozen=True)
class Resolution:
    """What a service says one name is: an artist, several, or none.

    ``cached`` says whether the answer came from the cache, ``origin`` whether a
    person chose the mapping or a search found it — the two are never the same
    evidence, and a report says which it was.
    """

    status: LookupStatus
    source: str
    query: str
    artist: RemoteArtist | None = None
    candidates: tuple[RemoteArtist, ...] = ()
    cached: bool = False
    origin: str = "automatic"
    detail: str = ""

    @property
    def wants_tracks(self) -> bool:
        """Whether there is an artist whose discography may be read."""
        return self.status is LookupStatus.FOUND and self.artist is not None


def _cached(
    cache: Cache | None,
    kind: str,
    scope: str,
    source: str,
    entity_id: str,
    stats: CatalogStats,
    *,
    refresh: bool = False,
) -> dict | None:
    """One cache lookup, counted: a hit, or a miss when a cache was asked.

    `refresh` bypasses the read without counting it a miss: nothing was looked
    for, so nothing was missing.
    """
    if cache is None or refresh:
        return None
    payload = cache.get(kind, scope, source, entity_id)
    if payload is None:
        stats.cache_misses += 1
    else:
        stats.cache_hits += 1
    return payload


async def resolve_artist(
    client: Client,
    source: str,
    name: str,
    *,
    limit: int = SEARCH_LIMIT,
    cache: Cache | None = None,
    scope: str = "",
    refresh: bool = False,
    stats: CatalogStats | None = None,
) -> Resolution:
    """Which artist of the service is called `name`: resolved, or not.

    The answer is cached on its own — separately from the discography, because a
    name is settled once while a catalog is reread — so a warm scan does not pay
    for one search per artist. Only an answer the service actually gave is
    stored: an ambiguous name stays ambiguous (with its candidates), an absent
    one stays absent, and a search that failed is never remembered as either.
    """
    stats = stats if stats is not None else CatalogStats()
    key = name_key(name)
    if payload := _cached(
        cache, IDENTITY, scope, source, f"name:{key}", stats, refresh=refresh
    ):
        known = _resolution_from_payload(source, name, payload)
        if known is not None:
            return known
    if refresh and cache is not None:
        # A mapping a person chose is not a cache entry to be refreshed: a
        # search must never quietly replace it. Giving `--remote-artist-id`
        # again is how a mapping is changed.
        kept = cache.get_raw(IDENTITY, scope, source, f"name:{key}")
        if kept is not None and str(kept.get("origin")) == "user":
            chosen = _resolution_from_payload(source, name, kept)
            if chosen is not None:
                return chosen

    try:
        candidates = await find_artists(client, source, name, limit=limit)
    except Exception as e:  # upstream raises several kinds
        # A search that failed is not a search that found nothing.
        return Resolution(
            status=LookupStatus.FAILED,
            source=source,
            query=name,
            detail=f"{type(e).__name__}: {e}",
        )
    stats.provider_calls += 1

    exact = [artist for artist in candidates if name_key(artist.name) == key]
    if len(exact) == 1:
        resolution = Resolution(
            status=LookupStatus.FOUND, source=source, query=name, artist=exact[0]
        )
    elif len(exact) > 1:
        resolution = Resolution(
            status=LookupStatus.AMBIGUOUS,
            source=source,
            query=name,
            candidates=tuple(exact),
            detail=f"{len(exact)} artists of this name: none was chosen",
        )
    elif candidates:
        resolution = Resolution(
            status=LookupStatus.AMBIGUOUS,
            source=source,
            query=name,
            candidates=tuple(candidates),
            detail="no artist of exactly this name: none was chosen",
        )
    else:
        resolution = Resolution(
            status=LookupStatus.ABSENT,
            source=source,
            query=name,
            detail="the service has no artist of this name",
        )
    if cache is not None:
        cache.put(IDENTITY, scope, source, f"name:{key}", _identity_payload(resolution))
    return resolution


def remember_identity(
    cache: Cache | None,
    scope: str,
    source: str,
    name: str,
    artist: RemoteArtist,
) -> None:
    """Record a mapping a person chose, marked as theirs and not as a search.

    A later scan of that name reuses it — and says the mapping was chosen, so a
    wrong pairing is visible in the report rather than silently kept.
    """
    if cache is None:
        return
    resolution = Resolution(
        status=LookupStatus.FOUND,
        source=source,
        query=name,
        artist=artist,
        origin="user",
        detail="chosen by the user",
    )
    cache.put(
        IDENTITY,
        scope,
        source,
        f"name:{name_key(name)}",
        _identity_payload(resolution),
    )


def _identity_payload(resolution: Resolution) -> dict:
    """One name resolution, as the cache stores it: names and ids, nothing else."""
    return {
        "query": resolution.query,
        "status": resolution.status.value,
        "origin": resolution.origin,
        "detail": resolution.detail,
        "artist": (
            None
            if resolution.artist is None
            else {
                "id": resolution.artist.id,
                "name": resolution.artist.name,
                "album_count": resolution.artist.album_count,
                "image": resolution.artist.image,
            }
        ),
        "candidates": [
            {
                "id": item.id,
                "name": item.name,
                "album_count": item.album_count,
                "image": item.image,
            }
            for item in resolution.candidates
        ],
    }


def _resolution_from_payload(
    source: str, query: str, payload: dict
) -> Resolution | None:
    """A cached resolution, or None when the record cannot be trusted."""
    try:
        status = LookupStatus(str(payload.get("status")))
    except ValueError:
        return None
    if status is LookupStatus.FAILED:
        return None  # never cached as such, and never to be believed
    artist = payload.get("artist")
    if status is LookupStatus.FOUND:
        if not isinstance(artist, dict) or not _text(artist.get("id")):
            return None
        found = RemoteArtist(
            source=source,
            id=str(artist["id"]),
            name=str(artist.get("name") or ""),
            album_count=_int(artist.get("album_count")),
            image=_text(artist.get("image")),
        )
    else:
        found = None
    candidates = tuple(
        RemoteArtist(
            source=source,
            id=str(item["id"]),
            name=str(item.get("name") or ""),
            album_count=_int(item.get("album_count")),
            image=_text(item.get("image")),
        )
        for item in payload.get("candidates") or ()
        if isinstance(item, dict) and _text(item.get("id"))
    )
    return Resolution(
        status=status,
        source=source,
        query=query,
        artist=found,
        candidates=candidates,
        cached=True,
        origin=str(payload.get("origin") or "automatic"),
        detail=str(payload.get("detail") or ""),
    )


async def read_album(client: Client, source: str, album_id: str) -> RemoteAlbum:
    """One release, read again from the service, mapped as a catalog read maps it.

    Used to check a choice before it is downloaded: the same client, the same
    mapping, the same pacing — no cache, because a choice must be checked
    against what the service says now. Raises CatalogError when it cannot answer.
    """
    try:
        resp = await client.get_metadata(album_id, "album")
    except Exception as e:  # upstream raises several kinds
        raise CatalogError(f"{type(e).__name__}: {e}") from e
    if not isinstance(resp, dict):
        raise CatalogError("the service's answer was not an object")
    album = _remote_album(source, resp, album_id)
    ids = _inline_track_ids(source, resp)
    if ids and not album.tracks:
        # What the release holds, by identifier, from the answer itself: no
        # request per track, and enough to tell whether it is still the release
        # a selection was made from.
        album = replace(
            album,
            tracks=tuple(
                RemoteTrack(source=source, id=track_id, album_id=album.id, title=None)
                for track_id in ids
            ),
        )
    return album


def _inline_track_ids(source: str, resp: dict) -> list[str]:
    """The ids of the recordings a release's own answer lists, if it lists any.

    Qobuz names them in `track_ids` (it is asked for them), or inlined them in
    `tracks.items`; Tidal lists `items`, Spotify `tracks.items`. None of that is
    guaranteed, and an answer without them is still a complete release answer.
    """
    for candidate in (
        resp.get("track_ids"),
        (resp.get("tracks") or {}).get("items")
        if isinstance(resp.get("tracks"), dict)
        else resp.get("tracks"),
        resp.get("items"),
    ):
        if not isinstance(candidate, list):
            continue
        found = [_text(item.get("id")) for item in candidate if isinstance(item, dict)]
        found = [track_id for track_id in found if track_id]
        if found:
            return found
    return []


async def read_track(client: Client, source: str, track_id: str) -> RemoteTrack:
    """One recording, read again from the service. Raises CatalogError."""
    try:
        resp = await client.get_metadata(track_id, "track")
    except Exception as e:  # upstream raises several kinds
        raise CatalogError(f"{type(e).__name__}: {e}") from e
    if not isinstance(resp, dict):
        raise CatalogError("the service's answer was not an object")
    track = _remote_track(source, resp, "")
    if track is None:
        raise CatalogError("the service's answer does not describe a track")
    return track


async def find_artists(
    client: Client, source: str, name: str, *, limit: int = SEARCH_LIMIT
) -> tuple[RemoteArtist, ...]:
    """What the service's search returns for `name`, in its own order.

    No result is preferred and none is chosen: a search that matches loosely
    (and lists collaborations first) is a list of candidates, as it is on the
    library side.
    """
    pages = await client.search("artist", name, limit)
    found: list[RemoteArtist] = []
    for page in pages:
        found.extend(
            artist
            for item in _search_items(source, page)
            if (artist := _remote_artist(source, item)) is not None
        )
    return tuple(found)


async def catalog_for_name(
    client: Client,
    source: str,
    name: str,
    *,
    limit: int = SEARCH_LIMIT,
    album_concurrency: int = ALBUM_CONCURRENCY,
    cache: Cache | None = None,
    scope: str = "",
    refresh: bool = False,
    budget: TrackBudget | None = None,
    stats: CatalogStats | None = None,
) -> Catalog:
    """The catalog of the artist called `name`, if exactly one is.

    The name is settled first (`resolve_artist`, cached on its own); several
    exact matches, or several candidates and no exact one, stay candidates:
    enumerating the wrong artist's discography silently is the one mistake this
    module must not make.
    """
    resolution = await resolve_artist(
        client,
        source,
        name,
        limit=limit,
        cache=cache,
        scope=scope,
        refresh=refresh,
        stats=stats,
    )
    if resolution.status is LookupStatus.FAILED:
        return Catalog(
            source=source,
            coverage=Coverage.FAILED,
            failures=(
                Failure(
                    kind=FailureKind.LIBRARY,
                    entity=f"{source}: search {name}",
                    detail=resolution.detail,
                ),
            ),
        )
    if resolution.artist is not None:
        return await catalog_for_artist(
            client,
            source,
            resolution.artist,
            album_concurrency=album_concurrency,
            cache=cache,
            scope=scope,
            refresh=refresh,
            budget=budget,
            stats=stats,
        )
    return Catalog(
        source=source,
        candidates=resolution.candidates,
        notes=(resolution.detail,),
    )


async def catalog_for_id(
    client: Client,
    source: str,
    artist_id: str,
    *,
    album_concurrency: int = ALBUM_CONCURRENCY,
    track_concurrency: int = TRACK_CONCURRENCY,
    cache: Cache | None = None,
    scope: str = "",
    refresh: bool = False,
    budget: TrackBudget | None = None,
    stats: CatalogStats | None = None,
) -> Catalog:
    """The catalog of the artist with this service-specific id.

    The id goes straight through: `catalog_for_artist` reads the cached index
    when it has one and asks the service only when it does not, so an id lookup
    is one decision, not two.
    """
    return await catalog_for_artist(
        client,
        source,
        RemoteArtist(source=source, id=artist_id, name=""),
        album_concurrency=album_concurrency,
        track_concurrency=track_concurrency,
        cache=cache,
        scope=scope,
        refresh=refresh,
        budget=budget,
        stats=stats,
    )


async def catalog_for_artist(
    client: Client,
    source: str,
    artist: RemoteArtist,
    *,
    resp: dict | None = None,
    album_concurrency: int = ALBUM_CONCURRENCY,
    track_concurrency: int = TRACK_CONCURRENCY,
    cache: Cache | None = None,
    scope: str = "",
    refresh: bool = False,
    budget: TrackBudget | None = None,
    needs_tracks: Callable[[RemoteAlbum], bool] | None = None,
    stats: CatalogStats | None = None,
) -> Catalog:
    """One artist's releases and tracks, and how much of them was read.

    With a cache, the artist's release list, each release's metadata and each
    track are reused while they are young enough; `refresh` ignores them all.
    `needs_tracks` may say a release's tracks are not needed (a release with no
    local candidate): its tracks are then not read, and the comparison reports
    them as not inspected rather than absent.
    """
    stats = stats if stats is not None else CatalogStats()
    if resp is None:
        cached = _cached(
            cache, ARTIST, scope, source, artist.id, stats, refresh=refresh
        )
        if cached is not None:
            stats.cache_hits += 1
            artist = _artist_from_payload(source, cached)
            resp = {"id": artist.id, "name": artist.name, "albums": {"items": []}}
            release_ids = list(cached.get("release_ids") or [])
            entries = [{"id": release_id} for release_id in release_ids]
            complete = bool(cached.get("complete", True))
            notes: tuple[str, ...] = ()
            built = _read_from_ids(release_ids)
            return await _assemble(
                client,
                source,
                artist,
                entries,
                complete,
                notes,
                built,
                album_concurrency=album_concurrency,
                track_concurrency=track_concurrency,
                cache=cache,
                scope=scope,
                refresh=refresh,
                budget=budget,
                needs_tracks=needs_tracks,
                stats=stats,
            )
        started = time.monotonic()
        resolved, resp = await _artist_response(client, source, artist.id)
        stats.artist_seconds += time.monotonic() - started
        if resolved is None:
            return _failed(source, FailureKind.ARTIST, f"{source}:{artist.id}", resp)
        artist = resolved
        stats.provider_calls += 1

    entries, complete, notes = _releases(source, resp)
    if cache is not None and complete:
        # Written whatever read it: `--refresh` ignores what is cached, but
        # what it read is metadata the next run may reuse.
        cache.put(
            ARTIST,
            scope,
            source,
            artist.id,
            _artist_payload(artist, entries),
        )
    return await _assemble(
        client,
        source,
        artist,
        entries,
        complete,
        notes,
        None,
        album_concurrency=album_concurrency,
        track_concurrency=track_concurrency,
        cache=cache,
        scope=scope,
        refresh=refresh,
        budget=budget,
        needs_tracks=needs_tracks,
        stats=stats,
    )


def _read_from_ids(release_ids: list[str]) -> list[str]:
    """The release ids of a cached artist, in the order they were read."""
    return list(dict.fromkeys(release_ids))


async def _assemble(
    client: Client,
    source: str,
    artist: RemoteArtist,
    entries: list[dict],
    complete: bool,
    notes: tuple[str, ...],
    cached_ids: list[str] | None,
    *,
    album_concurrency: int,
    track_concurrency: int,
    cache: Cache | None,
    scope: str,
    refresh: bool,
    budget: TrackBudget | None,
    needs_tracks: Callable[[RemoteAlbum], bool] | None,
    stats: CatalogStats,
) -> Catalog:
    """Read every release of the list, then say how much of it came back."""
    ids = (
        cached_ids
        if cached_ids is not None
        else [
            album_id
            for album_id in (
                _text(entry.get("id")) for entry in entries if entry is not None
            )
            if album_id
        ]
    )
    # Every release id, in the service's order, before anything is filtered:
    # upstream's deduplication is deliberately not used here (see the module
    # docstring), so a deluxe or regional edition is still here to compare.
    ids = list(dict.fromkeys(ids))

    failures: list[Failure] = []
    albums = await _read_releases(
        client,
        source,
        ids,
        failures,
        album_concurrency,
        track_concurrency,
        cache=cache,
        scope=scope,
        refresh=refresh,
        budget=budget,
        needs_tracks=needs_tracks,
        stats=stats,
    )
    if not complete:
        notes = (*notes, "the service's release list was not read in full")
    short = [album for album in albums if album.tracks_incomplete]
    if short:
        notes = (
            *notes,
            f"{len(short)} release(s) returned fewer tracks than the service says",
        )
    if budget is not None and budget.exhausted:
        stats.budget_exhausted = True
        notes = (
            *notes,
            (
                "the track-read budget ran out: releases after it were not "
                "inspected track by track"
            ),
        )
    skipped = [album for album in albums if not album.tracks]
    if skipped:
        notes = (
            *notes,
            f"{len(skipped)} release(s) were not inspected track by track",
        )

    coverage = _coverage(albums, failures, complete and not short and not skipped)
    return Catalog(
        source=source,
        artist=artist,
        albums=tuple(albums),
        coverage=coverage,
        failures=tuple(failures),
        notes=notes,
        listed=len(entries),
    )


# -- reading the releases ---------------------------------------------------


async def _read_releases(
    client: Client,
    source: str,
    album_ids: list[str],
    failures: list[Failure],
    album_concurrency: int,
    track_concurrency: int,
    *,
    cache: Cache | None = None,
    scope: str = "",
    refresh: bool = False,
    budget: TrackBudget | None = None,
    needs_tracks: Callable[[RemoteAlbum], bool] | None = None,
    stats: CatalogStats | None = None,
) -> list[RemoteAlbum]:
    """Read each release once, a few at a time; a failure costs only itself."""
    stats = stats if stats is not None else CatalogStats()
    semaphore = asyncio.Semaphore(max(1, album_concurrency))
    tracks = asyncio.Semaphore(max(1, track_concurrency))

    async def read(album_id: str) -> RemoteAlbum | None:
        async with semaphore:
            album: RemoteAlbum | None = None
            track_ids: list[str] = []
            resp: dict | None = None

            if cache is not None:
                payload = _cached(
                    cache, ALBUM, scope, source, album_id, stats, refresh=refresh
                )
                if payload is not None:
                    album = _album_from_payload(source, payload)
                    track_ids = list(payload.get("track_ids") or [])
            if album is None:
                started = time.monotonic()
                try:
                    resp = await client.get_metadata(album_id, "album")
                except Exception as e:  # upstream raises several kinds
                    stats.album_seconds += time.monotonic() - started
                    failures.append(
                        Failure(
                            kind=FailureKind.ALBUM,
                            entity=f"{source}:{album_id}",
                            detail=f"{type(e).__name__}: {e}",
                        )
                    )
                    return None
                stats.album_seconds += time.monotonic() - started
                stats.provider_calls += 1
                album = _remote_album(source, resp, album_id)
                track_ids = _track_ids(source, resp, album)
                if cache is not None and _worth_caching(album, track_ids):
                    cache.put(
                        ALBUM,
                        scope,
                        source,
                        album_id,
                        _album_payload(album, track_ids),
                    )

        if needs_tracks is not None and not needs_tracks(album):
            # Nothing local can be this release: its tracks are not read at all,
            # and the comparison will report them as not inspected.
            return replace(album, tracks=())

        found = await _read_tracks(
            client,
            source,
            album_id,
            track_ids,
            resp,
            tracks,
            failures,
            cache=cache,
            scope=scope,
            refresh=refresh,
            budget=budget,
            stats=stats,
        )
        return replace(album, tracks=found)

    return [
        album
        for album in await asyncio.gather(*(read(album_id) for album_id in album_ids))
        if album is not None
    ]


def _track_ids(source: str, resp: dict, album: RemoteAlbum) -> list[str]:
    """The release's track ids, from the answer that has the tracks."""
    if source != "qobuz":
        return [track.id for track in album.tracks]
    try:
        return list(get_album_track_ids(source, resp))
    except KeyError, TypeError:
        return [track.id for track in album.tracks]


def _worth_caching(album: RemoteAlbum, track_ids: list[str]) -> bool:
    """Whether this release's metadata is complete enough to keep.

    An incomplete answer is not stored as a complete record: the release is
    cached with the ids it did state, and its short track list is never taken
    for the whole release.
    """
    if not album.id or not track_ids:
        return False
    return album.track_count is None or len(track_ids) >= album.track_count


async def _read_tracks(
    client: Client,
    source: str,
    album_id: str,
    track_ids: list[str],
    resp: dict | None,
    semaphore: asyncio.Semaphore,
    failures: list[Failure],
    *,
    cache: Cache | None = None,
    scope: str = "",
    refresh: bool = False,
    budget: TrackBudget | None = None,
    stats: CatalogStats | None = None,
) -> tuple[RemoteTrack, ...]:
    """A release's whole track list, from the cache, the release, or a request.

    Tidal and Spotify inline their tracks in the album response, which is used
    when it is there; Qobuz sends ids only, so each track is a request of its
    own unless the cache has it. A track that fails leaves the release shorter
    than the service said, which `tracks_incomplete` records.
    """
    stats = stats if stats is not None else CatalogStats()
    if resp is not None and source != "qobuz":
        items = resp.get("tracks") or []
        found: list[RemoteTrack] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            track = _remote_track(source, item, album_id)
            if track is None:
                continue
            found.append(track)
            if cache is not None:
                cache.put(TRACK, scope, source, track.id, _track_payload(track))
        return tuple(found)

    found = []
    for start in range(0, len(track_ids), TRACK_BATCH):
        batch = track_ids[start : start + TRACK_BATCH]

        async def read(track_id: str) -> RemoteTrack | None:
            payload = _cached(
                cache, TRACK, scope, source, track_id, stats, refresh=refresh
            )
            if payload is not None:
                return _track_from_payload(source, payload)
            async with semaphore:
                if budget is not None and not budget.take():
                    stats.budget_exhausted = True
                    return None
                started = time.monotonic()
                try:
                    item = await client.get_metadata(track_id, "track")
                except Exception as e:  # upstream raises several kinds
                    stats.track_seconds += time.monotonic() - started
                    failures.append(
                        Failure(
                            kind=FailureKind.TRACK,
                            entity=f"{source}:{track_id}",
                            detail=f"{type(e).__name__}: {e}",
                        )
                    )
                    return None
                stats.track_seconds += time.monotonic() - started
                stats.provider_calls += 1
                stats.track_reads += 1
                if not isinstance(item, dict):
                    return None
                track = _remote_track(source, item, album_id)
                if track is not None and cache is not None:
                    cache.put(TRACK, scope, source, track.id, _track_payload(track))
                return track

        found.extend(
            track
            for track in await asyncio.gather(*(read(i) for i in batch))
            if track is not None
        )
    return tuple(found)


# -- normalized records, as the cache stores them ---------------------------

_TRACK_FIELDS = (
    "source",
    "id",
    "album_id",
    "title",
    "artists",
    # The service's own identifiers for the recording's artists, where it states
    # them. Kept with the rest: a check that reads this recording from the cache
    # must weigh the same evidence the comparison weighed, and an identifier
    # dropped on the way to disk is evidence a later check no longer has.
    "artist_ids",
    "disc_number",
    "track_number",
    "duration_ms",
    "isrc",
    "explicit",
    "available",
)
_ALBUM_FIELDS = (
    "source",
    "id",
    "title",
    "albumartist",
    "artist_ids",
    "year",
    "release_date",
    "release_types",
    "version",
    "track_count",
    "disc_count",
    "upc",
    "musicbrainz_id",
    "compilation",
    "available",
    "image",
)


def _artist_payload(artist: RemoteArtist, entries: list[dict]) -> dict:
    release_ids = [
        album_id
        for album_id in (_text(entry.get("id")) for entry in entries if entry)
        if album_id
    ]
    return {
        "artist": {
            "source": artist.source,
            "id": artist.id,
            "name": artist.name,
            "album_count": artist.album_count,
            "image": artist.image,
        },
        "release_ids": list(dict.fromkeys(release_ids)),
        "complete": True,
    }


def _artist_from_payload(source: str, payload: dict) -> RemoteArtist:
    raw = payload.get("artist") or {}
    return RemoteArtist(
        source=raw.get("source") or source,
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or ""),
        album_count=raw.get("album_count"),
        image=_text(raw.get("image")),
    )


def _album_payload(album: RemoteAlbum, track_ids: list[str]) -> dict:
    record = {name: getattr(album, name) for name in _ALBUM_FIELDS}
    for name, value in list(record.items()):
        if isinstance(value, tuple):
            record[name] = list(value)
    return {"album": record, "track_ids": list(track_ids)}


def _album_from_payload(source: str, payload: dict) -> RemoteAlbum:
    raw = dict(payload.get("album") or {})
    raw["source"] = raw.get("source") or source
    for name in ("artist_ids", "release_types"):
        raw[name] = tuple(raw.get(name) or ())
    known = {name: raw[name] for name in _ALBUM_FIELDS if name in raw}
    return RemoteAlbum(**known)


def _track_payload(track: RemoteTrack) -> dict:
    record = {name: getattr(track, name) for name in _TRACK_FIELDS}
    for name in ("artists", "artist_ids"):
        if isinstance(record.get(name), tuple):
            record[name] = list(record[name])
    return {"track": record}


def _track_from_payload(source: str, payload: dict) -> RemoteTrack:
    raw = dict(payload.get("track") or {})
    raw["source"] = raw.get("source") or source
    raw["artists"] = tuple(raw.get("artists") or ())
    # Absent in a cache written before the field was stored: empty is the truth
    # about that payload, and no identifier is invented for it.
    raw["artist_ids"] = tuple(raw.get("artist_ids") or ())
    known = {name: raw[name] for name in _TRACK_FIELDS if name in raw}
    return RemoteTrack(**known)


# -- the artist's own answer ------------------------------------------------


async def _artist_response(
    client: Client, source: str, artist_id: str
) -> tuple[RemoteArtist | None, dict]:
    """The service's answer for an artist, and the artist it describes."""
    try:
        resp = await client.get_metadata(artist_id, "artist")
    except Exception as e:  # upstream raises several kinds
        return None, {"error": f"{type(e).__name__}: {e}"}
    if not isinstance(resp, dict):
        return None, {"error": "the service's answer was not an object"}
    artist = _remote_artist(source, {**resp, "id": resp.get("id") or artist_id})
    return artist, resp


def _releases(source: str, resp: dict) -> tuple[list[dict], bool, tuple[str, ...]]:
    """The release entries of an artist response, and whether it was all of them.

    Qobuz states how many releases the artist has (`albums_count`), so a short
    list is detectable. Tidal and Spotify are paged by upstream until the last
    page, and say no total here: their list is taken as complete because
    upstream's own paging is, and the account's region is what it is.
    """
    if source == "qobuz":
        block = resp.get("albums") or {}
        entries = [e for e in block.get("items") or [] if isinstance(e, dict)]
        total = _int(resp.get("albums_count"))
        if total is not None and len(entries) < total:
            return (
                entries,
                False,
                (f"the service lists {len(entries)} of {total} releases",),
            )
        return entries, True, ()
    entries = [e for e in resp.get("albums") or [] if isinstance(e, dict)]
    return entries, True, ()


# -- provider-specific mapping ---------------------------------------------


def _search_items(source: str, page: dict) -> list[dict]:
    """The artist entries of one search page, whichever shape the source sends."""
    if source == "qobuz":
        return [i for i in (page.get("artists") or {}).get("items") or [] if i]
    return [i for i in page.get("items") or [] if i]


def _remote_artist(source: str, item: dict) -> RemoteArtist | None:
    artist_id = _text(item.get("id"))
    if not artist_id:
        return None
    return RemoteArtist(
        source=source,
        id=artist_id,
        name=plain_text(_text(item.get("name"))) or "",
        album_count=_int(item.get("albums_count") or item.get("albumCount")),
        image=_image(source, item),
    )


def _remote_album(source: str, resp: dict, album_id: str) -> RemoteAlbum:
    """One release, from the service's own answer.

    Album-level fields come from upstream's `AlbumMetadata` where it can build
    them (title, album artist, year, counts, edition, barcode), and from the
    raw answer where it cannot (release type, availability, UPC).
    """
    meta = _album_metadata(source, resp)
    raw_type = _album_release_type(source, resp)
    canonical = release_type(raw_type)
    title = (
        plain_text(_placeholder(meta.album if meta else None))
        or plain_text(_text(resp.get("title")) or _text(resp.get("name")))
        or ""
    )
    release_date = (
        (meta.date if meta else None)
        or _text(safe_get(resp, "release_date_original"))
        or _text(safe_get(resp, "release_date"))
        or _text(safe_get(resp, "releaseDate"))
    )
    year = _year(meta.year if meta else None, release_date)
    return RemoteAlbum(
        source=source,
        id=_text(resp.get("id")) or album_id,
        title=title,
        albumartist=(
            plain_text(_placeholder(meta.albumartist if meta else None))
            or plain_text(_text(safe_get(resp, "artist", "name")))
            or (", ".join(_names(resp.get("artists"))) or None)
        ),
        artist_ids=_artist_ids(resp),
        year=year,
        release_date=release_date,
        release_types=(canonical or raw_type,) if (canonical or raw_type) else (),
        version=(meta.version if meta else None)
        or _text(resp.get("version"))
        or edition_of(title),
        track_count=(meta.tracktotal if meta else None)
        or _int(
            safe_get(resp, "tracks_count")
            or safe_get(resp, "numberOfTracks")
            or safe_get(resp, "total_tracks")
        ),
        disc_count=(meta.disctotal if meta else None)
        or _int(
            safe_get(resp, "media_count")
            or safe_get(resp, "numberOfVolumes")
            or safe_get(resp, "total_volumes")
        ),
        upc=(meta.barcode if meta else None)
        or gtin13(_text(resp.get("upc")) or safe_get(resp, "external_ids", "upc")),
        # None of the three services' payloads streamrip reads carry a
        # MusicBrainz id: a matching engine may not assume one.
        musicbrainz_id=None,
        compilation=(canonical == "compilation") if canonical else None,
        available=_available(source, resp),
        image=_image(source, resp),
    )


def _remote_track(source: str, item: dict, album_id: str) -> RemoteTrack | None:
    """One track, from the service's own answer for it or for its release."""
    track_id = _text(item.get("id"))
    title = plain_text(_text(item.get("title")) or _text(item.get("name")))
    if not track_id or title is None:
        return None
    version = _text(item.get("version"))
    # Tidal and Qobuz name a different recording ("Live", "Remix") in `version`;
    # its own title is what was recorded, so the two are kept together.
    if version and version.casefold() not in title.casefold():
        title = f"{title} ({version})"
    millions = _duration_ms(source, item)
    return RemoteTrack(
        source=source,
        id=track_id,
        album_id=_text(item.get("albumId")) or album_id,
        title=title,
        artists=tuple(_names(item.get("artists")))
        or tuple(qobuz_artists(item) if source == "qobuz" else ()),
        # Only the services that name a recording's artists as objects state
        # their identifiers. Qobuz credits its tracks in display strings, so a
        # Qobuz recording carries names and no ids — which is what the catalog
        # membership rule has to know before it weighs anything.
        artist_ids=_track_artist_ids(item),
        disc_number=_int(
            safe_get(item, "disc_number")
            or safe_get(item, "media_number")
            or safe_get(item, "volumeNumber")
            or safe_get(item, "discNumber")
        ),
        track_number=_int(
            safe_get(item, "track_number")
            or safe_get(item, "trackNumber")
            or safe_get(item, "track")
        ),
        duration_ms=millions,
        isrc=normalize_isrc(
            _text(item.get("isrc")) or _text(safe_get(item, "external_ids", "isrc"))
        ),
        explicit=_flag(
            item.get("parental_warning") if source == "qobuz" else item.get("explicit")
        ),
        available=_available(source, item),
    )


def _duration_ms(source: str, item: dict) -> int | None:
    """A track's length in milliseconds, from the unit its service counts in.

    Spotify sends milliseconds already; Qobuz and Tidal send whole seconds.
    """
    if source == "spotify":
        return _int(safe_get(item, "duration_ms"))
    seconds = item.get("duration")
    if seconds is None:
        return None
    try:
        return round(float(seconds) * 1000)
    except TypeError, ValueError:
        return None


def _album_metadata(source: str, resp: dict) -> AlbumMetadata | None:
    """Upstream's view of a release, where it can build one from this answer."""
    try:
        return AlbumMetadata.from_album_resp(resp, source)
    except Exception as e:  # an unexpected shape is not fatal
        logger.debug("could not read album metadata for %s: %s", source, e)
        return None


def _album_release_type(source: str, resp: dict) -> str | None:
    """The service's own word for what kind of release this is."""
    if source == "qobuz":
        return _text(resp.get("release_type")) or _text(resp.get("product_type"))
    if source == "tidal":
        return _text(resp.get("type"))
    return _text(resp.get("album_type"))


def _available(source: str, item: dict) -> bool | None:
    """Whether the account may download it, when the service says."""
    if source == "spotify":
        return _flag(item.get("is_playable"))
    return _flag(item.get("streamable"))


# -- small helpers ----------------------------------------------------------


def _image(source: str, resp: dict) -> str | None:
    """Where a service says a picture is, when it says, as a URL.

    Metadata only: nothing is fetched here, and nothing is fetched to show it —
    the browser loads the URL the service already gave (the interface allows
    images from other hosts for exactly this). Qobuz names a set of sizes,
    Deezer a few, Spotify a list, Tidal an image id whose URL its own CDN serves
    at a size chosen by the caller.
    """
    if not isinstance(resp, dict):
        return None
    for key in (
        "image",
        "images",
        # The largest size each service offers under its own name first.
        "cover_xl",
        "cover_big",
        "cover",
        "picture",
        "album_image",
    ):
        found = _picture_url(source, resp.get(key))
        if found:
            return found
    return _picture_url(source, safe_get(resp, "album", "image"))


def _picture_url(source: str, value: object) -> str | None:
    """One provider's picture field, as a URL: the largest size it names."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("https://"):
            return text
        if source == "tidal" and _TIDAL_IMAGE.fullmatch(text):
            # Tidal names an image by id; its CDN serves it at whatever size is
            # asked for, so ask for a cover-sized one.
            return f"https://resources.tidal.com/images/{text.replace('-', '/')}/640x640.jpg"
        return None
    if isinstance(value, list):
        urls = [
            item.get("url")
            for item in value
            if isinstance(item, dict) and isinstance(item.get("url"), str)
        ]
        # Spotify lists its images largest first; others do not, so pick by width.
        sized = [
            (item.get("width") or 0, item["url"])
            for item in value
            if isinstance(item, dict) and isinstance(item.get("url"), str)
        ]
        if sized:
            return max(sized, key=lambda pair: pair[0])[1]
        return urls[0] if urls else None
    if isinstance(value, dict):
        for key in ("large", "extralarge", "xl", "big", "cover_xl", "cover_big", "url"):
            found = _picture_url(source, value.get(key))
            if found:
                return found
        # Whatever else it holds, in a fixed order, so a provider that renames
        # its field still yields its picture.
        for key in sorted(value):
            found = _picture_url(source, value[key])
            if found:
                return found
    return None


def _artist_ids(resp: dict) -> tuple[str, ...]:
    ids = [
        _text(artist.get("id"))
        for artist in resp.get("artists") or []
        if isinstance(artist, dict)
    ]
    if main := _text(safe_get(resp, "artist", "id")):
        ids.append(main)
    return tuple(dict.fromkeys(value for value in ids if value))


def _track_artist_ids(item: dict) -> tuple[str, ...]:
    """The identifiers a recording states for its own artists, if it states any.

    The same shape the album answer uses (`artists`, and a single `artist`
    object), plus Qobuz's `performer` where it names one artist as an object
    rather than in a credit string. Nothing is derived from a name.
    """
    ids = list(_artist_ids(item))
    if performer := _text(safe_get(item, "performer", "id")):
        ids.append(performer)
    return tuple(dict.fromkeys(value for value in ids if value))


def _names(entries: object) -> list[str]:
    if not isinstance(entries, list):
        return []
    return [
        name
        for entry in entries
        if isinstance(entry, dict) and (name := plain_text(_text(entry.get("name"))))
    ]


def _placeholder(text: object) -> str | None:
    """Upstream's stand-in for a missing name is not a name."""
    return None if text in {None, "Unknown Artist", "Unknown Album"} else str(text)


def _text(value: object) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _year(year: str | int | None, release_date: str | None) -> int | None:
    if (found := _int(year)) is not None:
        return found
    if release_date:
        return _int(release_date.partition("-")[0])
    return None


def _coverage(
    albums: list[RemoteAlbum], failures: list[Failure], complete: bool
) -> Coverage:
    """What came back: nothing, some of it, or all of it."""
    if not albums and failures:
        return Coverage.FAILED
    if failures or not complete:
        return Coverage.PARTIAL
    return Coverage.COMPLETE


def _failed(source: str, kind: FailureKind, entity: object, resp: dict) -> Catalog:
    """A catalog that could not start."""
    detail = _text(resp.get("error")) or "the service did not answer"
    return Catalog(
        source=source,
        coverage=Coverage.FAILED,
        failures=(Failure(kind=kind, entity=str(entity), detail=detail),),
    )
