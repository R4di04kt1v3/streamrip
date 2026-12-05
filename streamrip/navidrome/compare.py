"""Comparing a library artist with a service artist: offline, conservative, deterministic.

Inputs are records that were already retrieved — an `ArtistRecord` (and its
releases) from the inventory, a `Catalog` from the provider adapter. Nothing
here makes a request, which is what makes the whole engine testable offline.

Three rules decide everything:

1. **Two strong pieces, or nothing.** A track is `confirmed` only when strong
   title or identifier evidence agrees *and* nothing conflicts: a different
   ISRC, a different version qualifier (live, remix, acoustic, ...), a different
   artist, or a length further apart than the API's own precision explains.
   A similarity score is supporting evidence and never confirms anything.
2. **Absence has to be licensed.** `missing` needs complete local data for what
   is being claimed: the artist's own releases read in full (`AbsenceBasis.ARTIST`)
   or the whole library verified (`AbsenceBasis.LIBRARY`). A release the artist's
   own records cannot answer for — a collaboration, filed under somebody else —
   is settled by `LibraryIndex`, which asks the narrower question the whole
   library can answer: is this recording anywhere in it? Otherwise the result is
   `uncertain_match`/`unknown` — never a missing album that is really an unread
   one.
3. **Contents before editions.** Every remote release is compared by its tracks,
   one remote track per local track, before any statement about editions is
   made. Editions that turn out to hold the same recordings are reported as
   editions of one local release, and a recording several editions share is
   counted once as missing, with all the releases that hold it. Which local
   release a remote one is measured against is decided the same way: on the
   album-level facts, and — where two candidates state the same facts, as a
   standard edition and the deluxe one beside it do — on which of them actually
   holds the recordings. Never on the order the library happened to list them.
4. **One release is not the whole library.** A recording the chosen local
   release does not hold is looked up across the rest of the library before it
   is called missing, when the library was read in full and can answer: a bonus
   track that lives on another edition, on a single or on a compilation is in
   the library even though it is not on that release. Only a confirmation is
   taken from that lookup — a recording the release could not place is never
   downgraded by a library that has nothing to add.

Streamrip's own matching primitives are the substrate: `MatchTrack`,
`normalize_isrc`, `same_recording`, `version_tags` (via `normalize`) and
`similarity`. They were built for finding a track on another service; album
completeness needs more than a per-track best match, which is what the evidence
rules and the one-to-one assignment below add.
"""

import logging
from dataclasses import dataclass, field, replace

from ..client.audio_match import MatchTrack, normalize_isrc
from . import normalize
from .models import (
    AbsenceBasis,
    AlbumComparison,
    AlbumRecord,
    AlbumState,
    ArtistComparison,
    ArtistRecord,
    Catalog,
    Coverage,
    Evidence,
    LibraryCoverage,
    MissingRecording,
    RemoteAlbum,
    RemoteTrack,
    TrackComparison,
    TrackRecord,
    TrackState,
)

logger = logging.getLogger("streamrip")

# Two lengths within this are the same recording: Navidrome reports whole
# seconds, so rounding alone can differ by most of one.
DURATION_STRONG_MS = 2500
# Beyond this they are not plausibly one recording, whatever the titles say.
DURATION_LIMIT_MS = 5000
# How alike two titles must be before one is even considered as the other.
# Supporting evidence only: no confirmation ever rests on it.
TITLE_SUPPORT = 0.85
# Share of a release's tracks that must be confirmed before weak metadata is
# overruled by the content itself.
CONTENT_SHARE = 0.6
# Local releases compared against a remote title that is not equal but similar.
SIMILAR_CANDIDATES = 5
# Local recordings reported as the conflicting evidence of one ambiguity.
MAX_CONFLICTS = 3
#: The states that offer a release for download, and so the states a conflicting
#: catalog association must turn into `uncertain_match`.
_DOWNLOADABLE_STATES = frozenset(
    {
        AlbumState.MISSING_ALBUM,
        AlbumState.PARTIAL_ALBUM,
        AlbumState.ADDITIONAL_TRACKS,
    }
)

# Release categories this policy knows. Any other word a service uses is kept
# and reported as unknown rather than mapped to a category it may not be.
_ALBUM_CATEGORIES = {
    "album": "albums",
    "single": "singles",
    "ep": "eps",
    "extended play": "eps",
    "compilation": "compilations",
    "compile": "compilations",
    "live": "live",
    "remix": "remixes",
    "remixes": "remixes",
}


@dataclass(slots=True, frozen=True)
class Policy:
    """Which releases take part. Filtering happens here, never at retrieval."""

    albums: bool = True
    singles: bool = True
    eps: bool = True
    live: bool = True
    remixes: bool = True
    compilations: bool = False
    #: A release whose type the service did not state: kept, and said so.
    unknown: bool = True

    def allows(self, categories: frozenset[str]) -> bool:
        """Whether every category a release carries is one this policy keeps."""
        for category in categories:
            switch = _ALBUM_CATEGORIES.get(category)
            if switch is None:
                if category != "unknown":
                    continue  # a word this policy does not know: kept as it is
                if not self.unknown:
                    return False
                continue
            if not getattr(self, switch):
                return False
        return True


def release_categories(album: RemoteAlbum) -> frozenset[str]:
    """What kind of release this is, from its stated type and its title.

    A service that sends no type still names a live album or a remix in the
    title, which is evidence enough for filtering — not for identity.
    """
    categories = {_category(raw) for raw in album.release_types if raw}
    tags = normalize.recording_tags(album.title)
    if "live" in tags or _live_title(album.title):
        categories.add("live")
    if "remix" in tags:
        categories.add("remix")
    categories.discard("")
    return frozenset(categories or {"unknown"})


def _live_title(title: str | None) -> bool:
    """Whether the title itself says the release is a live one.

    "Live at Budokan", "Live in Tokyo", "Live from Brixton": the words a live
    album is named with. A studio song that happens to be called "Live Wire" is
    not one, which is why this is not a bare word search.
    """
    words = f" {normalize.fold(title)} "
    return any(
        marker in words for marker in (" live at ", " live in ", " live from ")
    ) or words.strip().startswith("live ")


def _category(raw: str) -> str:
    """A service's word for a release type, comparable and kept as it is."""
    return normalize.fold(raw)


def apply_policy(
    albums: tuple[RemoteAlbum, ...], policy: Policy
) -> tuple[tuple[RemoteAlbum, ...], tuple[tuple[str, str], ...]]:
    """The releases a policy keeps, and what it left out (id, description)."""
    kept: list[RemoteAlbum] = []
    dropped: list[tuple[str, str]] = []
    for album in albums:
        categories = release_categories(album)
        if policy.allows(categories):
            kept.append(album)
        else:
            dropped.append(
                (album.id, f"{album.title} ({', '.join(sorted(categories))})")
            )
    return tuple(kept), tuple(dropped)


# -- the library as one scope ----------------------------------------------


@dataclass(slots=True, frozen=True)
class GlobalMatch:
    """What the whole library has of one remote recording."""

    state: TrackState
    track: TrackRecord | None = None
    evidence: tuple[Evidence, ...] = ()
    #: The local recordings that stop a confirmation: same title, another code.
    #: Kept so a caller can say *which* recording conflicts, and on what facts,
    #: instead of leaving an ambiguity as a sentence with nothing behind it.
    conflicts: tuple[TrackRecord, ...] = ()


def recording_facts(track: TrackRecord) -> dict:
    """One local recording, as the facts a conflict is made of."""
    return {
        "id": track.id,
        "title": track.title,
        "artists": list(track.artists),
        "album_id": track.album_id,
        "isrc": list(track.isrc),
        "duration_ms": track.duration_ms,
        "track_number": track.track_number,
        "disc_number": track.disc_number,
    }


