"""Navidrome through its documented OpenSubsonic API: read-only, always.

Every request is a ``GET /rest/<endpoint>.view`` with the token/salt login the
API documents (``u``, ``t`` = md5(password + salt), ``s``, ``v``, ``c``,
``f=json``). Nothing here writes: no annotations, no favourites, no playlist,
no rescan.

Navidrome answers a failed call with HTTP 200 and
``subsonic-response.status = "failed"``, so the envelope is checked on every
answer and its error code is classified: a failure is never an empty result.

The behaviour follows the Navidrome probe recorded in the MusicRadar project
(``docs/phase-0-findings.md`` there): token auth, an error code that must be
read from the envelope, and optional metadata that may be absent.
"""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from typing import Any

import aiohttp

lazy from ..client import new_session
lazy from .config import NavidromeConfig

logger = logging.getLogger("streamrip")

# Subsonic error codes, from the API reference. 40 to 50 are about the login,
# 70 a missing id, 20/30 a client or server too old for what was asked.
AUTH_ERROR_CODES = frozenset({40, 41, 42, 43, 50})
NOT_FOUND_ERROR_CODES = frozenset({70})
UNSUPPORTED_ERROR_CODES = frozenset({20, 30})

# getAlbumList2 and getArtists take at most this many at a time.
MAX_PAGE_SIZE = 500
# Pages of an album listing followed before it is called incomplete rather than
# continuing (each page is one request against the server).
MAX_PAGES = 100


class NavidromeError(Exception):
    """Navidrome was asked and did not answer with usable data."""


class NavidromeAuthError(NavidromeError):
    """The server refused the login."""


class NavidromeNotFoundError(NavidromeError):
    """The server does not have the item asked for."""


class NavidromeUnsupportedError(NavidromeError):
    """The server cannot do what was asked (an optional endpoint, usually)."""


class NavidromeResponseError(NavidromeError):
    """The answer was an error, or not an answer at all."""


@dataclass(slots=True)
class ServerInfo:
    """What the server says it is, and what it can do."""

    server_type: str | None = None
    server_version: str | None = None
    api_version: str | None = None
    open_subsonic: bool = False
    extensions: tuple[str, ...] = ()

    def capability(self, name: str) -> bool:
        """Whether the server lists an OpenSubsonic extension."""
        return name in self.extensions


@dataclass(slots=True)
class Artist:
    """An artist of the library."""

    id: str
    name: str
    album_count: int | None = None
    musicbrainz_id: str | None = None
    # The server's sort form of the name: the closest thing it has to an alias.
    sort_name: str | None = None


@dataclass(slots=True)
class Album:
    """An album of the library."""

    id: str
    name: str
    artist: str | None = None
    artist_id: str | None = None
    year: int | None = None
    release_date: str | None = None
    track_count: int | None = None
    duration_seconds: int | None = None
    compilation: bool = False
    musicbrainz_id: str | None = None
    # Every artist the album is credited to, ids only: the same album is filed
    # under each of them.
    artist_ids: tuple[str, ...] = ()
    # "Album", "Single", "EP", "Compilation", ... as the server classifies it.
    release_types: tuple[str, ...] = ()
    # The edition's own name ("Deluxe Edition"), when it has one.
    version: str | None = None


@dataclass(slots=True)
class Track:
    """A track of the library. Duration is whole seconds on this API."""

    id: str
    title: str
    artist: str | None = None
    album: str | None = None
    album_id: str | None = None
    disc_number: int | None = None
    track_number: int | None = None
    duration_ms: int | None = None
    isrc: tuple[str, ...] = ()
    musicbrainz_id: str | None = None
    # The track's credited artists and album artists, names only: the raw
    # entries carry ids and image references nobody here needs.
    artists: tuple[str, ...] = ()
    album_artists: tuple[str, ...] = ()


@dataclass(slots=True)
class AlbumListing:
    """A paged album listing, and whether it reached the end of the library.

    ``complete`` is False when the page limit was reached or the server
    repeated a page: an incomplete listing, never an empty library.
    """

    albums: list[Album]
    complete: bool


