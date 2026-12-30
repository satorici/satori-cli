"""Silent core of a local run: nothing in here may print; callers report progress via callbacks."""

import asyncio
import contextlib
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import IO, Any, Optional

import httpx2
import msgpack

from ..api import client
from ..constants import SATORI_HOME
from ..exceptions import SatoriError
from .execution.runner import (
    OnChunk,
    OnCommandDone,
    OnCommandStart,
    TimedOut,
    process_commands,
)


#: Results that Satori did not take, each named after its job and how it ended
KEPT_RESULTS = SATORI_HOME / "results"
#: Seconds for which the upload form that comes with a job is surely good
FORM_LASTS = 50 * 60
#: Seconds to wait before each attempt to upload
UPLOAD_PAUSES = (0, 5, 30)
#: Seconds between two questions whether somebody has stopped the run
STOP_ASKED_EVERY = 20


@dataclass
class LocalRunResult:
    job: dict
    execution_id: Optional[str]
    report: Optional[dict]
    timed_out: bool


def upload_results(
    job_id: str, results: IO[bytes], status: str, form: Optional[dict] = None
) -> None:
    """Hand the results of a local run to Satori.

    ``form`` is an upload form that is still good. Without one, and after an attempt that
    failed, Satori is asked for another.
    """
    for attempt, pause in enumerate(UPLOAD_PAUSES, 1):
        time.sleep(pause)
        try:
            if form is None or attempt > 1:
                form = client.post(f"/jobs/locals/{job_id}/results-upload").json()
            results.seek(0)
            res = httpx2.post(
                form["url"],
                data=form["fields"] | {"x-amz-meta-status": status},
                files={"file": results},
            )
            res.raise_for_status()
            return
        except httpx2.HTTPError:
            if attempt == len(UPLOAD_PAUSES):
                raise


def _keep_results(job_id: str, results: IO[bytes], status: str) -> Path:
    KEPT_RESULTS.mkdir(exist_ok=True)
    path = KEPT_RESULTS / f"{job_id}.{status}.msgpack"
    results.seek(0)
    # They hold what the commands printed: only for their owner
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as kept:
        shutil.copyfileobj(results, kept)
    return path


def upload_kept_results(path: Path) -> str:
    """Upload what an earlier run kept, and remove the file. Returns the job's ID."""
    try:
        job_id, status, _ = path.name.split(".")
    except ValueError:
        raise SatoriError(f"{path.name} is not a file that a local run kept") from None
    with path.open("rb") as results:
        upload_results(job_id, results, status)
    path.unlink()
    return job_id


def _give_up(job_id: str) -> None:
    """Tell Satori that no results will come, so that the job does not wait for them forever."""
    try:
        client.patch(f"/jobs/locals/{job_id}", json={"status": "CANCELED"}, timeout=5)
    except (httpx2.HTTPError, SatoriError):
        pass  # whoever pressed Ctrl-C wants to leave, whatever Satori answers


async def _until_stopped(job_id: str) -> None:
    """Return when the job was closed from elsewhere, with ``satori stop ID`` or on the dashboard."""
    while True:
        await asyncio.sleep(STOP_ASKED_EVERY)
        with contextlib.suppress(httpx2.HTTPError):
            job = await asyncio.to_thread(client.get, f"/jobs/{job_id}", timeout=10)
            if job.json().get("status") == "CANCELED":
                return


async def run_local_job(
    playbook_source: str,
    *,
    parameters: Optional[dict[str, Any]] = None,
    visibility: str = "PRIVATE",
    tags: Optional[dict[str, str]] = None,
    repository: Optional[str] = None,
    workdir: Optional[str] = None,
    run: tuple[str, ...] = (),
    timeout: Optional[int] = None,
    needs_report: bool = True,
    results: Optional[IO[bytes]] = None,
    on_running: Optional[Callable[[str], None]] = None,
    on_job: Optional[Callable[[dict], None]] = None,
    on_stdout: Optional[OnChunk] = None,
    on_stderr: Optional[OnChunk] = None,
    on_command_start: Optional[OnCommandStart] = None,
    on_command_done: Optional[OnCommandDone] = None,
    poll_attempts: int = 60,
    poll_interval: float = 2,
) -> LocalRunResult:
    """Create a LOCAL job, run its recipe in ``workdir``, upload results, find the execution."""
    body = {
        "playbook_source": playbook_source,
        "parameters": parameters,
        "visibility": visibility,
        "tags": tags or {},
        "repository": repository,
    }
    # Not a monotonic clock: that one stands still while a laptop sleeps
    began = time.time()
    local_job = (await asyncio.to_thread(client.post, "/jobs/locals", json=body)).json()
    if on_job is not None:
        on_job(local_job)

    # `satori stop` closes the job in Satori: whoever runs its commands has to ask
    run_itself = asyncio.current_task()
    stopped = False

    async def end_when_stopped() -> None:
        nonlocal stopped
        await _until_stopped(local_job["id"])
        stopped = True
        run_itself.cancel()

    asking = asyncio.create_task(end_when_stopped())
    own_results = results is None
    results = results if results is not None else SpooledTemporaryFile()
    timed_out = False
    running = True
    try:
        with SpooledTemporaryFile() as recipe:
            res = await asyncio.to_thread(httpx2.get, local_job["recipe_url"])
            recipe.write(res.content)
            recipe.seek(0)
            unpacked = msgpack.Unpacker(recipe)
            if run:
                unpacked = (c for c in unpacked if c["path"].startswith(tuple(run)))

            settings = (
                await asyncio.to_thread(httpx2.get, local_job["settings_url"])
            ).json()

            try:
                async for cline, result in process_commands(
                    unpacked,
                    settings,
                    timeout,
                    on_running=on_running,
                    cwd=workdir,
                    on_stdout=on_stdout,
                    on_stderr=on_stderr,
                    on_command_start=on_command_start,
                    on_command_done=on_command_done,
                ):
                    msgpack.pack(cline | {"output": result}, results)
            except TimedOut:
                timed_out = True

        running = False
        asking.cancel()
        status = "CANCELED" if timed_out else "FINISHED"
        in_time = time.time() - began < FORM_LASTS
        form = local_job["results_upload"] if in_time else None
        try:
            await asyncio.to_thread(
                upload_results, local_job["id"], results, status, form
            )
        except httpx2.HTTPError as e:
            kept = _keep_results(local_job["id"], results, status)
            raise SatoriError(
                f"the run is over, but its results could not be uploaded ({e}). "
                f"To try again: satori upload {kept}"
            ) from e

        execution_id: Optional[str] = None
        report: Optional[dict] = None
        # The execution (and its report) are created by the backend after the
        # results upload, so poll instead of querying once.
        for _ in range(poll_attempts):
            res = await asyncio.to_thread(
                client.get,
                "/executions",
                params={"job_id": local_job["id"], "quantity": 1},
            )
            if items := res.json()["items"]:
                execution_id = items[0]["id"]
                if not needs_report:
                    break
                execution = (
                    await asyncio.to_thread(client.get, f"/executions/{execution_id}")
                ).json()
                if report := execution.get("report"):
                    break
            await asyncio.sleep(poll_interval)
    except (asyncio.CancelledError, KeyboardInterrupt) as e:
        if stopped:
            raise SatoriError("the run was stopped") from e
        if running:
            _give_up(local_job["id"])
        raise
    finally:
        asking.cancel()
        if own_results:
            results.close()

    return LocalRunResult(local_job, execution_id, report, timed_out)
