"""navidrome.toml: the Navidrome server this module reads.

Navidrome's settings live in a file of their own, next to the streamrip config
that was selected on the command line, so a development configuration and a
production one never share a server or a cache:

    ~/.config/streamrip/config.toml           -> .../navidrome.toml
    ~/.config/streamrip-navidrome/config.toml -> .../navidrome.toml

(`--config-path` puts the pair wherever it is asked to, which is how a
development and a production configuration are kept apart.)

The password is not one of its settings: it is read from the environment
variable the file names, ``STREAMRIP_NAVIDROME_PASSWORD`` unless it says
otherwise. Nothing here is ever logged or printed.
"""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

# The file's name, beside the streamrip config it belongs to.
CONFIG_NAME = "navidrome.toml"
# Points the module at another file than the one beside the config.
CONFIG_ENV = "STREAMRIP_NAVIDROME_CONFIG"
# What the file's own "password_env" defaults to.
PASSWORD_ENV = "STREAMRIP_NAVIDROME_PASSWORD"
# Settings the environment may give instead of the file, for a shell that sets
# them once (they win over the file's own values).
URL_ENV = "STREAMRIP_NAVIDROME_URL"
USERNAME_ENV = "STREAMRIP_NAVIDROME_USERNAME"

DEFAULT_TIMEOUT = 30.0
# The API version Navidrome and OpenSubsonic servers answer; a newer server
# still serves it.
DEFAULT_API_VERSION = "1.16.1"
# What Navidrome is told this program is, in its own logs (the "c" parameter).
DEFAULT_CLIENT = "streamrip"

SECTION = "navidrome"
CACHE_SECTION = "cache"
SCAN_SECTION = "scan"
REPORTS_SECTION = "reports"
DOWNLOAD_SECTION = "download"

DEFAULT_ARTIST_TTL_HOURS = 24.0
DEFAULT_ALBUM_TTL_HOURS = 168.0
DEFAULT_TRACK_TTL_HOURS = 720.0
DEFAULT_RETENTION_DAYS = 90


class NavidromeConfigError(Exception):
    """A configuration that cannot be used, saying what to change."""


@dataclass(slots=True)
class CacheConfig:
    """How long provider metadata stays usable. The cache is disposable."""

    enabled: bool = True
    artist_ttl_hours: float = DEFAULT_ARTIST_TTL_HOURS
    album_ttl_hours: float = DEFAULT_ALBUM_TTL_HOURS
    track_ttl_hours: float = DEFAULT_TRACK_TTL_HOURS


@dataclass(slots=True)
class ScanConfig:
    """How a scan reads, and which releases it compares."""

    #: Read the whole library before comparing, so a release missing from one
    #: artist's own records can be checked against every artist. Off is the
    #: faster, artist-scoped way: nothing across artists can then be called
    #: absent, and the comparison says so.
    verify_library: bool = True
    artist_concurrency: int = 1
    include_albums: bool = True
    include_singles: bool = True
    include_eps: bool = True
    include_live: bool = True
    include_remixes: bool = True
    include_compilations: bool = False


@dataclass(slots=True)
class DownloadConfig:
    """Where a download may and may not put files.

    Both lists are empty by default: the built-in refusals (a relative path, a
    configuration directory, the checkout) still apply, and these add to them.
    """

    #: When set, the destination must resolve under one of these folders.
    allowed_roots: tuple[Path, ...] = ()
    #: Never write under any of these — a Navidrome library, a production
    #: download folder — after resolving symlinks.
    protected_roots: tuple[Path, ...] = ()


@dataclass(slots=True)
class ReportsConfig:
    """Where scan reports go, and how long they are kept."""

    enabled: bool = True
    retention_days: int = DEFAULT_RETENTION_DAYS


@dataclass(slots=True)
class NavidromeConfig:
    """Where the server is, who to log in as, and how long to wait."""

    path: Path
    url: str
    username: str
    # From the environment only; never read from the file, never printed.
    password: str
    timeout: float = DEFAULT_TIMEOUT
    api_version: str = DEFAULT_API_VERSION
    client: str = DEFAULT_CLIENT
    cache: CacheConfig = field(default_factory=CacheConfig)
    scan: ScanConfig = field(default_factory=ScanConfig)
    reports: ReportsConfig = field(default_factory=ReportsConfig)
    download: DownloadConfig = field(default_factory=DownloadConfig)

    @property
    def directory(self) -> Path:
        """The configuration directory: where the cache and reports live."""
        return self.path.parent

    def __repr__(self) -> str:
        """The configuration without its password, whatever prints it."""
        return (
            f"NavidromeConfig(path={str(self.path)!r}, url={self.url!r}, "
            f"username={self.username!r}, timeout={self.timeout!r}, "
            f"cache_enabled={self.cache.enabled!r})"
        )