class NavidromeClient:
    """A read-only OpenSubsonic client for one server.

    Used as ``async with NavidromeClient(config) as client:``; a session passed
    in is the caller's to close, one made here is closed here.
    """

    def __init__(
        self,
        config: NavidromeConfig,
        *,
        session: aiohttp.ClientSession | None = None,
    ):
        self.config = config
        self._session = session
        self._own = session is None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.close()

    async def close(self):
        """Close the session, if this client made it."""
        if self._own and self._session is not None:
            await self._session.close()
            self._session = None

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or (self._own and self._session.closed):
            self._own = True
            # streamrip's own session: it says streamrip, checks certificates
            # against certifi's bundle and honours proxy variables.
            self._session = new_session()
        return self._session

    # -- transport ---------------------------------------------------------

    def _auth_params(self) -> dict[str, str]:
        """The login parameters of one request: a fresh salt and its token."""
        salt = secrets.token_hex(8)
        # The Subsonic API defines the token as md5(password + salt): it is
        # the protocol's, not a hash anything is stored by.
        token = hashlib.md5((self.config.password + salt).encode()).hexdigest()
        return {
            "u": self.config.username,
            "t": token,
            "s": salt,
            "v": self.config.api_version,
            "c": self.config.client,
            "f": "json",
        }

    async def _call(self, endpoint: str, **params: Any) -> dict[str, Any]:
        """One read-only request, its envelope validated; the body it carries.

        The query string is never part of a message: it holds the token and the
        salt, and an error is what people paste into a bug report.
        """
        query = self._auth_params()
        query.update(
            {key: str(value) for key, value in params.items() if value is not None}
        )
        session = await self._ensure_session()
        url = f"{self.config.url}/rest/{endpoint}.view"
        timeout = aiohttp.ClientTimeout(total=self.config.timeout)
        try:
            async with session.get(url, params=query, timeout=timeout) as resp:
                if resp.status != 200:
                    raise _status_error(endpoint, resp.status)
                try:
                    payload = await resp.json(content_type=None)
                except ValueError:
                    raise NavidromeResponseError(
                        f"Navidrome's answer to {endpoint} was not JSON."
                    ) from None
        except TimeoutError:
            raise NavidromeResponseError(
                f"Navidrome did not answer {endpoint} within {self.config.timeout:g} s."
            ) from None
        except aiohttp.ClientError as e:
            raise NavidromeResponseError(
                f"Navidrome could not be reached for {endpoint}: {type(e).__name__}."
            ) from e

        body = payload.get("subsonic-response") if isinstance(payload, dict) else None
        if not isinstance(body, dict):
            raise NavidromeResponseError(
                f"Navidrome's answer to {endpoint} has no subsonic-response."
            )
        if body.get("status") != "ok":
            raise _envelope_error(endpoint, body)
        return body

    # -- server ------------------------------------------------------------

    async def ping(self) -> dict[str, Any]:
        """The server's hello: its type, version and API version."""
        body = await self._call("ping")
        logger.debug("Navidrome ping: type=%s", body.get("type"))
        return body

    async def extensions(self) -> tuple[str, ...]:
        """The OpenSubsonic extensions the server lists.

        Servers that predate the endpoint, or that answer with an error, have
        none: an empty tuple, not a failure.
        """
        try:
            body = await self._call("getOpenSubsonicExtensions")
        except NavidromeUnsupportedError, NavidromeNotFoundError:
            return ()
        found = body.get("openSubsonicExtensions") or []
        return tuple(
            str(item["name"])
            for item in found
            if isinstance(item, dict) and item.get("name")
        )

    async def server_info(self) -> ServerInfo:
        """What the server is and what it can do. Raises if it does not answer."""
        ping = await self.ping()
        return ServerInfo(
            server_type=_text(ping.get("type")),
            server_version=_text(ping.get("serverVersion")),
            api_version=_text(ping.get("version")),
            open_subsonic=bool(ping.get("openSubsonic")),
            extensions=await self.extensions(),
        )

    # -- library -----------------------------------------------------------

    async def artists(self) -> list[Artist]:
        """Every artist of the library, from the whole index.

        ``getArtists`` returns the index in one answer and offers no paging, so
        this is one request however large the library is.
        """
        body = await self._call("getArtists")
        indexes = (body.get("artists") or {}).get("index") or []
        return [
            _artist(item)
            for index in indexes
            for item in index.get("artist") or []
            if isinstance(item, dict)
        ]

    async def artist(self, artist_id: str) -> tuple[Artist, list[Album]]:
        """One artist and the albums the library files under them."""
        body = await self._call("getArtist", id=artist_id)
        raw = body.get("artist") or {}
        return _artist(raw), [_album(item) for item in raw.get("album") or []]

    async def album(self, album_id: str) -> tuple[Album, list[Track]]:
        """One album and its tracks, in disc and track order as the server lists them."""
        body = await self._call("getAlbum", id=album_id)
        raw = body.get("album") or {}
        return _album(raw), [_track(item) for item in raw.get("song") or []]

    async def albums(
        self,
        *,
        page_size: int = MAX_PAGE_SIZE,
        max_pages: int = MAX_PAGES,
        list_type: str = "alphabeticalByName",
    ) -> AlbumListing:
        """The library's albums, one ``getAlbumList2`` page at a time.

        Stops at the first page shorter than asked for, which is the last one.
        A page limit reached, or a page the server repeats without progress,
        gives an incomplete listing rather than a shorter library.
        """
        size = max(1, min(page_size, MAX_PAGE_SIZE))
        albums: list[Album] = []
        seen: set[str] = set()
        for page in range(max_pages):
            body = await self._call(
                "getAlbumList2", type=list_type, size=size, offset=page * size
            )
            batch = (body.get("albumList2") or {}).get("album") or []
            ids = {
                str(item.get("id") or "") for item in batch if isinstance(item, dict)
            }
            if batch and page > 0 and ids <= seen:
                logger.warning(
                    "Navidrome repeated a page of its album listing at offset %s: "
                    "the listing stops here, incomplete",
                    page * size,
                )
                return AlbumListing(albums, complete=False)
            albums.extend(_album(item) for item in batch)
            seen |= ids
            if len(batch) < size:
                return AlbumListing(albums, complete=True)
        logger.warning(
            "Navidrome listed %s albums, the most this run reads: the listing is "
            "incomplete",
            len(albums),
        )
        return AlbumListing(albums, complete=False)

    async def search(
        self,
        query: str,
        *,
        artists: int = 0,
        albums: int = 0,
        songs: int = 0,
        artist_offset: int = 0,
        album_offset: int = 0,
        song_offset: int = 0,
    ) -> dict[str, list[dict[str, Any]]]:
        """``search3``: the raw artist, album and song entries it found.

        Navidrome matches loosely and lists pseudo-artists of collaborations
        first, so nothing here picks a winner: choosing one is the caller's.
        """
        body = await self._call(
            "search3",
            query=query,
            artistCount=artists,
            artistOffset=artist_offset,
            albumCount=albums,
            albumOffset=album_offset,
            songCount=songs,
            songOffset=song_offset,
        )
        found = body.get("searchResult3") or {}
        return {
            kind: [item for item in found.get(kind) or [] if isinstance(item, dict)]
            for kind in ("artist", "album", "song")
        }

    async def starred(self) -> dict[str, list[dict[str, Any]]]:
        """``getStarred2``: the starred artists, albums and songs, raw.

        A server too old for the endpoint raises NavidromeUnsupportedError: a
        library with no starred items is an empty answer, and this is not that.
        """
        body = await self._call("getStarred2")
        found = body.get("starred2") or {}
        return {
            kind: [item for item in found.get(kind) or [] if isinstance(item, dict)]
            for kind in ("artist", "album", "song")
        }


