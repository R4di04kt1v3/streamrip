"""The library, artist by artist: what Navidrome holds, and how completely.

The traversal is the API's own order of operations, not a copy of the library:

    getArtists            every artist, one request, no paging
    getArtist             one artist and the releases filed under them
    getAlbum              one release and its whole track list

That is enough for an inventory: `getArtist` files a release under every artist
it is credited to (a collaboration is one release seen twice, a compilation is
filed under "Various Artists"), so a full pass reads every release without
listing the library a second time. **Known gap**: a release whose artist id
resolves to no artist at all is in no artist's list, so this traversal does not
see it. `getAlbumList2` would, at the cost of a whole second traversal; that
belongs to the phase that needs it, and for now `docs/navidrome.md` says so.

Requests are deduplicated by Navidrome id within one run: a release credited to
three artists is read once, and an artist listed twice is read once. Artists are
read one at a time, and the releases of one artist a few at a time
(`ALBUM_CONCURRENCY`): a bounded number of requests in flight, and progress that
a large library can still show.
"""

import asyncio
import logging
import unicodedata
from dataclasses import dataclass, field

from . import api
from .models import (
    AlbumRecord,
    ArtistRecord,
    ArtistRef,
    Coverage,
    Failure,
    FailureKind,
    Inventory,
    LibraryCoverage,
    Lookup,
    LookupStatus,
    Mode,
    TrackRecord,
)

logger = logging.getLogger("streamrip")

# Releases of one artist read at a time. Bounded on purpose: an unbounded
# gather over a discography is a burst the server did not ask for.
ALBUM_CONCURRENCY = 4
# Search results a name lookup looks at before calling the name unresolved.
LOOKUP_CANDIDATES = 20
# Releases of the album index fetched at a time when it lists ones no artist
# files: the same bound, applied to a list that is the whole library's size.
CROSS_CHECK_BATCH = 50


@dataclass(slots=True)
class _Shelf:
    """What one inventory run has already read, and what it could not read."""

    semaphore: asyncio.Semaphore
    albums: dict[str, AlbumRecord] = field(default_factory=dict)
    artists: dict[str, ArtistRecord] = field(default_factory=dict)
    failures: list[Failure] = field(default_factory=list)


# -- the three inventory modes ---------------------------------------------


async def all_artists(
    client: api.NavidromeClient,
    *,
    album_concurrency: int = ALBUM_CONCURRENCY,
    verify_albums: bool = True,
) -> Inventory:
    """Every artist of the library, each with their releases and tracks.

    `getArtist` only lists releases filed under an artist, so on its own it
    cannot tell a release that is absent from one that is filed under nobody.
    With verify_albums, the album index (`getAlbumList2`) is read as well, and
    only the releases it lists that no artist filed are fetched: the index is
    ids and album-level metadata, so nothing is read twice, and the inventory
    can then say `VERIFIED` — an absence that may be believed.
    """
    shelf = _shelf(album_concurrency)
    try:
        listed = await client.artists()
    except api.NavidromeError as e:
        return _failed(Mode.ALL, FailureKind.LIBRARY, "getArtists", e)

    records: list[ArtistRecord] = []
    for artist in listed:
        record = await _artist_record(client, shelf, artist)
        if record is not None:
            records.append(record)

    orphans: list[AlbumRecord] = []
    coverage = LibraryCoverage.ARTIST_ASSOCIATIONS
    notes: list[str] = []
    if verify_albums:
        orphans, coverage = await _cross_check(client, shelf)
        if orphans:
            notes.append(
                f"{len(orphans)} release(s) of the library are filed under no "
                "artist and were read from the album index"
            )
    return _inventory(
        Mode.ALL,
        records,
        shelf,
        notes=tuple(notes),
        requested=len(listed),
        orphan_albums=tuple(orphans),
        library_coverage=coverage,
    )