@dataclass(slots=True)
class LibraryIndex:
    """The whole library, indexed so a recording can be looked up across artists.

    An artist's own releases cannot answer for a release credited to several
    artists: it may sit in the library under another one, or on a compilation,
    or on somebody else's album as a featured track. This index answers the
    narrower question that can be answered — *is this recording anywhere in the
    library?* — from one read of the library, so nothing is fetched per missing
    track.

    ``trusted`` is what licenses an absence: the library was read through the
    album index, and no release came back short of tracks. Without it the index
    still confirms what it finds and says nothing about what it does not.
    """

    albums: tuple[AlbumRecord, ...] = ()
    coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS
    by_isrc: dict[str, tuple[TrackRecord, ...]] = field(default_factory=dict)
    by_title: dict[str, tuple[TrackRecord, ...]] = field(default_factory=dict)
    tracks: int = 0
    complete_tracks: bool = True

    @classmethod
    def build(
        cls,
        albums: tuple[AlbumRecord, ...] | list[AlbumRecord],
        *,
        coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS,
    ) -> LibraryIndex:
        """Index one already-read library. No request is made here."""
        by_isrc: dict[str, list[TrackRecord]] = {}
        by_title: dict[str, list[TrackRecord]] = {}
        found = 0
        short = False
        for album in albums:
            short = short or album.tracks_incomplete
            for track in album.tracks:
                found += 1
                for raw in track.isrc:
                    if key := normalize_isrc(raw):
                        by_isrc.setdefault(key, []).append(track)
                if key := normalize.title_key(track.title):
                    by_title.setdefault(key, []).append(track)
        return cls(
            albums=tuple(albums),
            coverage=coverage,
            by_isrc={key: tuple(value) for key, value in by_isrc.items()},
            by_title={key: tuple(value) for key, value in by_title.items()},
            tracks=found,
            complete_tracks=not short,
        )

    @classmethod
    def from_inventory(cls, inventory) -> LibraryIndex:
        """The index of an inventory that was read in full."""
        return cls.build(inventory.albums, coverage=inventory.library_coverage)

    @property
    def trusted(self) -> bool:
        """Whether "not in this index" may be read as "not in the library"."""
        return self.coverage is LibraryCoverage.VERIFIED and self.complete_tracks

    def look(
        self, remote: RemoteTrack, *, exclude: set[str] | None = None
    ) -> GlobalMatch:
        """Whether the library has this recording, and on what evidence.

        An ISRC settles it, unless the two titles name different versions: a
        live take carrying the studio recording's code is a metadata conflict,
        not a match, which is the rule the release-by-release comparison applies
        to the same pair — and the same holds for two lengths further apart than
        the API's precision accounts for. Failing an ISRC, the same title by a
        shared artist with a length the API's precision accounts for settles it —
        unless the local track carries a *different* ISRC, which is a conflict
        worth recording rather than a confirmation.

        `exclude` names local tracks already spoken for: one local recording
        cannot stand in for two different remote ones.
        """
        taken = exclude or set()
        isrc = normalize_isrc(remote.isrc)
        if isrc:
            for known in self.by_isrc.get(isrc, ()):
                if known.id in taken:
                    continue
                if normalize.recording_tags(remote.title) != normalize.recording_tags(
                    known.title
                ):
                    continue
                if normalize.qualifiers_clash(remote.title, known.title):
                    continue
                gap = _duration_gap(remote.duration_ms, known.duration_ms)
                if gap is not None and gap > DURATION_LIMIT_MS:
                    continue
                return GlobalMatch(
                    TrackState.CONFIRMED,
                    known,
                    (
                        Evidence(
                            "isrc",
                            "strong",
                            f"the library has this ISRC, on {known.id}",
                        ),
                    ),
                )
        plausible: list[tuple[int, TrackRecord]] = []
        conflicting: list[TrackRecord] = []
        for track in self.by_title.get(normalize.title_key(remote.title), ()):
            if track.id in taken:
                continue
            if normalize.recording_tags(remote.title) != normalize.recording_tags(
                track.title
            ):
                continue
            if normalize.qualifiers_clash(remote.title, track.title):
                continue
            if (
                remote.artists
                and track.artists
                and not _artists_agree(remote.artists, track.artists)
            ):
                continue
            delta = _duration_gap(remote.duration_ms, track.duration_ms)
            if delta is not None and delta > DURATION_LIMIT_MS:
                continue
            local_isrc = normalize_isrc(track.isrc[0]) if track.isrc else None
            if isrc and local_isrc and local_isrc != isrc:
                conflicting.append(track)
                continue
            plausible.append((delta if delta is not None else DURATION_LIMIT_MS, track))
        if plausible:
            _, best = min(plausible, key=lambda pair: (pair[0], pair[1].id))
            return GlobalMatch(
                TrackState.CONFIRMED,
                best,
                (
                    Evidence(
                        "title",
                        "strong",
                        f"the library has this title by the same artist, on {best.id}",
                    ),
                ),
            )
        if conflicting:
            return GlobalMatch(
                TrackState.AMBIGUOUS,
                None,
                (
                    Evidence(
                        "isrc",
                        "conflicting",
                        f"a local track of this title carries another code, on "
                        f"{conflicting[0].id}",
                    ),
                ),
                # Bounded on purpose: a title shared by a hundred recordings is
                # one ambiguity, not a hundred lines of it.
                tuple(conflicting[:MAX_CONFLICTS]),
            )
        return GlobalMatch(TrackState.MISSING)


def _duration_gap(left: int | None, right: int | None) -> int | None:
    if left is None or right is None:
        return None
    return abs(left - right)


# -- is the release really this artist's? ------------------------------------
#
# A provider's artist catalog is a list of releases it associates with an
# artist. Its membership is the provider's statement, and it is not always
# supported by the release itself: one catalog held 46 releases, of which two
# were credited — album artist and recordings alike — to somebody whose
# identifier was not the artist's at all. That is neither a collaboration
# (nothing on those releases credits the artist) nor an attribution this project
# made (the list is passed through as it came), and calling such a release
# "missing from the library" and downloading it invites a duplicate of something
# nobody can identify from metadata alone.
#
# So the association is weighed on its own, before anything is compared:
#
#   1. the queried artist's identifier among the release's own → `confirmed`;
#   2. no such identifier, but a recording credits the artist by name → also
#      `confirmed`: a legitimate appearance is an association, featured or not;
#   3. the release states its artists and none of them is the queried artist,
#      by identifier or by any known name → `conflicting`;
#   4. nothing usable to decide (no identifiers, or credits missing on either
#      side) → `insufficient`: silence is not a contradiction, and a missing
#      credit is never reported as a wrong association.
#
# Names are folded before they are compared, and every known alias counts as a
# name of the artist; identifiers are compared first, and only the identifiers
# the release itself states are used.

#: The release is the artist's own: its album credits name them.
CONFIRMED_ASSOCIATION = "confirmed"
#: The release belongs to somebody else, and the artist takes part in it — a
#: featured appearance, a track on a compilation, a joint release credited at
#: recording level. Participation is an association; it is not ownership.
PARTICIPATING_ASSOCIATION = "participating"
#: The release's own metadata contradicts the catalog's association.
CONFLICTING_ASSOCIATION = "conflicting"
#: Not enough was stated to say either way.
INSUFFICIENT_ASSOCIATION = "insufficient"

ASSOCIATION_STATES = (
    CONFIRMED_ASSOCIATION,
    PARTICIPATING_ASSOCIATION,
    CONFLICTING_ASSOCIATION,
    INSUFFICIENT_ASSOCIATION,
)


@dataclass(slots=True, frozen=True)
class Association:
    """What a release's own metadata says about belonging to one artist."""

    state: str
    evidence: tuple[Evidence, ...] = ()

    @property
    def conflicting(self) -> bool:
        return self.state == CONFLICTING_ASSOCIATION


