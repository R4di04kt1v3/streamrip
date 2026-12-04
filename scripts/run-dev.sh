#!/usr/bin/env bash
# Run this checkout of streamrip against a development configuration only.
#
# It exists so a development run cannot reach the production installation or a
# production configuration by accident:
#
#   * the interpreter is the checkout's own .venv, never a PATH lookup;
#   * --config-path always names the development config.toml;
#   * XDG_CONFIG_HOME points inside the development tree, so the parts of
#     streamrip that use the app directory (config.APP_DIR: `streamrip web`'s
#     secret key, state file and log) write there too;
#   * STREAMRIP_NO_UPDATE_CHECK=1 keeps a development run off the network for
#     the release check;
#   * a configuration directory that resolves to a production one is refused,
#     and so is a --config-path of the caller's own.
#
# What it does not do: it cannot stop someone running .venv/bin/streamrip
# directly (which uses ~/.config/streamrip for its app directory), and it does
# not police the download folder, which comes from config.toml. See
# docs/navidrome.md, "Development environment".
#
# Usage:
#   scripts/run-dev.sh [streamrip arguments...]
#
#   scripts/run-dev.sh navidrome check
#   scripts/run-dev.sh navidrome inventory --all
#   scripts/run-dev.sh web                    # port 8899, loopback, its own log
#   scripts/run-dev.sh web --background
#   scripts/run-dev.sh --help
#
# `web` gets a port of its own (8899, not the production 8888) unless one is
# asked for, and listens on 127.0.0.1 only. Its secret key, its state file and
# its log go to $XDG_CONFIG_HOME/streamrip, which this script points inside the
# development tree; the cache, the reports, the selections and the execution
# records it works on live beside the development config.toml.
#
# Environment:
#   STREAMRIP_DEV_CONFIG_DIR   development configuration directory
#                              (default: ~/.config/streamrip-navidrome-dev).
#                              A production directory is refused.
#   STREAMRIP_DEV_WEB_PORT     the port `web` listens on (default: 8899).
#   STREAMRIP_PROTECTED_DIRS   more directories this run must never write to,
#                              space- or colon-separated (a second installation's
#                              configuration, a copied config.toml). They are
#                              resolved first, so a symlink to one is refused.

set -euo pipefail

fail() {
	printf 'run-dev: %s\n' "$*" >&2
	exit 1
}

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd -- "$script_dir/.." && pwd -P)

command -v realpath >/dev/null 2>&1 ||
	fail "realpath is required to resolve configuration paths; install coreutils."

# Symlinks, "..", trailing separators and relative paths all resolve before
# anything is compared, so a symlink into a production directory cannot pass
# for a development one.
resolve() { realpath -m -- "$1"; }

production_dirs=(
	"$(resolve "$HOME/.config/streamrip")"
	"$(resolve "$HOME/.config/streamrip-navidrome")"
)

# Anything else this machine keeps a real installation in: a second
# configuration directory, a system-wide one, a copied config.toml. Space- or
# colon-separated, resolved like the rest, so a symlink to one of them is
# refused too. The defaults above are always protected.
if [ -n "${STREAMRIP_PROTECTED_DIRS:-}" ]; then
	while IFS= read -r extra; do
		[ -n "$extra" ] && production_dirs+=("$(resolve "$extra")")
	# The newline matters: `read` fails on a last line without one, and the
	# loop would never run at all.
	done < <(printf '%s\n' "$STREAMRIP_PROTECTED_DIRS" | tr ': ' '\n\n')
fi

in_production() {
	local path=$1 dir
	for dir in "${production_dirs[@]}"; do
		case $path in
		"$dir" | "$dir"/*) return 0 ;;
		esac
	done
	return 1
}

dev_dir=$(resolve "${STREAMRIP_DEV_CONFIG_DIR:-$HOME/.config/streamrip-navidrome-dev}")
in_production "$dev_dir" &&
	fail "$dev_dir is a production configuration directory: this launcher only runs the development one."

config=$(resolve "$dev_dir/config.toml")
in_production "$config" &&
	fail "$config is a production configuration file: this launcher only runs the development one."

# A caller-supplied --config-path would point the run at whatever it names; a
# production config is refused above, and any other one is refused here, so the
# launcher never has to choose between two configurations.
for arg in "$@"; do
	case $arg in
	--config-path | --config-path=*)
		fail "--config-path is set by this launcher (the development config at $config)."
		;;
	esac
done

[ -f "$config" ] || fail "no development config at $config: see docs/navidrome.md, 'Development environment'."

# `web` on a port of its own: the production installation serves 8888.
if [ "${1:-}" = web ]; then
	# Everything after `web`, to see whether a port was asked for.
	for arg in "${@:2}"; do
		case $arg in
		--port | --port=*) port_given=1 ;;
		esac
	done
	if [ -z "${port_given:-}" ]; then
		set -- "$1" --port "${STREAMRIP_DEV_WEB_PORT:-8899}" "${@:2}"
	fi
fi

python=$repo/.venv/bin/python
[ -x "$python" ] || fail "no development environment at $repo/.venv: run 'uv sync --locked --python 3.15' in $repo first."

# The app directory (config.APP_DIR) is click.get_app_dir("streamrip"), which on
# Linux is $XDG_CONFIG_HOME/streamrip. Pointed inside the development tree, its
# web-secret-key, web.json and web.log stay out of the production one.
mkdir -p "$dev_dir/xdg"
export XDG_CONFIG_HOME=$dev_dir/xdg
export STREAMRIP_NO_UPDATE_CHECK=1

exec "$python" -m streamrip --config-path "$config" "$@"
