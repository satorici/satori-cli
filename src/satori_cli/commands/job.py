from typing import Optional

import rich_click as click

from ..api import client
from ..utils import options as opts
from ..utils.console import stdout
from ..utils.format import is_json_output
from ..utils.misc import list_jobs
from ..utils.wrappers import ExecutionListWrapper, JobWrapper
from ..utils.public_id import JOB_ID
from .stop import stop_run


class JobCommand(click.Command):
    """`job stop ID` is `job ID stop`, the order that `scan` has."""

    def parse_args(self, ctx, args):
        if args[:1] == ["stop"]:
            args = [*args[1:2], "stop", *args[2:]]
        return super().parse_args(ctx, args)


@click.command("jobs")
@click.option("--public", "visibility", flag_value="PUBLIC")
@opts.json_opt
@opts.pagination_opts
def jobs(page: int, quantity: int, visibility: Optional[str], **kwargs):
    return list_jobs(page, quantity, None, visibility)


@click.command(cls=JobCommand)
@click.argument("job-id", type=JOB_ID)
@click.argument("action", type=click.Choice(["stop"]), required=False)
@opts.json_opt
def job(job_id: str, action: Optional[str], **kwargs):
    """Show the job JOB_ID, or stop it with: job JOB_ID stop"""
    if action == "stop":
        return stop_run(job_id)
    res = client.get(f"/jobs/{job_id}")
    if is_json_output():
        executions = client.get(
            "/executions", params={"job_id": job_id, "quantity": 5}
        ).json()["items"]
        stdout.print_json(data={**res.json(), "executions": executions})
        return
    stdout.print(JobWrapper(res.json()))
    res = client.get("/executions", params={"job_id": job_id, "quantity": 5})
    stdout.print("[b]Last 5 executions[/b]")
    stdout.print(ExecutionListWrapper(res.json()["items"]))
