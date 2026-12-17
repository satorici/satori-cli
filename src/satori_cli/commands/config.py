import sys

import rich_click as click
from httpx2 import HTTPStatusError

from ..api import client
from ..config import config
from ..constants import TOKENS_URL
from ..utils.console import stderr, stdout
from ..utils.options import organization_label, profile_opt, resolve_organization

# Secrets are never read back, and their value is best kept out of argv (shell history,
# `ps`): without VALUE, or with `-`, they are read from a no-echo prompt or from stdin.
SECRET_LABELS = {"token": "Token", "pat": "GitHub PAT"}
PROMPT_HELP = {
    "token": (
        "Paste your Satori API token. It won't be shown as you paste it.\n"
        f"Don't have one? Create it at {TOKENS_URL}\n"
    ),
}


def _stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def _read_secret(key: str, value: str | None) -> str:
    if value is not None and value != "-":
        return value
    if value == "-" or not _stdin_is_tty():
        return sys.stdin.read().strip()
    if key in PROMPT_HELP:
        stderr.print(PROMPT_HELP[key])
    return click.prompt(
        SECRET_LABELS[key], hide_input=True, default="", show_default=False
    ).strip()


@click.command("config")
@click.argument("key", required=False)
@click.argument("value", required=False)
@profile_opt
def config_(key: str | None, value: str | None, **kwargs):
    """Show or change the CLI configuration.

    \b
    config                  show it (the token is shown as ***)
    config KEY              show one value
    config KEY VALUE        set it
    config token            set the token from a prompt without echo, or from stdin
                            when piped (also: pbpaste | satori config token -)
    config pat              set the GitHub PAT the same way
    """
    if key is None:
        stdout.print(config)
        return

    if key in SECRET_LABELS:
        value = _read_secret(key, value)

    if key == "organization" and value is None:
        _show_organization(kwargs["profile"])
        return

    if value is None:
        try:
            stdout.print(config.display_dict()[key])
        except KeyError:
            stderr.print(f"'{key}' not found in profile {kwargs['profile']}")
        return

    if key and value == "":
        stderr.print(f"'{key}' value must not be empty")
        sys.exit(1)

    if key == "pat":
        client.patch("/settings", json={"github": {"token": value}})
        stdout.print("Github PAT updated")
        return

    if key == "organization":
        if value.lower() in ("none", "personal"):
            config.save(key, "null", kwargs["profile"])
            stdout.print("Using your own account")
            return
        organization_id = resolve_organization(value)
        # check the membership on your own account, not on the saved organization
        config["organization"] = None
        org = client.get(f"/organizations/{organization_id}").json()
        config.save(key, str(organization_id), kwargs["profile"])
        stdout.print(
            f"Using organization {organization_id} ({organization_label(org)}) by default"
        )
        return

    config.save(key, value, kwargs["profile"])
    stdout.print(f"{key} updated")


def _show_organization(profile: str):
    if not (organization_id := config.get("organization")):
        stdout.print("Using your own account")
        return
    # look it up on your own account, not scoped to the organization itself
    config["organization"] = None
    try:
        org = client.get(f"/organizations/{organization_id}").json()
    except HTTPStatusError:
        stdout.print(organization_id)
        stderr.print(f"Organization {organization_id} not found in profile {profile}")
        return
    stdout.print(f"{organization_id} ({organization_label(org)})")
