"""The library as the rest of the feature needs it: small, typed records.

Every record keeps the server's own strings. Nothing here normalizes a title,
joins credited artists or decides that two releases are the same: that is the
matcher's work, later, and it needs the originals to do it.

Unavailable metadata is ``None``; a list the API gives no way to mark unknown is
an empty tuple. A real ``0``, ``""`` or ``False`` from the server stays as it
is, so "the server did not say" and "the server said none" stay different.
``AlbumRecord.upc`` and ``AlbumRecord.musicbrainz_release_group_id`` are always
``None``: this API does not carry them. They are here because the provider side
of a comparison will.
"""

from dataclasses import dataclass
from enum import StrEnum


class Mode(StrEnum):
    """What an inventory was asked for."""

    ALL = "all"
    STARRED = "starred"
    ARTISTS = "artists"


class Coverage(StrEnum):
    """How much of what was asked for actually came back.

    ``COMPLETE`` with no artists is an empty answer, not a failure: the server
    was asked, answered, and holds nothing. ``FAILED`` always has a failure
    saying what went wrong.
    """

    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"


class LibraryCoverage(StrEnum):
    """How far the inventory's view of the whole library can be trusted.

    An artist-based traversal only knows releases that are filed under an
    artist. ``VERIFIED`` means the album index was also read and every release
    it lists was accounted for, so an absence can be believed. Anything less and
    "not in the inventory" is not the same as "not in the library".
    """

    #: What getArtist lists under each artist: no claim beyond that.
    ARTIST_ASSOCIATIONS = "artist_associations"
    #: Cross-checked against the album index, with nothing left over.
    VERIFIED = "verified"
    #: A cross-check was attempted and did not complete.
    INCOMPLETE = "incomplete"


class LookupStatus(StrEnum):
    """How one manual artist lookup ended."""

    FOUND = "found"
    #: The server answered and has no such artist.
    ABSENT = "absent"
    #: Several artists could be the one meant: none was chosen.
    AMBIGUOUS = "ambiguous"
    #: The question could not be asked, or the answer was an error.
    FAILED = "failed"


class FailureKind(StrEnum):
    """What could not be read."""

    ARTIST = "artist"
    ALBUM = "album"
    TRACK = "track"
    LIBRARY = "library"
    #: An optional endpoint this server does not have.
    UNSUPPORTED = "unsupported"


@dataclass(slots=True, frozen=True)
class TrackRecord:
    """One track of the library."""

    id: str
    title: str
    artists: tuple[str, ...] = ()
    album_artists: tuple[str, ...] = ()
    album_id: str = ""
    disc_number: int | None = None
    track_number: int | None = None
    #: Whole seconds on this API, carried as milliseconds: a multiple of 1000.
    duration_ms: int | None = None
    isrc: tuple[str, ...] = ()
    musicbrainz_id: str | None = None


@dataclass(slots=True, frozen=True)
class AlbumRecord:
    """One release of the library, with its tracks."""

    id: str
    title: str
    albumartist: str | None = None
    #: Every artist the release is credited to, by id.
    artist_ids: tuple[str, ...] = ()
    year: int | None = None
    release_date: str | None = None
    release_types: tuple[str, ...] = ()
    #: The edition's own name ("Deluxe Edition"), when the server has one.
    version: str | None = None
    compilation: bool = False
    musicbrainz_id: str | None = None
    #: Not carried by this API; see the module docstring.
    upc: str | None = None
    musicbrainz_release_group_id: str | None = None
    tracks: tuple[TrackRecord, ...] = ()
    #: What the server said the album holds, when it said (it can differ from
    #: the tracks read: a partial read is a partial read).
    track_count: int | None = None
    duration_seconds: int | None = None

    @property
    def tracks_read(self) -> int:
        """How many tracks were actually retrieved."""
        return len(self.tracks)

    @property
    def tracks_incomplete(self) -> bool:
        """Whether the server claims more tracks than came back.

        True means the track list read is short of the album, so nothing may be
        concluded from it: not a missing track, not a complete one. Unknown when
        the server gave no count, so it stays False and ``track_count`` says so.
        """
        return self.track_count is not None and self.tracks_read < self.track_count

    @property
    def disc_count(self) -> int | None:
        """How many discs the tracks read are on; None when none says."""
        discs = {t.disc_number for t in self.tracks if t.disc_number is not None}
        return max(discs) if discs else None