async def _cross_check(
    client: api.NavidromeClient, shelf: _Shelf
) -> tuple[list[AlbumRecord], LibraryCoverage]:
    """Read the album index, and fetch what no artist filed.

    Returns the releases no artist lists and how much of the library this
    establishes. A release already read under an artist costs nothing here: the
    index gives its id, the shelf has its record.
    """
    try:
        listing = await client.albums()
    except api.NavidromeError as e:
        shelf.failures.append(_failure(FailureKind.LIBRARY, "getAlbumList2", e))
        return [], LibraryCoverage.INCOMPLETE

    unseen = [
        album.id
        for album in listing.albums
        if album.id and album.id not in shelf.albums
    ]
    failed_before = len(shelf.failures)
    orphans: list[AlbumRecord] = []
    for batch in _batches(unseen, CROSS_CHECK_BATCH):
        records = await asyncio.gather(
            *(_album_record(client, shelf, album_id) for album_id in batch)
        )
        orphans.extend(record for record in records if record is not None)

    complete = listing.complete and len(shelf.failures) == failed_before
    if not listing.complete:
        logger.debug("Navidrome album index was truncated: coverage unverified")
    return orphans, (
        LibraryCoverage.VERIFIED if complete else LibraryCoverage.INCOMPLETE
    )


async def starred_artists(
    client: api.NavidromeClient, *, album_concurrency: int = ALBUM_CONCURRENCY
) -> Inventory:
    """The artists starred in Navidrome.

    Only artists. A starred album or track says nothing about its artist, so
    the two are counted in a note and never turned into artist entries. A
    server without the endpoint fails the inventory instead of answering with
    an empty one: no stars and no starred-artist support are different things.
    """
    try:
        found = await client.starred()
    except api.NavidromeUnsupportedError as e:
        return _failed(Mode.STARRED, FailureKind.UNSUPPORTED, "getStarred2", e)
    except api.NavidromeError as e:
        return _failed(Mode.STARRED, FailureKind.LIBRARY, "getStarred2", e)

    starred = [api.parse_artist(item) for item in found["artist"]]
    notes = []
    albums, songs = len(found["album"]), len(found["song"])
    if albums or songs:
        notes.append(
            f"{albums} starred album(s) and {songs} starred track(s) are not "
            "counted as starred artists"
        )
    shelf = _shelf(album_concurrency)
    records: list[ArtistRecord] = []
    for artist in starred:
        record = await _artist_record(client, shelf, artist, starred=True)
        if record is not None:
            records.append(record)
    return _inventory(
        Mode.STARRED, records, shelf, notes=tuple(notes), requested=len(starred)
    )


async def manual_artists(
    client: api.NavidromeClient,
    *,
    ids: tuple[str, ...] = (),
    names: tuple[str, ...] = (),
    album_concurrency: int = ALBUM_CONCURRENCY,
) -> Inventory:
    """Artists asked for by id or by name, one lookup per request.

    An id is preferred evidence and is used first. A name is matched exactly
    after case, width and spacing (``_name_key``): never by position in a
    search result, and never fuzzy. Several exact matches, or several plausible
    search results, stay several candidates and no artist is chosen. An artist
    the library does not have is a recorded outcome of its own, not a failure.
    """
    shelf = _shelf(album_concurrency)
    records: list[ArtistRecord] = []
    lookups: list[Lookup] = []
    index: list[api.Artist] | None = None

    if names:
        try:
            index = await client.artists()
        except api.NavidromeError as e:
            # Not fatal: a search can still find the names. It is recorded so
            # an unresolved name is not mistaken for an absent artist.
            shelf.failures.append(_failure(FailureKind.LIBRARY, "getArtists", e))

    for artist_id in ids:
        record, lookup = await _by_id(client, shelf, artist_id)
        lookups.append(lookup)
        if record is not None:
            records.append(record)

    for name in names:
        record, lookup = await _by_name(client, shelf, name, index)
        lookups.append(lookup)
        if record is not None:
            records.append(record)

    return _inventory(
        Mode.ARTISTS,
        records,
        shelf,
        lookups=tuple(lookups),
        requested=len(ids) + len(names),
    )


# -- one artist, one release ------------------------------------------------


