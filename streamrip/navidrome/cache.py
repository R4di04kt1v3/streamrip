"""The provider metadata cache: a disposable sqlite file of normalized records.

It exists because a comparison costs provider requests, and the same artist is
compared again tomorrow: a Qobuz album comparison is one request per release plus
one per track, and none of that changes between two runs of a scan.

What is stored is the *normalized* record, never a provider response: ids,
titles, names, numbers, durations, ISRC, UPC, availability flags. No credentials,
no tokens, no signed URLs, no raw payloads — so the file can be deleted at any
moment without losing anything but time.

The cache holds metadata, never verdicts: comparisons are recomputed from it on
every run, so a change in the library or in the comparison rules shows up at
once (see `scan.py`).

Everything is versioned and disposable:

* ``meta.schema_version`` is checked at open; a file written by another schema is
  emptied, not migrated. It is a cache.
* A file sqlite cannot read is moved aside (``cache.sqlite3.corrupt``) and a new
  one started, with a warning.
* Expiry is per entity kind: the artist index ages fastest, track metadata
  slowest. An expired record is a miss — never "fresh enough".
"""

import json
import logging
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
lazy from collections.abc import Callable

lazy from .config import CacheConfig

logger = logging.getLogger("streamrip")

SCHEMA_VERSION = 1
CACHE_DIR = "navidrome"
CACHE_NAME = "cache.sqlite3"

#: The entity kinds the cache knows, and the table they share.
ARTIST = "artist"
ALBUM = "album"
TRACK = "track"
#: Which service artist a name resolves to. Kept apart from the discography: a
#: name resolution is one decision, and re-asking for it once per artist is
#: exactly the cost a warm scan should not pay.
IDENTITY = "identity"
ENTITIES = (ARTIST, ALBUM, TRACK, IDENTITY)

_HOUR = 3600.0


class CacheError(Exception):
    """A cache that cannot be used. Never fatal: the scan goes on without it."""


#: The sqlite errors that mean a file is no longer a database. Anything else —
#: a lock held by another run, a full disk, a file that cannot be opened — is a
#: cache that is unavailable *now*, not one that has to be thrown away.
_UNUSABLE = frozenset(
    {sqlite3.SQLITE_CORRUPT, getattr(sqlite3, "SQLITE_NOTADB", sqlite3.SQLITE_CORRUPT)}
)


def _unusable(error: sqlite3.Error) -> bool:
    """Whether a cache file is corrupt, rather than merely busy for the moment."""
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None:
        return code in _UNUSABLE
    text = str(error).casefold()
    return "malformed" in text or "not a database" in text


@dataclass(slots=True)
class CacheStats:
    """What one run got out of the cache, and what it cost."""

    hits: int = 0
    misses: int = 0
    writes: int = 0
    errors: int = 0

    @property
    def total(self) -> int:
        return self.hits + self.misses

    @property
    def hit_rate(self) -> float:
        return self.hits / self.total if self.total else 0.0

    def as_dict(self) -> dict:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "writes": self.writes,
            "errors": self.errors,
            "hit_rate": round(self.hit_rate, 4),
        }


def cache_path(directory: Path) -> Path:
    """Where the cache of this configuration directory lives."""
    return Path(directory) / CACHE_DIR / CACHE_NAME


