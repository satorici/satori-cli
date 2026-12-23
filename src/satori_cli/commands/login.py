import re
import secrets
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode

import rich_click as click
from httpx2 import HTTPStatusError, TimeoutException, TransportError
from yaml import YAMLError

from ..api import client
from ..config import config
from ..constants import CLI_AUTHORIZE_URL
from ..utils.console import stderr
from ..utils.options import profile_opt
from .config import _read_secret, _stdin_is_tty

CHECK_TIMEOUT_S = 30
APPROVAL_TIMEOUT_S = 5 * 60
CONNECTION_TIMEOUT_S = 10
MAX_CALLBACK_BYTES = 4096
MAX_DRAINED_BYTES = 65536
MAX_TOKEN_NAME = 100
TOKEN_REGEX = re.compile(r"sat_[0-9A-Za-z]{49}")

# What the commands call. No scope manages tokens: that stays in the dashboard.
TOKEN_SCOPES = [
    f"{resource}:{access}"
    for resource in (
        "jobs",
        "executions",
        "findings",
        "advisories",
        "repos",
        "ssh",
        "settings",
        "organizations",
    )
    for access in ("read", "write")
]


def _say(message: str) -> None:
    stderr.print(message, markup=False, highlight=False, soft_wrap=True)


def _save_token(token: str) -> bool:
    """Check the token against the API and save it in the active profile"""
    try:
        # auth=None: neither the saved token nor the saved organization is sent
        settings = client.get(
            "/settings",
            auth=None,
            headers={"Authorization": f"Bearer {token}"},
            timeout=CHECK_TIMEOUT_S,
        ).json()
    except HTTPStatusError as e:
        status = e.response.status_code
        if status == 401:
            _say("Token rejected. Nothing was saved.")
        elif status == 403:
            _say(
                "Token rejected: checking it needs the settings:read scope. "
                "Nothing was saved."
            )
        else:
            _say(
                f"Could not check the token: the API answered HTTP {status}. "
                "Nothing was saved."
            )
        return False
    except TransportError as e:
        kind = "timed out" if isinstance(e, TimeoutException) else "failed to connect"
        _say(f"Could not check the token: the request {kind}. Nothing was saved.")
        return False
    except ValueError:
        # not JSON (or a token that can't go in a header): not Satori's answer
        _say("Could not check the token: unexpected answer. Nothing was saved.")
        return False

    try:
        config.save("token", token, config.profile)
    except (OSError, YAMLError) as e:
        _say(f"Could not write {config.CONFIG_FILE}: {type(e).__name__}")
        return False

    profile = settings.get("profile") or {}
    who = profile.get("name") or profile.get("email")
    _say(f"Logged in{f' as {who}' if who else ''} (profile {config.profile}).")
    if "token" in config._env_config:
        _say("Warning: SATORI_TOKEN is set and overrides the saved token.")
    return True


def _authorize_url(port: int, state: str) -> str:
    query = urlencode(
        {
            "port": port,
            "state": state,
            "name": f"CLI ({socket.gethostname()})"[:MAX_TOKEN_NAME],
            "scopes": ",".join(TOKEN_SCOPES),
        }
    )
    return f"{CLI_AUTHORIZE_URL}?{query}"


def _page(title: str, text: str) -> bytes:
    return (
        '<!doctype html><meta charset="utf-8"><title>Satori</title>'
        '<body style="font-family:system-ui;margin:4rem auto;max-width:28rem">'
        f"<h1>{title}</h1><p>{text}</p>"
    ).encode()


class _CallbackServer(ThreadingHTTPServer):
    """Waits for the dashboard to post `token` and `state` to /callback.

    Only the request carrying our `state` ends the wait, so another page can't hand us its
    token. Threaded: browsers open idle connections that would block a single thread.
    """

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.state = secrets.token_urlsafe(32)
        self.finished = threading.Event()
        self.logged_in = False
        self.accepted = False
        self._lock = threading.Lock()

    def handle_error(self, request, client_address):
        pass  # a dropped connection is not worth a traceback

    def accept(self, body: bytes) -> str | None:
        """The token in BODY, the first time it comes with our state"""
        form = parse_qs(body.decode("ascii", errors="replace"))
        token = form.get("token", [""])[0]
        state = form.get("state", [""])[0]
        if not secrets.compare_digest(state.encode(), self.state.encode()):
            return None
        if not TOKEN_REGEX.fullmatch(token):
            return None
        with self._lock:
            if self.accepted:
                return None
            self.accepted = True
        return token


class _CallbackHandler(BaseHTTPRequestHandler):
    timeout = CONNECTION_TIMEOUT_S

    def log_message(self, format, *args):
        pass

    def _reply(self, status: int, title: str, text: str) -> None:
        body = _page(title, text)
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes | None:
        length = self.headers.get("Content-Length", "")
        if not (length.isascii() and length.isdigit()):
            return None
        # read some of a refused body too, or closing would reset the connection
        body = self.rfile.read(min(int(length), MAX_DRAINED_BYTES))
        return body if int(length) <= MAX_CALLBACK_BYTES else None

    def do_GET(self):
        self._reply(404, "Not found", "Nothing to see here.")

    def do_POST(self):
        server = self.server
        assert isinstance(server, _CallbackServer)
        body = self._read_body()
        host = f"127.0.0.1:{server.server_port}"
        if self.path != "/callback" or self.headers.get("Host") != host:
            return self.do_GET()
        token = server.accept(body) if body is not None else None
        if token is None:
            return self._reply(
                400,
                "Login refused",
                "This request did not come from the login you started.",
            )
        try:
            server.logged_in = _save_token(token)
            if server.logged_in:
                self._reply(
                    200,
                    "Logged in",
                    "The Satori CLI is authorized. You can close this tab.",
                )
            else:
                self._reply(
                    200,
                    "Login failed",
                    "The token could not be saved. See the terminal for details.",
                )
        finally:
            server.finished.set()


def _browser_login() -> bool:
    try:
        server = _CallbackServer()
    except OSError as e:
        _say(
            f"Could not listen for the approval: {e.strerror}. "
            "Try: satori login --paste"
        )
        return False

    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = _authorize_url(server.server_port, server.state)
        _say(f"Approve this login in your browser:\n\n  {url}\n")
        _say("Waiting for the approval...")
        webbrowser.open(url)

        deadline = time.monotonic() + APPROVAL_TIMEOUT_S
        # short waits: Windows can't interrupt a long one with Ctrl+C
        while not server.finished.wait(0.2):
            # a token that is already being checked is not cut off
            if time.monotonic() >= deadline and not server.accepted:
                _say("Timed out waiting for the approval. Nothing was saved.")
                return False
        return server.logged_in
    except KeyboardInterrupt:
        _say("Login canceled.")
        raise SystemExit(130) from None
    finally:
        server.shutdown()
        server.server_close()


@click.command("login")
@click.option(
    "--paste",
    is_flag=True,
    help="Paste a token created in the dashboard instead of opening the browser",
)
@profile_opt
def login(paste: bool, **kwargs):
    """Log in: approve a new API token in the dashboard and save it.

    The dashboard sends the token to this computer, where it is checked and saved in the
    profile. On a machine without a browser use --paste, or pipe the token on stdin.
    """
    if _stdin_is_tty() and not paste:
        logged_in = _browser_login()
    elif token := _read_secret("token", None):
        logged_in = _save_token(token)
    else:
        _say("No token given. Nothing was saved.")
        logged_in = False
    if not logged_in:
        raise SystemExit(1)
