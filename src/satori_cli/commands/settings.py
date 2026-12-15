import math
import time
import webbrowser
from typing import Any

import rich_click as click
from httpx2 import HTTPStatusError, TransportError
from rich.table import Table

from ..api import client
from ..utils import options as opts
from ..utils.console import stderr, stdout
from ..utils.format import is_json_output

NOTIFY_KEYS = (
    "default",
    "email",
    "slack_workspace",
    "slack_channel",
    "discord",
    "telegram",
)
NOTIFY_DEFAULTS = frozenset({"slack", "email", "discord", "telegram"})
AI_PROVIDERS = ("anthropic", "openai", "openrouter")
AI_CREDENTIAL_KEYS = tuple(f"ai.{p}" for p in AI_PROVIDERS)
PLAYBOOKS_KEYS = ("ai.playbooks.provider", "ai.playbooks.budget")
PLAYBOOKS_BUDGET_MAX = 1000
FIX_PRS_VALUES = ("true", "false")
SETTINGS_KEYS = (
    "name",
    "github",
    "ai.provider",
    "ai.model_id",
    *AI_CREDENTIAL_KEYS,
    *PLAYBOOKS_KEYS,
    *NOTIFY_KEYS,
    "fix_prs",
)
NOT_SET = "(not set)"
CONFIGURED = "configured"

OPENROUTER_KEYS_URL = "https://openrouter.ai/settings/keys"
CONNECT_PROVIDERS = ("openrouter",)
CONNECT_POLL_INTERVAL_S = 3
CONNECT_TIMEOUT_S = 300
# warn when less than this share of the OpenRouter key's cap is left
OPENROUTER_LOW_REMAINING = 0.10


def _display(value: str | None) -> str:
    return value if value else NOT_SET


def _secret_status(configured: bool) -> str:
    return CONFIGURED if configured else NOT_SET


def _fetch_settings() -> dict[str, Any]:
    return client.get("/settings").json()


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _patch(body: dict[str, Any]) -> None:
    """PATCH /settings, turning a 4xx into the API's own explanation."""
    try:
        client.patch("/settings", json=body)
    except HTTPStatusError as e:
        if not 400 <= e.response.status_code < 500:
            raise
        try:
            detail = _as_dict(e.response.json()).get("detail")
        except ValueError:  # not JSON
            detail = None
        raise click.ClickException(
            str(detail) if detail else e.response.text or str(e)
        ) from e


def _openrouter(settings: dict[str, Any]) -> dict[str, Any] | None:
    value = _as_dict(settings.get("ai")).get("openrouter")
    return value if isinstance(value, dict) else None


