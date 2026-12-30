from concurrent.futures import ThreadPoolExecutor

import httpx2
import rich_click as click

from ..api import client
from ..utils import options as opts
from ..utils.console import stdout
from ..utils.format import is_json_output
from ..utils.public_id import JOB_ID

job_id_arg = click.argument("run-id", type=JOB_ID)


@click.group()
def stop():
    pass


@stop.command()
@job_id_arg
@opts.json_opt
def run(run_id: str, **kwargs):
    """Stop the run RUN_ID. Of a local run, which Ctrl-C stops, only the wait for its results ends."""
    try:
        client.patch(f"/jobs/runs/{run_id}", json={"status": "CANCELED"})
    except httpx2.HTTPStatusError as e:
        if e.response.status_code != 404:
            raise
        client.patch(f"/jobs/locals/{run_id}", json={"status": "CANCELED"})
    if is_json_output():
        stdout.print_json(data={"id": run_id, "status": "CANCELED"})
    else:
        stdout.print("Run stopped")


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
