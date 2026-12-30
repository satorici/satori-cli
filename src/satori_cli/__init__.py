import json
import time
from contextlib import suppress
from datetime import datetime
from importlib.metadata import distribution, version
from typing import Optional

import rich_click as click
from httpx2 import HTTPStatusError, TimeoutException, TransportError

from .commands.advisory import advisories, advisory
from .commands.config import config_
from .commands.execution import execution
from .commands.issue import issue, issues
from .commands.job import job, jobs
from .commands.local import local
from .commands.login import login
from .commands.monitor import list_monitors, monitor
from .commands.organization import organization, organizations
from .commands.output import output
from .commands.parameters import parameters
from .commands.playbook import playbook, playbooks
from .commands.repo import repos
from .commands.report import report, reports
from .commands.run import run
from .commands.scan import list_scans, scan
from .commands.search import search
from .commands.secrets import secrets
from .commands.settings import settings
from .commands.shards import shards
from .commands.shell import shell
from .commands.stop import stop
from .commands.update import update
from .commands.upload import upload
from .commands.webhook import webhook
from .commands.whoami import whoami
from .exceptions import SatoriError
from .utils import options as opts
from .utils.console import stderr
from .utils.misc import list_jobs

PACKAGE_NAME = "satori-ci"
VERSION = version(PACKAGE_NAME)


def _get_installed_commit() -> str | None:
    with suppress(Exception):
        dist = distribution(PACKAGE_NAME)

        if text := dist.read_text("direct_url.json"):
            data = json.loads(text)
            return data.get("vcs_info", {}).get("commit_id")
    return None


@click.group(invoke_without_command=True)
@click.option("--public", "visibility", flag_value="PUBLIC")
@opts.debug_opt
@opts.output_format_opts
@opts.pagination_opts
@click.pass_context
def cli(
    ctx,
    page: int,
    quantity: int,
    visibility: Optional[str],
    debug: bool = False,
    **kwargs,
):
    opts.configure_logging(debug)
    if ctx.invoked_subcommand is None:
        list_jobs(page, quantity, None, visibility)


cli.add_command(login)
cli.add_command(config_)
cli.add_command(local)
cli.add_command(run)
cli.add_command(scan)
cli.add_command(list_scans)
cli.add_command(playbooks)
cli.add_command(playbook)
cli.add_command(monitor)
cli.add_command(list_monitors)
cli.add_command(jobs)
cli.add_command(job)
cli.add_command(execution)
cli.add_command(reports)
cli.add_command(report)
cli.add_command(repos)
cli.add_command(issues)
cli.add_command(issue)
cli.add_command(advisories)
cli.add_command(advisory)
cli.add_command(stop)
cli.add_command(search)
cli.add_command(shards)
cli.add_command(update)
cli.add_command(upload)
cli.add_command(output)
cli.add_command(shell)
cli.add_command(whoami)
cli.add_command(settings)
cli.add_command(parameters)
cli.add_command(secrets)
cli.add_command(webhook)
cli.add_command(organizations)
cli.add_command(organization)
opts.add_org_option(cli)


def main():
    now = datetime.fromtimestamp(int(time.time()))
    full_version = VERSION

    if commit_sha := _get_installed_commit():
        full_version += f" {commit_sha[:7]}"

    stderr.print(f"Satori CLI {full_version} - Started on {now}")

    try:
        cli()
        return
    except HTTPStatusError as e:
        try:
            stderr.print_json(e.response.text)
        except ValueError:
            # Not from the API itself: S3 answers in XML, a gateway in HTML
            stderr.print(f"ERROR: {e}", e.response.text[:500], sep="\n", markup=False)
    except TransportError as e:
        # a network timeout / connection failure: a clean message, not a traceback (the name
        # is kept so callers that retry transient errors can still recognise it)
        kind = "timed out" if isinstance(e, TimeoutException) else "failed to connect"
        stderr.print(f"ERROR: request to Satori {kind} ({type(e).__name__})")
    except SatoriError as e:
        stderr.print("ERROR:", e)

    return 1