def config_path(streamrip_config: Path) -> Path:
    """Where this streamrip config keeps its Navidrome settings.

    Beside the config file itself, so the configuration directory in use --
    a development one, a container's, one passed with --config-path -- decides
    which server is read. ``STREAMRIP_NAVIDROME_CONFIG`` names another file.
    """
    if override := os.environ.get(CONFIG_ENV):
        return Path(override).expanduser()
    return streamrip_config.with_name(CONFIG_NAME)


def load(streamrip_config: Path, *, credentials: bool = True) -> NavidromeConfig:
    """The Navidrome settings of the streamrip config at `streamrip_config`.

    Raises NavidromeConfigError, with the file and the setting to change, when
    anything is missing or malformed.

    `credentials=False` reads only what does not need the server: the cache and
    report settings of a machine whose password is not in this shell. Reading a
    stored report must not need a password, a login or a reachable server.
    """
    path = config_path(streamrip_config)
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise NavidromeConfigError(
            f"No Navidrome configuration at {path}. Copy the example from "
            f"docs/navidrome.md into that file, or set {CONFIG_ENV} to one."
        ) from None
    except OSError as e:
        raise NavidromeConfigError(f"Cannot read {path}: {e.strerror or e}") from e
    except ValueError as e:  # not TOML, or not UTF-8
        raise NavidromeConfigError(f"{path} is not valid TOML: {e}") from e

    section = data.get(SECTION)
    if not isinstance(section, dict):
        raise NavidromeConfigError(
            f"{path} has no [{SECTION}] section: add one with url, username and "
            f"password_env (see docs/navidrome.md)."
        )

    if "password" in section:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] password belongs in the environment, not the "
            f"file. Remove it, set {PASSWORD_ENV} in the environment that runs "
            "streamrip, and keep password_env pointing at that variable."
        )

    raw_url = _env(URL_ENV) or _text(section.get("url")) or ""
    if not raw_url:
        if credentials:
            raise NavidromeConfigError(
                f"{path}: [{SECTION}] url is empty. Set it there, or set {URL_ENV} "
                "in the environment."
            )
        url = ""
    else:
        url = _url(raw_url, path)
    username = (_env(USERNAME_ENV) or _text(section.get("username")) or "").strip()
    if not username and credentials:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] username is empty. Set it there, or set "
            f"{USERNAME_ENV} in the environment."
        )

    password_var = _text(section.get("password_env")) or PASSWORD_ENV
    password = _env(password_var)
    if not password and credentials:
        raise NavidromeConfigError(
            f"{path}: no password. Set {password_var} in the environment that "
            "runs streamrip (the file never holds it)."
        )

    timeout = _timeout(section.get("timeout"), path)
    return NavidromeConfig(
        path=path,
        url=url,
        username=username,
        password=password,
        timeout=timeout,
        api_version=_text(section.get("api_version")) or DEFAULT_API_VERSION,
        client=_text(section.get("client")) or DEFAULT_CLIENT,
        cache=_cache_config(data, path),
        scan=_scan_config(data, path),
        reports=_reports_config(data, path),
        download=_download_config(data, path),
    )


def _section_of(data: dict, name: str, path: Path) -> dict:
    """One optional section; a file from before it existed has none, and that is fine."""
    section = data.get(name, {})
    if not isinstance(section, dict):
        raise NavidromeConfigError(f"{path}: [{name}] is not a section.")
    return section


def _cache_config(data: dict, path: Path) -> CacheConfig:
    section = _section_of(data, CACHE_SECTION, path)
    return CacheConfig(
        enabled=_bool(section.get("enabled"), True, path, CACHE_SECTION, "enabled"),
        artist_ttl_hours=_hours(
            section.get("artist_ttl_hours"),
            DEFAULT_ARTIST_TTL_HOURS,
            path,
            "artist_ttl_hours",
        ),
        album_ttl_hours=_hours(
            section.get("album_ttl_hours"),
            DEFAULT_ALBUM_TTL_HOURS,
            path,
            "album_ttl_hours",
        ),
        track_ttl_hours=_hours(
            section.get("track_ttl_hours"),
            DEFAULT_TRACK_TTL_HOURS,
            path,
            "track_ttl_hours",
        ),
    )


