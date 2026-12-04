"""scripts/run-dev.sh: a development run cannot be a production one.

The launcher is shell, so these tests run it as a subprocess. Every check that
must refuse happens before the interpreter is started, which is why they pass
without a development environment: a refusal is the whole point.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
LAUNCHER = REPO / "scripts" / "run-dev.sh"


def run(args=(), *, env=None, home=None, cwd=None) -> subprocess.CompletedProcess:
    """The launcher, with its own environment: nothing of this session's leaks in."""
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": str(home) if home else os.environ["HOME"],
    }
    environment.update(env or {})
    return subprocess.run(
        ["bash", str(LAUNCHER), *args],
        capture_output=True,
        text=True,
        env=environment,
        cwd=str(cwd) if cwd else None,
        timeout=60,
        check=False,
    )


def test_the_launcher_is_executable_and_parses():
    assert LAUNCHER.is_file()
    assert os.access(LAUNCHER, os.X_OK)
    assert subprocess.run(["bash", "-n", str(LAUNCHER)], check=False).returncode == 0


@pytest.mark.parametrize(
    "target",
    [
        ".config/streamrip-navidrome",
        ".config/streamrip",
    ],
)
def test_a_production_configuration_directory_is_refused(target, tmp_path):
    home = tmp_path / "home"
    (home / target).mkdir(parents=True)

    result = run(
        ["config", "path"],
        env={"STREAMRIP_DEV_CONFIG_DIR": str(home / target)},
        home=home,
    )

    assert result.returncode == 1
    assert "production configuration directory" in result.stderr
    assert result.stdout == ""


def test_a_trailing_separator_does_not_hide_a_production_directory(tmp_path):
    home = tmp_path / "home"
    prod = home / ".config" / "streamrip-navidrome"
    prod.mkdir(parents=True)

    result = run(
        ["config", "path"], env={"STREAMRIP_DEV_CONFIG_DIR": f"{prod}/"}, home=home
    )

    assert result.returncode == 1
    assert "production configuration directory" in result.stderr


def test_a_relative_path_that_climbs_into_production_is_refused(tmp_path):
    home = tmp_path / "home"
    (home / ".config" / "streamrip").mkdir(parents=True)
    (home / ".config" / "streamrip-navidrome").mkdir(parents=True)

    # A relative directory resolves against the working directory, as any
    # path does: ".." must not be a way around the production check.
    result = run(
        ["config", "path"],
        env={"STREAMRIP_DEV_CONFIG_DIR": ".config/streamrip/../streamrip-navidrome"},
        home=home,
        cwd=home,
    )

    assert result.returncode == 1
    assert "production configuration directory" in result.stderr


def test_a_symlink_into_production_is_refused(tmp_path):
    home = tmp_path / "home"
    prod = home / ".config" / "streamrip-navidrome"
    prod.mkdir(parents=True)
    link = tmp_path / "dev-link"
    link.symlink_to(prod)

    result = run(
        ["config", "path"], env={"STREAMRIP_DEV_CONFIG_DIR": str(link)}, home=home
    )

    assert result.returncode == 1
    assert "production configuration directory" in result.stderr


def test_another_installation_can_be_protected_by_name(tmp_path):
    """A machine may keep a real installation anywhere; the launcher refuses it."""
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    elsewhere = tmp_path / "second-install"
    elsewhere.mkdir()
    (elsewhere / "config.toml").write_text("[downloads]\n")

    result = run(
        ["config", "path"],
        env={
            "STREAMRIP_DEV_CONFIG_DIR": str(elsewhere),
            "STREAMRIP_PROTECTED_DIRS": str(elsewhere),
        },
        home=home,
    )

    assert result.returncode == 1
    assert "production configuration directory" in result.stderr