async def _artist_record(
    client: api.NavidromeClient,
    shelf: _Shelf,
    artist: api.Artist,
    *,
    starred: bool = False,
    detailed: tuple[api.Artist, list[api.Album]] | None = None,
) -> ArtistRecord | None:
    """One artist with the releases filed under them; None if they could not be read."""
    known = shelf.artists.get(artist.id)
    if known is not None:
        if starred and not known.starred:
            known = _as_starred(known)
            shelf.artists[known.id] = known
        return known
    if detailed is None:
        try:
            detailed = await client.artist(artist.id)
        except api.NavidromeError as e:
            shelf.failures.append(_failure(FailureKind.ARTIST, artist.id, e))
            return None
    read, albums = detailed
    # One release, one read: the same album id under two artists is one album.
    album_ids = list(dict.fromkeys(album.id for album in albums if album.id))
    tracks = await asyncio.gather(*(_album_record(client, shelf, i) for i in album_ids))
    record = ArtistRecord(
        id=read.id or artist.id,
        name=read.name or artist.name,
        sort_name=read.sort_name or artist.sort_name,
        musicbrainz_id=read.musicbrainz_id or artist.musicbrainz_id,
        album_count=(
            read.album_count if read.album_count is not None else artist.album_count
        ),
        starred=starred,
        albums=tuple(album for album in tracks if album is not None),
    )
    shelf.artists[record.id] = record
    return record


async def _album_record(
    client: api.NavidromeClient, shelf: _Shelf, album_id: str
) -> AlbumRecord | None:
    """One release with its whole track list; None if it could not be read.

    The semaphore is taken *after* the cache check and the check repeated once
    it is held: a queue of artists waiting on the same release must not each
    fetch it as they come through.
    """
    if (known := shelf.albums.get(album_id)) is not None:
        return known
    async with shelf.semaphore:
        if (known := shelf.albums.get(album_id)) is not None:
            return known
        try:
            album, tracks = await client.album(album_id)
        except api.NavidromeError as e:
            shelf.failures.append(_failure(FailureKind.ALBUM, album_id, e))
            return None
        record = AlbumRecord(
            id=album.id or album_id,
            title=album.name,
            albumartist=album.artist,
            artist_ids=album.artist_ids
            or ((album.artist_id,) if album.artist_id else ()),
            year=album.year,
            release_date=album.release_date,
            release_types=album.release_types,
            version=album.version,
            compilation=album.compilation,
            musicbrainz_id=album.musicbrainz_id,
            track_count=album.track_count,
            duration_seconds=album.duration_seconds,
            tracks=tuple(_track_record(track) for track in tracks),
        )
        shelf.albums[record.id] = record
        return record


def _track_record(track: api.Track) -> TrackRecord:
    """One track, as the scanner will compare it."""
    return TrackRecord(
        id=track.id,
        title=track.title,
        # A server that credits one artist says it in `artist` alone.
        artists=track.artists or ((track.artist,) if track.artist else ()),
        album_artists=track.album_artists,
        album_id=track.album_id or "",
        disc_number=track.disc_number,
        track_number=track.track_number,
        duration_ms=track.duration_ms,
        isrc=track.isrc,
        musicbrainz_id=track.musicbrainz_id,
    )


# -- the two manual lookups ------------------------------------------------


async def _by_id(
    client: api.NavidromeClient, shelf: _Shelf, artist_id: str
) -> tuple[ArtistRecord | None, Lookup]:
    try:
        detailed = await client.artist(artist_id)
    except api.NavidromeNotFoundError:
        return None, Lookup(
            LookupStatus.ABSENT,
            artist_id=artist_id,
            detail="the library has no artist with this id",
        )
    except api.NavidromeError as e:
        shelf.failures.append(_failure(FailureKind.ARTIST, artist_id, e))
        return None, Lookup(LookupStatus.FAILED, artist_id=artist_id, detail=str(e))
    record = await _artist_record(client, shelf, detailed[0], detailed=detailed)
    if record is None:
        return None, Lookup(
            LookupStatus.FAILED,
            artist_id=artist_id,
            detail="the artist could not be read",
        )
    return record, Lookup(
        LookupStatus.FOUND,
        artist_id=artist_id,
        candidates=(_ref(record),),
        detail="by id",
    )


