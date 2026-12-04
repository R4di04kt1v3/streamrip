"""navidrome.toml: where it is found, what it must say, what it refuses.

The settings sit beside the streamrip config in use, which is what keeps a
development configuration and a production one on different servers.
"""

lazy from pathlib import Path

import pytest

from streamrip.navidrome.config import (
    CONFIG_ENV,
    DEFAULT_TIMEOUT,
    NavidromeConfigError,
    config_path,
    load,
)

PASSWORD = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch):
    """Only the variables a test sets are set."""
    for name in (
        CONFIG_ENV,
        "STREAMRIP_NAVIDROME_PASSWORD",
        "STREAMRIP_NAVIDROME_URL",
        "STREAMRIP_NAVIDROME_USERNAME",
        "ANOTHER_NAVIDROME_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STREAMRIP_NAVIDROME_PASSWORD", PASSWORD)


def write(directory: Path, text: str, name: str = "navidrome.toml") -> Path:
    path = directory / name
    path.write_text(text)
    return path


SETTINGS = """
[navidrome]
url = "http://127.0.0.1:4533"
username = "reader"
"""


def streamrip_config(directory: Path) -> Path:
    """A streamrip config path; the file itself is never opened by this module."""
    return directory / "config.toml"


def test_the_settings_sit_beside_the_streamrip_config(tmp_path):
    assert config_path(streamrip_config(tmp_path)) == tmp_path / "navidrome.toml"


