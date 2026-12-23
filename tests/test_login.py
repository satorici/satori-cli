import http.client
import sys
import threading
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import pytest
from click.testing import CliRunner
from yaml import safe_dump, safe_load

from satori_cli import cli
from satori_cli.commands import login as login_cmd
from satori_cli.config import Config, config

TOKEN = "sat_" + "a" * 49


@pytest.fixture
def creds(tmp_path, monkeypatch):
    path = tmp_path / "creds.yml"
    monkeypatch.setattr(Config, "CONFIG_FILE", path)
    monkeypatch.setattr(config, "_config", {})
    monkeypatch.setattr(config, "_env_config", {})
    monkeypatch.setattr(config, "_current_config", {})
    monkeypatch.setattr(config, "profile", "default")
    return path


@pytest.fixture
def api(monkeypatch):
    """Satori's API: records the requests and answers with `api.answer`"""

    class Api:
        def __init__(self):
            self.requests: list[httpx2.Request] = []
            self.answer: httpx2.Response | Exception = httpx2.Response(
                200, json={"profile": {"name": "Ada"}}
            )

    api = Api()

    def handle(request):
        api.requests.append(request)
        if isinstance(api.answer, Exception):
            raise api.answer
        return api.answer

    monkeypatch.setattr(login_cmd.client, "_transport", httpx2.MockTransport(handle))
    monkeypatch.setattr(login_cmd.client, "_mounts", {})
    return api


def _paste(typed=TOKEN):
    return CliRunner().invoke(cli, ["login", "--paste"], input=f"{typed}\n")


def test_checks_the_token_and_saves_it(creds, api):
    result = _paste()

    assert result.exit_code == 0, result.output
    assert [r.url.path for r in api.requests] == ["/settings"]
    assert api.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert safe_load(creds.read_text()) == {"default": {"token": TOKEN}}
    assert "Logged in as Ada (profile default)." in result.output
    assert TOKEN not in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permissions")
def test_only_the_owner_can_read_the_file(creds, api):
    _paste()

    assert creds.stat().st_mode & 0o777 == 0o600


def test_saves_to_the_active_profile_and_keeps_the_others(creds, api, monkeypatch):
    creds.write_text(safe_dump({"default": {"token": "old"}}))
    monkeypatch.setattr(config, "profile", "work")

    assert _paste().exit_code == 0
    assert safe_load(creds.read_text()) == {
        "default": {"token": "old"},
        "work": {"token": TOKEN},
    }


def test_does_not_send_the_saved_token_or_organization(creds, api, monkeypatch):
    monkeypatch.setattr(
        config, "_config", {"default": {"token": "old", "organization": 7}}
    )

    assert _paste().exit_code == 0
    assert api.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert "X-Satori-Organization" not in api.requests[0].headers


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx2.Response(401), "Token rejected"),
        (httpx2.Response(403), "settings:read"),
        (httpx2.Response(500), "HTTP 500"),
        (httpx2.Response(200, text="<html>"), "unexpected answer"),
        (httpx2.ConnectError("no"), "failed to connect"),
        (httpx2.ReadTimeout("no"), "timed out"),
    ],
)
def test_saves_nothing_when_the_check_fails(creds, api, answer, message):
    api.answer = answer

    result = _paste()

    assert result.exit_code == 1
    assert message in result.output
    assert "Nothing was saved" in result.output
    assert not creds.exists()


def test_no_token_given(creds, api):
    result = _paste("")

    assert result.exit_code == 1
    assert api.requests == []
    assert not creds.exists()


def test_warns_when_the_environment_overrides_the_token(creds, api, monkeypatch):
    monkeypatch.setattr(config, "_env_config", {"token": "other"})

    result = _paste()

    assert result.exit_code == 0
    assert "SATORI_TOKEN is set and overrides the saved token" in result.output


class Browser:
    """`satori login` running in a thread, and the browser it opened"""

    def __init__(self, monkeypatch):
        opened = threading.Event()

        def open_(url):
            self.url = url
            opened.set()

        monkeypatch.setattr(login_cmd, "_stdin_is_tty", lambda: True)
        monkeypatch.setattr(login_cmd.webbrowser, "open", open_)
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        assert opened.wait(5)
        self.query = {k: v[0] for k, v in parse_qs(urlsplit(self.url).query).items()}
        self.port = int(self.query["port"])
        self.state = self.query["state"]

    def _run(self):
        self.result = CliRunner().invoke(cli, ["login"])

    def request(self, method="POST", path="/callback", host=None, **fields):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if host:
            headers["Host"] = host
        connection.request(method, path, urlencode(fields), headers)
        response = connection.getresponse()
        return response.status, response.read().decode()

    def wait(self):
        self.thread.join(5)
        assert not self.thread.is_alive()
        return self.result


@pytest.fixture
def start(creds, api, monkeypatch):
    """Starts the login. Called in the test: pytest swaps sys.stderr after the fixtures"""
    return lambda: Browser(monkeypatch)


def test_browser_saves_the_token_the_dashboard_posts(start, creds):
    browser = start()
    assert urlsplit(browser.url).path == "/cli/authorize"
    assert browser.query["name"].startswith("CLI (")
    assert browser.query["scopes"].split(",") == login_cmd.TOKEN_SCOPES
    assert len(browser.state) >= 43

    status, page = browser.request(token=TOKEN, state=browser.state)

    assert status == 200
    assert "Logged in" in page
    result = browser.wait()
    assert result.exit_code == 0, result.output
    assert browser.url in result.output
    assert "Logged in as Ada" in result.output
    assert TOKEN not in result.output
    assert safe_load(creds.read_text()) == {"default": {"token": TOKEN}}


def test_browser_refuses_requests_that_are_not_the_dashboards(start, creds, api):
    browser = start()
    good = {"token": TOKEN, "state": browser.state}

    assert browser.request(token=TOKEN, state="guess")[0] == 400
    assert browser.request(token=TOKEN)[0] == 400
    assert browser.request(token="nope", state=browser.state)[0] == 400
    assert browser.request(**good, padding="x" * 5000)[0] == 400
    assert browser.request(path="/", **good)[0] == 404
    assert browser.request(host="evil.example", **good)[0] == 404
    assert browser.request("GET", f"/callback?{urlencode(good)}")[0] == 404
    assert api.requests == []
    assert not creds.exists()

    # and it is still waiting for the right one
    assert browser.request(**good)[0] == 200
    assert browser.wait().exit_code == 0


def test_an_idle_connection_does_not_block_the_login(start):
    browser = start()
    idle = http.client.HTTPConnection("127.0.0.1", browser.port)
    idle.connect()
    try:
        assert browser.request(token=TOKEN, state=browser.state)[0] == 200
        assert browser.wait().exit_code == 0
    finally:
        idle.close()


def test_browser_shows_that_the_token_was_rejected(start, creds, api):
    browser = start()
    api.answer = httpx2.Response(401)

    _, page = browser.request(token=TOKEN, state=browser.state)

    assert "Login failed" in page
    result = browser.wait()
    assert result.exit_code == 1
    assert "Token rejected" in result.output
    assert not creds.exists()


def test_gives_up_when_nobody_approves(start, creds, monkeypatch):
    monkeypatch.setattr(login_cmd, "APPROVAL_TIMEOUT_S", 0)
    browser = start()

    result = browser.wait()

    assert result.exit_code == 1
    assert "Timed out waiting for the approval" in result.output
    assert not creds.exists()
    with pytest.raises(ConnectionRefusedError):
        browser.request(token=TOKEN, state=browser.state)