def test_a_protected_directory_behind_a_link_is_refused_too(tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    real = tmp_path / "second-install"
    real.mkdir()
    (real / "config.toml").write_text("[downloads]\n")
    link = tmp_path / "second-link"
    link.symlink_to(real)

    result = run(
        ["config", "path"],
        env={
            "STREAMRIP_DEV_CONFIG_DIR": str(link),
            "STREAMRIP_PROTECTED_DIRS": f"{real}:{tmp_path / 'unused'}",
        },
        home=home,
    )

    assert result.returncode == 1
    assert "production configuration directory" in result.stderr


def test_a_config_path_argument_is_refused(tmp_path):
    home = tmp_path / "home"
    dev = home / ".config" / "streamrip-navidrome-dev"
    dev.mkdir(parents=True)
    (dev / "config.toml").write_text("[downloads]\n")

    for argument in (
        f"--config-path={dev}/config.toml",
        str(home / ".config" / "streamrip-navidrome" / "config.toml"),
    ):
        result = run(["--config-path", argument, "config", "path"], home=home)

        assert result.returncode == 1
        assert "--config-path is set by this launcher" in result.stderr


def test_a_missing_development_config_says_what_to_create(tmp_path):
    home = tmp_path / "home"
    empty = home / ".config" / "streamrip-navidrome-dev"
    empty.mkdir(parents=True)

    result = run(["config", "path"], home=home)

    assert result.returncode == 1
    assert "no development config at" in result.stderr
    assert "docs/navidrome.md" in result.stderr


def test_a_missing_environment_says_what_to_run(tmp_path):
    """A copy of the launcher in a repository without .venv."""
    home = tmp_path / "home"
    fake = tmp_path / "repo"
    (fake / "scripts").mkdir(parents=True)
    shutil.copy2(LAUNCHER, fake / "scripts" / "run-dev.sh")
    dev = home / ".config" / "streamrip-navidrome-dev"
    dev.mkdir(parents=True)
    (dev / "config.toml").write_text("[downloads]\n")

    result = subprocess.run(
        ["bash", str(fake / "scripts" / "run-dev.sh"), "config", "path"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
        timeout=60,
        check=False,
    )

    assert result.returncode == 1
    assert "no development environment" in result.stderr
    assert "uv sync --locked --python 3.15" in result.stderr


def recorded(tmp_path, args) -> subprocess.CompletedProcess:
    """The launcher in a fake repository, with a python that says what it got."""
    home = tmp_path / "home"
    dev = home / ".config" / "streamrip-navidrome-dev"
    dev.mkdir(parents=True)
    (dev / "config.toml").write_text("[downloads]\n")
    fake = tmp_path / "repo"
    (fake / "scripts").mkdir(parents=True)
    shutil.copy2(LAUNCHER, fake / "scripts" / "run-dev.sh")
    (fake / ".venv" / "bin").mkdir(parents=True)
    recorder = fake / ".venv" / "bin" / "python"
    recorder.write_text(
        "#!/bin/sh\n"
        'echo "XDG_CONFIG_HOME=$XDG_CONFIG_HOME"\n'
        'echo "NO_UPDATE=$STREAMRIP_NO_UPDATE_CHECK"\n'
        'echo "ARGS=$*"\n'
    )
    recorder.chmod(0o755)
    return subprocess.run(
        ["bash", str(fake / "scripts" / "run-dev.sh"), *args],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
        timeout=60,
        check=False,
    )


def test_the_web_page_gets_a_port_of_its_own(tmp_path):
    """8888 is what the production installation serves: development uses 8899."""
    result = recorded(tmp_path, ["web", "--no-browser"])

    assert result.returncode == 0, result.stderr
    assert "web --port 8899 --no-browser" in result.stdout


def test_a_port_that_was_asked_for_is_kept(tmp_path):
    result = recorded(tmp_path, ["web", "--port", "9123"])

    assert "web --port 9123" in result.stdout
    assert "8899" not in result.stdout


def test_the_launcher_sets_the_isolation_it_documents(tmp_path):
    """The variables, without starting streamrip: the exec is what fails here."""
    home = tmp_path / "home"
    dev = home / ".config" / "streamrip-navidrome-dev"
    dev.mkdir(parents=True)
    (dev / "config.toml").write_text("[downloads]\n")
    fake = tmp_path / "repo"
    (fake / "scripts").mkdir(parents=True)
    shutil.copy2(LAUNCHER, fake / "scripts" / "run-dev.sh")
    # A .venv/bin/python that reports what it was given, instead of streamrip.
    (fake / ".venv" / "bin").mkdir(parents=True)
    recorder = fake / ".venv" / "bin" / "python"
    recorder.write_text(
        "#!/bin/sh\n"
        'echo "XDG_CONFIG_HOME=$XDG_CONFIG_HOME"\n'
        'echo "NO_UPDATE=$STREAMRIP_NO_UPDATE_CHECK"\n'
        'echo "ARGS=$*"\n'
    )
    recorder.chmod(0o755)

    result = subprocess.run(
        [
            "bash",
            str(fake / "scripts" / "run-dev.sh"),
            "--verbose",
            "navidrome",
            "check",
        ],
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert f"XDG_CONFIG_HOME={dev}/xdg" in result.stdout
    assert "NO_UPDATE=1" in result.stdout
    assert f"--config-path {dev}/config.toml --verbose navidrome check" in result.stdout