def test_the_environment_can_name_another_file(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere.toml"
    monkeypatch.setenv(CONFIG_ENV, str(elsewhere))
    assert config_path(streamrip_config(tmp_path)) == elsewhere


def test_development_and_production_read_their_own_server(tmp_path):
    """Two configuration directories, two servers: never one for both."""
    dev = tmp_path / "streamrip-dev"
    prod = tmp_path / "streamrip"
    dev.mkdir()
    prod.mkdir()
    write(dev, SETTINGS)  # the development one keeps the port it is given
    write(prod, SETTINGS.replace("4533", "4534"))

    dev_settings = load(streamrip_config(dev))
    prod_settings = load(streamrip_config(prod))
    assert dev_settings.path != prod_settings.path
    assert dev_settings.url.endswith(":4533")
    assert prod_settings.url.endswith(":4534")


def test_a_missing_file_says_where_it_belongs(tmp_path):
    with pytest.raises(NavidromeConfigError) as caught:
        load(streamrip_config(tmp_path))
    message = str(caught.value)
    assert str(tmp_path / "navidrome.toml") in message
    assert CONFIG_ENV in message


def test_a_file_without_the_section_says_which_one(tmp_path):
    write(tmp_path, "[other]\nurl = 'http://127.0.0.1:4533'\n")
    with pytest.raises(NavidromeConfigError, match=r"no \[navidrome\] section"):
        load(streamrip_config(tmp_path))


def test_a_file_that_is_not_toml_says_so(tmp_path):
    write(tmp_path, "this is not TOML at all\n")
    with pytest.raises(NavidromeConfigError, match="not valid TOML"):
        load(streamrip_config(tmp_path))


def test_the_settings_are_read(tmp_path):
    write(tmp_path, SETTINGS)
    settings = load(streamrip_config(tmp_path))

    assert settings.url == "http://127.0.0.1:4533"
    assert settings.username == "reader"
    assert settings.password == PASSWORD
    assert settings.timeout == DEFAULT_TIMEOUT
    assert settings.api_version == "1.16.1"
    assert settings.client == "streamrip"


def test_a_trailing_slash_is_not_part_of_the_address(tmp_path):
    write(tmp_path, SETTINGS.replace("4533", "4533/"))
    assert load(streamrip_config(tmp_path)).url == "http://127.0.0.1:4533"


def test_a_server_under_a_path_keeps_it(tmp_path):
    write(
        tmp_path,
        SETTINGS.replace("http://127.0.0.1:4533", "https://music.example/navidrome/"),
    )
    assert load(streamrip_config(tmp_path)).url == "https://music.example/navidrome"


def test_an_empty_username_is_refused_and_names_the_variable(tmp_path):
    write(tmp_path, SETTINGS.replace('username = "reader"', 'username = ""'))
    with pytest.raises(NavidromeConfigError) as caught:
        load(streamrip_config(tmp_path))
    assert "username" in str(caught.value)
    assert "STREAMRIP_NAVIDROME_USERNAME" in str(caught.value)


def test_the_environment_gives_the_username_too(tmp_path, monkeypatch):
    write(tmp_path, SETTINGS.replace('username = "reader"', 'username = ""'))
    monkeypatch.setenv("STREAMRIP_NAVIDROME_USERNAME", "someone-else")
    assert load(streamrip_config(tmp_path)).username == "someone-else"


def test_the_environment_wins_over_the_file(tmp_path, monkeypatch):
    write(tmp_path, SETTINGS)
    monkeypatch.setenv("STREAMRIP_NAVIDROME_URL", "https://music.example")
    monkeypatch.setenv("STREAMRIP_NAVIDROME_USERNAME", "someone-else")

    settings = load(streamrip_config(tmp_path))
    assert settings.url == "https://music.example"
    assert settings.username == "someone-else"


def test_a_missing_password_names_the_variable_to_set(tmp_path, monkeypatch):
    monkeypatch.delenv("STREAMRIP_NAVIDROME_PASSWORD")
    write(tmp_path, SETTINGS)
    with pytest.raises(NavidromeConfigError) as caught:
        load(streamrip_config(tmp_path))
    assert "STREAMRIP_NAVIDROME_PASSWORD" in str(caught.value)


def test_the_file_names_the_variable_the_password_comes_from(tmp_path, monkeypatch):
    monkeypatch.setenv("ANOTHER_NAVIDROME_PASSWORD", "another-secret")
    write(
        tmp_path,
        SETTINGS + 'password_env = "ANOTHER_NAVIDROME_PASSWORD"\n',
    )
    assert load(streamrip_config(tmp_path)).password == "another-secret"


def test_a_password_in_the_file_is_refused_not_ignored(tmp_path):
    write(tmp_path, SETTINGS + 'password = "in-the-file"\n')
    with pytest.raises(NavidromeConfigError) as caught:
        load(streamrip_config(tmp_path))
    message = str(caught.value)
    assert "environment" in message
    assert "in-the-file" not in message


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("127.0.0.1:4533", "http:// or"),
        ("ftp://127.0.0.1:4533", "http:// or"),
        ("http://", "no host"),
        ("http://reader:secret@127.0.0.1:4533", "credentials"),
        ("http://127.0.0.1:4533/?u=x", "query"),
        ("http://127.0.0.1:4533/#fragment", "query"),
    ],
)
def test_an_address_that_is_not_one_is_refused(tmp_path, url, why):
    write(tmp_path, SETTINGS.replace("http://127.0.0.1:4533", url))
    with pytest.raises(NavidromeConfigError) as caught:
        load(streamrip_config(tmp_path))
    assert why in str(caught.value)


@pytest.mark.parametrize("timeout", ["0", "-1", '"30"', "true"])
def test_a_timeout_that_is_not_a_positive_number_is_refused(tmp_path, timeout):
    write(tmp_path, SETTINGS + f"timeout = {timeout}\n")
    with pytest.raises(NavidromeConfigError, match="timeout"):
        load(streamrip_config(tmp_path))


def test_a_timeout_is_kept_as_given(tmp_path):
    write(tmp_path, SETTINGS + "timeout = 5\n")
    assert load(streamrip_config(tmp_path)).timeout == 5.0


def test_the_password_never_reaches_a_representation(tmp_path):
    write(tmp_path, SETTINGS)
    settings = load(streamrip_config(tmp_path))
    assert PASSWORD not in repr(settings)
    assert PASSWORD not in str(settings)
    assert "reader" in repr(settings)