def association(
    album: RemoteAlbum, *, artist_id: str, names: tuple[str, ...] = ()
) -> Association:
    """Whether this release involves that artist, on the release's own word.

    `artist_id` is the provider's identifier for the artist whose catalog listed
    it, and `names` are the names that artist goes by — its own, and any alias.

    Two different facts are weighed, because they are two different facts:

    * **Ownership** — whose release it is. Its album credits say so: the
      identifiers on the release, then the album artist's name.
    * **Participation** — whether the artist appears on it. Its recordings say
      so: a recording whose own artists include the artist (by identifier
      first, by credit when no identifier was stated) is an appearance, and an
      appearance is a legitimate association.

    An album artist is not an exhaustive list of everybody on the release, so a
    release belonging to another artist is not evidence that this one does not
    take part in it. What it does mean is that the association is
    `participating` rather than `confirmed`: the release is not the artist's.

    The order is what keeps a name from being mistaken for an identity. A
    release that carries this artist's name on the **release** while its
    identifier belongs to somebody else is the same-name case — two artists of
    one name — and it is reported as conflicting before any recording is
    weighed. A **recording** that credits the artist is participation, however
    the release is credited, unless the recording states an identifier that
    contradicts its own credit: that is the same-name case one level down, and
    it is review rather than a verdict.

    A contradiction is reported only when the release *states* something that
    excludes the artist. Anything unstated — no identifiers, or credits missing
    on a side — is `insufficient`, and never a contradiction. The same holds for
    the caller's side: an identifier conflict is claimed only when an identifier
    was supplied to conflict *with*, so a caller that knows the artist's name and
    not their identifier cannot turn a name match into a contradiction.
    """
    known = {normalize.name_key(name) for name in names if name}
    if artist_id and artist_id in album.artist_ids:
        return Association(
            CONFIRMED_ASSOCIATION,
            (
                Evidence(
                    "artist",
                    "strong",
                    f"the release names this artist ({artist_id})",
                ),
            ),
        )
    if _credited_by(album, known):
        if artist_id and album.artist_ids and artist_id not in album.artist_ids:
            # This artist's name on the release, another artist's identifier on
            # it: two artists of one name, and the identifier is what decides.
            return Association(
                CONFLICTING_ASSOCIATION,
                (
                    Evidence(
                        "artist",
                        "conflicting",
                        "the release carries this artist's name and another "
                        f"artist's identifier ({', '.join(album.artist_ids)})",
                    ),
                ),
            )
        return Association(
            CONFIRMED_ASSOCIATION,
            (
                Evidence(
                    "artist",
                    "supporting",
                    "the release credits this artist by name (no identifier was stated)"
                    if not album.artist_ids
                    # The caller brought no identifier to weigh the release's
                    # against, so the name is the whole of the evidence: a
                    # contradiction needs something to contradict.
                    else "the release credits this artist by name (the caller "
                    "supplied no identifier to weigh its own against)",
                ),
            ),
        )

    participation = _participation(album, artist_id, known)
    if participation.state in {PARTICIPATING_ASSOCIATION, CONFLICTING_ASSOCIATION}:
        return participation

    if artist_id and album.artist_ids and artist_id not in album.artist_ids:
        # Whose release it is was stated, and it is somebody else's; whether the
        # artist takes part was weighed and did not say so either. Without an
        # identifier to look for, the release's own states nothing about this
        # artist, and an unstated fact is not a contradiction.
        return Association(
            CONFLICTING_ASSOCIATION,
            (
                Evidence(
                    "artist",
                    "conflicting",
                    "the service lists it under this artist, and the release's "
                    f"own identifier is another artist's ({', '.join(album.artist_ids)})",
                ),
            ),
        )
    if album.albumartist and any(track.artists for track in album.tracks):
        # Names only, but both sides spoke and neither names this artist.
        return Association(
            CONFLICTING_ASSOCIATION,
            (
                Evidence(
                    "artist",
                    "conflicting",
                    "the service lists it under this artist, and the release "
                    f"credits {album.albumartist!r} by name (no identifier was "
                    "stated on either side)",
                ),
            ),
        )
    return Association(
        INSUFFICIENT_ASSOCIATION,
        (
            Evidence(
                "artist",
                "supporting",
                "the release states neither an identifier nor a credit this "
                "comparison can weigh",
            ),
        ),
    )


def _participation(album: RemoteAlbum, artist_id: str, known: set[str]) -> Association:
    """Whether any recording on the release credits the artist.

    A recording's own identifiers settle it when the service states them; its
    credits do when they do not. A recording that names the artist while its own
    identifier names somebody else is a contradiction worth review, and one that
    names nobody is no evidence either way.
    """
    for track in album.tracks:
        if artist_id and artist_id in track.artist_ids:
            return Association(
                PARTICIPATING_ASSOCIATION,
                (
                    Evidence(
                        "artist",
                        "strong",
                        "a recording of the release names this artist "
                        f"({artist_id}), though the release is another's",
                    ),
                ),
            )
        named = bool(known) and any(
            normalize.name_key(name) in known for name in track.artists
        )
        if not named:
            continue
        if artist_id and track.artist_ids and artist_id not in track.artist_ids:
            return Association(
                CONFLICTING_ASSOCIATION,
                (
                    Evidence(
                        "artist",
                        "conflicting",
                        "a recording of the release carries this artist's name "
                        "and another artist's identifier "
                        f"({', '.join(track.artist_ids)}), so its identity is "
                        "not settled",
                    ),
                ),
            )
        return Association(
            PARTICIPATING_ASSOCIATION,
            (
                Evidence(
                    "artist",
                    "supporting",
                    "a recording of the release credits this artist, though the "
                    "release is another's",
                ),
            ),
        )
    return Association(INSUFFICIENT_ASSOCIATION)


def _credited_by(album: RemoteAlbum, known: set[str]) -> bool:
    """Whether the release's own album credit names the artist."""
    if not known or not album.albumartist:
        return False
    return normalize.name_key(album.albumartist) in known


def _credited_on_a_track(album: RemoteAlbum, known: set[str]) -> bool:
    """Whether any recording credits the artist: a featured appearance counts."""
    if not known:
        return False
    return any(
        normalize.name_key(name) in known
        for track in album.tracks
        for name in track.artists
    )


# -- artist identity -------------------------------------------------------


@dataclass(slots=True, frozen=True)
class LocalArtistMatch:
    """What the library has of a service artist."""

    #: "found", "absent" or "ambiguous" — never a guess.
    status: str
    artist: ArtistRecord | None = None
    candidates: tuple[ArtistRecord, ...] = ()


def find_local_artist(
    artists: tuple[ArtistRecord, ...] | list[ArtistRecord],
    remote_name: str,
    *,
    aliases: tuple[str, ...] = (),
) -> LocalArtistMatch:
    """The library artist of this name, by name only.

    The two sides share no artist identifier (Navidrome's ids are its own), so
    identity is the name: equal after case, width and punctuation, or equal to
    the artist's sort name. A collaboration pseudo-artist ("X, Y") is never
    taken for "X": the strings are different strings.
    """
    keys = {normalize.name_key(name) for name in (remote_name, *aliases) if name}
    keys.discard("")
    exact = [
        artist
        for artist in artists
        if normalize.name_key(artist.name) in keys
        or (artist.sort_name and normalize.name_key(artist.sort_name) in keys)
    ]
    if len(exact) == 1:
        return LocalArtistMatch("found", exact[0])
    if len(exact) > 1:
        return LocalArtistMatch("ambiguous", candidates=tuple(exact))
    return LocalArtistMatch("absent")


# -- the comparison --------------------------------------------------------


def compare_artist(
    catalog: Catalog,
    local: ArtistRecord | None,
    *,
    absence_basis: AbsenceBasis = AbsenceBasis.NONE,
    library_coverage: LibraryCoverage = LibraryCoverage.ARTIST_ASSOCIATIONS,
    orphans: tuple[AlbumRecord, ...] = (),
    aliases: tuple[str, ...] = (),
    policy: Policy = Policy(),
    library: LibraryIndex | None = None,
) -> ArtistComparison:
    """Compare one service artist's catalog with one local artist, or with nothing.

    `local` is None when the artist is not in the library at all — a valid case:
    everything they have is then missing, under the same absence rules.

    `orphans` are library releases filed under no artist at all. They are
    candidates like any other: a release of this artist could be one of them,
    which is exactly why artist associations alone cannot call anything absent.

    `library` is the whole library's index, when a scan read it: it answers for
    the releases an artist's own records cannot (a collaboration filed under
    somebody else), it answers for the single recordings the chosen local release
    does not hold, and it is what turns "the artist does not have it" into "the
    library does not have it".
    """
    if catalog.artist is None:
        return ArtistComparison(
            remote=None,
            local=local,
            coverage=catalog.coverage,
            library_coverage=library_coverage,
            absence_basis=absence_basis,
            failures=catalog.failures,
            notes=catalog.notes,
        )

    albums, filtered = apply_policy(catalog.albums, policy)
    index = _local_index(local, orphans)
    # One index of the whole library per artist, not per release: a release only
    # consults it when the artist's own records had nothing to say.
    library_index = (
        _local_index(None, library.albums)
        if library is not None and library.trusted
        else None
    )
    artist_names = (catalog.artist.name, *aliases)
    comparisons: list[AlbumComparison] = []
    seen_local: dict[str, str] = {}

    for remote_album in albums:
        comparison = _compare_album(
            remote_album,
            local,
            index,
            absence_basis=absence_basis,
            artist_names=artist_names,
            library=library,
            library_index=library_index,
        )
        comparison = _with_association(
            comparison,
            association(
                remote_album,
                artist_id=catalog.artist.id,
                names=artist_names,
            ),
            artist_names,
        )
        if comparison.local is not None:
            earlier = seen_local.get(comparison.local.id)
            if earlier is not None:
                comparison = _as_repeat_edition(comparison, earlier)
            else:
                seen_local[comparison.local.id] = remote_album.id
        comparisons.append(comparison)

    notes = list(catalog.notes)
    if filtered:
        notes.append(
            f"{len(filtered)} release(s) left out by the release policy: "
            + ", ".join(title for _, title in filtered[:5])
            + (" ..." if len(filtered) > 5 else "")
        )
    if catalog.coverage is not Coverage.COMPLETE:
        notes.append(
            "the service's catalog was not read completely: nothing here is "
            "evidence of a whole discography"
        )
    short = [album for album in albums if album.tracks_incomplete]
    if short:
        notes.append(
            f"{len(short)} release(s) came back with fewer tracks than the "
            "service says: their missing tracks are not reported"
        )
    if absence_basis is AbsenceBasis.NONE:
        notes.append(
            "local absence is not established (incomplete local data): no "
            "release is reported as missing"
        )

    return ArtistComparison(
        remote=catalog.artist,
        local=local,
        albums=tuple(comparisons),
        missing_recordings=_missing_recordings(comparisons),
        failures=catalog.failures,
        notes=tuple(notes),
        coverage=catalog.coverage,
        library_coverage=library_coverage,
        absence_basis=absence_basis,
        filtered=filtered,
    )