@dataclass(slots=True, frozen=True)
class ArtistRecord:
    """One artist of the library, with the releases filed under them."""

    id: str
    name: str
    sort_name: str | None = None
    musicbrainz_id: str | None = None
    #: What the server said the artist has, not what was read.
    album_count: int | None = None
    starred: bool = False
    albums: tuple[AlbumRecord, ...] = ()


# -- a music service's catalog: the same shapes, namespaced by provider ----


@dataclass(slots=True, frozen=True)
class RemoteArtist:
    """An artist as a music service lists them.

    ``source`` is part of the identity: an id is only unique within the service
    that issued it, so nothing may compare a Spotify id with a Tidal one.
    """

    source: str
    id: str
    name: str
    album_count: int | None = None
    #: Where the service says its picture is, when it says; None when it does not.
    image: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.id)


@dataclass(slots=True, frozen=True)
class RemoteTrack:
    """One track of a service's release."""

    source: str
    id: str
    album_id: str
    title: str
    artists: tuple[str, ...] = ()
    #: The service's own identifiers for the artists credited on this recording,
    #: when it states them: Tidal and Spotify send artist objects with ids, Qobuz
    #: sends credit strings and none. Empty means "not stated", never "nobody".
    artist_ids: tuple[str, ...] = ()
    disc_number: int | None = None
    track_number: int | None = None
    #: Milliseconds, converted from whatever the service counts in.
    duration_ms: int | None = None
    isrc: str | None = None
    explicit: bool | None = None
    #: Whether the account may download it; None when the service did not say.
    available: bool | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.id)


@dataclass(slots=True, frozen=True)
class RemoteAlbum:
    """One release of a service, with whatever tracks were readable."""

    source: str
    id: str
    title: str
    albumartist: str | None = None
    artist_ids: tuple[str, ...] = ()
    year: int | None = None
    release_date: str | None = None
    #: "album", "single", "ep", "compilation", ... as the service classifies it.
    release_types: tuple[str, ...] = ()
    #: The edition's own name ("Deluxe Edition"), when it has one.
    version: str | None = None
    #: What the service said the release holds, when it said.
    track_count: int | None = None
    disc_count: int | None = None
    upc: str | None = None
    musicbrainz_id: str | None = None
    compilation: bool | None = None
    #: Whether the account may download it; None when the service did not say.
    available: bool | None = None
    #: Where the service says the cover is, when it says; None when it does not.
    image: str | None = None
    tracks: tuple[RemoteTrack, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.id)

    @property
    def tracks_read(self) -> int:
        return len(self.tracks)

    @property
    def tracks_incomplete(self) -> bool:
        """Whether fewer tracks came back than the service says the release has."""
        return self.track_count is not None and self.tracks_read < self.track_count


@dataclass(slots=True, frozen=True)
class Catalog:
    """What a service lists for one artist, and how completely it was read.

    ``artist`` is None when the artist itself is not resolved — an ambiguous or
    absent name lookup, where ``candidates`` holds what was found instead.
    """

    source: str
    artist: RemoteArtist | None = None
    albums: tuple[RemoteAlbum, ...] = ()
    coverage: Coverage = Coverage.COMPLETE
    failures: tuple[Failure, ...] = ()
    candidates: tuple[RemoteArtist, ...] = ()
    notes: tuple[str, ...] = ()
    #: How many releases the service listed, when that differs from what was read.
    listed: int | None = None

    @property
    def track_count(self) -> int:
        return sum(len(album.tracks) for album in self.albums)

    @property
    def release_types(self) -> tuple[str, ...]:
        """Every release type seen, once each, in a stable order."""
        found = {kind for album in self.albums for kind in album.release_types if kind}
        return tuple(sorted(found))

    @property
    def empty(self) -> bool:
        """Resolved, read, and the artist has nothing: not a failure."""
        return (
            self.coverage is Coverage.COMPLETE
            and self.artist is not None
            and not self.albums
        )


# -- comparing a library artist with a service artist ----------------------


class TrackState(StrEnum):
    """What a comparison established about one remote track."""

    #: Present in the library, on evidence strong enough to say so.
    CONFIRMED = "confirmed"
    #: Not in the library, and the local data is complete enough to say so.
    MISSING = "missing"
    #: Candidates exist, but the evidence neither confirms nor rules out a match.
    AMBIGUOUS = "ambiguous"
    #: The question could not be answered: local data incomplete, or nothing to go on.
    UNKNOWN = "unknown"
    #: The service says it cannot be downloaded.
    UNAVAILABLE = "unavailable"