def _scan_config(data: dict, path: Path) -> ScanConfig:
    section = _section_of(data, SCAN_SECTION, path)
    concurrency = section.get("artist_concurrency", 1)
    if isinstance(concurrency, bool) or not isinstance(concurrency, int):
        raise NavidromeConfigError(
            f"{path}: [{SCAN_SECTION}] artist_concurrency is {concurrency!r}: it is "
            "a whole number, 1 or more."
        )
    if concurrency < 1:
        raise NavidromeConfigError(
            f"{path}: [{SCAN_SECTION}] artist_concurrency is {concurrency}: it must "
            "be 1 or more."
        )
    return ScanConfig(
        verify_library=_bool(
            section.get("verify_library"),
            True,
            path,
            SCAN_SECTION,
            "verify_library",
        ),
        artist_concurrency=concurrency,
        include_albums=_bool(
            section.get("include_albums"), True, path, SCAN_SECTION, "include_albums"
        ),
        include_singles=_bool(
            section.get("include_singles"), True, path, SCAN_SECTION, "include_singles"
        ),
        include_eps=_bool(
            section.get("include_eps"), True, path, SCAN_SECTION, "include_eps"
        ),
        include_live=_bool(
            section.get("include_live"), True, path, SCAN_SECTION, "include_live"
        ),
        include_remixes=_bool(
            section.get("include_remixes"), True, path, SCAN_SECTION, "include_remixes"
        ),
        include_compilations=_bool(
            section.get("include_compilations"),
            False,
            path,
            SCAN_SECTION,
            "include_compilations",
        ),
    )


def _reports_config(data: dict, path: Path) -> ReportsConfig:
    section = _section_of(data, REPORTS_SECTION, path)
    retention = section.get("retention_days", DEFAULT_RETENTION_DAYS)
    if isinstance(retention, bool) or not isinstance(retention, int) or retention < 0:
        raise NavidromeConfigError(
            f"{path}: [{REPORTS_SECTION}] retention_days is {retention!r}: it is a "
            "whole number of days, 0 or more."
        )
    return ReportsConfig(
        enabled=_bool(section.get("enabled"), True, path, REPORTS_SECTION, "enabled"),
        retention_days=retention,
    )


def _download_config(data: dict, path: Path) -> DownloadConfig:
    section = _section_of(data, DOWNLOAD_SECTION, path)
    return DownloadConfig(
        allowed_roots=_roots(section.get("allowed_roots"), path, "allowed_roots"),
        protected_roots=_roots(section.get("protected_roots"), path, "protected_roots"),
    )


def _roots(value: object, path: Path, name: str) -> tuple[Path, ...]:
    """A list of folders: absolute after expanding `~`, and each non-empty."""
    if value is None:
        return ()
    if not isinstance(value, list) or any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        raise NavidromeConfigError(
            f"{path}: [{DOWNLOAD_SECTION}] {name} is {value!r}: it is a list of "
            "folder paths, each written out in full or starting with ~/."
        )
    roots = []
    for item in value:
        root = Path(item.strip()).expanduser()
        if not root.is_absolute():
            raise NavidromeConfigError(
                f"{path}: [{DOWNLOAD_SECTION}] {name} has {item!r}: give an "
                "absolute path (or one starting with ~/)."
            )
        roots.append(root)
    return tuple(roots)


def _bool(value: object, default: bool, path: Path, section: str, name: str) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise NavidromeConfigError(
            f"{path}: [{section}] {name} is {value!r}: it is true or false."
        )
    return value


def _hours(value: object, default: float, path: Path, name: str) -> float:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise NavidromeConfigError(
            f"{path}: [{CACHE_SECTION}] {name} is {value!r}: it is a number of "
            "hours, more than 0."
        )
    return float(value)


def _url(value: str, path: Path) -> str:
    """A base URL of a Navidrome server: http(s), a host, nothing else.

    A query string or credentials in the URL are refused rather than carried
    into every request: the API's own parameters sit there, and nothing
    secret belongs in a URL that a log or an error may show.
    """
    parts = urlsplit(value.strip())
    if parts.scheme not in {"http", "https"}:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] url is {value!r}: it starts with http:// or "
            "https://, as in http://127.0.0.1:4533."
        )
    if not parts.netloc:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] url is {value!r}: it has no host."
        )
    if parts.username or parts.password:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] url carries credentials. Log in with username "
            "and password_env instead."
        )
    if parts.query or parts.fragment:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] url has a query or fragment; give only the "
            "server's address, as in http://127.0.0.1:4533."
        )
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


def _timeout(value: object, path: Path) -> float:
    """How long one request may take: a positive number of seconds."""
    if value is None:
        return DEFAULT_TIMEOUT
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] timeout is {value!r}: it is a number of seconds."
        )
    if value <= 0:
        raise NavidromeConfigError(
            f"{path}: [{SECTION}] timeout is {value!r}: it must be more than 0."
        )
    return float(value)


def _text(value: object) -> str | None:
    """A setting as text, or None when it is absent or empty."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _env(name: str) -> str | None:
    """A non-empty environment variable, or None."""
    return (os.environ.get(name) or "").strip() or None