def _with_association(
    comparison: AlbumComparison,
    found: Association,
    artist_names: tuple[str, ...] = (),
) -> AlbumComparison:
    """One comparison, with what the release says about belonging to the artist.

    The catalog's membership is not revised: the release stays in the report, its
    own metadata is untouched, and a verdict that rests on recordings the
    library really has is kept. What changes is a release that would otherwise be
    *missing* — and so be offered for download — while its own credits say it is
    somebody else's. That becomes `uncertain_match`, with the contradiction in
    its reasons and its evidence, and it is never downloadable.
    """
    recorded = replace(comparison, association=found.state)
    if found.state == PARTICIPATING_ASSOCIATION:
        # The release is somebody else's and the artist takes part in it: a
        # legitimate association, and not ownership. Said, so that a release
        # credited to another artist is not mistaken for theirs.
        return replace(
            recorded,
            reasons=(
                (
                    "the release belongs to another artist, and its recordings "
                    "credit this one"
                ),
                *comparison.reasons,
            ),
            evidence=(*found.evidence, *comparison.evidence),
        )
    if not found.conflicting:
        return recorded
    artist = artist_names[0] if artist_names else "this artist"
    note = (
        f"the service lists it under {artist}, and the release's own credits do "
        "not: the association is unverified"
    )
    if comparison.state in _DOWNLOADABLE_STATES:
        return replace(
            recorded,
            state=AlbumState.UNCERTAIN_MATCH,
            # The association is the reason the verdict changed, so it is the
            # reason a reader meets first; what the library looked like is kept
            # after it, because it is still true.
            reasons=(note, *comparison.reasons),
            evidence=(*found.evidence, *comparison.evidence),
        )
    # They are already here, the service cannot supply it, or its identity was
    # never settled: the verdict stands, and the contradiction is recorded
    # beside it rather than over it.
    return replace(
        recorded,
        reasons=(*comparison.reasons, note),
        evidence=(*comparison.evidence, *found.evidence),
    )


def _compare_album(
    remote: RemoteAlbum,
    local_artist: ArtistRecord | None,
    index: dict[str, dict],
    *,
    absence_basis: AbsenceBasis,
    artist_names: tuple[str, ...] = (),
    library: LibraryIndex | None = None,
    library_index: dict[str, dict] | None = None,
) -> AlbumComparison:
    """One release: candidates first, then its tracks, then a state."""
    if remote.available is False:
        return AlbumComparison(
            remote=remote,
            state=AlbumState.UNAVAILABLE,
            evidence=(
                Evidence(
                    "availability", "conflicting", "the service cannot provide it"
                ),
            ),
        )

    candidates = _candidates(remote, local_artist, index)
    if not candidates and library_index is not None:
        # Nothing of this artist's own: the rest of the library still may have
        # it, filed under another artist or on a compilation.
        candidates = _candidates(remote, None, library_index)
    if not candidates:
        if library is not None and library.trusted:
            return _compare_against_library(remote, library)
        licensed = absence_basis is AbsenceBasis.LIBRARY or (
            absence_basis is AbsenceBasis.ARTIST
            and _artist_scope_answers(remote, artist_names)
        )
        state = AlbumState.MISSING_ALBUM if licensed else AlbumState.UNCERTAIN_MATCH
        if licensed:
            reason = "no release of this artist in the library has this title"
        elif absence_basis is AbsenceBasis.ARTIST:
            reason = (
                "a release credited to several artists may be filed in the "
                "library under another one: artist-scoped absence cannot answer"
            )
        else:
            reason = "no candidate, and the local data cannot establish absence"
        missing = state is AlbumState.MISSING_ALBUM
        tracks = tuple(
            TrackComparison(
                remote=track,
                state=_unmatched_state(track, None, absence_basis)
                if missing
                else TrackState.UNKNOWN,
                evidence=(Evidence("absence", "conflicting", reason),)
                if missing
                else (),
            )
            for track in remote.tracks
        )
        return AlbumComparison(
            remote=remote,
            state=state,
            tracks=tracks,
            reasons=(reason,),
            tracks_inspected=bool(remote.tracks),
        )

    chosen, ambiguous, album_evidence, reasons = _choose_candidate(remote, candidates)
    if chosen is None:
        if library is not None and library.trusted:
            # The same title belongs to somebody else: what the library holds of
            # the recordings themselves is still an answerable question.
            return _compare_against_library(remote, library, reasons=tuple(reasons))
        return AlbumComparison(
            remote=remote,
            state=AlbumState.UNCERTAIN_MATCH,
            candidates=candidates,
            evidence=album_evidence,
            reasons=tuple(reasons) or ("several candidates, none better than another",),
            tracks=tuple(
                TrackComparison(remote=track, state=TrackState.UNKNOWN)
                for track in remote.tracks
            ),
            tracks_inspected=bool(remote.tracks),
        )

    if not remote.tracks:
        # The release's tracks were not read (a budget, or a release left
        # uninspected): nothing about its contents may be claimed.
        return AlbumComparison(
            remote=remote,
            state=AlbumState.UNCERTAIN_MATCH,
            local=chosen,
            candidates=candidates,
            evidence=album_evidence,
            reasons=(
                (
                    "the release's tracks were not inspected, so its contents "
                    "cannot be compared"
                ),
            ),
            tracks_inspected=False,
        )

    if not chosen.tracks and (chosen.track_count or 0) > 0:
        return AlbumComparison(
            remote=remote,
            state=AlbumState.SCAN_ERROR,
            local=chosen,
            candidates=candidates,
            evidence=album_evidence,
            reasons=("the local release's track list could not be read",),
            tracks=tuple(
                TrackComparison(remote=track, state=TrackState.UNKNOWN)
                for track in remote.tracks
            ),
        )

    tracks = _compare_tracks(remote, chosen, absence_basis=absence_basis)
    tracks, elsewhere = _look_up_elsewhere(tracks, library)
    state, state_reasons = _album_state(remote, chosen, tracks, absence_basis)
    stats = _counts(tracks)
    evidence = (
        *album_evidence,
        Evidence(
            "content",
            "supporting",
            f"{stats.get(TrackState.CONFIRMED, 0)} of {len(tracks)} track(s) confirmed",
        ),
    )
    reason = (*reasons, *state_reasons)
    if elsewhere:
        reason = (
            *reason,
            f"{elsewhere} recording(s) are on other releases of the library",
        )
    if ambiguous:
        reason = (*reason, "other candidates were considered and rejected")
    return AlbumComparison(
        remote=remote,
        state=state,
        local=chosen,
        tracks=tracks,
        local_only=_local_only(chosen, tracks),
        candidates=candidates,
        evidence=evidence,
        reasons=reason,
        tracks_inspected=True,
    )


def _as_repeat_edition(
    comparison: AlbumComparison, earlier_remote_id: str
) -> AlbumComparison:
    """The same local release reached again by another remote edition."""
    return AlbumComparison(
        remote=comparison.remote,
        state=comparison.state,
        local=comparison.local,
        tracks=comparison.tracks,
        local_only=comparison.local_only,
        candidates=comparison.candidates,
        evidence=comparison.evidence,
        reasons=(*comparison.reasons, f"an edition of the release {earlier_remote_id}"),
        same_local_album_as=earlier_remote_id,
    )


