# Navidrome

`streamrip navidrome` reads a [Navidrome](https://www.navidrome.org/) library
through its documented OpenSubsonic API, so a later phase can compare it with
what a music provider holds: missing albums, missing tracks, and the tracks
another edition of a release has. This page covers what exists now — the
connection, the inventory of artists — and how to run it without touching a
production installation.

Navidrome is only ever read. No annotation, favourite, playlist, rating or
rescan is sent, and nothing is written to its database.

## What exists now

| Command | Does |
| --- | --- |
| `streamrip navidrome check` | proves the connection and the login, and says what the server can do |
| `streamrip navidrome artists` | lists the artists of the library |
| `streamrip navidrome inventory` | reads a whole inventory and says what it covers |
| `streamrip navidrome catalog` | reads one artist's catalog from a music service |
| `streamrip navidrome compare` | compares that catalog with the library, and says what is what |
| `streamrip navidrome scan` | does that for many artists, with caching and a report |
| `streamrip navidrome cache` | shows or clears the provider metadata cache |
| `streamrip navidrome report` | lists, filters and compares what earlier scans kept |
| `streamrip navidrome select` | chooses what to take from a report, and writes a plan |
| `streamrip navidrome plan` | lists and shows those plans |
| `streamrip navidrome download` | checks a plan again, then downloads what is still missing |
| `streamrip navidrome execution` | lists, shows and retries what a download came to |

`select` writes a plan; `download` checks it against the library and the service
as they are now, and hands the survivors to streamrip's own pipeline — its login,
pacing, retries, history, quality, tagging and folders. The inventory is kept in
memory for one run — there is no second copy of the library on disk.

The same work is a tab of `streamrip web`, at `/navidrome`: the pages render the
stored reports, plans and records, and start scans and downloads as jobs. See
"The web interface" below.

## Development environment

The development install is a virtual environment inside the checkout, with a
configuration directory of its own. The production installation
(`~/.local/bin/streamrip`, its pipx venv, `~/.config/streamrip-navidrome`)
is not touched, not read, and not upgraded.

```bash
cd /path/to/streamrip-navidrome
uv sync --locked --python 3.15

# a configuration of its own: config.toml, state.toml, databases, navidrome.toml
XDG_CONFIG_HOME=~/.config/streamrip-navidrome-dev/xdg \
STREAMRIP_NO_UPDATE_CHECK=1 \
  .venv/bin/streamrip --config-path ~/.config/streamrip-navidrome-dev/config.toml \
  config reset --yes
```

Then point that `config.toml` at development-only places, so a development
download can never land in the production music folder:

| Setting | Development value |
| --- | --- |
| `[downloads] folder` | `~/StreamripDownloads` |
| `[database] downloads_path` | `~/.config/streamrip-navidrome-dev/downloads.db` |
| `[database] failed_downloads_path` | `~/.config/streamrip-navidrome-dev/failed_downloads.db` |

Everything else that is written follows the configuration automatically: the
logins in `state.toml`, the pacing files (`pacing-<source>.json`) and the
databases all live next to the `config.toml` in use.

One part of streamrip does not follow `--config-path`: the app directory
(`config.APP_DIR`, which holds `streamrip web`'s secret key, state and log).
It is `$XDG_CONFIG_HOME/streamrip`, so a development run sets `XDG_CONFIG_HOME`
inside the development tree. That is what the launcher does.

Where things live, and which installation owns them: this fork keeps every
mutable file in `~/.config/streamrip-navidrome/` — its own `config.toml`,
`state.toml` (provider logins), the download databases, `streamrip web`'s secret
and log, and the cache, reports, plans and records under `navidrome/` —
so a stock streamrip install on the same machine shares nothing with it.
`--config-path` moves the configuration (and everything filed beside it);
`STREAMRIP_APP_DIR` moves the application directory itself. Building,
installing, upgrading and running it as a service is in
[packaging.md](packaging.md).

### The launcher

`scripts/run-dev.sh` runs the checkout's own environment against the
development configuration, and refuses to be pointed anywhere else:

```bash
scripts/run-dev.sh navidrome check
scripts/run-dev.sh navidrome artists --limit 50
scripts/run-dev.sh --help
```

It resolves the repository from its own path (the current directory does not
matter), uses `.venv/bin/python`, always passes the development `config.toml`,
sets `XDG_CONFIG_HOME` inside the development directory, sets
`STREAMRIP_NO_UPDATE_CHECK=1`, forwards your arguments, and stops with a clear
message when the environment or the configuration is missing. A `--config-path`
of your own is refused rather than forwarded: one of the two would silently win.

`STREAMRIP_DEV_CONFIG_DIR` selects another development configuration directory,
and it is checked, not trusted. Before anything runs, the directory and the
`config.toml` in it are resolved to real paths — symlinks, `..`, trailing
separators and relative paths included — and refused when they are, or sit
inside, a production configuration directory (`~/.config/streamrip-navidrome`,
`~/.config/streamrip`). A symlink to a production directory is therefore a
production directory.

What that guarantees: no run started through this launcher reads or writes a
production configuration, and the app directory (`~/.config/streamrip`) stays
untouched because `XDG_CONFIG_HOME` is moved into the development tree.

What it does not guarantee, on purpose: it is a launcher, not a sandbox.
`.venv/bin/streamrip` run by hand uses the default configuration and app
directory (`~/.config/streamrip`), the download folder comes from whatever the
configuration says, and nothing here inspects it. The production installation
(`~/.local/bin/streamrip`) is a separate pipx environment, which this
launcher never names.

## Configuration

The settings live in `navidrome.toml`, beside the `config.toml` in use:

| Configuration in use | Settings read |
| --- | --- |
| `~/.config/streamrip-navidrome-dev/config.toml` | `~/.config/streamrip-navidrome-dev/navidrome.toml` |
| `~/.config/streamrip-navidrome/config.toml` | `~/.config/streamrip-navidrome/navidrome.toml` |

So a development run and a production run can only ever read their own server.
`STREAMRIP_NAVIDROME_CONFIG` names another file instead.

```toml
[navidrome]

# The server's address: scheme, host and port. No query, no credentials.
url = "http://127.0.0.1:4533"

# The Navidrome user to read the library as. Read-only: any user will do.
username = "your-user"

# The environment variable holding the password. Never the password itself:
# a file in a configuration directory is a file that gets copied, shared and
# committed. If this line is left out, STREAMRIP_NAVIDROME_PASSWORD is used.
password_env = "STREAMRIP_NAVIDROME_PASSWORD"

# How long one request may take, in seconds (default 30).
timeout = 30
```

| Environment variable | Overrides |
| --- | --- |
| `STREAMRIP_NAVIDROME_CONFIG` | the path of `navidrome.toml` |
| `STREAMRIP_NAVIDROME_URL` | `url` |
| `STREAMRIP_NAVIDROME_USERNAME` | `username` |
| `STREAMRIP_NAVIDROME_PASSWORD` | the variable named by `password_env` |

The password is only ever read from the environment. A `password = "..."` line
is refused with a message saying where it belongs, because a TOML file that
holds one ends up in a backup, a container image or a git repository.

Nothing secret is printed: not the password, not the token, not the salt, and
not the request URL, which carries the token. Failures name the endpoint and
the error the server gave.

## Commands

```console
$ scripts/run-dev.sh navidrome check
Server: http://127.0.0.1:4533
Type: navidrome <server version> (API <api version>)
OpenSubsonic: yes
Extensions: <what your server lists, or "none listed">
Artists: <how many the library has>
Log in: ok as your-user (~/.config/streamrip-navidrome-dev/navidrome.toml)
```

The values in angle brackets are the server's own; nothing here records them
for you. The counts and names below are illustrative, not a claim about any
particular library.

`check` makes two requests: `ping` (which is also the login) and `getArtists`.
It fails with exit code 1, and says why, when the server is unreachable, the
login is refused or the answer is not what the API documents.

```console
$ scripts/run-dev.sh navidrome artists --limit 10
  (the first ten names, as the server has them)
  N artists, N-10 more (--limit)

$ scripts/run-dev.sh navidrome artists --json --limit 2
[
  {
    "id": "2oqINvXw7VjN60GDqM2IvG",
    "name": "Example Artist",
    "album_count": 20,
    "musicbrainz_id": null
  }
]
```

## Inventory

`navidrome inventory` reads the library into small typed records and reports how
much of it came back. It exists to be checked by eye now and compared against a
provider catalogue later.

```console
$ scripts/run-dev.sh navidrome inventory --all
Mode: all
Artists: <how many the library has>
Albums: <distinct releases read>
Tracks: <distinct tracks read>
Coverage: complete
Library coverage: verified
Failures: none

$ scripts/run-dev.sh navidrome inventory --artist "Example Artist" --artist "サンプル"
Mode: artists
Artists: 2
Albums: <the two artists' releases>
Tracks: <their tracks>
Coverage: complete
  "Example Artist": found - by name [Example Artist (<artist id>)]
  "サンプル": found - by name [サンプル (<artist id>)]
Failures: none

$ scripts/run-dev.sh navidrome inventory --starred --json
```

The values in angle brackets are the server's; the shape is what this prints.

Modes, one per run: `--all`, `--starred`, `--artist NAME` (repeatable) and
`--artist-id ID` (repeatable). Nothing is downloaded and nothing in Navidrome is
written.

### What it reads

```
getArtists   every artist, one answer, no paging
getArtist    one artist and the releases filed under them
getAlbum     one release and its whole track list
```

`getArtist` files a release under every artist it is credited to, so a
collaboration is one release seen twice and a compilation is filed under
"Various Artists"; one pass therefore reads every release without listing the
library a second time. Requests are deduplicated by Navidrome id within a run: a
release credited to three artists is read once, and a release listed twice under
one artist is read once.

**Releases filed under no artist** would be invisible to that traversal alone: a
release whose artist id resolves to nobody is in nobody's list. `--all` therefore
also reads the album index (`getAlbumList2`) — ids and album-level metadata only
— and fetches just the releases no artist filed. Nothing is read twice: a
release already read under an artist costs nothing here.

That is what the inventory's **library coverage** reports:

| Library coverage | Meaning |
| --- | --- |
| `verified` | the album index was read in full and every release it lists is accounted for, so an absence can be believed |
| `artist_associations` | only what `getArtist` files under an artist was read: no claim about the whole library |
| `incomplete` | the index was read but not completely (a page limit, a repeated page, a failed read or a failed release) |

Only `verified` is evidence that a release is *not* in the library. The matching
phase has to read this field before reporting anything absent.

An album whose track list came back shorter than the server's own `songCount` is
marked `tracks_incomplete` (`Releases with fewer tracks than the server says` in
the summary): its tracks may not be read as missing tracks.

Artists are read one at a time; the releases of one artist up to
`ALBUM_CONCURRENCY` (4) at a time. That is a bounded number of requests in
flight and progress a large library can still show. The cost of a full pass is
one `getArtist` per artist plus one `getAlbum` per distinct release, which is
what the API charges for the data; nothing here reads a release twice.

### What it keeps

`streamrip/navidrome/models.py` holds the records. Every string is the server's
own: no title, artist name or qualifier is rewritten, and non-Latin metadata
stays as written. Unavailable metadata is `None`; a real `0` or `""` from the
server stays as it is. Durations arrive in whole seconds and are carried as
milliseconds (a multiple of 1000), because this API has no finer precision.

Nothing raw is kept: cover-art ids, image URLs (which carry share tokens), file
paths and the rest of a payload are read for the fields above and dropped. A
failure keeps the endpoint and the server's error code, never a URL or a
credential.

### What the coverage means

| Coverage | Meaning |
| --- | --- |
| `complete` | everything asked for was read |
| `partial` | some of it was; the failures say which artist or release |
| `failed` | nothing was read, and the inventory says why |

`complete` with no artists is an empty answer, not a failure — a library with no
starred artists, or a search that found none. `failed` always carries at least
one failure, and the command exits 1 so a script sees it. One artist's or one
release's failure never costs the others.

A manual lookup has its own outcomes, because they are different questions:

| Status | Meaning |
| --- | --- |
| `found` | the library has exactly this artist |
| `absent` | the server answered, and has no such artist |
| `ambiguous` | several artists could be the one meant: none is chosen |
| `failed` | the question could not be asked, so absence is not claimed |

Names are matched exactly after case, width and spacing (`ＥＸＡＭＰＬＥ` and
`example` are one name), never by position in a search result and never
fuzzily. `search3` matches loosely and lists collaboration pseudo-artists first,
so its results are only candidates: `Example Artist` never resolves to
`Example Artist, Guest`. Fuzzy matching of two spellings of a name is the matcher's
work, in a later phase.

### JSON

`--json` writes one document on stdout and nothing else (streamrip's own log
lines are held back for the duration, since they share that stream). It carries
`schema_version`, the mode, the coverage, totals, notes, every lookup, every
failure, and the artists with their albums and tracks:

```json
{
  "schema_version": 1,
  "mode": "all",
  "coverage": "complete",
  "library_coverage": "verified",
  "totals": {
    "artists": 1,
    "requested": 1,
    "albums": 1,
    "tracks": 2,
    "starred_artists": 0,
    "orphan_albums": 0,
    "albums_with_missing_tracks": 0
  },
  "notes": [],
  "lookups": [],
  "failures": [],
  "artists": [
    {
      "id": "ar-1",
      "name": "Example Artist",
      "sort_name": null,
      "musicbrainz_id": null,
      "album_count": 1,
      "starred": false,
      "albums": [
        {
          "id": "al-1",
          "title": "Example Album",
          "albumartist": "Example Artist",
          "artist_ids": ["ar-1"],
          "year": 2014,
          "release_date": "2014",
          "release_types": ["Album"],
          "version": null,
          "compilation": false,
          "musicbrainz_id": null,
          "upc": null,
          "musicbrainz_release_group_id": null,
          "track_count": 2,
          "tracks_read": 2,
          "tracks_incomplete": false,
          "disc_count": 1,
          "tracks": [
            {
              "id": "s-1",
              "title": "Example Artist DEATH",
              "artists": ["Example Artist"],
              "album_artists": ["Example Artist"],
              "album_id": "al-1",
              "disc_number": 1,
              "track_number": 1,
              "duration_ms": 346000,
              "isrc": ["JPTF01217602"],
              "musicbrainz_id": null
            }
          ]
        }
      ]
    }
  ],
  "orphan_albums": []
}
```

`upc` and `musicbrainz_release_group_id` are always `null`: this API does not
carry them. They are in the shape because the provider side of a comparison
will have them.

## Catalog

`navidrome catalog` reads one artist's catalog from a music service, through
streamrip's own provider client: its login, its session, its pacing, its
pagination. It is metadata only — nothing is downloaded, and none of the audio
machinery (Soloist, YouTube Music, ffmpeg) is involved.

```console
$ scripts/run-dev.sh navidrome catalog --source qobuz --artist "Fleetwood Mac"
Provider: qobuz
Artist: Fleetwood Mac (132127)
Releases: 21
Tracks: 268
Release types: album, ep, single
Coverage: complete
Failures: none
  l0k3yv1q2w8pc  Rumours - 1977 - album - 11 track(s)
  ...
```

| Provider | Discography | Why |
| --- | --- | --- |
| Qobuz | yes | upstream pages the artist's albums 500 at a time and states the total |
| Tidal | yes | upstream reads albums and EPs/singles, both paged to the last page |
| Spotify | yes | upstream pages `artists/{id}/albums` to the last page |
| Deezer | no | upstream reads an artist's releases from a single page, so a discography cannot be enumerated reliably — refused, with that reason |
| SoundCloud | no | upstream has no artist discography at all — refused, with that reason |

### Identity first

`--artist NAME` searches; `--artist-id ID` reads that id directly (no search).

A name that matches exactly one artist reads that artist. Several exact matches,
or several candidates and no exact one, are printed as candidates with their ids
and **nothing is enumerated**: the command never picks a search result by
position, so it cannot quietly read the wrong artist's discography. An artist the
service does not have is `Artist: not resolved` with a note saying so — different
from a failed search, which is `Coverage: failed` and exits 1.

`--source` is required, one of `qobuz`, `tidal`, `spotify`; any other name is
refused with the reason above. Exactly one of `--artist` and `--artist-id`.

### What it keeps

`streamrip/navidrome/models.py` holds `RemoteArtist`, `RemoteAlbum`,
`RemoteTrack`, `Catalog`. Every record carries its `source`, and `key` is
`(source, id)`: a Spotify id and a Tidal id are never the same thing, even when
they are the same number.

- **Every release id**, in the service's order. Upstream's `ArtistMetadata`
  deduplicates a release listed twice (clean and explicit, two quality tiers);
  that is right for downloading and wrong here, so the ids come from the same raw
  answer instead, and nothing upstream changes. A deluxe or regional edition
  keeps its own id and its own `version`.
- Album: title, album artist, credited artist ids, year, release date, release
  type, edition/version, track count, disc count, UPC (as a 13-digit EAN),
  availability. `musicbrainz_id` is always `None`: none of these three services'
  payloads carries one.
- Track: title, credited artists, disc and track numbers, duration in
  milliseconds, ISRC (upper case), explicit flag, availability.
- Durations: Spotify sends milliseconds, Qobuz and Tidal whole seconds — each
  converted once, in the adapter.
- Upstream's `TrackMetadata` has no duration field at all, which is why the
  duration and ISRC come from the provider payloads the client already fetched.
- Missing metadata stays `None`; upstream's "Unknown Artist" placeholder is
  dropped rather than stored as a name.
- No raw payload survives: signed cover URLs and the rest of a response are read
  for the fields above and dropped.

### Cost and coverage

- One `getMetadata(artist)` request per artist; one `getMetadata(album)` per
  release; and, **for Qobuz only**, one request per track, because Qobuz sends
  `track_ids` instead of the tracks. Tidal and Spotify inline their track lists,
  so they cost one request per release.
- Releases are read a few at a time (`ALBUM_CONCURRENCY`, 3), tracks 4 at a time
  in batches of 25; upstream's pacing and rate limiting apply underneath.
- `complete`: the release list was read in full, everything was read, and every
  track list matched the count the service stated.
- `partial`: a release or track failed, the service listed fewer releases than it
  said it has (`the service lists N of M releases`), or a track list came back
  short.
- `failed`: the artist could not be read or the search failed. Exit 1.
- A provider error is never an empty catalog. A service with no releases for that
  artist is `complete` with `Releases: 0`.
- Completeness is a statement about *this account, in this region*: what the
  service shows a logged-in account is what was read.

### JSON

Same rules as `inventory --json`: one document on stdout, streamrip's log lines
held back. `schema_version`, `source`, `artist` (or `null` plus `candidates`),
`coverage`, `listed`, `release_types`, `notes`, `totals`, `failures`, and every
album with its tracks — each carrying its `source`.

### Which artist a release belongs to

A service's artist catalog is a list of releases it associates with an artist,
and that association is the service's statement, not a fact of the release.
Ownership and participation are two different facts, and
`compare.association` weighs both, from the release's own metadata, in this
order:

1. **The release's own identifiers name the artist** → `confirmed`: the release
   is theirs.
2. **The release's album credit carries this artist's name while its identifier
   belongs to somebody else** → `conflicting`: two artists of one name, and the
   identifier is what tells them apart. "Somebody else" needs an identifier to
   compare *with*: a caller that knows the artist's name and not their provider
   id — an old report, an unresolved artist — gets `confirmed` on the name, with
   the evidence saying the identifiers were not weighed. An unstated fact is not
   a contradiction, at either end of the comparison.
3. **A recording names the artist** → `participating`. A recording's own
   identifiers settle it when the service states them (Tidal and Spotify send
   artist objects with ids; Qobuz credits its recordings in display strings and
   states none). When they do not, a recording that credits the artist's name —
   or an alias — settles it. Those identifiers are kept in the cache with the
   rest of the record, so a warm comparison weighs what a cold one did; a cache
   written before they were kept reads as a recording that stated none, which is
   the truth about that payload, and expires on its own TTL. An album artist is not an exhaustive list of
   everybody on the release, so a release belonging to another artist is not
   evidence that this one does not appear on it.
4. **A recording carries this artist's name but its own identifier names
   somebody else** → `conflicting`: the same-name case one level down, and a
   case for review rather than for a verdict.
5. **The release's identifiers name somebody else, and no recording names this
   artist** → `conflicting` — again only when an identifier was supplied to
   weigh them against; otherwise the name-only rules below decide.
6. **No identifiers anywhere, the release naming this artist** → `confirmed`.
7. **No identifiers anywhere, both the release and its recordings naming
   somebody else** → `conflicting`, on names alone, and said as such.
8. **Nothing usable** — no identifiers, or credits missing on a side →
   `insufficient`, which changes nothing. A missing credit is never reported as
   a wrong association.

Nothing is inferred from a title or a length, and no alias is invented: the
names weighed are the artist's own and the ones a caller supplies (a sort name,
for instance).

What each state does:

* **`confirmed`** — as before. The comparison decides what the library has of it.
* **`participating`** — a legitimate association and not ownership: the release
  keeps whatever verdict its recordings earn, and its reasons say that it belongs
  to another artist and its recordings credit this one. It stays discoverable and
  downloadable when otherwise eligible: the selection policy is the release's
  own, unchanged.
* **`conflicting`** — a release that would otherwise be *missing* becomes
  `uncertain_match`, shown as **Needs review** with the contradiction in its
  reasons and its evidence. It is not offered — not as a whole, not per
  recording, not by *Download all missing* — and a selection that predates the
  rule is refused when it is revalidated. A conflicting release whose recordings
  the library verifiably **has** keeps that verdict: presence is a fact of its
  own, and a wrong association does not undo it.
* **`insufficient`** — nothing changes, and nothing is claimed.

The catalog's membership is never revised: the release stays in the report and
in the discography with the provider's own metadata exactly as it came.

A comparison written before associations were recorded says nothing about them
(`association` empty). A release target is then weighed against the release the
service returns at check time; a **recording** target is weighed against its
parent release, read once per release for the whole batch, so ten recordings of
one release are one question about it. A parent release that cannot be read is
not an answer: the recording is weighed on its own evidence, the run says the
release could not be read, and nothing is refused for it.

Both targets carry the artist the report recorded — the provider's identifier
*and* the name — so a check weighs exactly what the comparison weighed. It did
not always: a recording target carried only the name, so the release's own
identifier (the artist's) came back as "another artist's identifier" and a
release the comparison had confirmed was refused as contradicted. A check that
knows less than the comparison is not a second opinion, and it must never be
allowed to look like one.

### Nothing is downloaded

`catalog` calls only the metadata side of an upstream client. Downloads remain
`streamrip url|id|search`, unchanged, and a catalog read cannot start one.

## Compare

`navidrome compare` puts a service artist next to a library artist and says, release
by release, what is complete, what is an edition of something owned, what is
genuinely missing, and what cannot be decided. It is read-only and offline in its
judgement: the provider adapter and the inventory do the reading, and the engine
(`streamrip/navidrome/compare.py`) only reasons about the records they return.

```console
$ scripts/run-dev.sh navidrome compare --source qobuz --artist-id <id>
Provider: qobuz
Remote artist: <name> (<provider id>)
Local artist: <name> (<library id>)
Coverage: remote complete
Local absence: artist
Releases compared: <how many the policy kept>
  complete: <n>
  equivalent_edition: <n>
  additional_tracks: <n>
  missing_album: <n>
  uncertain_match: <n>
Missing recordings: <n>
Failures: none
  additional_tracks: <release title> (<release id>) - <confirmed>/<tracks> track(s) confirmed
      missing: <track title>
```

The values in angle brackets are yours; the shape is what this prints.

### States

Album level:

| State | Meaning |
| --- | --- |
| `complete` | every track of the release is in the library, under the same release id and edition |
| `equivalent_edition` | every track is there, under another release id, edition or cover |
| `additional_tracks` | the tracks are there and the release genuinely holds more |
| `partial_album` | some tracks are there; others are unresolved rather than missing |
| `missing_album` | no release of it is in the library, and local absence is established |
| `uncertain_match` | candidates exist, but no comparison can be trusted |
| `unavailable` | the service cannot provide it |
| `scan_error` | the release's own data could not be read well enough to compare |

Track level: `confirmed`, `missing`, `ambiguous`, `unknown`, `unavailable`.
Every album and track carries the evidence behind its state — `strong`,
`supporting` or `conflicting`, with the fact itself — so a result can be argued
with instead of believed.

### What confirms a track

Strong title or identifier evidence **and** no conflict:

- **Strong**: the same ISRC; an identical title; the same title after width, case
  and punctuation; or the same main title (brackets and " - Remastered" style
  suffixes aside — but see the conflicts).
- **Conflicts, any one of which prevents confirmation**: different ISRCs; other
  version qualifiers (live, remix, acoustic, instrumental, demo, radio edit,
  extended — streamrip's own `version_tags` table); **two different qualifiers
  that are not in that table** ("Song (English Version)" and "Song (Japanese
  Version)", "(Part 1)" and "(Part 2)", "(Album Version)" and "(Single
  Version)"); another artist; a length further apart than the API's own precision
  explains (over 5 s, since Navidrome counts whole seconds); a title that does not
  agree at all.
- A qualifier on **one side only** is not a conflict: "Song (Live)" next to
  "Song" may be one recording whose tag the library did not keep, so it is read
  as before, on the main title and the length.
- A similarity score is **supporting evidence only**. No threshold from another
  project was carried across, and no match is confirmed on a score.

An unmatched track is `ambiguous` when a plausible local track was considered
(main titles agree) and `missing` only when nothing plausible was there and local
absence is established. Otherwise it is `unknown`.

### One release is not the whole library

A recording the chosen local release does not hold is looked up across the rest of
the library before it is called missing, whenever the library was read in full
(`Library coverage: verified`) — a bonus track on another edition, on a single, on
a compilation or on somebody else's album is in the library even though it is not
on that release. What the lookup finds is recorded as evidence
(`the library has this title by the same artist, on <track id>`, or the shared
ISRC) and the assembler's summary says how many recordings were settled that way.

Only a **confirmation** is taken from the lookup. A recording the release could not
place keeps the verdict and the rejection evidence it had: a library that has
nothing to add never turns `ambiguous` into `missing`, and never confirms a pair
the release-by-release comparison rejected. When the library was not read in full,
the release's own answer stands as it did before.

### The release the comparison is made against

Every candidate the title and UPC indexes produce is scored on its album-level
facts — UPC, title, album artist, year, track count, edition — and the best
supported one is compared. Candidates that state the same facts, as a standard
album and the deluxe edition filed beside it usually do, are separated by their
**contents**: the one that actually holds this release's recordings is the one the
comparison uses. The order the library listed them in is never evidence, and a
release filed first does not stand in for the right one. When neither the facts nor
the contents separate two candidates, nothing does: the pairing is refused rather
than guessed, and the release is then settled recording by recording against the
library — or reported as `uncertain_match` when the library was not read in full
and cannot answer.

### One-to-one, and why it matters

The same local track cannot satisfy two remote tracks. Assignment maximizes the
number of confirmed pairs (augmenting paths over confirmable pairs, remote tracks
visited fewest-candidates-first), so duplicate titles and repeated recordings
resolve deterministically: one confirmed, the other `ambiguous`, never both
confirmed. Reordered tracks and multi-disc releases are compared by recording,
not by position.

The library-wide path (a recording anywhere in the library) enforces the same rule
with a different mechanism, and it is keyed by **code**: a local recording may
answer for a second remote track only when the two carry the same ISRC, which is
what "one recording listed twice" means. Keyed by the local id — as it was — any
later remote track could take a recording an earlier one had been confirmed
against, whatever code it carried, so one file could stand for two unrelated
songs. A recording the service will not serve is still answered for by the
library if the library holds it: both paths read one pair the same way, and
availability is asked only when nothing was found.

### Editions

Contents come first. A release is compared track by track before anything is said
about editions; only then is `equivalent_edition` used instead of `complete`. Two
remote editions that reach the same local release are reported as editions of it —
the second says which release it is an edition of, and a recording both editions
hold is counted **once** in `Missing recordings`, with the releases that hold it.
A remaster is not assumed identical: its tracks still have to confirm.

The edition is compared only when both sides name one: a service states it as its
own field, a library usually states it in the title or not at all, and an absent
tag is not a disagreement — a release whose titles, year, track count and
recordings all agree is the same release, whatever one side left unsaid. A title
made only of symbols or pictographs folds to nothing and is therefore never the
same text as another: such a release is reported as `equivalent_edition` rather
than `complete`, however well every one of its recordings confirms.

### Absence

`missing_album` needs a basis, and the command says which one it used:

| `Local absence` | Established by |
| --- | --- |
| `artist` | that artist's releases were read in full (no failures, complete coverage) |
| `library` | the whole library was verified (`Library coverage: verified`) |
| `none` | neither: nothing is reported as missing |

No absence is ever claimed from artist associations alone for a library-wide
question, and a short local track list (`tracks_incomplete`) turns would-be
`missing` tracks into `unknown` — the track may be among the ones not read. A
release that the library files under no artist at all is passed in as a candidate,
so an orphan in the library is not mistaken for a missing album.

An artist's own records cannot answer for a release credited to several artists:
it may sit in the library under the other one, on a compilation, or as a featured
track on somebody else's album. With the whole library read (`--all`, or
`--verify-library` on any other mode), those releases are settled by asking the
narrower question the library *can* answer — is this recording anywhere in it? —
through a `LibraryIndex` built once per scan:

| Held by the library | State |
| --- | --- |
| every recording, on other releases | `equivalent_edition` |
| some of them | `additional_tracks` (only the others are reported missing) |
| none | `missing_album` |

The same index answers for the recordings of a release that *was* found in the
library but does not hold them all: its unmatched tracks are looked up before any
of them is called missing (see *One release is not the whole library*). A release
the library has, minus a track that another local release has, is therefore not
reported as short of anything.

That index is only trusted when the library was read through the album index and
no release came back short of tracks; otherwise it still confirms what it finds
and claims nothing about what it does not. Absence is never established by
weakening the artist-scoped rule.

### Filtering

| Release | Default |
| --- | --- |
| album, single, EP, live, remix | included |
| compilation | **excluded** (`--compilations` includes them) |
| any other type the service names | kept, and described as it is |

`--no-singles`, `--no-eps`, `--no-live`, `--no-remixes` turn the others off.
Filtering happens in the comparison; retrieval never drops anything. What was
left out is counted and named in the output and in the JSON.

### Cost

A comparison needs the release's track list, not only its existence: track-level
identity is what licenses every state above. For Tidal and Spotify that comes with
the album response; **for Qobuz it is one request per track**, so a full artist
comparison costs what the catalog read costs. Release-level only questions ("is
this album present at all?") could be answered from the artist and album responses
alone; a completeness claim could not, and this phase does not make one it cannot
support. Phase 5 is where caching and progressive retrieval belong.

### What drawing the interface costs

Measured offline against a library of the machine's own size (369 artists, 2 214
releases, 17 712 recordings) with a 10 MB report of 60 artists and 26 releases
each:

| Work | Before | Now |
| --- | --- | --- |
| Global library index | — | 62 ms, 4.2 MB |
| 208 index lookups | — | 2 ms |
| One 26-release comparison | — | 21 ms |
| One artist's discography (a page section) | 608 ms | 37 ms |
| One report, read and filtered | — | 69 ms / 88 ms |

The 16× on the discography was `reports.normalize` deep-copying the whole report
on **every** call, and it is called once per artist drawn: a current-schema
document now gets a copy of its top level, which is all the readers need (they
copy whatever they change). The Artists page also keeps the summaries it drew
until the set of reports on disk changes — report files are never rewritten, so
that is the only thing that can change the answer, not a timeout.

Writing a report is the slowest step (279 ms for 10 MB) and is done once per scan,
on the downloads' loop.

### JSON

Same rules as the other commands: one document on stdout. `schema_version`,
`source`, `artist`, `local_artist`, `coverage`, `library_coverage`,
`absence_basis`, `notes`, `filtered`, `failures`, `totals` (with a per-state
count), every album (state, ids, counts, reasons, evidence, tracks) and
`missing_recordings` with the releases that hold each one.

## Cache, scans and reports

Three commands make repeated scans practical without changing a single verdict
rule: `scan` reads a whole library against a service, `cache` manages the
metadata that makes the second run cheap, and `report` reads what earlier scans
kept.

### The cache

```toml
[cache]
enabled = true
artist_ttl_hours = 24
album_ttl_hours = 168
track_ttl_hours = 720
```

`navidrome/cache.sqlite3`, beside the configuration. It holds normalized records
only — ids, titles, names, numbers, durations, ISRC, UPC, availability — never a
raw provider response, a token or a URL. It is disposable: delete it and the next
scan reads the metadata again.

Per-entity lifetimes: the artist index ages fastest (a day), an album's metadata
a week, a track's a month. An expired record is a **miss**, never "fresh enough".
A record is only written when the answer was complete (`_worth_caching`), so a
short response is never stored as a whole release. Records are keyed by provider,
by entity and by a **scope** — a hash of the account and region fields that decide
which catalog you see — so two accounts never share availability.

```console
$ scripts/run-dev.sh navidrome cache stats
$ scripts/run-dev.sh navidrome cache clear            # asks first
$ scripts/run-dev.sh navidrome cache clear -y --source qobuz
```

Clearing touches only `cache.sqlite3`: download databases, logins and the
Navidrome library are not its business.

A file that is not a database is moved aside as `.corrupt` and a new one started.
A file that is merely **held open by another run** is not: `sqlite3.OperationalError`
is a `DatabaseError`, so "database is locked" used to take the corruption path and
rename a live cache away from a scan that was writing to it. Now only sqlite's own
corrupt and not-a-database codes replace the file; anything else is a miss, which
is what a cache is supposed to cost.

**Comparisons are never cached.** Every run recomputes them from the library and
whatever metadata is valid, so a change in the library — a new album, a deleted
track — or a change in the policy shows up immediately.

### Scans

```console
$ scripts/run-dev.sh navidrome scan --source qobuz --artist "サンプル"
$ scripts/run-dev.sh navidrome scan --source qobuz --starred
$ scripts/run-dev.sh navidrome scan --source qobuz --all --limit 10
$ scripts/run-dev.sh navidrome scan --source qobuz --all --refresh
$ scripts/run-dev.sh navidrome scan --source qobuz --all --max-track-reads 500 --json
$ scripts/run-dev.sh navidrome scan --source qobuz --artist Sample Artist            # verifies the library
$ scripts/run-dev.sh navidrome scan --source qobuz --artist Sample Artist --no-verify-library
$ scripts/run-dev.sh navidrome scan --source qobuz --artist "Ghost Artist"     # not in the library
$ scripts/run-dev.sh navidrome scan --source qobuz --artist Sample Artist --remote-artist-id 1234567
```

The library is read once, then artists one at a time (`[scan] artist_concurrency`,
default 1; raised only if the configuration says so). Album and track reads
inside an artist stay bounded, and every request goes through upstream's own
pacing — nothing here raises it.

One artist's failure is recorded and the scan continues. `--max-track-reads N`
caps *provider* track reads — cached tracks are free — and when it runs out the
remaining releases are reported as **not inspected**, never as missing tracks.
`--limit` caps how many artists are read. Reading the whole library first is the
**default** (`[scan] verify_library`, `--no-verify-library` turns it off), so a
release missing from this artist's own records is checked against every artist —
see *Absence*. It is what settles a collaboration, and the only thing that lets a
download call anything absent.

A `--artist` name the library does not have is still scanned: the artist is
resolved on the service and compared as a remote-only one. `--remote-artist-id`
gives the provider id outright, which is how an ambiguous name is settled — and
that mapping is remembered as the user's, so a later scan of the same name
reuses it and says so.

#### Refresh, and turning the cache off

| | Reads the cache | Writes to it |
| --- | --- | --- |
| default | yes | yes |
| `--refresh` | no | yes — what it read is metadata the next run may reuse |
| `--no-cache` | no | no |

`--refresh` is per run and touches nothing else: the records it replaces are
simply replaced. A refresh that fails cannot damage what is there — an answer is
only written when it was complete, so a failed or short read leaves the previous
record as it was.

An artist's **identity** is cached apart from their discography, under the same
24-hour lifetime: a name is settled once, and a warm scan therefore asks the
service nothing at all — not one search. An ambiguous name is remembered as
ambiguous, with its candidates; a search that failed is never remembered.

Progress goes to stderr while a scan runs (stdout belongs to `--json`), one line
per artist: releases, tracks, cache hits, provider operations, failures, elapsed.

Ctrl-C keeps what is done: a partial report is written and marked `cancelled` —
never `complete`.

### Reading a report

`navidrome/reports/<scan id>.json`, written atomically. A report carries the
schema version, the scan id, start/finish and elapsed time, mode, provider, the
comparison policy, status (`complete`, `partial`, `failed`, `cancelled`), local
and remote coverage, per-artist resolution and states, every album with reasons
and evidence, **every track with its state and evidence**, deduplicated missing
recordings with the releases holding them, failures, cache and request
statistics, and timings.

```console
$ scripts/run-dev.sh navidrome report list
$ scripts/run-dev.sh navidrome report show 20260101T000000Z-abcdef
$ scripts/run-dev.sh navidrome report show 20260101T000000Z-abcdef --uncertain-only
$ scripts/run-dev.sh navidrome report show 20260101T000000Z-abcdef --artist "Sample Artist"
$ scripts/run-dev.sh navidrome report show 20260101T000000Z-abcdef --state missing_album
$ scripts/run-dev.sh navidrome report show 20260101T000000Z-abcdef --missing-only --json
$ scripts/run-dev.sh navidrome report diff 20251231T000000Z-abcdef 20260101T000000Z-abcdef
```

Filters: `--artist`, `--state`, `--track-state`, `--release-type`,
`--missing-only`, `--uncertain-only`, `--unavailable-only`, `--failures`. They
return a **view**: the stored report is never rewritten. Reading one needs no
password, no login and no server — it is a file.

`report show` says which schema wrote the file, and when it is older it says how
it is being read (`schema 1, read as 2`).

Schema 2 added each track's own state and evidence, so a report stays readable
after the cache that produced it is gone. A schema 1 report is still read: its
missing and unresolved track ids become entries marked as carrying no evidence,
because that is what they are.

`report diff` names newly listed releases, releases no longer listed, newly
missing recordings, recordings now present, still-missing recordings, releases
that changed state and changes in availability. It also says whether the two
scans **can** be compared: a different provider, mode, policy, artist set or
absence basis, or a scan that did not finish, makes the differences unverified —
what one scan does not list may be unread rather than absent in the other.

```toml
[reports]
enabled = true
retention_days = 90

[scan]
# Read the whole library before comparing, so a release missing from one
# artist's own records can be checked against every artist. Off is faster and
# artist-scoped: nothing across artists can then be called absent.
verify_library = true
artist_concurrency = 1
```

Retention deletes only files whose names this module wrote
(`YYYYMMDDTHHMMSSZ-xxxxxx.json`) and only ones older than the window; anything
else in that directory is left alone.

### Selecting from a report

```console
$ scripts/run-dev.sh navidrome select 20260101T000000Z-abcdef
$ scripts/run-dev.sh navidrome select 20260101T000000Z-abcdef --all-eligible --yes
$ scripts/run-dev.sh navidrome select 20260101T000000Z-abcdef --select-release abcdefghijklmn
$ scripts/run-dev.sh navidrome select 20260101T000000Z-abcdef --select-track 123456789
$ scripts/run-dev.sh navidrome select 20260101T000000Z-abcdef --missing-only --dry-run --json
```

Without selection flags the command lists the report's releases and asks which
to take (numbers, ranges, or `all`); empty input cancels and writes nothing.
With flags it is non-interactive, which is what a script wants.

Only what the report **established** may be chosen: a release it calls
`missing_album` whose tracks were inspected, and the missing recordings of a
`partial_album` or an `additional_tracks` release. `uncertain_match`,
`unavailable`, `scan_error` and any release whose tracks were never inspected are
shown with the reason they are refused. A release always carries its own tracks,
so choosing it and then its tracks counts nothing twice.

The plan goes to `navidrome/selections/<selection id>.json`, written atomically
and readable afterwards:

```json
{
  "schema_version": 1,
  "selection_id": "20260101T010000Z-abcdef",
  "scan_id": "20260101T000000Z-abcdef",
  "source": "qobuz",
  "provenance": {"origin": "scan report", "command": "navidrome select",
                 "interactive": false, "note": "proposed actions, not proof: ..."},
  "releases": [{"source": "qobuz", "album_id": "...", "title": "...", "state": "missing_album"}],
  "tracks": [{"source": "qobuz", "track_id": "...", "album_id": "...", "title": "..."}],
  "totals": {"releases": 1, "tracks": 0}
}
```

It holds provider ids and the metadata known when the scan ran — never
credentials, never a raw response, never a path or a command. `--dry-run` prints
it and writes nothing; `--json` prints it instead of the summary.

### Downloading a selection

```console
$ scripts/run-dev.sh navidrome plan list
$ scripts/run-dev.sh navidrome plan show 20260101T010000Z-abcdef
$ scripts/run-dev.sh navidrome download 20260101T010000Z-abcdef --dry-run
$ scripts/run-dev.sh navidrome download 20260101T010000Z-abcdef
$ scripts/run-dev.sh navidrome download 20260101T010000Z-abcdef --yes
$ scripts/run-dev.sh navidrome download 20260101T010000Z-abcdef --yes --limit 2
$ scripts/run-dev.sh navidrome execution list
$ scripts/run-dev.sh navidrome execution show 20260101T020000Z-abcdef
$ scripts/run-dev.sh navidrome execution retry 20260101T020000Z-abcdef --dry-run
```

**A plan is the boundary.** `download` takes a *selection* id. Given a scan id it
says so and stops: a scan is not permission to download everything in it.
Nothing else in this command group can start a download.

What happens, in order:

1. **Validation, from the documents alone.** The plan's schema, id, provider,
   provenance, and every release or recording it names must be one the report
   actually established as missing. A plan for a `complete` release, or a
   recording the report called `confirmed`, is refused before any request.
2. **The library, read afresh.** One inventory per run, indexed as the whole
   library (`--all`'s pass, not a copy of it), never cached across runs. A target
   the library now holds is `already_present`; one it partly holds is refused
   with the missing recordings named, so the next selection can be the rest of
   it. A conflicting code is `uncertain`. If the library could not be verified,
   **nothing** is downloaded: absence is never assumed.
3. **The service, before fetching.** Each target is read again by id — never
   searched for by title. Gone or unstreamable is `unavailable`; renamed, or
   holding a different number of tracks than when it was chosen, is refused as
   changed. `--dry-run` stops at step 2 and checks the service only with
   `--check-provider`; a real download always checks it.
4. **Confirmation**, with the preview above it: selection, provider, destination,
   quality, what will be downloaded, what was refused and why. `--yes` skips the
   question; it skips no check.
5. **The download**, through `Main`: the album as an album, a recording as a
   recording, at the configured quality, into the configured folder, with
   streamrip's own history and failure table. A track is never quietly turned
   into its album, and an album's edition is never substituted for it.
6. **A record**, in `navidrome/executions/<execution id>.json`, written
   atomically: what was attempted, how it was revalidated, and what upstream's
   own history says came of it.

Outcomes are `downloaded`, `already_present`, `skipped_by_history`,
`unavailable`, `uncertain`, `unsupported`, `failed`, `cancelled`,
`not_attempted` — and `downloaded` means streamrip recorded the file, not that it
was queued. Nothing claims Navidrome now has it: that takes another inventory.

```console
$ scripts/run-dev.sh navidrome download ... ; echo $?
0   every target settled (downloaded, already present, or in history)
1   something failed, was refused, or the run was cancelled
```

A failure costs only its own target, and Ctrl-C keeps what was done.
`execution retry` proposes the failed and never-attempted targets again as a new
selection, which is validated and revalidated like any other — so a target that
has appeared since, or changed, is refused rather than fetched twice.

#### Where files may go

Before anything is fetched, the effective folder is checked against: a relative
path, `/`, your home folder, the configuration directory (where the databases and
logins live), any `~/.config/streamrip*` directory, and the checkout. All of it
after resolving symlinks. Two settings add to that:

```toml
[download]
# When set, the destination must resolve under one of these.
allowed_roots = ["/home/you/Music/Downloads"]
# Never write under any of these, after resolving symlinks.
protected_roots = ["/home/you/Music"]
```

### Configuration

The sections are optional: a `navidrome.toml` from Phase 1 keeps working with
the defaults above. Values are validated — a non-positive lifetime, an
`artist_concurrency` that is not a whole number of 1 or more, a root that is not
an absolute path, or a negative retention is an error naming the file and the
setting.

### Folders below the destination

The destination guard resolves the folder itself and refuses one that is inside a
configuration directory, the checkout, the home directory, a protected root, or
outside `allowed_roots`. What streamrip creates *below* it is its own naming (an
artist folder, then a release), and a link there is not something the guard can
see in advance: the entries that exist under the destination are checked one
level (a symlink leading out of the folder refuses the run), and anything deeper
is the user's own arrangement, documented rather than claimed to be safe.

## The web interface

The tab is part of `streamrip web` — the same server, the same stylesheet, the
same jobs — and it is reachable at `/navidrome`. Nothing is asked of Navidrome
or of a provider until a button is pressed:

```bash
scripts/run-dev.sh web                     # http://127.0.0.1:8899/navidrome
scripts/run-dev.sh web --background        # then: --log, --stop
```

`scripts/run-dev.sh web` listens on 127.0.0.1 and on port 8899 (the production
installation serves 8888); `STREAMRIP_DEV_WEB_PORT` or `--port` changes it. Its
secret key, its state file and its log go to `$XDG_CONFIG_HOME/streamrip`, which
the launcher points inside the development tree, so nothing of a development run
is shared with a production one.

### The ordinary workflow

Navidrome is a tab of the interface, in the same row as Download and Library,
and it opens on **Discover**:

```
search an artist      →  pick the right one     →  its discography is compared
                      →  browse the releases    →  download one, its missing
                         recordings, or the whole discography
                      →  confirm                 →  streamrip downloads it
```

- **Discover** (`/navidrome`) searches the service you choose, once per submit,
  and lists every candidate with its picture and its id. Nothing is chosen for
  you: a search that matches loosely lists several artists, and picking one is
  what starts the comparison. Choosing one runs a whole-library comparison as a
  background job, with the library read whole, and opens the artist's
  discography when it finishes. An artist who is not in your library at all is
  the normal case, not an error.
- **Artists** (`/navidrome/artists`) lists the library's own artists (and its
  starred ones), with what the last comparison of each found. Opening it asks
  the server for the list and reads the reports on disk; it compares nothing by
  itself.
- **Scans** (`/navidrome/scan`) is the advanced form: the whole library, the
  starred artists, several named artists or explicit provider ids, release
  filters, cache refresh, no-cache, a track-read budget.
- **History** (`/navidrome/reports`, `/navidrome/plans`, `/navidrome/executions`)
  is every report, selection and execution record, with filtering, pagination,
  two reports compared, JSON export and retry.
- **Settings** (`/navidrome/settings`) is `navidrome.toml` as it is read, the
  cache and its clearing, and the destination guard. The technical summary lives
  at `/navidrome/status`, one link from there.

### The discography

Each release carries its own verdict in words — *In your library*, *Recordings
already in your library*, *Missing*, *Partly in your library*, *Your copy is
shorter*, *Needs review*, *Not on the service*, *Could not be read* — and the
reason the comparison gave. A release may be expanded to its recordings, each
with its own state, duration and evidence — **every** recording, whatever it is
eligible for: present, missing, needing review, unavailable, downloaded and not
imported, refused by the last check. Eligibility decides what a download button
may say, never what the list shows. A release whose recordings nobody knows
(never read track by track, or stated without any) expands to a sentence saying
so rather than to an empty list.

A **Download** button appears only where the report established something as
missing: on a missing release, on the missing recordings of a partly owned one,
and on the missing recordings of an expanded edition. *Download all missing*
beside the artist's name is the whole discography's missing content, deduplicated
by `streamrip/navidrome/discover.py`: two editions of one release are proposed
once (the most complete), and a recording a proposed release already covers is
not proposed again. It ignores the page's filter, and says so.

Nothing uncertain, unavailable, uninspected or unsupported becomes a button, and
neither does a recording the newest check refused: the count on the card is what
is still offerable, and a release whose missing recordings were *all* refused
offers **Recheck** instead — the same tracks, checked again, since a refusal is
an observation and not a permanent verdict.

The confirmation names a target by what it is: a recording by its own title with
its release beside it, a release by its title alone, each with its own refusal
and evidence. Eight refused recordings of one release are eight names, not eight
copies of the album's. It shows what was checked — targets, provider, quality,
destination, what is refused and why — and carries a token this process issued
for exactly that check. After it runs, the page says what was downloaded and
that Navidrome has to import it; it never claims a release is in the library
before a new comparison says so.

### Library ownership and download history are different facts

A recording streamrip downloaded is not in Navidrome until Navidrome imports it.
The two are shown apart, and neither is inferred from the other:

| The library says | streamrip says | What the page shows |
| --- | --- | --- |
| `missing_album` | nothing yet | *Missing* |
| `missing_album` | in upstream's download history | *Missing* + **In download history** |
| `missing_album` | a run downloaded it | *Missing* + **Downloaded, not in Navidrome yet** |
| `missing_album` | a run failed on it | *Missing* + **Download failed** |
| `complete` | anything | *In your library* |

"Downloaded" is a fact about a file streamrip wrote, not proof that the file is
still on disk: history says what happened, and the interface never claims more
(`verified_on_disk` is false everywhere).

The history is upstream's own — `[database] downloads_path` from `config.toml`,
read through `streamrip.db`, never written and never duplicated. Nothing here
clears it, forces a redownload or bypasses it.

### A preview does not promise what history will skip

Upstream skips a release whose every recording it already has, deterministically
and without fetching audio. A preview that counted such a target as executable
promised work the run would not do — it said *1 of 1 can be downloaded* for a
release the run then skipped as already in history.

`downloads.preview` now asks the history before it counts: targets whose every
recording is there are `skipped_by_history`, excluded from `executable` and from
`run`, listed with what history says, and shown in the confirmation as "already
in streamrip's history". The same count reaches the execution record
(`totals.skipped`) and the job's sentence ("skipped (already downloaded
before)"). A release only *partly* in history stays executable: the pipeline
fetches the recordings it does not have.

The bulk action uses the same rule: `discover.proposal` leaves out what history
already holds, so *Download all missing* counts only what it can fetch, while the
library comparison keeps reporting those releases as missing from Navidrome.

A limit counts downloads, not targets looked at. `--limit 1` fetches one release
the history does not already hold, and the confirmation says that number, before
anything is asked for. Two things follow, and both are tested: the preview's
`deferred` flag is set only for a ready target *past the limit* (a target history
holds is `skipped`, never "left for a later run"), and `execute` applies the cap
to the same list the preview did. It used to slice every ready target, so a limit
of one could land on the release the pipeline then skipped and download nothing
after the confirmation had promised one.

### One execution at a time, across processes

A selection can be executed from the terminal while the browser is executing one,
or by two shells. Both would fetch the same recordings, write into the same
folders and race on streamrip's own databases, so a run takes a lock first:
`navidrome/executions/execution.lock`, an `flock` the kernel releases when the
process ends — normally, on an exception, on a cancellation or on `kill -9`. A
second run is refused, naming the holder's pid, rather than waiting behind a long
download. `download.execute(..., directory=...)` takes it; the CLI and the web tab
both pass their configuration directory.

What it covers, exactly:

* **The download execution.** Resolution and ripping of one selection — not a
  scan, not a preview, not the writing of the record afterwards (those are
  atomic or read-only on their own).
* **One configuration directory.** The lock file lives in that directory, so two
  configurations with separate folders and databases are independent, which is
  the point of the separation.
* **Processes on this host, on that filesystem.** `flock` is the kernel's: it is
  reliable between processes (and between threads of one process, which take
  separate descriptors) on a local filesystem. On a network filesystem whose
  locking is not honoured, treat the lock as advisory only.
* **Not a queue.** The second run fails, with the holder's pid, instead of
  waiting: a download can run for an hour, and a silent wait is worse than a
  refusal that says why. The CLI exits non-zero; the web job records the
  refusal.

### One recording, one rule: what a check weighs

A comparison and the check that precedes a download weigh the same evidence, and
they must, because they answer the same question about the same recording. The
check used to look a recording up by its title and its code alone: every
same-titled recording in the library then became a conflict, whatever its artist
and whatever its length, and a release the comparison had established as absent
was refused as *"in the library under a different code"*. A 2003 song called the
same thing, by a band nobody had confused with anyone, was enough.

`ReportedTrack` now carries the recording's credits and its length beside its
title and code — from the report (which records all four, and older reports are
read as saying nothing about the two they never kept) and from the service read
the check makes anyway. `_presence` hands all of it to `LibraryIndex.look`, the
function the comparison uses, so the two cannot drift apart again: same title,
same artist, same length and another code is a conflict; another artist, or a
length no rounding explains, is another recording.

What a conflict is made of is kept: `look` returns the local recordings that
stopped a confirmation, and the check carries them into the preview as
`conflicts` — the recording's id and title, its artists, its release, its code
and its length, beside the release's own. That is what the page and the
confirmation show, and it is what a refusal is judged on.

A refusal also says *why* in one word, and the word is taken from the evidence
that was actually short: `isrc_conflict` (the credits and the lengths agree, the
codes do not), `credits_missing` or `duration_missing` (one side never sent
them), `insufficient_metadata` (nothing but titles), `provider_failed` (the
service could not be asked). A conflict of codes is not the same sentence as a
title nobody could check, and the check no longer says one when it means the
other.

Fresh revalidation is unchanged and still the point: a recording the library
*gained* since the comparison is `already_present`, a release whose contents
changed under the selection is refused, an unread or unverified library confirms
nothing, and a recording that cannot be told apart from one the library holds
stays ineligible.

### What a check leaves behind

`navidrome/checks/<selection_id>.json` holds the last check of each selection:
one file per selection, replaced on every check, written by the page and by the
terminal alike. It is what Discover reads beside the comparison — the newer of
the two facts, never a revision of it. A target the check refused is shown as
*Needs review* (`uncertain`), or as *In your library now* (`already_present`),
and is not offered for download; the comparison's own verdict, evidence and
reasons are left exactly as that scan wrote them, and the report file is not
touched.

An observation, in five parts:

* **Its own target only.** A check is keyed by provider, kind and identifier:
  two services' identifiers are two namespaces, and a release's verdict never
  answers for a recording's.
* **Only while it is the newer word.** A check made *before* the comparison being
  read describes a library that has since been read again, so it is not shown:
  a new comparison supersedes every older one, and a recording the library
  gained or lost since is reported as the new comparison finds it.
* **Never a permanent refusal.** A refused target keeps its *Check again* action,
  which is a new selection and a new check: a library or metadata change that
  settles the conflict makes it downloadable again, and nothing has to be
  deleted by hand.
* **Never a failed request.** A refusal that came from a request that failed
  (`provider_failed`) is dropped when the check is stored: nothing was learnt,
  and a timeout is not a recording's identity.
* **Bounded.** The newest 50 checks are kept (`downloads.CHECK_RETENTION`); older
  ones are removed as new ones are written. Reading them tolerates damage: an
  unreadable or malformed file is skipped, and one bad file cannot take the
  discography down with it. Writing is atomic — a temporary file beside it, then
  a rename — so a crash mid-write leaves the previous check whole.

A confirmation with nothing to confirm says *No tracks eligible for download*,
keeps every refusal and its evidence, and offers no download button at all —
only a way to close it.

### What a target's evidence has to be

Two things a run will not do on an old report's word:

* **Fetch a release nobody ever inspected.** A release whose report holds no
  recordings is checked against the service's current track list first. If that
  answers without titles — Qobuz lists a release's recordings by identifier only —
  it is refused with that reason, and a fresh comparison is what it needs; a
  release is never downloaded blind because a report called it missing.
* **Call a failed request an unavailable release.** `None` from upstream means
  upstream itself said no (it will not stream it, or its metadata cannot be
  built); a request that failed is raised, recorded as `failed` — which
  `execution retry` can pick up — instead of claiming the provider dropped it.

Execution records are read only from a schema this build wrote, and only when the
file and the identifier inside it agree; a record from another version is refused
rather than guessed at. A retry derived from one is validated before it is
written, so a plan in the listing can always be run.

### What `complete` means

`complete` is not "the recordings are somewhere in the library": that is
`equivalent_edition`. It means the release's own facts agree with one local
release — title, edition, year (within one), track count, and every recording
confirmed against it — so the release is the one the library holds, under a
different provider id. A release whose recordings are present under another
edition, a compilation or a deluxe issue is `equivalent_edition`, and the page
says *Recordings present elsewhere*. The artist header counts the two apart.

### Editions in a bulk action, by evidence

Two releases with the same title are only candidates for one edition.
`discover._same_edition` decides on recordings: every recording of the smaller
must be found in the larger, by ISRC when both sides have one, otherwise by
comparable title, the same version tags (a live take is not the studio one) and
durations within 2.5 s. A title alone never discards a release, so a
re-recording, a live album or a remix that shares a title is proposed as itself.

### How it is built

Discover and Artists are **Svelte pages of the interface's own build**
(`frontend/src/pages/Navidrome.svelte`, `NavidromeArtists.svelte`), served by the
Flask blueprint at those two paths; they talk to `/navidrome/api/...`
(`streamrip/web/navidrome_api.py`), which reads reports and calls the same
modules the commands use. The administrative pages — scans, history, plans,
executions, settings, status — stay Jinja templates in
`streamrip/web/templates/navidrome/`, wearing the same built stylesheet. The
Navidrome entries are in the interface's navigation, so the tab is reachable from
every page and comes back to the other pages the same way.

Rebuilding the interface needs Node, and only then:

```bash
cd frontend && npm ci && npm run build      # writes streamrip/web/static/app/
```

`src/app.css` names `streamrip/web/templates/navidrome` as a Tailwind source, so
the classes the Jinja pages use are in the built stylesheet too. The two files
under `streamrip/web/static/app/assets/` are the build's output, committed as
they are: running streamrip needs no Node.

## Known limitations of the web tab

- **It has no authentication of its own**, and neither has the rest of
  `streamrip web`: it answers only to `127.0.0.1` and `localhost`, refuses
  changes started by another website (`Sec-Fetch-Site`/`Origin`, no tokens
  needed), and sends a Content-Security-Policy that allows only its own files.
  That is a loopback interface, not a public one: publishing the port is not
  something this project supports, and `streamrip web --host 0.0.0.0` says so.
- **A search is synchronous.** Looking an artist up by name is one request per
  submit, made while the page waits; a scan is not.
- **Artwork comes from the metadata that was stored.** Reports written before
  artwork was recorded (`image` on a release, `image` on an artist) show an
  initial instead, and the cache holds no picture for them either: the next
  comparison with a refreshed catalog fills it in ("Compare again" reads the
  service again). Nothing is guessed from an id, and no image request is made
  for a report that has none.
- **The settings are read, not written.** `navidrome.toml` is edited by hand, as
  the rest of the file already is; the page shows what it currently says and
  the cache actions that are safe to offer.
- **Per-track outcomes need a record written by this version.** Records from
  before it (schema 1 without `tracks`) render exactly as they did, with their
  targets and no invented per-track lines.
- **A provider may list a release under an artist whose own credits name
  somebody else.** The discography is the service's list, passed through as it
  came: of one artist's 46 listed releases, two were credited — album artist and
  recording alike — to another artist entirely, with an artist id that was not
  the one asked for. Those are neither collaborations (nothing on them credits
  the artist) nor an attribution this project made. Since `2.8.4+navidrome.5`
  such a release is `uncertain_match` under **Needs review** and is never
  offered. What the association *cannot* settle is whether the audio is the same
  recording under another name: that needs identifiers or credits that agree, and
  nothing here infers it from a title and a length. A release the provider states
  no identifiers for, and which names no artist anywhere, is `insufficient`: it is
  reported exactly as it was, and reviewed by a person.

## What the API gives, and what it does not

The documented behaviour, and what the earlier probe recorded in the MusicRadar
project (`docs/phase-0-findings.md` there) had measured on a Navidrome 0.64.2
on this host. Re-run `navidrome check` to see what your server says today:

- **Login**: the Subsonic token/salt scheme (`u`, `t = md5(password + salt)`,
  `s`), a fresh salt per request. That probe found no OpenSubsonic `apiKey`
  extension advertised on this server, so no other scheme is offered; `check`
  prints the extensions a server does list.
- **Errors arrive inside a success**: Navidrome answers a refused login with
  HTTP 200 and `subsonic-response.status = "failed"`. Codes 40-50 are the
  login, 70 a missing id, 20 and 30 a client or server too old for the request.
  A failed answer is never taken for an empty one.
- **`getArtists` has no paging**: the whole index arrives in one response, so
  the artist list is one request however big the library is. `getAlbumList2`
  pages 500 at a time, stops at the first short page, and gives up with a
  warning after 100 pages (50,000 albums) rather than reading for ever.
- **Optional metadata is optional**: `musicBrainzId` is often empty,
  `releaseDate` may hold only a year, and a track's `isrc` may be absent.
  Missing values stay missing rather than becoming `""` or `0`.
- **Duration is whole seconds** on this API; tracks carry it as milliseconds
  here, so a comparison needs a tolerance.
- **`search3` matches loosely** and lists collaboration pseudo-artists
  ("Example Artist, Poppy") first. Nothing picks a result by position; that is a
  later phase's decision.
- **`getStarred2` is implemented but unsupported servers are reported as such**:
  a server too old for it raises instead of pretending the library has no
  starred artists. No command uses it yet.

## Tests

```bash
uv run --locked pytest tests/test_navidrome_config.py tests/test_navidrome_api.py \
  tests/test_navidrome_inventory.py tests/test_navidrome_catalog.py \
  tests/test_navidrome_compare.py tests/test_navidrome_scan.py \
  tests/test_navidrome_cli.py tests/test_navidrome_report.py \
  tests/test_navidrome_selection.py tests/test_navidrome_download.py \
  tests/test_navidrome_discover.py tests/test_navidrome_web.py \
  tests/test_navidrome_surface.py tests/test_navidrome_web_integration.py \
  tests/test_navidrome_threads.py tests/test_navidrome_launcher.py
uv run --locked pytest -m "not login"
uv run --locked --only-group dev ruff check . && \
  uv run --locked --only-group dev ruff format --check .
```

`test_navidrome_threads.py` runs a comparison the way the browser does: the real
`JobManager` worker thread, the real `Runner` loop thread, a real sqlite cache in
a temporary directory, and only the Navidrome server and the music service
faked. It exists because a `FakeRunner` that runs a coroutine in the calling
thread cannot see a resource crossing threads — the cache's connection was made
on the downloads' loop and closed on the job's, which sqlite refuses. The test
now asserts that both happen on one thread.

`test_navidrome_web_integration.py` is the one that keeps the browser's own
path honest: it runs `prepare` → the whole library → `downloads.inventory_facts`
→ `revalidate` → `preview` → the execution with only the server and the service
stood in for, so a helper the web calls but nobody else does cannot go missing
again without a test failing.

The tests use a local `aiohttp` server with recorded shapes of the API's
answers, so they need no Navidrome server and no credentials, and they download
nothing. Talking to a real server is a separate, deliberate act:
`scripts/run-dev.sh navidrome check` with your own credentials in the
environment.

## Upstream integration points

Everything this feature does lives in its own files; what it changes elsewhere
is small enough to read in one sitting:

| Where | What |
| --- | --- |
| `streamrip/rip/cli.py` | two lines: the import of the group, and `rip.add_command(navidrome)` beside `rip.add_command(playlist)` |
| `streamrip/web/__init__.py` | one line: the registration of the Navidrome blueprint |
| `streamrip/web/jobs.py` | four job kinds in `PHASES`, and one field (`Job.extra`) for the counters a scan reports |
| `streamrip/web/runner.py` | `Runner.exclusive`: run a job in the downloads' turn, one download at a time |

Everything else is in `streamrip/navidrome/`, `streamrip/rip/navidrome_cli.py`
and `streamrip/web/navidrome.py`. The `navidrome` group appears under "Other"
in `streamrip --help`; a row in `_StreamripGroup.SECTIONS` would give it a
heading of its own.