def _usd(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return NOT_SET
    return f"${value:,.2f}"


def _openrouter_status(settings: dict[str, Any]) -> str:
    ai = _as_dict(settings.get("ai"))
    connection = _openrouter(settings)
    if connection is None:
        if "openrouter" not in ai:
            # an API that predates OAuth reports the key among the credentials
            credentials = _as_dict(ai.get("credentials"))
            return _secret_status(
                bool(_as_dict(credentials.get("openrouter")).get("configured"))
            )
        return NOT_SET
    state = connection.get("state") or "unknown"
    source = connection.get("source")
    return f"connected ({source}, {state})" if source else f"connected ({state})"


def _openrouter_rows(connection: dict[str, Any]) -> list[tuple[str, str]]:
    limit = connection.get("limit")
    return [
        ("ai.openrouter.source", _display(connection.get("source"))),
        ("ai.openrouter.state", _display(connection.get("state"))),
        ("ai.openrouter.label", _display(connection.get("label"))),
        ("ai.openrouter.cap", _usd(limit) if limit is not None else "no cap"),
        ("ai.openrouter.used", _usd(connection.get("usage"))),
        (
            "ai.openrouter.remaining",
            _usd(connection.get("limit_remaining")) if limit is not None else "no cap",
        ),
        ("ai.openrouter.connected_at", _display(connection.get("connected_at"))),
        ("ai.openrouter.expires_at", connection.get("expires_at") or "never"),
    ]


def _openrouter_warning(connection: dict[str, Any]) -> str | None:
    if connection.get("state") == "rejected":
        return (
            "OpenRouter rejects the connected key (revoked or expired): reconnect with "
            "`satori settings connect openrouter`"
        )
    limit = connection.get("limit")
    remaining = connection.get("limit_remaining")
    if (
        isinstance(limit, (int, float))
        and isinstance(remaining, (int, float))
        and limit > 0
        and remaining < limit * OPENROUTER_LOW_REMAINING
    ):
        return (
            f"OpenRouter key almost spent: {_usd(remaining)} left of its {_usd(limit)} "
            "cap; raise it at " + OPENROUTER_KEYS_URL
        )
    return None


def _playbooks(settings: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(_as_dict(settings.get("ai")).get("playbooks"))


def _budget_display(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return NOT_SET
    return f"{_usd(value)} per execution"


def _parse_budget(value: str) -> float | int:
    try:
        budget = float(value)
    except ValueError:
        budget = math.nan
    if not math.isfinite(budget) or not 0 < budget <= PLAYBOOKS_BUDGET_MAX:
        stderr.print(
            f"Invalid ai.playbooks.budget: {value!r} (a number of USD per execution, "
            f"more than 0 and at most {PLAYBOOKS_BUDGET_MAX})"
        )
        raise SystemExit(1)
    return int(budget) if budget.is_integer() else budget


def _print_section(title: str, rows: list[tuple[str, str]]) -> None:
    table = Table(title=title, show_header=True, header_style="bold")
    table.add_column("Key")
    table.add_column("Value")
    for key, value in rows:
        table.add_row(key, value)
    stdout.print(table)


def _fix_prs(settings: dict[str, Any]) -> str:
    automation = _as_dict(settings.get("automation"))
    return "true" if automation.get("automatically_open_fix_prs") else "false"


def _print_all(settings: dict[str, Any]) -> None:
    profile = _as_dict(settings.get("profile"))
    _print_section("profile", [("name", _display(profile.get("name")))])

    github = _as_dict(settings.get("github"))
    token = _as_dict(github.get("token"))
    _print_section(
        "github",
        [("github", _secret_status(bool(token.get("configured"))))],
    )

    ai = _as_dict(settings.get("ai"))
    credentials = _as_dict(ai.get("credentials"))
    ai_rows: list[tuple[str, str]] = [
        ("ai.provider", _display(ai.get("provider"))),
        ("ai.model_id", _display(ai.get("model_id"))),
    ]
    for provider in AI_PROVIDERS:
        if provider == "openrouter":
            ai_rows.append(("ai.openrouter", _openrouter_status(settings)))
            continue
        configured = bool(_as_dict(credentials.get(provider)).get("configured"))
        ai_rows.append((f"ai.{provider}", _secret_status(configured)))
    connection = _openrouter(settings)
    if connection is not None:
        ai_rows.extend(_openrouter_rows(connection))
    playbooks = _playbooks(settings)
    ai_rows.extend(
        [
            ("ai.playbooks.provider", _display(playbooks.get("provider"))),
            ("ai.playbooks.budget", _budget_display(playbooks.get("budget"))),
        ]
    )
    _print_section("ai", ai_rows)
    if connection is not None and (warning := _openrouter_warning(connection)):
        stderr.print(f"[yellow]WARNING:[/] {warning}")

    notify = _as_dict(settings.get("notify"))
    _print_section(
        "notify",
        [(key, _display(notify.get(key))) for key in NOTIFY_KEYS],
    )

    _print_section("automation", [("fix_prs", _fix_prs(settings))])


def _get_value(settings: dict[str, Any], key: str) -> str:
    if key == "name":
        return _display(_as_dict(settings.get("profile")).get("name"))

    if key == "fix_prs":
        return _fix_prs(settings)

    if key == "github":
        token = _as_dict(_as_dict(settings.get("github")).get("token"))
        return _secret_status(bool(token.get("configured")))

    if key == "ai.provider":
        return _display(_as_dict(settings.get("ai")).get("provider"))

    if key == "ai.model_id":
        return _display(_as_dict(settings.get("ai")).get("model_id"))

    if key == "ai.openrouter":
        return _openrouter_status(settings)

    if key == "ai.playbooks.budget":
        budget = _playbooks(settings).get("budget")
        return NOT_SET if budget is None else str(budget)

    if key in PLAYBOOKS_KEYS:
        return _display(_playbooks(settings).get(key.removeprefix("ai.playbooks.")))

    if key in AI_CREDENTIAL_KEYS:
        provider = key.removeprefix("ai.")
        credentials = _as_dict(_as_dict(settings.get("ai")).get("credentials"))
        return _secret_status(
            bool(_as_dict(credentials.get(provider)).get("configured"))
        )

    notify = _as_dict(settings.get("notify"))
    return _display(notify.get(key))


def _resolve_model_id(ai: dict[str, Any], provider: str) -> str:
    models = _as_dict(ai.get("models")).get(provider) or []
    if not isinstance(models, list) or not models:
        raise click.ClickException(f"No models available for provider {provider!r}")
    current = ai.get("model_id")
    if isinstance(current, str) and current in models:
        return current
    return models[0]


def _clear_key(key: str) -> None:
    if key == "name":
        _patch({"profile": {"name": None}})
    elif key == "fix_prs":
        _patch({"automation": {"automatically_open_fix_prs": False}})
    elif key == "github":
        _patch({"github": {"token": None}})
    elif key == "ai.provider":
        _patch({"ai": {"provider": None}})
    elif key == "ai.model_id":
        stderr.print("Cannot clear ai.model_id alone; use: settings ai.provider --clear")
        raise SystemExit(1)
    elif key in PLAYBOOKS_KEYS:
        _patch({"ai": {"playbooks": {key.removeprefix("ai.playbooks."): None}}})
    elif key in AI_CREDENTIAL_KEYS:
        provider = key.removeprefix("ai.")
        _patch({"ai": {"credentials": {provider: None}}})
        if provider == "openrouter":
            stdout.print(
                "OpenRouter disconnected. Satori no longer uses the key; to revoke it "
                f"on OpenRouter too, delete it at {OPENROUTER_KEYS_URL}"
            )
            return
    else:
        _patch({"notify": {key: None}})
    stdout.print(f"{key} cleared")


def _set_key(key: str, value: str) -> None:
    if key == "name":
        _patch({"profile": {"name": value}})
    elif key == "fix_prs":
        if value.lower() not in FIX_PRS_VALUES:
            stderr.print(
                f"Invalid fix_prs: {value!r} (use {' | '.join(FIX_PRS_VALUES)})"
            )
            raise SystemExit(1)
        _patch({"automation": {"automatically_open_fix_prs": value.lower() == "true"}})
    elif key == "github":
        _patch({"github": {"token": value}})
    elif key == "ai.provider":
        if value not in AI_PROVIDERS:
            stderr.print(
                f"Invalid ai.provider: {value!r} "
                f"(use {' | '.join(AI_PROVIDERS)})"
            )
            raise SystemExit(1)
        settings = _fetch_settings()
        ai = _as_dict(settings.get("ai"))
        model_id = _resolve_model_id(ai, value)
        _patch({"ai": {"provider": value, "model_id": model_id}})
    elif key == "ai.model_id":
        settings = _fetch_settings()
        ai = _as_dict(settings.get("ai"))
        provider = ai.get("provider")
        if not provider:
            stderr.print("Select an AI provider first: settings ai.provider PROVIDER")
            raise SystemExit(1)
        _patch({"ai": {"provider": provider, "model_id": value}})
    elif key == "ai.playbooks.budget":
        _patch({"ai": {"playbooks": {"budget": _parse_budget(value)}}})
    elif key in PLAYBOOKS_KEYS:
        _patch({"ai": {"playbooks": {key.removeprefix("ai.playbooks."): value}}})
    elif key in AI_CREDENTIAL_KEYS:
        provider = key.removeprefix("ai.")
        _patch({"ai": {"credentials": {provider: value}}})
    else:
        if key == "default" and value not in NOTIFY_DEFAULTS:
            stderr.print(
                f"Invalid default: {value!r} "
                f"(use {' | '.join(sorted(NOTIFY_DEFAULTS))})"
            )
            raise SystemExit(1)
        _patch({"notify": {key: value}})
    stdout.print(f"{key} updated")


def _show(key: str | None) -> None:
    settings = _fetch_settings()
    if key is None:
        if is_json_output():
            stdout.print_json(data=settings)
        else:
            _print_all(settings)
        return
    current = _get_value(settings, key)
    if is_json_output():
        stdout.print_json(data={key: current})
    else:
        stdout.print(current)


def _require_value(key: str, value: str) -> None:
    if value == "":
        stderr.print(f"'{key}' value must not be empty; use --clear to remove it")
        raise SystemExit(1)


class SettingsGroup(click.Group):
    """`settings connect|set|clear ...` are subcommands; anything else is the
    `settings KEY [VALUE] [--clear]` form, handled by the hidden `key` command."""

    def resolve_command(self, ctx, args):
        if args and args[0] not in self.commands and not args[0].startswith("-"):
            return "key", self.commands["key"], args
        return super().resolve_command(ctx, args)

    def list_commands(self, ctx):
        return [name for name in super().list_commands(ctx) if name != "key"]


KEY_ARGUMENT = click.argument(
    "key", type=click.Choice(SETTINGS_KEYS, case_sensitive=False)
)


@click.group("settings", cls=SettingsGroup, invoke_without_command=True)
@opts.json_opt
@click.pass_context
def settings(ctx, **kwargs):
    """List, get, or set personal settings (name, github, AI, notification
    defaults, and fix_prs: open a pull request for each fix without asking).

    \b
    settings                      list every setting
    settings KEY                  show one setting
    settings KEY VALUE            set it (same as: settings set KEY VALUE)
    settings KEY --clear          clear it (same as: settings clear KEY)
    settings connect openrouter   connect OpenRouter through its consent page

    \b
    AI keys: ai.provider, ai.model_id, ai.anthropic, ai.openai and
    ai.openrouter (API keys; OpenRouter also connects with
    `settings connect openrouter`, clearing it disconnects), and the defaults for official playbooks that call an LLM
    through Satori: ai.playbooks.provider (the one OpenRouter provider to use)
    and ai.playbooks.budget (max USD per execution, more than 0 and at most
    1000, default 10; clearing resets it). Those playbooks pick their own
    model, or take the job's MODEL parameter.
    """
    if ctx.invoked_subcommand is None:
        _show(None)


@settings.command("key", hidden=True)
@KEY_ARGUMENT
@click.argument("value", required=False)
@click.option(
    "--clear",
    "clear_value",
    is_flag=True,
    help="Clear the setting (send null to the API)",
)
@opts.json_opt
def settings_key(
    key: str, value: str | None = None, clear_value: bool = False, **kwargs
):
    key = key.lower()

    if clear_value:
        if value is not None:
            raise click.UsageError("Cannot combine VALUE with --clear")
        _clear_key(key)
        return

    if value is None:
        _show(key)
        return

    _require_value(key, value)
    _set_key(key, value)


@settings.command("set")
@KEY_ARGUMENT
@click.argument("value")
def settings_set(key: str, value: str):
    """Set KEY to VALUE (`settings KEY VALUE` does the same)."""
    key = key.lower()
    _require_value(key, value)
    _set_key(key, value)


@settings.command("clear")
@KEY_ARGUMENT
def settings_clear(key: str):
    """Clear KEY (`settings KEY --clear` does the same)."""
    _clear_key(key.lower())


def _connected(
    connection: dict[str, Any] | None, before: dict[str, Any] | None
) -> bool:
    """Whether the connection differs from the one there was before connecting: a
    new connected_at, or now active when it was not."""
    if connection is None:
        return False
    if before is None:
        return True
    if connection.get("connected_at") != before.get("connected_at"):
        return True
    return connection.get("state") == "active" and before.get("state") != "active"


def _connect_summary(connection: dict[str, Any]) -> str:
    limit = connection.get("limit")
    cap = _usd(limit) if limit is not None else "no cap"
    return (
        f"OpenRouter connected ({connection.get('state') or 'unknown'}): "
        f"cap {cap}, used {_usd(connection.get('usage'))}"
    )


@settings.command("connect")
@click.argument("provider", type=click.Choice(CONNECT_PROVIDERS, case_sensitive=False))
@click.option(
    "--no-browser",
    is_flag=True,
    help="Only print the consent URL, do not open it",
)
@opts.json_opt
def settings_connect(provider: str, no_browser: bool, **kwargs):
    """Connect OpenRouter with OAuth: open its consent page, then wait for the
    dashboard to finish the connection.

    After you approve, OpenRouter sends the browser to the Satori dashboard, which
    stores the key; this command only waits for it to show up (up to 5 minutes).
    """
    before = _openrouter(_fetch_settings())
    url = client.post("/settings/ai/openrouter/authorize").json()["url"]
    stderr.print("Approve Satori on OpenRouter's consent page:")
    stderr.print(url, soft_wrap=True, highlight=False)
    if not no_browser:
        webbrowser.open(url)

    deadline = time.monotonic() + CONNECT_TIMEOUT_S
    pending = (
        "The dashboard finishes the connection once you approve in the browser; "
        "check it with `satori settings ai.openrouter`"
    )
    try:
        with stderr.status("Waiting for the connection..."):
            while True:
                time.sleep(CONNECT_POLL_INTERVAL_S)
                try:
                    connection = _openrouter(_fetch_settings())
                except TransportError:
                    connection = None
                if _connected(connection, before):
                    break
                if time.monotonic() >= deadline:
                    stderr.print(
                        f"Timed out after {CONNECT_TIMEOUT_S // 60} minutes "
                        f"waiting for OpenRouter. {pending}"
                    )
                    raise SystemExit(1)
    except KeyboardInterrupt:
        stderr.print(f"Stopped waiting. {pending}")
        raise SystemExit(130) from None

    assert connection is not None
    if is_json_output():
        stdout.print_json(data=connection)
    else:
        stdout.print(_connect_summary(connection))
    if warning := _openrouter_warning(connection):
        stderr.print(f"[yellow]WARNING:[/] {warning}")
