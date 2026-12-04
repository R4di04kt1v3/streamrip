"""What the distribution says about itself, and where it keeps its files.

Packaging facts, checked where they can be: the version a wheel carries, the
application directory an installation uses, and the absence of any path that
belongs to one machine.

Everything here is offline: `tomllib` on the checkout's own pyproject, a
subprocess for the module-level constants, and a walk of the package.
"""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import streamrip
from streamrip import config as config_module

ROOT = Path(streamrip.__file__).resolve().parents[1]


def pyproject() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return tomllib.load(handle)


# -- the version a wheel carries -------------------------------------------


def test_the_version_is_upstream_s_plus_this_fork_s_revision():
    """PEP 440: `2.8.4+navidrome.1` sorts after 2.8.4, and says which fork."""
    parts = streamrip.__version__.split("+")

    assert len(parts) == 2
    public, local = parts
    assert public == streamrip.UPSTREAM_VERSION
    assert local == f"{streamrip.FORK}.{streamrip.FORK_REVISION}"
    assert streamrip.FORK == "navidrome"


def test_the_metadata_and_the_code_agree_on_the_version():
    """A wheel whose metadata and `--version` disagree is two facts, not one."""
    declared = pyproject()["project"]["version"]

    assert declared == streamrip.__version__


def test_the_distribution_keeps_upstream_s_name_and_script():
    """pipx installs it beside an existing streamrip with `--suffix=-navidrome`."""
    project = pyproject()["project"]

    assert project["name"] == "streamrip"
    assert project["scripts"] == {"streamrip": "streamrip.rip:rip"}


def test_the_module_namespace_is_upstream_s():
    """Nothing was renamed: `import streamrip` is the package, as before."""
    assert (ROOT / "streamrip" / "__init__.py").is_file()
    assert streamrip.__name__ == "streamrip"


def test_version_is_what_the_command_prints():
    from click.testing import CliRunner

    from streamrip.rip import cli as cli_module

    result = CliRunner().invoke(cli_module.rip, ["--version"])

    assert result.exit_code == 0, result.output
    assert streamrip.__version__ in result.output


# -- where an installation keeps its files ---------------------------------


def test_the_application_directory_is_the_fork_s_own():
    """Never `~/.config/streamrip`: that belongs to the original installation."""
    assert config_module.APP_DIR.name == "streamrip-navidrome"
    assert config_module.DEFAULT_CONFIG_PATH == config_module.APP_DIR / "config.toml"


def a_config(tmp_path):
    """A configuration of this checkout's own, made where a test may write."""
    from streamrip.config import Config, set_user_defaults

    path = tmp_path / "config.toml"
    set_user_defaults(path)
    return Config(path)


def test_every_mutable_file_is_below_the_application_directory(tmp_path):
    session = a_config(tmp_path).session

    assert Path(session.database.downloads_path).parent == config_module.APP_DIR
    assert Path(session.database.failed_downloads_path).parent == config_module.APP_DIR


def test_the_environment_can_put_the_application_directory_elsewhere(tmp_path):
    """A sandbox, a test and a development checkout all need their own."""
    script = (
        "import streamrip.config as c; print(c.APP_DIR); print(c.DEFAULT_CONFIG_PATH)"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "STREAMRIP_APP_DIR": str(tmp_path / "mine")},
        check=True,
    )

    app_dir, config_path = result.stdout.split()
    assert app_dir == str(tmp_path / "mine")
    assert config_path == str(tmp_path / "mine" / "config.toml")


def test_the_web_state_is_below_the_same_directory():
    """`web-secret-key`, `web.json` and `web.log` follow APP_DIR."""
    import streamrip.web

    assert streamrip.web.APP_DIR is config_module.APP_DIR


# -- nothing of one machine ships ------------------------------------------


#: Directories and markers that belong to one development machine rather than to
#: a distribution. Named generically: the guard must not publish the very strings
#: it exists to keep out.
NOT_SHIPPED = ("Projects/Development", "Sandbox/streamrip", "/mnt/WD03")

#: An absolute home path is only acceptable when it is visibly an example.
HOME_PATH = re.compile(r"(?:/home|/Users)/[A-Za-z0-9_.-]+")
#: Home paths that are plainly examples, including the ones a comment uses to
#: show prefix matching ("/home/alice2" is not inside "/home/alice").
ALLOWED_HOMES = {
    "/home/you",
    "/home/user",
    "/Users/you",
    "/path/to",
    "/home/alice",
    "/home/alice2",
}


def test_no_development_path_is_hardcoded_in_the_package():
    offenders: list[str] = []
    for path in sorted((ROOT / "streamrip").rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".html", ".css", ".js"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        where = path.relative_to(ROOT)
        offenders.extend(
            f"{where}: {marker}" for marker in NOT_SHIPPED if marker in text
        )
        offenders.extend(
            f"{where}: {home}"
            for home in set(HOME_PATH.findall(text))
            if home not in ALLOWED_HOMES
        )

    assert offenders == []


def test_the_download_folder_comes_from_the_configuration(tmp_path):
    """No destination is baked in, and none points inside the app directory."""
    folder = Path(a_config(tmp_path).session.downloads.folder).expanduser()

    assert folder.is_absolute()
    assert not folder.is_relative_to(config_module.APP_DIR)
