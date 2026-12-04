# Building, installing and running `streamrip-navidrome`

How this fork is built, installed beside an existing streamrip, upgraded, rolled
back, and run as a service. The integration itself — how the comparison works,
what a scan does, what may be downloaded — is in [navidrome.md](navidrome.md).

## What this distribution is

| | |
| --- | --- |
| Repository | `streamrip-navidrome` |
| Distribution name in the metadata | **`streamrip`** (upstream's, unchanged) |
| Python module | **`streamrip`** (upstream's, unchanged) |
| Executable | `streamrip` in the wheel; **`streamrip-navidrome`** once installed with `pipx --suffix=-navidrome` |
| Version | upstream's release + this fork's revision: `2.8.4+navidrome.1` |
| Application directory | `~/.config/streamrip-navidrome/` (never `~/.config/streamrip/`) |
| Licence | AGPL-3.0-only AND GPL-3.0-only, upstream's notices kept |

Keeping upstream's distribution name is deliberate: the wheel is a drop-in
streamrip, `pipx --suffix` gives it its own environment and its own command name,
and a future upstream merge stays a merge rather than a rename. pipx 1.8 installs
the same distribution twice this way — two virtual environments, two commands,
neither touching the other (verified with a purpose-built wheel before this was
written).

## Versioning

`2.8.4+navidrome.1` is PEP 440: the public version `2.8.4` is the upstream
release this fork is built on, and the local part `+navidrome.1` is this fork's
revision of it.

| Question | Where the answer is |
| --- | --- |
| Upstream version | `UPSTREAM_VERSION` in `streamrip/__init__.py` |
| Fork revision | `FORK_REVISION` (and `FORK`) in the same file |
| Upstream commit | the `dev` merge this branch was cut from (`git log --oneline dev -1`) |
| Release tag | the same string as the version: `v2.8.4+navidrome.1` |
| What is installed | `streamrip-navidrome --version` |

The two places a version lives — `pyproject.toml` and `__version__` — must agree;
`tests/test_navidrome_packaging.py` fails if they drift.

**When upstream releases a new version** (for example 2.9.0), merge `dev` into
this branch, set `UPSTREAM_VERSION = "2.9.0"` and `FORK_REVISION = 1` in
`streamrip/__init__.py`, set the same version in `pyproject.toml`, `uv lock`, and
build. A revision of the same upstream (`+navidrome.2`) is a fix to this fork
alone. `2.9.0+navidrome.1` sorts after `2.8.4+navidrome.9`, which is what PIP and
pipx compare.

**Upstream's update check** is kept, but this build tells the truth with it: it
says which upstream version is out and that this is the Navidrome fork, and it
prints **no command that would install upstream's wheel over it**.

## Building a release

```console
$ scripts/build-release.sh                  # into ./dist
$ scripts/build-release.sh /path/to/out     # or somewhere else
```

The script is the whole procedure; it uses nothing that is not in the checkout:

1. `npm ci` in `frontend/` — the frontend lockfile, so the same packages every
   time — then `npm run check` and `npm run build`, which writes the compiled
   assets into `streamrip/web/static/app/`.
2. `uv sync --locked --no-dev` — the Python dependencies at the versions
   `uv.lock` records, at the Python version `pyproject.toml` requires (3.15).
   `--locked` means a dependency that moved fails the build instead of shipping.
3. `uv build` — the repository's own build backend (`uv_build`, declared in
   `pyproject.toml`): one wheel and one source distribution.
4. It then reads the wheel back and fails if a module, a template, the static
   CSS/JS, the compiled SPA, the entry point or the licence is missing, and
   writes `SHA256SUMS`.

No `sudo`, no global Python, no global npm package, no new packaging framework.

Artifacts (2.8.4+navidrome.1, on the machine this was first built on):

```
streamrip-2.8.4+navidrome.1-py3-none-any.whl   607 kB   159 files
streamrip-2.8.4+navidrome.1.tar.gz             550 kB
SHA256SUMS
```

The wheel contains the whole `streamrip` package — upstream's modules, the
`navidrome` modules, the Navidrome CLI, the Flask blueprints, the Jinja
templates, the tab's CSS and JS, the compiled Svelte application and its
referenced assets, the `config.toml` template and the licence. **Node is not
needed at run time**: the assets are inside the wheel.

The source distribution contains the Python package and its metadata (as
upstream's does). The compiled assets travel inside `streamrip/web/static/`, so
installing from the sdist gives the same application; rebuilding the frontend
from source needs the git checkout, which is what CI builds from.

## Installing

`pipx` is the supported way, beside an existing streamrip:

```console
$ pipx install --python 3.15 --suffix=-navidrome \
      ./streamrip-2.8.4+navidrome.1-py3-none-any.whl
  installed package streamrip 2.8.4+navidrome.1 (streamrip-navidrome)
    - streamrip-navidrome
$ streamrip-navidrome --version
streamrip-navidrome, version 2.8.4+navidrome.1
```

`--python 3.15` is not optional in practice: the wheel requires `>=3.15,<3.16`,
and pipx otherwise picks whatever `python3` is on `PATH`. If 3.15 is not
installed, `pipx` can fetch it (`PIPX_DEFAULT_PYTHON=3.15`, or
`pipx install --python 3.15 --fetch-missing-python …`).

The original `streamrip` command, its environment and its configuration are
untouched. Without pipx, any virtual environment works, with upstream's command
name:

```console
$ uv venv --python 3.15 ~/.local/share/streamrip-navidrome
$ uv pip install --python ~/.local/share/streamrip-navidrome/bin/python \
      ./streamrip-2.8.4+navidrome.1-py3-none-any.whl
$ ~/.local/share/streamrip-navidrome/bin/streamrip --version
```

From a URL, once the artifacts are on a Gitea release:

```console
$ pipx install --python 3.15 --suffix=-navidrome \
    "https://<gitea>/<owner>/streamrip-navidrome/releases/download/v2.8.4%2Bnavidrome.1/streamrip-2.8.4%2Bnavidrome.1-py3-none-any.whl"
```

(URL-encode the `+`: it is a legal filename character with a meaning in query
strings.)

Verify the download first:

```console
$ sha256sum -c SHA256SUMS
```

## Where an installation keeps its files

The first run creates `~/.config/streamrip-navidrome/` and puts everything there:

| What | Where |
| --- | --- |
| `config.toml` (made from the packaged template) | `~/.config/streamrip-navidrome/config.toml` |
| Provider logins (`state.toml`) | same directory |
| Download history, failed downloads | `~/.config/streamrip-navidrome/downloads.db`, `failed_downloads.db` |
| `streamrip web`'s secret, session state, log | same directory (`web-secret-key`, `web.json`, `web.log`) |
| Navidrome settings | `navidrome.toml` next to the config it belongs to |
| Provider cache | `navidrome/cache.sqlite3` |
| Reports, selection plans, execution records | `navidrome/reports/`, `navidrome/selections/`, `navidrome/executions/` |
| The execution lock | `navidrome/executions/execution.lock` |

Two knobs move it:

- `--config-path PATH` (upstream's) puts `config.toml` wherever you say; the
  cache, reports, plans, records and `navidrome.toml` follow it.
- `STREAMRIP_APP_DIR=/some/dir` moves the *application* directory — the default
  config, the databases and the web state — which is what a sandbox or a test
  uses. It is this fork's own addition, documented in `config.py`.

The download folder is never implied: it is `[downloads] folder` in
`config.toml`, and the guard refuses a relative path, the home directory, a
configuration directory, the checkout, or anything outside `allowed_roots` when
that is set. See navidrome.md, "Where files may go".

## Configuration format and what it promises

- `config.toml` is upstream's, unchanged: `[downloads]`, `[qobuz]`, `[tidal]`,
  `[database]`, `[cli]`, and so on. `streamrip-navidrome config open` edits it;
  `config path` prints where it is; `config reset` puts the template back.
- `navidrome.toml` is this fork's (`docs/navidrome.md`, "Configuration"). Its
  password is **never** in the file: it is read from the environment variable the
  file names (`STREAMRIP_NAVIDROME_PASSWORD` by default).
- `STREAMRIP_NO_UPDATE_CHECK=1` turns the update check off; so does
  `no_update_check = true` under `[cli]`.

### Document schemas

| Document | Schema | Reading an older one | Reading a newer one |
| --- | --- | --- | --- |
| Report | 2 (1 is still read) | v1 reports become v2 in memory, marked `evidence_complete: false`; nothing is invented | refused, with the version named |
| Selection plan | 1 | — | refused |
| Execution record | 1 | — | refused (the record is not guessed at) |
| Provider cache | 1 | a different schema is emptied and rebuilt (it is disposable) | same |

Reports, selections and execution records are **never** discarded by an upgrade;
the cache may be, and says so. Back up the configuration directory before an
upgrade that changes a schema — a report, plan or record from an older schema is
read as described above, and one from a *newer* schema is refused rather than
misread.

## Upgrading and rolling back

```console
# the configuration first, since an upgrade may read it
$ tar czf ~/streamrip-navidrome-config-$(date +%F).tar.gz -C ~/.config streamrip-navidrome

$ pipx install --suffix=-navidrome --force ./streamrip-2.9.0+navidrome.1-py3-none-any.whl
$ streamrip-navidrome --version
```

`pipx` replaces the environment and keeps the configuration; it never touches
`~/.config/streamrip-navidrome/`. (`--force` is what pipx asks for when a
different version of the same distribution is already installed under a suffix.)

Rolling back is installing the older wheel:

```console
$ pipx install --suffix=-navidrome --force ./streamrip-2.8.4+navidrome.1-py3-none-any.whl
```

Two things a rollback cannot undo by itself: a report or selection written by a
newer schema (it is refused, not misread — restore the backup if you need it),
and files already downloaded. Nothing here ever deletes downloads, rewrites
Navidrome or triggers a library rescan.

There is no automatic upgrade and no background update job, by design.

## Running it as a service

The web interface is Flask's development server behind a threaded Werkzeug
runner. It has **no authentication of its own** — upstream's interface has none
either. Keep it on loopback.

`streamrip-navidrome web --port 8899` listens on `127.0.0.1:8899`. As a user
service:

```ini
# ~/.config/systemd/user/streamrip-navidrome-web.service
[Unit]
Description=streamrip-navidrome web interface
After=network-online.target

[Service]
Type=simple
ExecStart=%h/.local/bin/streamrip-navidrome web --port 8899
Restart=on-failure
RestartSec=5
# Its own state, so a stock streamrip service on the same machine is unaffected.
Environment=STREAMRIP_NO_UPDATE_CHECK=1

[Install]
WantedBy=default.target
```

```console
$ systemctl --user daemon-reload
$ systemctl --user enable --now streamrip-navidrome-web.service
$ journalctl --user -u streamrip-navidrome-web.service -f
```

`Environment=STREAMRIP_APP_DIR=...` and `--config-path` are the two ways to give
a service its own configuration; nothing else is implied.

### Behind a reverse proxy, with authentication

The interface refuses any `Host` it does not recognise (DNS-rebinding
protection: `TRUSTED_HOSTS = ["127.0.0.1", "localhost", "[::1]"]`) and refuses a
state-changing request whose `Sec-Fetch-Site`/`Origin` is not its own (CSRF
protection). Both are deliberate and must not be weakened globally.

What a deployment behind Caddy and Authentik needs:

1. **A reverse proxy on the same host**, forwarding to `127.0.0.1:8899`, with
   `Host` preserved as a trusted name — `header_up Host 127.0.0.1:8899` in Caddy,
   or the site served as `localhost`. A public hostname reaches the app only if
   it is added to `TRUSTED_HOSTS`; that is a code change this fork has not made,
   because it is a per-deployment decision.
2. **Authentication in front of it** (Authentik's forward-auth or its Caddy
   integration). Nothing in the app checks a user; the proxy must.
3. **`X-Forwarded-*` are not trusted.** The app builds no absolute URLs from
   them and does not need them; keep `form-action 'self'` and the CSP in mind if
   the proxy rewrites the page.
4. **TLS at the proxy.** The app speaks plain HTTP on loopback only.
5. **State at rest** stays in `~/.config/streamrip-navidrome/`, readable by the
   service user only (the directory is created `0700`).

Do not expose the development server directly: it prints a warning saying as
much, and it is right.

## Continuous integration, for later

Jenkins builds what `scripts/build-release.sh` builds; nothing else is needed:

```groovy
stage('build') {
  steps {
    sh 'scripts/build-release.sh "$WORKSPACE/dist"'
    archiveArtifacts artifacts: 'dist/*.whl,dist/*.tar.gz,dist/SHA256SUMS'
  }
}
```

Then, per release — four separate operations, because a Gitea release and its
attachments are separate objects:

```console
# 1. the tag, on the commit that built the artifacts
$ git tag -a "v$VERSION" -m "streamrip-navidrome $VERSION"
$ git push gitea navidrome "v$VERSION"

# 2. checksums, made where the artifacts are
$ (cd dist && sha256sum "streamrip-$VERSION-py3-none-any.whl" "streamrip-$VERSION.tar.gz" >SHA256SUMS)

# 3. the release itself (Gitea UI, or the API's release endpoint)
# 4. each attachment, one request per file
```

With the Gitea MCP server the last two are `release_write` calls: `method:
"create"` with `tag_name`, `target`, `title`, `body`; then one `method:
"upload_asset"` per file, with its name and base64 content. The version in the
artifacts is the version in the tag and in the release title; `SHA256SUMS`
belongs to the release directory, not the repository root, and is what a user
checks with `sha256sum -c SHA256SUMS`.

## Updating from upstream, and publishing the next release

The branch `navidrome` carries this fork; `dev` tracks upstream. A new upstream
release is a merge, not a rewrite:

```console
# 1. bring the clean dev branch level with upstream
$ git fetch upstream
$ git checkout dev && git merge --ff-only upstream/dev
$ git push origin dev

# 2. merge it into this fork, and resolve the few shared files
$ git checkout navidrome
$ git merge dev
```

Conflicts come from the places this fork deliberately touches: `rip/cli.py` (the
`navidrome` command group), `web/__init__.py` (two blueprints), `web/jobs.py`
(four job kinds and `Job.extra`), `web/runner.py` (`Runner.exclusive`),
`web/views.py` (`/jobs/<id>` for the tab), the frontend shell and router,
`streamrip/__init__.py`, `streamrip/config.py`, `pyproject.toml` and `uv.lock`.
Resolve them by keeping upstream's change and re-applying the fork's addition on
top; never by dropping upstream's.

```console
# 3. the version: upstream's new release, revision 1
$ $EDITOR streamrip/__init__.py        # UPSTREAM_VERSION = "2.9.0", FORK_REVISION = 1
$ $EDITOR pyproject.toml               # version = "2.9.0+navidrome.1"
$ uv lock                              # the project's own version, and any dependency move
```

A fix to this fork alone keeps upstream's version and increments
`FORK_REVISION` (`+navidrome.2`).

```console
# 4. validate, build, publish
$ uv run --locked pytest -m "not login"
$ uv run --locked --only-group dev ruff check . && uv run --locked --only-group dev ruff format --check .
$ npm --prefix frontend ci && npm --prefix frontend run check && npm --prefix frontend run build
$ git add -A && git commit
$ scripts/build-release.sh dist
$ git tag -a "v2.9.0+navidrome.1" -m "streamrip-navidrome 2.9.0+navidrome.1"
$ git push gitea navidrome "v2.9.0+navidrome.1"
# then the release and its attachments (§ Continuous integration)
```

Everything in step 4 is what a Jenkins job runs; nothing in it is interactive, and
nothing needs a global tool. Upgrading and rolling back a deployment afterwards is
the section above (`pipx install --suffix=-navidrome --force <wheel>`).

## What is published, and what is not

The repository ships source, documentation, tests and the compiled assets — no
configuration, no database, no cache, no report, selection or execution record,
no downloaded media, no credential, and no path belonging to the machine this was
written on (`tests/test_navidrome_packaging.py` checks the last one).

Licensing: upstream's `LICENSE` (both texts: this fork inherits AGPL-3.0 from
Stensel8/streamrip and GPL-3.0 from nathom/streamrip), the metadata
`License-Expression: AGPL-3.0-only AND GPL-3.0-only`, and the licence file inside
the wheel. Modifying and redistributing it is what that licence allows, on its
terms: the source of what you distribute must be available, under the same
licence, with the notices kept.