@dataclass(slots=True)
class Cache:
    """Provider metadata, by provider, scope and entity, with per-kind expiry.

    ``scope`` names the catalog context the record was read in — a hash of the
    account's own identifier, so two accounts' availability and catalog never
    mix. It is computed by `catalog.scope_for`, never stored raw.
    """

    path: Path
    artist_ttl: float = 24 * _HOUR
    album_ttl: float = 168 * _HOUR
    track_ttl: float = 720 * _HOUR
    now: Callable[[], float] = time.time
    stats: CacheStats = field(default_factory=CacheStats)
    _connection: sqlite3.Connection | None = field(default=None, repr=False)
    #: The thread that opened the connection. sqlite connections belong to the
    #: thread that made them, so whoever opens one here must close it here.
    _owner: int | None = field(default=None, repr=False)

    @classmethod
    def from_config(cls, directory: Path, config: CacheConfig, **kwargs) -> Cache:
        """A cache beside the configuration, with the configured lifetimes."""
        return cls(
            path=cache_path(directory),
            artist_ttl=config.artist_ttl_hours * _HOUR,
            album_ttl=config.album_ttl_hours * _HOUR,
            track_ttl=config.track_ttl_hours * _HOUR,
            **kwargs,
        )

    # -- lifecycle ---------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        if self._connection is not None:
            return self._connection
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            self._prepare(connection)
        except sqlite3.DatabaseError as e:
            with closing(connection):  # nothing is used from a connection that failed
                pass
            if not _unusable(e):
                # A cache another run holds open answers "database is locked",
                # which is not corruption. Moving the file aside then — as this
                # used to, since `OperationalError` is a `DatabaseError` — left
                # a scan writing to a renamed file and emptied a live cache.
                raise
            self.stats.errors += 1
            logger.warning(
                "cache at %s is unreadable (%s): starting a new one", self.path, e
            )
            connection = self._replace()
        self._connection = connection
        self._owner = threading.get_ident()
        return connection

    def _replace(self) -> sqlite3.Connection:
        """Move an unusable file aside and start a fresh cache."""
        aside = self.path.with_name(f"{self.path.name}.corrupt")
        try:
            if aside.exists():
                aside.unlink()
            self.path.replace(aside)
        except OSError as e:  # nothing to move, or nowhere to move it
            logger.debug("could not move the cache aside: %s", e)
        try:
            self.path.unlink(missing_ok=True)
        except OSError as e:
            raise CacheError(f"cannot replace {self.path}: {e}") from e
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        self._prepare(connection)
        return connection

    def _prepare(self, connection: sqlite3.Connection) -> None:
        """Create the schema, or empty a file from another version of it."""
        with closing(connection.cursor()) as cursor, connection:
            cursor.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            version = cursor.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'"
            ).fetchone()
            if version is not None and int(version[0]) != SCHEMA_VERSION:
                # A cache is disposable: an older or newer schema is emptied, not
                # migrated, and nothing else on disk is touched.
                cursor.execute("DROP TABLE IF EXISTS records")
                cursor.execute("DELETE FROM meta")
                version = None
            cursor.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                " kind TEXT NOT NULL, scope TEXT NOT NULL, source TEXT NOT NULL,"
                " entity_id TEXT NOT NULL, fetched_at REAL NOT NULL,"
                " payload TEXT NOT NULL,"
                " PRIMARY KEY (kind, scope, source, entity_id))"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS records_by_kind"
                " ON records (kind, scope, source)"
            )
            if version is None:
                cursor.execute(
                    "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )

    @property
    def owner(self) -> int | None:
        """The thread that opened the connection, or None while there is none."""
        return self._owner

    def close(self) -> None:
        """Close the connection, on the thread that opened it.

        A sqlite connection may only be used, closed included, by the thread
        that created it — and this one is created by whichever thread first
        reads or writes the cache. Closing it from another thread is a bug in
        the caller's ownership, not a cache failure, so it is said plainly
        instead of surfacing as sqlite's own message.
        """
        if self._connection is None:
            return
        here = threading.get_ident()
        if self._owner is not None and self._owner != here:
            raise CacheError(
                f"the cache at {self.path} was opened on thread {self._owner} and "
                f"is being closed on thread {here}: a sqlite connection belongs to "
                "the thread that opened it, so the same thread must do both"
            )
        self._connection.close()
        self._connection = None
        self._owner = None

    def __enter__(self) -> Cache:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    # -- records -----------------------------------------------------------

    def get(self, kind: str, scope: str, source: str, entity_id: str) -> dict | None:
        """The record, if it is there and still young enough; else None."""
        self._check_kind(kind)
        ttl = self._ttl(kind)
        try:
            with closing(self._connect().cursor()) as cursor:
                row = cursor.execute(
                    "SELECT fetched_at, payload FROM records"
                    " WHERE kind = ? AND scope = ? AND source = ? AND entity_id = ?",
                    (kind, scope, source, entity_id),
                ).fetchone()
        except sqlite3.DatabaseError as e:
            self.stats.errors += 1
            logger.debug("cache read failed: %s", e)
            self.stats.misses += 1
            return None
        if row is None or self.now() - row["fetched_at"] > ttl:
            self.stats.misses += 1
            return None
        try:
            payload = json.loads(row["payload"])
        except ValueError:
            self.stats.errors += 1
            self.stats.misses += 1
            return None
        if not isinstance(payload, dict):
            self.stats.errors += 1
            self.stats.misses += 1
            return None
        self.stats.hits += 1
        return payload

    def get_raw(
        self, kind: str, scope: str, source: str, entity_id: str
    ) -> dict | None:
        """A record whatever its age, uncounted; None when there is none.

        For the few records whose age is not the point — a mapping a person
        chose is theirs until they change it, not for a day.
        """
        self._check_kind(kind)
        try:
            with closing(self._connect().cursor()) as cursor:
                row = cursor.execute(
                    "SELECT payload FROM records"
                    " WHERE kind = ? AND scope = ? AND source = ? AND entity_id = ?",
                    (kind, scope, source, entity_id),
                ).fetchone()
        except sqlite3.DatabaseError as e:
            logger.debug("cache read failed: %s", e)
            return None
        if row is None:
            return None
        try:
            payload = json.loads(row["payload"])
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    def put(
        self, kind: str, scope: str, source: str, entity_id: str, payload: dict
    ) -> None:
        """Store one normalized record, replacing what was there."""
        self._check_kind(kind)
        try:
            with closing(self._connect().cursor()) as cursor, self._connect():
                cursor.execute(
                    "INSERT OR REPLACE INTO records"
                    " (kind, scope, source, entity_id, fetched_at, payload)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        kind,
                        scope,
                        source,
                        entity_id,
                        self.now(),
                        json.dumps(payload, ensure_ascii=False),
                    ),
                )
            self.stats.writes += 1
        except (sqlite3.DatabaseError, CacheError) as e:
            self.stats.errors += 1
            logger.debug("cache write failed: %s", e)

    def _ttl(self, kind: str) -> float:
        return {
            ARTIST: self.artist_ttl,
            # An identity is as stable as a name, so it ages with the index: a
            # renamed artist is found again within the artist lifetime.
            IDENTITY: self.artist_ttl,
            ALBUM: self.album_ttl,
            TRACK: self.track_ttl,
        }[kind]

    @staticmethod
    def _check_kind(kind: str) -> None:
        if kind not in ENTITIES:
            raise ValueError(f"no cache entity {kind!r}; it is one of {ENTITIES}")

    # -- maintenance -------------------------------------------------------

    def counts(self) -> dict[str, int]:
        """How many records of each kind the cache holds, expired ones included."""
        counts = dict.fromkeys(ENTITIES, 0)
        try:
            with closing(self._connect().cursor()) as cursor:
                for row in cursor.execute(
                    "SELECT kind, COUNT(*) AS n FROM records GROUP BY kind"
                ):
                    counts[row["kind"]] = int(row["n"])
        except (sqlite3.DatabaseError, CacheError) as e:
            logger.debug("could not count the cache: %s", e)
        return counts

    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def clear(self, *, source: str | None = None) -> int:
        """Delete records — all of them, or one provider's. Returns how many."""
        try:
            with closing(self._connect().cursor()) as cursor, self._connect():
                if source is None:
                    row = cursor.execute("SELECT COUNT(*) FROM records").fetchone()
                    cursor.execute("DELETE FROM records")
                else:
                    row = cursor.execute(
                        "SELECT COUNT(*) FROM records WHERE source = ?", (source,)
                    ).fetchone()
                    cursor.execute("DELETE FROM records WHERE source = ?", (source,))
                return int(row[0])
        except (sqlite3.DatabaseError, CacheError) as e:
            raise CacheError(f"cannot clear the cache: {e}") from e

    def purge_expired(self) -> int:
        """Delete records that can no longer be used anyway."""
        deleted = 0
        try:
            with closing(self._connect().cursor()) as cursor, self._connect():
                for kind in ENTITIES:
                    cursor.execute(
                        "DELETE FROM records WHERE kind = ? AND fetched_at < ?",
                        (kind, self.now() - self._ttl(kind)),
                    )
                    deleted += cursor.rowcount
        except (sqlite3.DatabaseError, CacheError) as e:
            logger.debug("could not purge the cache: %s", e)
        return deleted
