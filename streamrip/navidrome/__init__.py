"""The optional Navidrome integration.

Navidrome tells this module what a library already holds; streamrip's own
provider clients say what a service has. Nothing here downloads, and streamrip
imports nothing from here unless `streamrip navidrome` runs:

    api.py     a read-only OpenSubsonic client
    config.py  navidrome.toml, beside the streamrip config in use
"""
