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
| Version | upstream's release + this fork's revision: `2.8.6+navidrome.1` |
| Application directory | `~/.config/streamrip-navidrome/` (never `~/.config/streamrip/`) |
| Licence | AGPL-3.0-only AND GPL-3.0-only, upstream's notices kept |

Keeping upstream's distribution name is deliberate: the wheel is a drop-in
streamrip, `pipx --suffix` gives it its own environment and its own command name,
and a future upstream merge stays a merge rather than a rename. pipx 1.8 installs
the same distribution twice this way — two virtual environments, two commands,
neither touching the other (verified with a purpose-built wheel before this was
written).

## Versioning

`2.8.6+navidrome.1` is PEP 440: the public version `2.8.6` is the upstream
release this fork is built on, and the local part `+navidrome.1` is this fork's
revision of it.

| Question | Where the answer is |
| --- | --- |
| Upstream version | `UPSTREAM_VERSION` in `streamrip/__init__.py` |
| Fork revision | `FORK_REVISION` (and `FORK`) in the same file |
| Upstream commit | the tagged release this branch is built on (`git log --oneline v2.8.6 -1`), not `dev`'s tip |
| Release tag | the same string as the version: `v2.8.6+navidrome.1` |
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

Artifacts (2.8.6+navidrome.1, on the machine this was first built on):

```
streamrip-2.8.6+navidrome.1-py3-none-any.whl   628 kB   163 files
streamrip-2.8.6+navidrome.1.tar.gz             572 kB
SHA256SUMS
```

The build is reproducible from a clean checkout: with `SOURCE_DATE_EPOCH` set to
the commit's timestamp, two builds of the same tree produce byte-identical
archives. `client/rip` — the Go program of the direct Spotify backend — is
excluded from the package (`source-exclude` in `pyproject.toml`); a wheel carries
Python only, and the program is fetched from the upstream release named by
`UPSTREAM_VERSION` the first time that backend is used, into
`~/.local/share/streamrip/streamrip-<UPSTREAM_VERSION>/`. It is kept per
release on purpose: this build no longer reads the flat
`~/.local/share/streamrip/streamrip` a stock streamrip also uses, because
whichever version fetched there first would have handed its binary to every
other one. To use a tool built by hand, name it in `STREAMRIP_TOOL`.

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
      ./streamrip-2.8.4+navidrome.6-py3-none-any.whl
  installed package streamrip 2.8.4+navidrome.6 (streamrip-navidrome)
    - streamrip-navidrome
$ streamrip-navidrome --version
streamrip-navidrome, version 2.8.4+navidrome.6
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
      ./streamrip-2.8.4+navidrome.6-py3-none-any.whl