# -- a release the library has nowhere --------------------------------------


def _compare_against_library(
    remote: RemoteAlbum,
    library: LibraryIndex,
    *,
    reasons: tuple[str, ...] = (),
) -> AlbumComparison:
    """A release with no local counterpart, checked recording by recording.

    Used only when the whole library was read and verified, and only when no
    release of the artist — nor of anybody else — looks like this one. Each
    track is looked up across every artist, so a collaboration filed under
    somebody else, or a song on a compilation, counts as present; what the index
    does not hold is then genuinely absent from the library.

    Nothing here weakens the artist-scoped rule: a track the library *does* hold
    is reported as present, and one it does not is reported absent only because
    the whole library was read.
    """
    if not remote.tracks:
        return AlbumComparison(
            remote=remote,
            state=AlbumState.UNCERTAIN_MATCH,
            reasons=(
                *reasons,
                (
                    "the release's tracks were not inspected, so its contents "
                    "cannot be compared"
                ),
            ),
            tracks_inspected=False,
        )

    comparisons: list[TrackComparison] = []
    used: set[str] = set()
    # The local recordings each ISRC has spoken for: a local track may answer
    # twice only for two listings of one recording, which is what a shared code
    # means. Keyed by the code, not by the local id — keyed by the id (as it
    # was) every later remote track could take a recording an earlier one had
    # already been confirmed against, whatever code it carried.
    reusable: dict[str, set[str]] = {}
    for track in remote.tracks:
        # One local recording answers for one remote recording — unless the two
        # remote tracks carry the same ISRC, in which case they are one
        # recording listed twice and the same file answers for both.
        code = normalize_isrc(track.isrc)
        found = library.look(track, exclude=used - reusable.get(code, set()))
        if found.track is None and track.available is False:
            # The service will not serve it and the library does not hold it:
            # it is neither here nor something a download could add. A recording
            # the library *does* hold is answered for by the library, whatever
            # the service's region says today — the album path reads it that
            # way, and the two paths must agree on the same pair.
            comparisons.append(
                TrackComparison(remote=track, state=TrackState.UNAVAILABLE)
            )
            continue
        comparisons.append(
            TrackComparison(
                remote=track,
                state=found.state,
                local=found.track,
                evidence=found.evidence,
            )
        )
        if found.track is not None:
            used.add(found.track.id)
            if code:
                reusable.setdefault(code, set()).add(found.track.id)
    tracks = tuple(comparisons)
    counts = _counts(tracks)
    confirmed = counts.get(TrackState.CONFIRMED, 0)
    missing = counts.get(TrackState.MISSING, 0)
    unresolved = (
        counts.get(TrackState.AMBIGUOUS, 0)
        + counts.get(TrackState.UNKNOWN, 0)
        + counts.get(TrackState.UNAVAILABLE, 0)
    )
    reasons = list(reasons)
    if remote.tracks_incomplete:
        reasons.append("the service returned fewer tracks than it says the release has")

    if unresolved and (confirmed or missing):
        reasons.append(f"{unresolved} track(s) could not be resolved either way")
        state = AlbumState.PARTIAL_ALBUM
    elif unresolved:
        reasons.append("no recording of this release could be settled")
        state = AlbumState.UNCERTAIN_MATCH
    elif confirmed and missing:
        reasons.append(
            f"{confirmed} of {len(tracks)} track(s) are elsewhere in the library, "
            f"{missing} are not"
        )
        state = AlbumState.ADDITIONAL_TRACKS
    elif confirmed:
        reasons.append(
            "every track of this release is in the library, on other releases"
        )
        state = AlbumState.EQUIVALENT_EDITION
    elif remote.tracks_incomplete:
        reasons.append(
            "the release's own track list is short: absence cannot be claimed"
        )
        state = AlbumState.UNCERTAIN_MATCH
    else:
        reasons.append("no recording of this release is anywhere in the library")
        state = AlbumState.MISSING_ALBUM

    evidence = (
        Evidence(
            "library",
            "strong",
            f"checked against the whole library ({library.tracks} track(s), read "
            "through the album index)",
        ),
    )
    return AlbumComparison(
        remote=remote,
        state=state,
        tracks=tracks,
        evidence=evidence,
        reasons=tuple(reasons),
        tracks_inspected=True,
    )


# -- local candidates ------------------------------------------------------


def _local_index(
    local_artist: ArtistRecord | None, orphans: tuple[AlbumRecord, ...] = ()
) -> dict[str, dict]:
    """The local releases indexed by title and by UPC, so a comparison is not a cross product."""
    by_title: dict[str, list[AlbumRecord]] = {}
    by_upc: dict[str, list[AlbumRecord]] = {}
    albums: list[AlbumRecord] = list(local_artist.albums) if local_artist else []
    albums.extend(orphans)
    for album in albums:
        by_title.setdefault(normalize.title_key(album.title), []).append(album)
        if album.upc:
            by_upc.setdefault(album.upc, []).append(album)
    return {"title": by_title, "upc": by_upc, "albums": albums}


def _candidates(
    remote: RemoteAlbum, local_artist: ArtistRecord | None, index: dict
) -> tuple[AlbumRecord, ...]:
    """The local releases worth comparing, found by index first.

    A UPC match is found by its own index; a title match by the title index; the
    remaining releases of the artist are only looked at when the title is close
    enough to be worth it, so a big library does not become a full cross product.
    """
    found: list[AlbumRecord] = []
    if remote.upc:
        found.extend(index["upc"].get(remote.upc, ()))
    found.extend(index["title"].get(normalize.title_key(remote.title), ()))
    if not found:
        similar = [
            (normalize.title_alike(remote.title, album.title), album)
            for album in index["albums"]
        ]
        similar = sorted(
            ((score, album) for score, album in similar if score >= TITLE_SUPPORT),
            key=lambda pair: (-pair[0], pair[1].id),
        )
        found.extend(album for _, album in similar[:SIMILAR_CANDIDATES])
    unique: dict[str, AlbumRecord] = {}
    for album in found:
        unique.setdefault(album.id, album)
    return tuple(unique.values())


def _choose_candidate(
    remote: RemoteAlbum, candidates: tuple[AlbumRecord, ...]
) -> tuple[AlbumRecord | None, tuple[AlbumRecord, ...], list[Evidence], list[str]]:
    """The best-supported candidate, or none when two are equally plausible.

    The comparison is between *all* the candidates, not between the first one
    and the rest: a release filed in the library before the right one must not
    be preferred to it merely by being first. Candidates the album-level facts
    score equally — a standard edition and the deluxe one filed beside it are
    both "same title, same artist, same year" — are separated by their contents,
    which is the only evidence that says which of them holds this release's
    recordings. When contents cannot separate them either, nothing does: the
    pairing is refused rather than guessed, and the release is then answered for
    by the library, recording by recording, or left undecided when the library
    cannot answer. The inventory's order never decides anything.
    """
    scored = [
        (evidence, album)
        for album in candidates
        if not _another_artist(remote, album)
        for evidence in (_album_evidence(remote, album),)
    ]
    if not scored:
        return (
            None,
            candidates,
            [],
            ["the only releases of this title belong to another artist"],
        )
    best_score = max(_evidence_score(evidence) for evidence, _ in scored)
    leading = [
        (evidence, album)
        for evidence, album in scored
        if _evidence_score(evidence) == best_score
    ]
    best_evidence, best = leading[0]
    tied = tuple(album for _, album in leading[1:])
    if len(leading) > 1:
        decided = _by_contents(remote, leading)
        if decided is not None:
            best, best_evidence = decided
            tied = tuple(album for _, album in leading if album is not best)
        else:
            return (
                None,
                candidates,
                best_evidence,
                [f"{len(leading)} candidates are equally plausible"],
            )
    reasons = [
        f"{item.detail}"
        for item in best_evidence
        if item.weight in {"strong", "conflicting"}
    ]
    return best, tied, best_evidence, reasons


def _by_contents(
    remote: RemoteAlbum, leading: list[tuple[list[Evidence], AlbumRecord]]
) -> tuple[AlbumRecord, list[Evidence]] | None:
    """The one candidate whose release holds this release's recordings.

    Only asked when the album-level facts are equal, and answered only when one
    candidate holds strictly more of the recordings than the others: two
    candidates that hold the same number are not separated by this, and a
    candidate that holds none of them says nothing.
    """
    if not remote.tracks:
        return None
    counted = [
        (_content_overlap(remote, album), album, evidence)
        for evidence, album in leading
    ]
    most = max(count for count, _, _ in counted)
    if most == 0:
        return None
    winners = [(album, evidence) for count, album, evidence in counted if count == most]
    if len(winners) > 1:
        return None
    return winners[0]