class AlbumState(StrEnum):
    """What a comparison established about one remote release."""

    #: Every track of the release is in the library, and the release is the same one.
    COMPLETE = "complete"
    #: Every track is in the library, under a different release id, edition or cover.
    EQUIVALENT_EDITION = "equivalent_edition"
    #: No release of it is in the library, and the local data permits saying so.
    MISSING_ALBUM = "missing_album"
    #: Some tracks are in the library; others are unresolved rather than missing.
    PARTIAL_ALBUM = "partial_album"
    #: The tracks are in the library, and the release genuinely holds more.
    ADDITIONAL_TRACKS = "additional_tracks"
    #: Candidates exist, but no comparison can be trusted.
    UNCERTAIN_MATCH = "uncertain_match"
    #: The service cannot provide it.
    UNAVAILABLE = "unavailable"
    #: The release's own data could not be read well enough to compare.
    SCAN_ERROR = "scan_error"


class AbsenceBasis(StrEnum):
    """What licenses calling something absent.

    ``MISSING_ALBUM`` is only used when one of these holds; otherwise the result
    is ``UNCERTAIN_MATCH``. Artist-scoped completeness is enough for "this
    artist's releases are all here", library-wide completeness for "the library
    has no such release at all".
    """

    #: The local artist was read in full: their releases are all present here.
    ARTIST = "artist"
    #: The whole library was verified (`LibraryCoverage.VERIFIED`).
    LIBRARY = "library"
    #: Nothing establishes absence: no absence claim is made.
    NONE = "none"


@dataclass(slots=True, frozen=True)
class Evidence:
    """One piece of evidence for (or against) a match, in words."""

    kind: str
    #: "strong", "supporting" or "conflicting".
    weight: str
    detail: str


@dataclass(slots=True, frozen=True)
class TrackComparison:
    """One remote track, and what the library has of it."""

    remote: RemoteTrack
    state: TrackState
    local: TrackRecord | None = None
    evidence: tuple[Evidence, ...] = ()
    duration_delta_ms: int | None = None