$ ~/.local/share/streamrip-navidrome/bin/streamrip --version
```

From a URL, once the artifacts are on a Gitea release:

```console
$ pipx install --python 3.15 --suffix=-navidrome \
    "https://<gitea>/<owner>/streamrip-navidrome/releases/download/v2.8.4%2Bnavidrome.6/streamrip-2.8.4%2Bnavidrome.6-py3-none-any.whl"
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
- `STREAMRIP_TRUSTED_HOSTS=name.example,other.example` lets `streamrip web`
  answer to further host names besides its loopback ones. It is a list of bare
  names, and it is described under
  [Behind a reverse proxy](#behind-a-reverse-proxy-with-authentication).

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

## Known limitations, by design

- **A record needs the run to end cleanly.** A cancelled run writes what
  arrived, after its work returns: a clean stop waits a bounded moment
  (`Runner.stop`'s `STOP_TIMEOUT`) for that to happen. `SIGKILL`, a power loss
  or a container killed from outside ends no thread gracefully, so that run
  leaves no execution record at all — nothing claims it finished, and the
  targets stay in the library as they were. There is no journal and none is
  planned: a record written by half a process would be worse than none.
- **Download history is not the disk.** A recording in streamrip's download
  history is skipped by the pipeline even if the file has since been deleted or
  moved, because history records a download, not a filesystem. The execution
  page says exactly that ("It never says Navidrome now has them"), and the
  recording is reported as `skipped_by_history`. Upstream's `--no-db` already
  downloads something already in history; a redownload action in the Navidrome
  tab would be a new workflow, and is proposed separately rather than added
  here.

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
$ pipx install --suffix=-navidrome --force ./streamrip-2.8.4+navidrome.6-py3-none-any.whl  # the release before this one
```

Two things a rollback cannot undo by itself: a report or selection written by a
newer schema (it is refused, not misread — restore the backup if you need it),
and files already downloaded. Nothing here ever deletes downloads, rewrites
Navidrome or triggers a library rescan.

One configuration change needs a line edited before rolling back past it. 2.8.6
renamed Spotify's `backend`: `"spotify"` became `"soloist"` (`"direct"` and
`"youtube"` are the others), and a configuration still saying `"spotify"` is
read as `"soloist"` and saved that way. A wheel from before 2.8.6 does not know
`soloist`: it loads without error, but reads the value as "not the Spotify
backend" and quietly sends Spotify downloads to YouTube Music instead. Before
rolling back to `2.8.4+navidrome.6` or earlier, set it back in `config.toml`:

```console
$ sed -i 's/^backend = "soloist"/backend = "spotify"/' \
      ~/.config/streamrip-navidrome/config.toml
```

There is no automatic upgrade and no background update job, by design.

## Running it as a service

The web interface is Flask's development server behind a threaded Werkzeug
runner. It has **no authentication of its own** — upstream's interface has none
either — so it listens on loopback only and must not be exposed to an untrusted
network. Authentication, TLS and external access are the deployment's business,
not the application's (see the reverse-proxy notes below).

```console
$ streamrip-navidrome web --host 127.0.0.1 --port 8899 --no-browser
```

`--host` defaults to `127.0.0.1`; `--no-browser` stops a service from trying to
open a page on a machine nobody is looking at. Do not pass `--background`: a
service manager supervises the foreground process, which is what `Type=simple`
expects.

### A system service (recommended for a server)

Save this as `/etc/systemd/system/streamrip-navidrome.service` and adapt the four
placeholders to the real installation:

```ini
[Unit]
Description=Streamrip Navidrome
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=YOUR_USER
Group=YOUR_GROUP

WorkingDirectory=/home/YOUR_USER

Environment=HOME=/home/YOUR_USER
Environment=STREAMRIP_NO_UPDATE_CHECK=1
Environment=STREAMRIP_APP_DIR=/home/YOUR_USER/.config/streamrip-navidrome

EnvironmentFile=/home/YOUR_USER/.config/streamrip-navidrome/credentials.env

ExecStart=/home/YOUR_USER/.local/bin/streamrip-navidrome web --host 127.0.0.1 --port 8899 --no-browser

Restart=on-failure
RestartSec=5s
TimeoutStopSec=120s

UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

What to adapt, and why each line is there:

- `YOUR_USER`, `YOUR_GROUP`, `WorkingDirectory`, `HOME` and the `ExecStart` path
  are the account that owns the installation, its configuration and its download
  folders. `HOME` is what makes `~/.config/streamrip-navidrome/` resolve to the
  right place; `STREAMRIP_APP_DIR` states it explicitly as well.
- `EnvironmentFile` is where the Navidrome username and password come from (see
  "Credentials" below). It is read by systemd, not by the application.
- **Do not run it as root.** It writes into a home directory and downloads into a
  music folder; both belong to the user.
- `PrivateTmp=true` and `NoNewPrivileges=true` are safe here. No `ProtectHome` or
  `ReadWritePaths` restriction is included: streamrip must reach the download
  folder from `[downloads] folder`, wherever that is, and a stricter sandbox
  would have to be written around it.
- `TimeoutStopSec=120s` gives an in-flight download time to stop cleanly when the
  service is asked to stop.

Install it, check it, start it:

```console
$ sudo systemd-analyze verify /etc/systemd/system/streamrip-navidrome.service
$ sudo systemctl daemon-reload
$ sudo systemctl enable --now streamrip-navidrome.service

$ systemctl status streamrip-navidrome.service --no-pager
$ journalctl -u streamrip-navidrome.service -f

$ ss -ltnp 'sport = :8899'
$ curl -I http://127.0.0.1:8899/
```

Stop it, restart it, or take it out of the boot sequence:

```console
$ sudo systemctl stop streamrip-navidrome.service
$ sudo systemctl restart streamrip-navidrome.service
$ sudo systemctl disable --now streamrip-navidrome.service
```

### A user service (alternative)

For a single-user machine where a system service is not wanted. Save this as
`~/.config/systemd/user/streamrip-navidrome.service`; `%h` is the user's home, so
there is nothing to adapt:

```ini
[Unit]
Description=streamrip-navidrome web interface
Wants=network-online.target
After=network-online.target

[Service]
Type=simple

Environment=STREAMRIP_NO_UPDATE_CHECK=1
Environment=STREAMRIP_APP_DIR=%h/.config/streamrip-navidrome

EnvironmentFile=%h/.config/streamrip-navidrome/credentials.env

ExecStart=%h/.local/bin/streamrip-navidrome web --host 127.0.0.1 --port 8899 --no-browser

Restart=on-failure
RestartSec=5s
TimeoutStopSec=120s
UMask=0077

[Install]
WantedBy=default.target
```

```console
$ systemctl --user daemon-reload
$ systemctl --user enable --now streamrip-navidrome.service
$ systemctl --user status streamrip-navidrome.service --no-pager
$ journalctl --user -u streamrip-navidrome.service -f
$ systemctl --user stop streamrip-navidrome.service
$ systemctl --user restart streamrip-navidrome.service
```

A user service stops when the last session of that user ends. To keep it running
on a headless machine after you log out:

```console
$ sudo loginctl enable-linger YOUR_USER
```

## Credentials: where the Navidrome password lives

`navidrome.toml`, beside the streamrip configuration, never contains the
password — it names the environment variable that does:

```toml
[navidrome]
url = "http://127.0.0.1:4533"
username = "your-navidrome-user"    # or leave it out and set STREAMRIP_NAVIDROME_USERNAME
password_env = "STREAMRIP_NAVIDROME_PASSWORD"   # the default when the line is absent

[download]
allowed_roots = ["/home/you/Music"]
```

The values come from the environment when they are set there:
`STREAMRIP_NAVIDROME_URL`, `STREAMRIP_NAVIDROME_USERNAME`, and the password in
the variable named by `password_env` (default `STREAMRIP_NAVIDROME_PASSWORD`).
The environment wins over the file, which is what lets a service keep its
credentials out of a configuration file.

Keep them in a file of their own, readable only by the account that runs the
service:

```console
$ install -d -m 700 ~/.config/streamrip-navidrome
$ touch ~/.config/streamrip-navidrome/credentials.env
$ chmod 600 ~/.config/streamrip-navidrome/credentials.env
```

```ini
STREAMRIP_NAVIDROME_USERNAME="your-navidrome-user"
STREAMRIP_NAVIDROME_PASSWORD="your-navidrome-password"
```

- Both values are **placeholders**: replace them with your own.
- The variable **names** must match what `navidrome.toml` says — in particular
  `password_env`, if you renamed it.
- The file holds plaintext secrets. Keep it `0600` inside a `0700` directory,
  never commit it, never attach it to a release, and never copy it into a
  report, a ticket or a chat.
- systemd reads it through `EnvironmentFile=`; the application only ever reads
  the environment.
- The service must run as the account that owns the configuration directory, or
  it cannot read the file at all.

A manual check, with the same variables, without starting anything persistent:

```console
$ set -a; . ~/.config/streamrip-navidrome/credentials.env; set +a
$ streamrip-navidrome navidrome check
```

**Passwords with special characters.** `EnvironmentFile` is not a shell: no
expansion, no `$VAR`, no backticks. Quote the value with double quotes and escape
an embedded `"` or `\` with a backslash; a line starting with `#` is a comment.
If the password contains `#` elsewhere it is fine as long as the value is quoted.
For the shell check above, the `.` (source) does perform expansion — export the
two variables by hand instead if the password contains `$`, backticks or `!`.

There is one mechanism, not two: the environment variable the configuration
names. Nothing in this fork stores a password in a file of its own.

## Upgrading the service, and rolling back

```console
# 1. wait for active downloads to finish (the navidrome tab shows a running job)
# 2. stop the service
$ sudo systemctl stop streamrip-navidrome.service

# 3. back up the configuration directory, credentials and provider sessions
$ tar czf ~/streamrip-navidrome-$(date +%F).tar.gz -C ~/.config streamrip-navidrome
$ chmod 600 ~/streamrip-navidrome-*.tar.gz     # it contains credentials

# 4. install the new versioned wheel, same suffix, explicit interpreter
$ pipx install --python 3.15 --suffix=-navidrome --force "<new wheel URL>"

# 5. verify what is installed
$ streamrip-navidrome --version

# 6. start it again
$ sudo systemctl start streamrip-navidrome.service

# 7. check it, and follow its log
$ systemctl status streamrip-navidrome.service --no-pager
$ journalctl -u streamrip-navidrome.service -f
```

Rolling back is the same procedure with the previous versioned wheel:

```console
$ sudo systemctl stop streamrip-navidrome.service
$ pipx install --python 3.15 --suffix=-navidrome --force \
    "https://gitea.jtrapero.eu.org/R4di04kt1v3/streamrip-navidrome/releases/download/v2.8.4+navidrome.4/streamrip-2.8.4+navidrome.4-py3-none-any.whl"
$ streamrip-navidrome --version
$ sudo systemctl start streamrip-navidrome.service
```

The configuration directory is not touched by either. A backup of it contains
provider logins (`state.toml`), the download databases and the Navidrome
credentials file, so treat the archive as a secret: keep it `0600`, off any
shared volume, and delete it when it is no longer needed.

### Removing it

`pipx` knows the installation by its suffixed name, so that is what to remove:

```console
$ pipx uninstall streamrip-navidrome
```

That deletes the virtual environment and the `streamrip-navidrome` command, and
nothing else: `~/.config/streamrip-navidrome/` — configuration, logins, download
history, cache, reports, plans and execution records — is left where it is, as is
an original streamrip installation beside it. Remove that directory yourself if
you mean to discard the state too; it contains credentials.

### Behind a reverse proxy, with authentication

The interface refuses any `Host` it does not recognise (DNS-rebinding
protection: `TRUSTED_HOSTS = ["127.0.0.1", "localhost", "[::1]"]`) and refuses a
state-changing request whose `Sec-Fetch-Site`/`Origin` is not its own (CSRF
protection). Both are deliberate and must not be weakened globally.

What a deployment behind Caddy and Authentik needs:

1. **A reverse proxy on the same host**, forwarding to `127.0.0.1:8899`. Either
   forward a name the app already answers to — `header_up Host 127.0.0.1:8899` in
   Caddy, or serve the site as `localhost` — or list the public name in
   `STREAMRIP_TRUSTED_HOSTS`, which the proxy then forwards unchanged (below).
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

### Trusting a host name

The names the app answers to are its loopback ones — `127.0.0.1`, `localhost`,
`[::1]` — plus whatever `STREAMRIP_TRUSTED_HOSTS` lists, comma-separated:

```console
$ STREAMRIP_TRUSTED_HOSTS=streamrip.example.com streamrip-navidrome web --port 8899
```

- The configured names are **added** to the loopback ones; nothing replaces them,
  and DNS-rebinding protection stays on — a name that is not listed is still
  refused, whatever its `Host` header says.
- Whitespace around each name is ignored and duplicates are dropped, so
  `streamrip.example.com, streamrip.example.com` is one name. A trailing comma is
  fine.
- Only bare host names are accepted. A URL (`https://…`), a port
  (`host:8899`), a path (`host/`), a wildcard (`*.example.com`) or a leading dot
  (`.example.com`, which would trust every name under it) is refused when the
  server starts, with a message naming the variable — a mistyped allow-list is
  an outage to find in a proxy's log otherwise. An internationalised name is
  written as it is and compared in its ASCII form.
- Cross-origin (CSRF) protection is unaffected: a change still has to come from
  the page itself, and `X-Forwarded-*` headers are still not trusted.
- The listening address is unchanged: `--host` still defaults to `127.0.0.1`.

In a service, list it once — a drop-in keeps the unit file itself generic:

```ini
# /etc/systemd/system/streamrip-navidrome.service.d/trusted-hosts.conf
[Service]
Environment=STREAMRIP_TRUSTED_HOSTS=streamrip.example.com
```

```console
$ sudo systemctl daemon-reload
$ sudo systemctl restart streamrip-navidrome.service
```

Read it back with `systemctl show streamrip-navidrome.service -p Environment`.
Removing the drop-in and restarting restores the loopback-only behaviour.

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
release is a merge, not a rewrite. Merge the **tagged release**, not `dev`'s
tip: between releases `dev` carries commits upstream has not published, and a
version that names a release must be that release. Check what is unreleased
before choosing:

```console
# 1. fetch, and see which release is newest and what dev has past it
$ git fetch upstream --tags
$ git tag --list 'v2.8.*' --sort=-v:refname | head -3
$ git log --oneline "v2.8.6^{}..upstream/dev"          # unreleased: keep it out

# 2. keep the upstream-tracking branch clean, then merge the release
$ git checkout dev && git merge --ff-only upstream/dev
$ git checkout navidrome
$ git checkout -b sync/2.8.6
$ git merge --no-ff "v2.8.6^{}"                        # the release commit, not dev
```

Two files needed a downstream change that a plain conflict resolution does not
show, because they merged cleanly:

- `client/riptool.py` builds the URL it fetches the direct backend's Go program
  from. Upstream used `__version__`, which here is `2.8.6+navidrome.1` and names
  no tag: it must name `UPSTREAM_VERSION`. `tests/test_navidrome_upstream_compat.py`
  holds that down.
- `tests/test_no_duplication.py` is a new upstream guard. This fork's three
  document stores (reports, plans, execution records) share one read/write shape
  on purpose; they are named in its `ALLOWED` list, with the reason.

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