def _content_overlap(remote: RemoteAlbum, album: AlbumRecord) -> int:
    """How many of a release's recordings this local release holds.

    The same test a track comparison applies — a shared ISRC, or the same main
    title with the same version tags, no clashing qualifier, an agreeing artist
    and a length within the tolerance — asked of every track rather than of one
    pair. Supporting evidence for choosing between candidates: it never
    confirms a recording on its own (that is `_compare_track`'s job).
    """
    codes = {code for track in album.tracks if (code := _first_isrc(track))}
    by_title: dict[str, list[TrackRecord]] = {}
    for track in album.tracks:
        by_title.setdefault(normalize.title_key(track.title), []).append(track)
    held = 0
    for track in remote.tracks:
        if (code := normalize_isrc(track.isrc)) and code in codes:
            held += 1
            continue
        for local in by_title.get(normalize.title_key(track.title), ()):
            if normalize.recording_tags(track.title) != normalize.recording_tags(
                local.title
            ):
                continue
            if normalize.qualifiers_clash(track.title, local.title):
                continue
            if (
                track.artists
                and local.artists
                and not _artists_agree(track.artists, local.artists)
            ):
                continue
            gap = _duration_gap(track.duration_ms, local.duration_ms)
            if gap is not None and gap > DURATION_LIMIT_MS:
                continue
            held += 1
            break
    return held


def _first_isrc(track: TrackRecord) -> str | None:
    """The recording code of a local track, normalized, when it has one."""
    return normalize_isrc(track.isrc[0]) if track.isrc else None


def _artist_scope_answers(remote: RemoteAlbum, artist_names: tuple[str, ...]) -> bool:
    """Whether an artist's own releases can answer for this one being absent.

    Only for a release of that artist alone. A release credited to several
    artists, or filed under a different album artist, may sit in the library
    under another artist: this artist's releases say nothing about it.
    """
    if remote.compilation:
        return False
    if len(remote.artist_ids) > 1:
        return False
    if not artist_names or not remote.albumartist:
        return len(remote.artist_ids) <= 1
    keys = {normalize.name_key(name) for name in artist_names if name}
    return normalize.name_key(remote.albumartist) in keys


def _another_artist(remote: RemoteAlbum, local: AlbumRecord) -> bool:
    """Whether the release-level facts say these belong to different artists.

    A UPC match overrules the names: one product is one release whatever it is
    called. Otherwise two album artists that are not the same name are enough to
    stop comparing contents — a "Greatest Hits" is a great many albums.
    """
    if remote.upc and local.upc and remote.upc == local.upc:
        return False
    if not remote.albumartist or not local.albumartist:
        return False
    return not normalize.same_text(remote.albumartist, local.albumartist)


def _album_evidence(remote: RemoteAlbum, local: AlbumRecord) -> list[Evidence]:
    """Independent facts about whether these two releases are the same one.

    Each is recorded as it is, conflicting ones included: nothing here decides,
    and a single fact — a title, or a track count — is never enough on its own.
    """
    evidence: list[Evidence] = []
    if remote.upc and local.upc:
        if remote.upc == local.upc:
            evidence.append(Evidence("upc", "strong", f"same UPC {remote.upc}"))
        else:
            evidence.append(
                Evidence(
                    "upc", "conflicting", f"different UPCs ({remote.upc} / {local.upc})"
                )
            )
    else:
        evidence.append(Evidence("upc", "supporting", "no UPC on one side"))

    if normalize.same_text(remote.title, local.title):
        evidence.append(Evidence("title", "strong", "same title"))
    else:
        likeness = normalize.title_alike(remote.title, local.title)
        weight = "supporting" if likeness >= TITLE_SUPPORT else "conflicting"
        evidence.append(Evidence("title", weight, f"titles alike {likeness:.2f}"))

    if remote.albumartist and local.albumartist:
        if normalize.same_text(remote.albumartist, local.albumartist):
            evidence.append(Evidence("albumartist", "supporting", "same album artist"))
        else:
            evidence.append(
                Evidence(
                    "albumartist",
                    "conflicting",
                    f"different album artists ({remote.albumartist} / {local.albumartist})",
                )
            )

    if remote.year is not None and local.year is not None:
        gap = abs(remote.year - local.year)
        weight = "supporting" if gap <= 1 else "conflicting"
        evidence.append(
            Evidence("year", weight, f"release years {remote.year} / {local.year}")
        )

    if remote.track_count is not None and local.track_count is not None:
        # Supporting either way: a deluxe edition legitimately holds more.
        evidence.append(
            Evidence(
                "track_count",
                "supporting",
                f"{remote.track_count} / {local.track_count} tracks",
            )
        )

    if normalize.edition(remote.title) and normalize.edition(
        remote.title
    ) != normalize.edition(local.title):
        evidence.append(
            Evidence(
                "edition",
                "supporting",
                f"edition {normalize.edition(remote.title)} on one side",
            )
        )
    return evidence


def _evidence_score(evidence: list[Evidence]) -> int:
    """How much the album-level facts support a match: strong counts double."""
    score = 0
    for item in evidence:
        if item.weight == "strong":
            score += 2
        elif item.weight == "supporting":
            score += 1
        elif item.weight == "conflicting" and item.kind in {"upc", "title"}:
            score -= 1
    return score


# -- track identity --------------------------------------------------------


def _compare_track(
    remote: RemoteTrack,
    local: TrackRecord,
    *,
    remote_album: RemoteAlbum,
    local_album: AlbumRecord,
) -> tuple[bool, tuple[Evidence, ...], tuple[str, ...], int | None]:
    """Whether this local track is this remote recording, and on what evidence.

    Confirmation needs strong title or identifier evidence and **no** conflict.
    Every conflict found is returned, and any one of them prevents a match: a
    different ISRC, other version qualifiers, another artist, a length further
    apart than the API's precision explains.
    """
    evidence: list[Evidence] = []
    conflicts: list[str] = []
    strong = False

    def conflict(kind: str, detail: str) -> None:
        """One disagreement, kept both as a gate and as evidence."""
        conflicts.append(detail)
        evidence.append(Evidence(kind, "conflicting", detail))

    remote_isrc = normalize_isrc(remote.isrc)
    local_isrc = normalize_isrc(local.isrc[0] if local.isrc else None)
    if remote_isrc and local_isrc:
        if remote_isrc == local_isrc:
            strong = True
            evidence.append(Evidence("isrc", "strong", f"same ISRC {remote_isrc}"))
        else:
            conflict("isrc", f"different ISRCs ({remote_isrc} / {local_isrc})")
    elif remote_isrc or local_isrc:
        evidence.append(Evidence("isrc", "supporting", "an ISRC on one side only"))

    remote_tags = normalize.recording_tags(remote.title)
    local_tags = normalize.recording_tags(local.title)
    if remote_tags != local_tags:
        conflict(
            "version",
            "other recording versions "
            f"({', '.join(sorted(remote_tags)) or 'studio'} / "
            f"{', '.join(sorted(local_tags)) or 'studio'})",
        )

    if normalize.qualifiers_clash(remote.title, local.title):
        conflict(
            "version",
            "other qualifiers "
            f"({normalize.title_qualifiers(remote.title)} / "
            f"{normalize.title_qualifiers(local.title)})",
        )

    if remote.title == local.title:
        strong = True
        evidence.append(Evidence("title", "strong", "identical title"))
    elif normalize.same_text(remote.title, local.title):
        strong = True
        evidence.append(Evidence("title", "strong", "same title after normalization"))
    elif normalize.title_key(remote.title) == normalize.title_key(local.title):
        strong = True
        evidence.append(Evidence("title", "strong", "same main title"))
    else:
        likeness = normalize.title_alike(remote.title, local.title)
        evidence.append(Evidence("title", "supporting", f"titles alike {likeness:.2f}"))
        if likeness < TITLE_SUPPORT:
            conflicts.append("titles do not agree")

    if remote.artists and local.artists:
        if _artists_agree(remote.artists, local.artists):
            evidence.append(Evidence("artist", "supporting", "a shared artist"))
        else:
            conflict(
                "artist",
                f"different artists ({', '.join(remote.artists)} / "
                f"{', '.join(local.artists)})",
            )
    else:
        evidence.append(Evidence("artist", "supporting", "artists on one side only"))

    delta = _duration_delta(remote, local)
    if delta is not None:
        if delta <= DURATION_STRONG_MS:
            evidence.append(Evidence("duration", "supporting", f"{delta} ms apart"))
        elif delta <= DURATION_LIMIT_MS:
            evidence.append(
                Evidence("duration", "supporting", f"{delta} ms apart (marginal)")
            )
        else:
            conflict("duration", f"lengths {delta} ms apart")

    if (
        remote_album.disc_count
        and local_album.disc_count
        and remote.disc_number
        and local.disc_number
        and remote.disc_number > local_album.disc_count
    ):
        conflict("disc", "disc number beyond the local release")

    return strong and not conflicts, tuple(evidence), tuple(conflicts), delta


