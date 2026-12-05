#!/usr/bin/env bash
# Build the release artifacts of this fork: the Svelte frontend, then one wheel
# and one source distribution, with their checksums.
#
# What it uses, and what it refuses to:
#
#   * the checkout's own uv and .venv, at the Python version pyproject.toml
#     requires — no system Python, no pip install, no sudo;
#   * uv.lock, unmodified (`--locked`): a dependency that moved fails the build
#     instead of shipping;
#   * frontend/package-lock.json, through `npm ci`, so the same tree of
#     packages is installed on every machine;
#   * the repository's own build backend (`uv_build`, from pyproject.toml).
#
# No network beyond what those three need: the Python dependencies come from
# uv's cache when it has them, npm from its own cache.
#
# Usage:
#   scripts/build-release.sh [output directory]        # default: dist/
#
# Output:
#   streamrip-<version>.tar.gz, streamrip-<version>-py3-none-any.whl,
#   SHA256SUMS, and a short report of what the wheel contains.
#
# The version is upstream's plus this fork's revision (see pyproject.toml):
# 2.8.4+navidrome.2 builds streamrip-2.8.4+navidrome.2-py3-none-any.whl. PEP 440
# local versions are legal in a wheel filename and understood by pip and pipx.

set -euo pipefail

fail() {
	printf 'build-release: %s\n' "$*" >&2
	exit 1
}

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd -- "$script_dir/.." && pwd -P)
out=${1:-$repo/dist}

cd "$repo"

command -v uv >/dev/null 2>&1 || fail "uv is required (https://docs.astral.sh/uv/)"
command -v npm >/dev/null 2>&1 || fail "npm is required to build the frontend"
[ -f uv.lock ] || fail "uv.lock is missing: a build must be reproducible"
[ -f frontend/package-lock.json ] || fail "frontend/package-lock.json is missing"

# The version the artifacts will carry, in one place.
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -1)
[ -n "$version" ] || fail "no version in pyproject.toml"

printf '==> %s: frontend\n' "$version"
npm --prefix frontend ci --no-audit --no-fund
npm --prefix frontend run check
npm --prefix frontend run build

printf '==> %s: python environment (locked)\n' "$version"
uv sync --locked --no-dev

printf '==> %s: wheel and source distribution\n' "$version"
mkdir -p "$out"
rm -f "$out/streamrip-${version}"*.whl "$out/streamrip-${version}"*.tar.gz
# `uv build` has no --locked: the lockfile was checked by the `uv sync`
# above, and the build backend comes from pyproject.toml.
uv build --out-dir "$out"

printf '==> %s: what the wheel contains\n' "$version"
uv run --locked --no-dev python - "$out" <<'PY'
import sys
import zipfile
from pathlib import Path

out = Path(sys.argv[1])
wheel = next(out.glob("streamrip-*.whl"))
names = zipfile.ZipFile(wheel).namelist()


def need(fragment: str, least: int = 1) -> None:
    found = [name for name in names if fragment in name]
    if len(found) < least:
        raise SystemExit(f"the wheel has no {fragment!r} ({len(found)} found)")
    print(f"  {fragment:34} {len(found):3} file(s)")


for fragment in (
    "streamrip/__init__.py",
    "streamrip/navidrome/__init__.py",
    "streamrip/navidrome/download.py",
    "streamrip/navidrome/lock.py",
    "streamrip/rip/navidrome_cli.py",
    "streamrip/web/navidrome.py",
    "streamrip/web/navidrome_api.py",
    "streamrip/web/templates/navidrome/scan.html",
    "streamrip/web/static/navidrome.css",
    "streamrip/web/static/navidrome.js",
    "streamrip/web/static/app/index.html",
    "streamrip/web/static/app/assets/index-",
    "dist-info/entry_points.txt",
    "dist-info/licenses/LICENSE",
):
    need(fragment)

if not any(name.endswith(".dist-info/METADATA") for name in names):
    raise SystemExit("the wheel has no METADATA")
print(f"  {'total':34} {len(names):3} file(s)")
PY

printf '==> %s: checksums\n' "$version"
(
	cd "$out"
	sha256sum "streamrip-${version}-py3-none-any.whl" "streamrip-${version}.tar.gz" \
		>SHA256SUMS
	cat SHA256SUMS
)

printf '\nArtifacts in %s\n' "$out"