def _status_error(endpoint: str, status: int) -> NavidromeError:
    """The exception an HTTP status means.

    Navidrome's own errors arrive inside a 200, so a status here is the proxy,
    the port or the address, not the API.
    """
    if status in {401, 403}:
        return NavidromeAuthError(f"Navidrome refused {endpoint} with HTTP {status}.")
    if status == 404:
        return NavidromeNotFoundError(
            f"Navidrome has no {endpoint} (HTTP 404): a server too old for it, or "
            "a wrong address."
        )
    return NavidromeResponseError(f"Navidrome answered HTTP {status} for {endpoint}.")


def _envelope_error(endpoint: str, body: dict[str, Any]) -> NavidromeError:
    """The exception a failed envelope means, by its Subsonic error code."""
    error = body.get("error") or {}
    code = error.get("code")
    message = error.get("message")
    detail = f"Subsonic error {code}" if code is not None else "an error"
    if message:
        detail = f"{detail}: {message}"
    said = f"Navidrome refused {endpoint} with {detail}."
    if code in AUTH_ERROR_CODES:
        return NavidromeAuthError(said)
    if code in NOT_FOUND_ERROR_CODES:
        return NavidromeNotFoundError(said)
    if code in UNSUPPORTED_ERROR_CODES:
        return NavidromeUnsupportedError(said)
    return NavidromeResponseError(said)