def _artists_agree(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    keys = {normalize.name_key(name) for name in left}
    their_keys = {normalize.name_key(name) for name in right}
    if keys & their_keys:
        return True
    return any(normalize.alike(one, other) >= 0.9 for one in left for other in right)


def _duration_delta(remote: RemoteTrack, local: TrackRecord) -> int | None:
    if remote.duration_ms is None or local.duration_ms is None:
        return None
    return abs(remote.duration_ms - local.duration_ms)


def _match_track(remote: RemoteTrack, album: RemoteAlbum) -> MatchTrack:
    """The upstream shape of a remote track, for its primitives."""
    return MatchTrack(
        title=remote.title,
        artists=list(remote.artists),
        album=album.title,
        duration_ms=remote.duration_ms,
        explicit=bool(remote.explicit),
        isrc=remote.isrc,
        ids={remote.source: remote.id},
    )


def _match_local(track: TrackRecord, album: AlbumRecord) -> MatchTrack:
    """The upstream shape of a local track."""
    return MatchTrack(
        title=track.title,
        artists=list(track.artists),
        album=album.title,
        duration_ms=track.duration_ms,
        isrc=track.isrc[0] if track.isrc else None,
        ids={"navidrome": track.id},
    )


def _compare_tracks(
    remote: RemoteAlbum,
    local: AlbumRecord,
    *,
    absence_basis: AbsenceBasis,
) -> tuple[TrackComparison, ...]:
    """Every remote track, matched one-to-one against the local release's tracks."""
    pairs: dict[int, list[_Option]] = {}
    for remote_at, remote_track in enumerate(remote.tracks):
        options: list[_Option] = []
        for local_at, local_track in enumerate(local.tracks):
            confirmable, evidence, _conflicts, delta = _compare_track(
                remote_track,
                local_track,
                remote_album=remote,
                local_album=local,
            )
            # A candidate is *plausible* when the titles could be the same
            # recording, even if a conflict (an ISRC, a version, a length) stops
            # confirmation. Only a plausible one makes "ambiguous" honest;
            # anything else is simply another song.
            plausible = _plausible(remote_track, local_track)
            if not confirmable and not plausible:
                continue
            options.append(
                _Option(local_at, confirmable, evidence, delta, _strength(evidence))
            )
        # Deterministic order: the confirmable ones first, identifier evidence
        # above title evidence, then the closest length.
        options.sort(
            key=lambda option: (
                not option.confirmable,
                -option.strength,
                option.delta if option.delta is not None else DURATION_LIMIT_MS,
                option.local_at,
            )
        )
        pairs[remote_at] = options

    assigned = _assign(pairs)

    comparisons: list[TrackComparison] = []
    for remote_at, remote_track in enumerate(remote.tracks):
        match = assigned.get(remote_at)
        if match is not None:
            comparisons.append(
                TrackComparison(
                    remote=remote_track,
                    state=TrackState.CONFIRMED,
                    local=local.tracks[match.local_at],
                    evidence=match.evidence,
                    duration_delta_ms=match.delta,
                )
            )
            continue
        options = pairs.get(remote_at, [])
        comparisons.append(
            TrackComparison(
                remote=remote_track,
                state=_unmatched_state(
                    remote_track,
                    local,
                    absence_basis,
                    had_candidate=bool(options),
                ),
                # What was weighed is kept: a rejection nobody can inspect is a
                # verdict, not evidence.
                evidence=(
                    *options[0].evidence,
                    Evidence(
                        "candidate",
                        "supporting",
                        "a plausible local track was considered and not confirmed",
                    ),
                )
                if options
                else (),
            )
        )
    return tuple(comparisons)


@dataclass(slots=True, frozen=True)
class _Option:
    """One local track considered for one remote track."""

    local_at: int
    confirmable: bool
    evidence: tuple[Evidence, ...]
    delta: int | None
    #: 2 for an identifier match (an ISRC), 1 for title evidence: an exact
    #: recording code is stronger than a name and must win in the assignment.
    strength: int = 1


def _strength(evidence: tuple[Evidence, ...]) -> int:
    """How the evidence ranks: an identifier match, or merely a title."""
    if any(item.kind == "isrc" and item.weight == "strong" for item in evidence):
        return 2
    return 1


def _plausible(remote: RemoteTrack, local: TrackRecord) -> bool:
    """Whether these two could be one recording, before any conflict is weighed.

    The main titles agreeing, or being close, is what makes a rejected pair worth
    reporting as ambiguous instead of passing over as another song.
    """
    if remote.title == local.title or normalize.same_text(remote.title, local.title):
        return True
    if normalize.title_key(remote.title) == normalize.title_key(local.title):
        return True
    return normalize.title_alike(remote.title, local.title) >= TITLE_SUPPORT


def _unmatched_state(
    remote: RemoteTrack,
    local: AlbumRecord | None,
    absence_basis: AbsenceBasis,
    *,
    had_candidate: bool = False,
) -> TrackState:
    """What an unmatched remote track is: never a guess, never a false absence."""
    if remote.available is False:
        return TrackState.UNAVAILABLE
    if had_candidate:
        return TrackState.AMBIGUOUS
    if local is None:
        return (
            TrackState.MISSING
            if absence_basis is not AbsenceBasis.NONE
            else TrackState.UNKNOWN
        )
    if local.tracks_incomplete:
        # The local release holds more tracks than were read: this one may be
        # among them, so its absence cannot be claimed.
        return TrackState.UNKNOWN
    if absence_basis is AbsenceBasis.NONE:
        return TrackState.UNKNOWN
    return TrackState.MISSING


#: The states a recording can be in when the chosen local release did not
#: account for it, and which the rest of the library may still answer for.
_LOOKUP_STATES = frozenset(
    {
        TrackState.MISSING,
        TrackState.AMBIGUOUS,
        TrackState.UNKNOWN,
        TrackState.UNAVAILABLE,
    }
)


def _look_up_elsewhere(
    tracks: tuple[TrackComparison, ...], library: LibraryIndex | None
) -> tuple[tuple[TrackComparison, ...], int]:
    """Unmatched recordings, looked up across the whole library.

    A recording the chosen local release does not hold can still be in the
    library: on another edition of the release, on a single, on a compilation,
    on somebody else's album. Comparing it against one local release and
    stopping there is what turns a bonus track into a false absence, so every
    recording the release left unaccounted for is asked of the library — when,
    and only when, the library was read in full and can answer.

    Only a confirmation is taken from this, and one admission: a recording the
    release could not place, whose title the library does hold under a different
    code, is `ambiguous` rather than missing — the pair may be one recording
    re-released under a new code, and saying "missing" of it would both overstate
    what is known and offer a download of something already there. Nothing else
    changes: a rejection keeps the evidence it was rejected on, doubt stays
    doubt, and a library that has nothing to add leaves the verdict as it was.
    """
    if library is None or not library.trusted:
        return tracks, 0
    taken = {track.local.id for track in tracks if track.local is not None}
    elsewhere = 0
    resolved: list[TrackComparison] = []
    for track in tracks:
        if track.state not in _LOOKUP_STATES:
            resolved.append(track)
            continue
        found = library.look(track.remote, exclude=taken)
        if found.state is TrackState.CONFIRMED and found.track is not None:
            taken.add(found.track.id)
            elsewhere += 1
            resolved.append(
                replace(
                    track,
                    state=TrackState.CONFIRMED,
                    local=found.track,
                    duration_delta_ms=_duration_gap(
                        track.remote.duration_ms, found.track.duration_ms
                    ),
                    evidence=(
                        *track.evidence,
                        *found.evidence,
                        Evidence(
                            "library",
                            "strong",
                            f"on another release of the library, {found.track.id}",
                        ),
                    ),
                )
            )
            continue
        if found.state is TrackState.AMBIGUOUS and track.state is TrackState.MISSING:
            resolved.append(
                replace(
                    track,
                    state=TrackState.AMBIGUOUS,
                    evidence=(*track.evidence, *found.evidence),
                )
            )
            continue
        resolved.append(
            replace(
                track,
                evidence=(
                    *track.evidence,
                    Evidence(
                        "library",
                        "supporting",
                        "no other release of the library has it either",
                    ),
                ),
            )
        )
    return tuple(resolved), elsewhere


def _assign(
    pairs: dict[int, list[_Option]],
) -> dict[int, _Option]:
    """One-to-one assignment, maximising the number of confirmed pairs.

    Each local track satisfies at most one remote track. Remote tracks are
    visited fewest-candidates-first, and an augmenting path may reassign an
    earlier pair, so a greedy first come, first served result cannot leave a
    remote track unmatched that another assignment would have covered. Results
    are deterministic: the same inputs give the same assignment.
    """
    confirmable = {
        remote_at: [option for option in options if option.confirmable]
        for remote_at, options in pairs.items()
    }
    confirmable = {
        remote_at: options for remote_at, options in confirmable.items() if options
    }
    owner: dict[int, int] = {}
    chosen: dict[int, _Option] = {}

    def augment(remote_at: int, seen: set[int]) -> bool:
        for option in confirmable[remote_at]:
            if option.local_at in seen:
                continue
            seen.add(option.local_at)
            if option.local_at not in owner or augment(owner[option.local_at], seen):
                owner[option.local_at] = remote_at
                chosen[remote_at] = option
                return True
        return False

    for remote_at in sorted(
        confirmable, key=lambda item: (len(confirmable[item]), item)
    ):
        augment(remote_at, set())
    return chosen


def _local_only(
    local: AlbumRecord, tracks: tuple[TrackComparison, ...]
) -> tuple[TrackRecord, ...]:
    """The local tracks the release does not have: owned, so never "missing"."""
    matched = {track.local.id for track in tracks if track.local is not None}
    return tuple(track for track in local.tracks if track.id not in matched)


def _counts(tracks: tuple[TrackComparison, ...]) -> dict[TrackState, int]:
    counts: dict[TrackState, int] = {}
    for track in tracks:
        counts[track.state] = counts.get(track.state, 0) + 1
    return counts


# -- the album's state -----------------------------------------------------


def _album_state(
    remote: RemoteAlbum,
    local: AlbumRecord,
    tracks: tuple[TrackComparison, ...],
    absence_basis: AbsenceBasis,
) -> tuple[AlbumState, tuple[str, ...]]:
    """What may be said about the release, from its tracks and its metadata."""
    counts = _counts(tracks)
    confirmed = counts.get(TrackState.CONFIRMED, 0)
    missing = counts.get(TrackState.MISSING, 0)
    unresolved = counts.get(TrackState.AMBIGUOUS, 0) + counts.get(TrackState.UNKNOWN, 0)
    reasons: list[str] = []

    if remote.tracks_incomplete:
        reasons.append("the service returned fewer tracks than it says the release has")
    if not tracks:
        return AlbumState.UNCERTAIN_MATCH, ("the release lists no tracks",)

    if confirmed / len(tracks) < CONTENT_SHARE and not _metadata_agrees(remote, local):
        return AlbumState.UNCERTAIN_MATCH, (*reasons, "the contents do not agree")

    if unresolved:
        reasons.append(f"{unresolved} track(s) could not be resolved either way")
        # Nothing settled either way is doubt, not a partially owned release —
        # the same reading the library-wide path gives the same tracks.
        if not (confirmed or missing):
            return AlbumState.UNCERTAIN_MATCH, tuple(reasons)
        return AlbumState.PARTIAL_ALBUM, tuple(reasons)

    if missing and confirmed:
        reasons.append(
            f"{missing} track(s) are not in the local release, {confirmed} are"
        )
        return AlbumState.ADDITIONAL_TRACKS, tuple(reasons)

    if missing and not confirmed:
        # The candidate shares no track with the release: the match is doubtful,
        # and a doubtful match is never a missing album.
        reasons.append("the chosen local release shares no track with this one")
        return AlbumState.UNCERTAIN_MATCH, tuple(reasons)

    if remote.tracks_incomplete:
        return AlbumState.PARTIAL_ALBUM, tuple(reasons)

    if _same_release(remote, local):
        return AlbumState.COMPLETE, ()
    reasons.append("the same recordings, under another release or edition")
    return AlbumState.EQUIVALENT_EDITION, tuple(reasons)


def _same_release(remote: RemoteAlbum, local: AlbumRecord) -> bool:
    """Whether both sides describe one release, judged on what they say.

    Native ids never decide this: Navidrome and a music service issue unrelated
    ids, so requiring them to match would call every release an edition. What
    both sides state is what decides — title, edition, UPC when both have one,
    year, and the number of tracks.

    The edition is compared only when both sides name one. A service states it
    as its own field, a library often states it only in the title, and neither
    absence is a disagreement: a release whose titles, year, track count and
    recordings are the same one is the same release, whatever one side left
    unsaid.
    """
    if not normalize.same_text(remote.title, local.title):
        return False
    theirs, ours = normalize.fold(remote.version), normalize.fold(local.version)
    if theirs and ours and theirs != ours:
        return False
    if remote.upc and local.upc and remote.upc != local.upc:
        return False
    if (
        remote.year is not None
        and local.year is not None
        and abs(remote.year - local.year) > 1
    ):
        return False
    return not (
        remote.track_count is not None
        and local.track_count is not None
        and remote.track_count != local.track_count
    )


def _metadata_agrees(remote: RemoteAlbum, local: AlbumRecord) -> bool:
    """Whether the release-level facts agree, or identify the release outright."""
    if remote.upc and local.upc and remote.upc == local.upc:
        return True
    if not normalize.same_text(remote.title, local.title):
        return False
    if (
        remote.albumartist
        and local.albumartist
        and not normalize.same_text(remote.albumartist, local.albumartist)
    ):
        return False
    same_year = (
        remote.year is not None
        and local.year is not None
        and abs(remote.year - local.year) <= 1
    )
    same_count = (
        remote.track_count is not None
        and local.track_count is not None
        and abs(remote.track_count - local.track_count) <= 1
    )
    return same_year or same_count


# -- missing recordings, counted once --------------------------------------


def _missing_recordings(
    comparisons: list[AlbumComparison],
) -> tuple[MissingRecording, ...]:
    """Every recording the library lacks, once, with all the releases holding it.

    Several editions of one release are not several missing songs: they are one
    recording and a list of the releases it is on.
    """
    found: dict[str, dict] = {}
    by_isrc: dict[str, str] = {}
    by_title: dict[str, str] = {}
    for comparison in comparisons:
        if comparison.state in {AlbumState.UNAVAILABLE, AlbumState.SCAN_ERROR}:
            continue
        for track in comparison.missing_tracks:
            isrc = normalize_isrc(track.remote.isrc)
            # Without a code, a title alone is not identity: the artist and the
            # version the title names are part of what makes it this recording.
            title = "|".join(
                (
                    normalize.title_key(track.remote.title),
                    normalize.name_key(", ".join(track.remote.artists)),
                    ",".join(sorted(normalize.recording_tags(track.remote.title))),
                )
            )
            # One recording, found twice: by its code when both sides have one,
            # and by its title — punctuation variants included — only when a
            # code cannot settle it. Two different codes stay two recordings
            # however alike their titles are.
            key = (
                (isrc and by_isrc.get(isrc)) or (not isrc and by_title.get(title)) or ""
            )
            if not key:
                key = isrc or title or f"{comparison.remote.id}:{track.remote.id}"
            if isrc:
                by_isrc.setdefault(isrc, key)
            if title:
                by_title.setdefault(title, key)
            entry = found.setdefault(
                key,
                {
                    "title": track.remote.title,
                    "isrc": isrc,
                    "releases": [],
                    "evidence": track.evidence,
                },
            )
            release = (
                comparison.remote.source,
                comparison.remote.id,
                comparison.remote.title,
            )
            if release not in entry["releases"]:
                entry["releases"].append(release)
    return tuple(
        MissingRecording(
            title=entry["title"],
            isrc=entry["isrc"],
            releases=tuple(entry["releases"]),
            evidence=entry["evidence"],
        )
        for _, entry in sorted(found.items())
    )