async def _by_name(
    client: api.NavidromeClient,
    shelf: _Shelf,
    name: str,
    index: list[api.Artist] | None,
) -> tuple[ArtistRecord | None, Lookup]:
    key = name_key(name)
    exact = [artist for artist in index or () if name_key(artist.name) == key]
    searched: list[api.Artist] = []

    if not exact:
        try:
            found = await client.search(name, artists=LOOKUP_CANDIDATES)
        except api.NavidromeError as e:
            shelf.failures.append(_failure(FailureKind.LIBRARY, f"search3 {name}", e))
            return None, Lookup(LookupStatus.FAILED, query=name, detail=str(e))
        searched = [api.parse_artist(item) for item in found["artist"]]
        exact = [artist for artist in searched if name_key(artist.name) == key]

    if not exact:
        if searched:
            return None, Lookup(
                LookupStatus.AMBIGUOUS,
                query=name,
                candidates=tuple(_ref(artist) for artist in searched),
                detail=(
                    f"no exact name match; the search found {len(searched)} "
                    "artist(s), none of them that name"
                ),
            )
        if index is None:
            return None, Lookup(
                LookupStatus.FAILED,
                query=name,
                detail="the artist index could not be read, so this artist's "
                "absence cannot be confirmed",
            )
        return None, Lookup(
            LookupStatus.ABSENT,
            query=name,
            detail="the library has no artist of this name",
        )

    if len(exact) > 1:
        return None, Lookup(
            LookupStatus.AMBIGUOUS,
            query=name,
            candidates=tuple(_ref(artist) for artist in exact),
            detail=f"{len(exact)} artists of this name; none was chosen",
        )

    record = await _artist_record(client, shelf, exact[0])
    if record is None:
        return None, Lookup(
            LookupStatus.FAILED,
            query=name,
            candidates=(_ref(exact[0]),),
            detail="the artist could not be read",
        )
    return record, Lookup(
        LookupStatus.FOUND,
        query=name,
        candidates=(_ref(record),),
        detail="by name",
    )


def name_key(text: str) -> str:
    """A name for exact comparison: case, width and spacing only.

    Not the matcher's normalization, which comes later: nothing is
    transliterated, no punctuation is dropped and no qualifier is removed. Two
    spellings of one name stay two names here unless they differ only in case,
    width or whitespace.
    """
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


# -- the result ------------------------------------------------------------


def _batches(items: list[str], size: int) -> list[list[str]]:
    """`items` in lists of at most `size`: a gather is bounded per batch."""
    return [items[start : start + size] for start in range(0, len(items), size)]


def _shelf(album_concurrency: int) -> _Shelf:
    return _Shelf(semaphore=asyncio.Semaphore(max(1, album_concurrency)))


def _ref(artist: ArtistRecord | api.Artist) -> ArtistRef:
    return ArtistRef(id=artist.id, name=artist.name, album_count=artist.album_count)


def _as_starred(artist: ArtistRecord) -> ArtistRecord:
    """The same record, marked starred (the records are frozen)."""
    return ArtistRecord(
        id=artist.id,
        name=artist.name,
        sort_name=artist.sort_name,
        musicbrainz_id=artist.musicbrainz_id,
        album_count=artist.album_count,
        starred=True,
        albums=artist.albums,
    )


def _failure(kind: FailureKind, entity: str, error: Exception) -> Failure:
    """A failure that names the entity, never a URL or a credential."""
    return Failure(kind=kind, entity=entity, detail=str(error))


def _failed(mode: Mode, kind: FailureKind, entity: str, error: Exception) -> Inventory:
    """An inventory that could not start: nothing read, and why."""
    return Inventory(
        mode=mode,
        coverage=Coverage.FAILED,
        failures=(_failure(kind, entity, error),),
    )


def _inventory(
    mode: Mode,
    records: list[ArtistRecord],
    shelf: _Shelf,
    *,
    lookups: tuple[Lookup, ...] = (),
    notes: tuple[str, ...] = (),
    requested: int | None = None,
    orphan_albums: tuple[AlbumRecord, ...] = (),
    library_coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS,
) -> Inventory:
    """The inventory, with its coverage worked out from what came back."""
    unresolved = any(lookup.status is LookupStatus.FAILED for lookup in lookups)
    if not records and (shelf.failures or unresolved):
        coverage = Coverage.FAILED
    elif shelf.failures or unresolved:
        coverage = Coverage.PARTIAL
    else:
        coverage = Coverage.COMPLETE
    if coverage is not Coverage.COMPLETE:
        logger.debug(
            "Navidrome inventory %s: %s artists, %s failures",
            mode.value,
            len(records),
            len(shelf.failures),
        )
    return Inventory(
        mode=mode,
        coverage=coverage,
        artists=tuple(records),
        failures=tuple(shelf.failures),
        lookups=lookups,
        notes=notes,
        requested=requested,
        orphan_albums=orphan_albums,
        library_coverage=library_coverage,
    )