@dataclass(slots=True, frozen=True)
class AlbumComparison:
    """One remote release, compared with the library."""

    remote: RemoteAlbum
    state: AlbumState
    local: AlbumRecord | None = None
    tracks: tuple[TrackComparison, ...] = ()
    #: Local tracks the release does not have: already owned, never "missing".
    local_only: tuple[TrackRecord, ...] = ()
    #: Local releases that were plausible candidates for this one.
    candidates: tuple[AlbumRecord, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    reasons: tuple[str, ...] = ()
    #: The remote id of an earlier edition of the same local release.
    same_local_album_as: str | None = None
    #: Whether the release's own tracks were read. False means they were not
    #: inspected: no per-track verdict, and no track listed as missing.
    tracks_inspected: bool = True
    #: Whether the release really belongs to the artist whose catalog listed it:
    #: `confirmed`, `conflicting` or `insufficient` (see `compare.association`).
    #: A catalog's membership is the provider's statement; this is what the
    #: release's own identifiers and credits say about it.
    association: str = ""

    @property
    def missing_tracks(self) -> tuple[TrackComparison, ...]:
        return tuple(
            track for track in self.tracks if track.state is TrackState.MISSING
        )

    @property
    def confirmed_tracks(self) -> tuple[TrackComparison, ...]:
        return tuple(
            track for track in self.tracks if track.state is TrackState.CONFIRMED
        )

    @property
    def unresolved_tracks(self) -> tuple[TrackComparison, ...]:
        return tuple(
            track
            for track in self.tracks
            if track.state in {TrackState.AMBIGUOUS, TrackState.UNKNOWN}
        )


@dataclass(slots=True, frozen=True)
class MissingRecording:
    """A recording the library lacks, and every release of the service holding it.

    One recording is one row here however many editions carry it: several
    editions of a release are not several missing songs.
    """

    title: str
    isrc: str | None = None
    #: (source, release id, release title) for each release holding it.
    releases: tuple[tuple[str, str, str], ...] = ()
    evidence: tuple[Evidence, ...] = ()


@dataclass(slots=True, frozen=True)
class ArtistComparison:
    """One service artist compared with the library."""

    remote: RemoteArtist | None = None
    local: ArtistRecord | None = None
    albums: tuple[AlbumComparison, ...] = ()
    missing_recordings: tuple[MissingRecording, ...] = ()
    #: Releases that could not be read from the service at all.
    failures: tuple[Failure, ...] = ()
    notes: tuple[str, ...] = ()
    #: How completely the service's catalog was read (`Catalog.coverage`).
    coverage: Coverage = Coverage.COMPLETE
    #: How much of the library was read for this comparison.
    library_coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS
    absence_basis: AbsenceBasis = AbsenceBasis.NONE
    #: Releases the policy left out of the comparison.
    filtered: tuple[tuple[str, str], ...] = ()

    @property
    def state_counts(self) -> dict[AlbumState, int]:
        counts: dict[AlbumState, int] = {}
        for album in self.albums:
            counts[album.state] = counts.get(album.state, 0) + 1
        return counts

    def albums_in(self, *states: AlbumState) -> tuple[AlbumComparison, ...]:
        return tuple(album for album in self.albums if album.state in states)


@dataclass(slots=True, frozen=True)
class ArtistRef:
    """An artist as a lookup found them: enough to choose between candidates."""

    id: str
    name: str
    album_count: int | None = None


@dataclass(slots=True, frozen=True)
class Lookup:
    """One manual artist lookup, and what it produced."""

    status: LookupStatus
    #: The name asked for, or None when the lookup was by id.
    query: str | None = None
    #: The id asked for, or None when the lookup was by name.
    artist_id: str | None = None
    candidates: tuple[ArtistRef, ...] = ()
    detail: str = ""


@dataclass(slots=True, frozen=True)
class Failure:
    """One thing that could not be read, and why.

    ``detail`` is the client's own message: it names the endpoint and the
    server's error code, never a URL, a token or a credential.
    """

    kind: FailureKind
    entity: str
    detail: str


@dataclass(slots=True, frozen=True)
class Inventory:
    """An inventory, what it covers, and everything that did not come through."""

    mode: Mode
    coverage: Coverage
    artists: tuple[ArtistRecord, ...] = ()
    failures: tuple[Failure, ...] = ()
    lookups: tuple[Lookup, ...] = ()
    notes: tuple[str, ...] = ()
    #: How many artists were asked for, when that is more than were returned.
    requested: int | None = None
    #: Releases the album index lists that no artist of the library files.
    orphan_albums: tuple[AlbumRecord, ...] = ()
    #: Whether this inventory can speak for the whole library.
    library_coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS

    @property
    def albums(self) -> tuple[AlbumRecord, ...]:
        """Every distinct release, in the order first seen.

        A release credited to several artists is filed under each of them, and
        is one release: counted once here.
        """
        seen: dict[str, AlbumRecord] = {}
        for artist in self.artists:
            for album in artist.albums:
                seen.setdefault(album.id, album)
        for album in self.orphan_albums:
            seen.setdefault(album.id, album)
        return tuple(seen.values())

    @property
    def album_count(self) -> int:
        return len(self.albums)

    @property
    def tracks(self) -> tuple[TrackRecord, ...]:
        """Every distinct track, in the order first seen."""
        seen: dict[str, TrackRecord] = {}
        for album in self.albums:
            for track in album.tracks:
                seen.setdefault(track.id, track)
        return tuple(seen.values())

    @property
    def track_count(self) -> int:
        return len(self.tracks)

    @property
    def starred_count(self) -> int:
        return sum(1 for artist in self.artists if artist.starred)

    @property
    def albums_with_missing_tracks(self) -> tuple[AlbumRecord, ...]:
        """Releases whose track list is shorter than the server said."""
        return tuple(album for album in self.albums if album.tracks_incomplete)

    @property
    def empty(self) -> bool:
        """A complete answer that holds no artists: not a failure, not absent."""
        return self.coverage is Coverage.COMPLETE and not self.artists


__all__ = [
    "AbsenceBasis",
    "AlbumComparison",
    "AlbumRecord",
    "AlbumState",
    "ArtistComparison",
    "ArtistRecord",
    "ArtistRef",
    "Catalog",
    "Coverage",
    "Evidence",
    "Failure",
    "FailureKind",
    "Inventory",
    "LibraryCoverage",
    "Lookup",
    "LookupStatus",
    "MissingRecording",
    "Mode",
    "RemoteAlbum",
    "RemoteArtist",
    "RemoteTrack",
    "TrackComparison",
    "TrackRecord",
    "TrackState",
]
