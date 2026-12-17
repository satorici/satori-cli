import pytest
from click.testing import CliRunner
from yaml import safe_load

from satori_cli.commands import config as config_cmd
from satori_cli.commands.config import config_
from satori_cli.config import Config, config
from satori_cli.constants import TOKENS_URL


@pytest.fixture
def creds(tmp_path, monkeypatch):
    path = tmp_path / "creds.yml"
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(config, "_config", {})
    monkeypatch.setattr(config, "_env_config", {})
    return path


def _saved_token(path):
    return safe_load(path.read_text())["default"]["token"]


def test_token_from_hidden_prompt(creds, monkeypatch):
    monkeypatch.setattr(config_cmd, "_stdin_is_tty", lambda: True)

    result = CliRunner().invoke(config_, ["token"], input="sat_prompted\n")

    assert result.exit_code == 0, result.output
    assert _saved_token(creds) == "sat_prompted"
    assert "sat_prompted" not in result.output
    assert TOKENS_URL in result.output


def test_piped_token_prints_no_help(creds):
    result = CliRunner().invoke(config_, ["token", "-"], input="sat_piped\n")

    assert result.exit_code == 0, result.output
    assert TOKENS_URL not in result.output


@pytest.mark.parametrize("args", [["token", "-"], ["token"]])
def test_token_from_stdin(creds, args):
    result = CliRunner().invoke(config_, args, input="sat_piped\n")

    assert result.exit_code == 0, result.output
    assert _saved_token(creds) == "sat_piped"
    assert "sat_piped" not in result.output


def test_empty_token_is_refused(creds):
    result = CliRunner().invoke(config_, ["token", "-"], input="\n")

    assert result.exit_code == 1
    assert not creds.exists()


def test_token_is_never_printed(creds, monkeypatch):
    config.save("token", "sat_stored")
    monkeypatch.setattr(config_cmd, "_stdin_is_tty", lambda: True)

    result = CliRunner().invoke(config_, [], input="")

    assert result.exit_code == 0, result.output
    assert "sat_stored" not in result.output


def test_other_key_read_alone(creds):
    config.save("host", "https://example.test")

    result = CliRunner().invoke(config_, ["host"])

    assert result.exit_code == 0, result.output
    assert "https://example.test" in result.output


def test_pat_from_hidden_prompt(monkeypatch):
    request = {}
    monkeypatch.setattr(config_cmd, "_stdin_is_tty", lambda: True)
    monkeypatch.setattr(
        config_cmd.client,
        "patch",
        lambda path, json: request.update(path=path, body=json),
    )

    result = CliRunner().invoke(config_, ["pat"], input="ghp_prompted\n")

    assert result.exit_code == 0, result.output
    assert request == {
        "path": "/settings",
        "body": {"github": {"token": "ghp_prompted"}},
    }
    assert "ghp_prompted" not in result.output
