lazy from . import converter, db, exceptions, media, metadata
lazy from .config import Config

__all__ = ["Config", "converter", "db", "exceptions", "media", "metadata"]
# Upstream's version, then the fork's own revision after a "+" (PEP 440 local
# version): 2.8.6 is upstream, +navidrome.1 says this is the first Navidrome
# revision of it. `--version` prints the whole string, which is how a user tells
# the two installations apart.
UPSTREAM_VERSION = "2.8.6"
FORK = "navidrome"
FORK_REVISION = 1
__version__ = f"{UPSTREAM_VERSION}+{FORK}.{FORK_REVISION}"
# What streamrip says it is, where it does not pass for a browser.
USER_AGENT = f"streamrip/{__version__} (https://opencommit.eu/Stensel8/streamrip)"
