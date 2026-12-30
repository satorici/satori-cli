from concurrent.futures import ThreadPoolExecutor

import rich_click as click

from ..api import client
from ..exceptions import SatoriError
from ..utils import options as opts
from ..utils.console import stdout
from ..utils.format import is_json_output
from ..utils.public_id import JOB_ID

job_id_arg = click.argument("run-id", type=JOB_ID)


#: Where the API stops a job, by its type. A monitor has its own command: stopping one ends its schedule.
STOPPED_AT = {"RUN": "runs", "LOCAL": "locals", "SCAN": "scans"}


class StopGroup(click.Group):
    """`stop ID` is `stop run ID`: the ID says what it is."""

    def parse_args(self, ctx, args):
        if args and not args[0].startswith("-") and args[0] not in self.commands:
            args = ["run", *args]
        return super().parse_args(ctx, args)


@click.group(cls=StopGroup)
def stop():
    """Stop a run or a scan (stop ID), or all runs (stop all)."""


def stop_run(run_id: str) -> None:
    """Stop a run or a scan. Of a local run, which Ctrl-C stops, only the wait for its results ends."""
    kind = client.get(f"/jobs/{run_id}").json()["type"]
    if kind not in STOPPED_AT:
        raise SatoriError(f"{run_id} is a {kind.lower()}: see satori {kind.lower()} --help")
    client.patch(f"/jobs/{STOPPED_AT[kind]}/{run_id}", json={"status": "CANCELED"})
    if is_json_output():
        stdout.print_json(data={"id": run_id, "status": "CANCELED"})
    else:
        stdout.print("Run stopped")


@stop.command()
@job_id_arg
@opts.json_opt
def run(run_id: str, **kwargs):
    """Stop the run or scan RUN_ID: the same as stop RUN_ID."""
    stop_run(run_id)


@stop.command()
@opts.json_opt
def all(**kwargs):
    res = client.get("/jobs", params={"type": "RUN", "quantity": 100})

    last_runs = res.json()

    run_ids = [
        run["id"]
        for run in last_runs["items"]
        if run["status"] in ("QUEUED", "RUNNING")
    ]

    with ThreadPoolExecutor() as executor:
        for run_id in run_ids:
            executor.submit(
                client.patch, f"/jobs/runs/{run_id}", json={"status": "CANCELED"}
            )

    if is_json_output():
        stdout.print_json(data={"ids": run_ids, "status": "CANCELED"})
    else:
        stdout.print("Runs stopped")