# -- the API's entries, as this module's own shapes ------------------------


def _text(value: Any) -> str | None:
    """An optional string: absent and empty are the same, and neither is "0"."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _int(value: Any) -> int | None:
    """An optional integer, as the API sends them (numbers or their text)."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def parse_artist(item: dict[str, Any]) -> Artist:
    """The Artist an entry describes, for the endpoints that hand entries back
    raw: ``getStarred2`` and ``search3``."""
    return _artist(item)


def _credits(entries: Any, key: str) -> tuple[str, ...]:
    """The ids or names of a credit list, in the order the server gave them."""
    if not isinstance(entries, list):
        return ()
    found: list[str] = []
    for entry in entries:
        if (
            isinstance(entry, dict)
            and (value := _text(entry.get(key)))
            and value not in found
        ):
            found.append(value)
    return tuple(found)


def _release_date(item: dict[str, Any]) -> str | None:
    """The album's release date as YYYY, YYYY-MM or YYYY-MM-DD, when it says."""
    date = item.get("releaseDate")
    if not isinstance(date, dict) or not date:
        return None
    year, month, day = (_int(date.get(k)) for k in ("year", "month", "day"))
    if not year:
        return None
    if month and day:
        return f"{year:04d}-{month:02d}-{day:02d}"
    if month:
        return f"{year:04d}-{month:02d}"
    return f"{year:04d}"


def _artist(item: dict[str, Any]) -> Artist:
    return Artist(
        id=str(item.get("id") or ""),
        name=str(item.get("name") or ""),
        album_count=_int(item.get("albumCount")),
        musicbrainz_id=_text(item.get("musicBrainzId")),
        sort_name=_text(item.get("sortName")),
    )


def _album(item: dict[str, Any]) -> Album:
    release_date = _release_date(item)
    year = _int(item.get("year"))
    if year is None and release_date:
        year = _int(release_date.partition("-")[0])
    return Album(
        id=str(item.get("id") or ""),
        name=str(item.get("name") or ""),
        artist=_text(item.get("displayArtist")) or _text(item.get("artist")),
        artist_id=_text(item.get("artistId")),
        year=year,
        release_date=release_date,
        track_count=_int(item.get("songCount")),
        duration_seconds=_int(item.get("duration")),
        compilation=bool(item.get("isCompilation")),
        musicbrainz_id=_text(item.get("musicBrainzId")),
        artist_ids=_credits(item, "id"),
        release_types=tuple(
            str(value) for value in item.get("releaseTypes") or () if value
        ),
        version=_text(item.get("version")),
    )


def _track(item: dict[str, Any]) -> Track:
    isrc = item.get("isrc") or ()
    if isinstance(isrc, str):
        isrc = (isrc,)
    seconds = _int(item.get("duration"))
    return Track(
        id=str(item.get("id") or ""),
        title=str(item.get("title") or ""),
        artist=_text(item.get("displayArtist")) or _text(item.get("artist")),
        album=_text(item.get("album")),
        album_id=_text(item.get("albumId")),
        disc_number=_int(item.get("discNumber")),
        track_number=_int(item.get("track")),
        duration_ms=seconds * 1000 if seconds is not None else None,
        isrc=tuple(str(value) for value in isrc if value),
        musicbrainz_id=_text(item.get("musicBrainzId")),
        artists=_credits(item.get("artists"), "name"),
        album_artists=_credits(item.get("albumArtists"), "name"),
    )
