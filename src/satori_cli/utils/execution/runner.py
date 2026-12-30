import asyncio
import contextlib
import logging
import os
import shlex
import signal
from asyncio import StreamReader, subprocess
from collections.abc import Callable, Iterable, Iterator
from itertools import groupby
from time import perf_counter

from .models import CommandData, CommandLine, FileBasedResultCache, Result, ResultCache
from .utils import (
    RESULT_REF_PATTERN,
    parse_result_ref,
    replace_results,
    replace_testcase,
)

log = logging.getLogger("runner")
log.setLevel(logging.INFO)
log.addHandler(logging.StreamHandler())

OnChunk = Callable[[bytes], None]
OnCommandStart = Callable[[CommandLine], None]
OnCommandDone = Callable[[CommandLine, Result], None]


async def _drain_stream(
    stream: StreamReader | None,
    buf: bytearray,
    on_chunk: OnChunk | None,
) -> None:
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        buf.extend(chunk)
        if on_chunk is not None:
            on_chunk(chunk)


async def _end(process: subprocess.Process, group: bool, grace: float = 15) -> None:
    """Tell a command to end, and end it when it has not after ``grace`` seconds."""

    def tell(number: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            if group:
                os.killpg(process.pid, number)
            else:
                process.send_signal(number)

    tell(signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), grace)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        tell(signal.SIGKILL)
        await process.wait()


async def run_command(
    stop_event: asyncio.Event,
    command_timeout_event: asyncio.Event,
    command: str,
    shell: bool | None = None,
    timeout_event: asyncio.Event | None = None,
    cwd: str | None = None,
    on_stdout: OnChunk | None = None,
    on_stderr: OnChunk | None = None,
) -> Result:
    if timeout_event is None:
        timeout_event = asyncio.Event()

    buffer_limit = 1024 * 1024 * 10

    try:
        if not shell:
            p = await subprocess.create_subprocess_exec(
                *shlex.split(command),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                limit=buffer_limit,
                cwd=cwd,
            )
        else:
            p = await subprocess.create_subprocess_shell(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                limit=buffer_limit,
                cwd=cwd,
            )
    except (OSError, ValueError) as e:
        return {
            "stdout": None,
            "stderr": None,
            "return_code": None,
            "time": None,
            "os_error": str(e),
        }

    start = perf_counter()
    stdout_buf = bytearray()
    stderr_buf = bytearray()

    p_task = asyncio.create_task(p.wait())
    stdout_task = asyncio.create_task(_drain_stream(p.stdout, stdout_buf, on_stdout))
    stderr_task = asyncio.create_task(_drain_stream(p.stderr, stderr_buf, on_stderr))

    waiters: list[asyncio.Task] = [
        p_task,
        asyncio.create_task(timeout_event.wait()),
        asyncio.create_task(command_timeout_event.wait()),
        asyncio.create_task(stop_event.wait()),
    ]

    try:
        done, pending = await asyncio.wait(waiters, return_when="FIRST_COMPLETED")
    except asyncio.CancelledError:
        # Ctrl-C does not reach a command in a session of its own. It gets the time to put away
        # what it has started, such as containers.
        await _end(p, bool(shell))
        for t in waiters:
            t.cancel()
        await asyncio.wait((stdout_task, stderr_task), timeout=1)
        raise

    if done != {p_task}:
        if not shell:
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)

    for t in done | pending:
        t.cancel()

    await asyncio.gather(stdout_task, stderr_task, return_exceptions=True)
    return_code = await p.wait()
    time = perf_counter() - start

    return {
        "stdout": bytes(stdout_buf),
        "stderr": bytes(stderr_buf),
        "return_code": return_code,
        "time": time,
        "os_error": None,
    }


async def set_after(event: asyncio.Event, after: float):
    await asyncio.sleep(after)
    event.set()


class TimedOut(Exception): ...


class Stopped(Exception): ...


def _references(clines: list[CommandLine]) -> set[str]:
    """Paths (``a:b`` form) of the results the commands of a group read."""
    refs: set[str] = set()
    for cl in clines:
        for ref in RESULT_REF_PATTERN.findall(cl["original"]):
            refs.add(parse_result_ref(ref)[0].replace(".", ":"))
    return refs


def _batches(
    groups: Iterable[tuple[str, CommandData, list[CommandLine]]],
) -> Iterator[list[tuple[str, CommandData, list[CommandLine]]]]:
    """Split the groups into batches that run at the same time.

    Consecutive groups with ``setParallel`` (their own or inherited, e.g. from the playbook
    root) share a batch. A group without it, an ``install`` group, or one that reads the
    output of a group already in the batch runs in a batch of its own (or starts the next).
    """
    batch: list[tuple[str, CommandData, list[CommandLine]]] = []
    paths: set[str] = set()
    for group in groups:
        path, data, clines = group
        joinable = bool(
            data["settings"].get("setParallel")
        ) and "install" not in path.split(":")
        if batch and (not joinable or _references(clines) & paths):
            yield batch
            batch, paths = [], set()
        batch.append(group)
        paths.add(path)
        if not joinable:
            yield batch
            batch, paths = [], set()
    if batch:
        yield batch


async def process_commands(
    command_lines: Iterable[CommandLine],
    commands_data: dict[str, CommandData],
    timeout: int | None = None,
    cache_class: type[ResultCache] = FileBasedResultCache,
    stop_event: asyncio.Event | None = None,
    on_running: Callable[[str], None] | None = None,
    cwd: str | None = None,
    on_stdout: OnChunk | None = None,
    on_stderr: OnChunk | None = None,
    on_command_start: OnCommandStart | None = None,
    on_command_done: OnCommandDone | None = None,
):
    """Run the command lines grouped by path and yield each (command line, result).

    ``setParallel`` runs the lines of a group at the same time, and consecutive groups that
    have it at the same time as each other (see ``_batches``); a batch's results are yielded
    in playbook order once it finishes.
    """
    if not stop_event:
        stop_event = asyncio.Event()

    # Per call, so a timeout never leaks into the next run in the same process.
    timeout_event = asyncio.Event()
    timeout_task = (
        asyncio.create_task(set_after(timeout_event, timeout))
        if timeout is not None
        else None
    )

    def check_events():
        if stop_event.is_set():
            raise Stopped
        if timeout_event.is_set():
            raise TimedOut

    try:
        groups = (
            (path, commands_data[path], list(clines))
            for path, clines in groupby(command_lines, lambda x: x["path"])
        )

        with cache_class() as result_cache:

            def build_command(cl: CommandLine):
                return replace_results(
                    replace_testcase(cl["original"], cl["testcase"]), result_cache
                )

            async def run_group(data: CommandData, clgroup: list[CommandLine]):
                """Yield each (command line, result) of one group, as it always ran."""
                inner_timeout = data["settings"].get("setCommandTimeout")
                parallel = data["settings"].get("setParallel")
                shell = data["settings"].get("setShell")

                if parallel:
                    steps = [clgroup]
                else:
                    steps = [[cl] for cl in clgroup]

                for step in steps:
                    command_timeout_event = asyncio.Event()
                    # Built per step: a sequential command sees the results before it.
                    tasks: dict[asyncio.Task[Result], CommandLine] = {}
                    for cline in step:
                        log.debug(f"Running {cline['path']}: {cline['original']}")
                        if on_running is not None:
                            on_running(cline["path"])
                        if on_command_start is not None:
                            on_command_start(cline)
                        tasks[
                            asyncio.create_task(
                                run_command(
                                    stop_event,
                                    command_timeout_event,
                                    build_command(cline),
                                    shell,
                                    timeout_event,
                                    cwd,
                                    on_stdout=on_stdout,
                                    on_stderr=on_stderr,
                                )
                            )
                        ] = cline

                    if inner_timeout is not None:
                        asyncio.create_task(
                            set_after(command_timeout_event, inner_timeout)
                        )

                    await asyncio.gather(*tasks)

                    for task, command_line in tasks.items():
                        result = await task
                        if data.get("cache", True):
                            result_cache.store(command_line["path"], result)
                        yield command_line, result

                    check_events()

            async def collect(data: CommandData, clgroup: list[CommandLine]):
                return [item async for item in run_group(data, clgroup)]

            for batch in _batches(groups):
                check_events()

                if len(batch) == 1:
                    _, data, clgroup = batch[0]
                    async for command_line, result in run_group(data, clgroup):
                        if on_command_done is not None:
                            on_command_done(command_line, result)
                        yield command_line, result
                    continue

                group_tasks = [
                    asyncio.create_task(collect(data, clgroup))
                    for _, data, clgroup in batch
                ]
                try:
                    outcomes = await asyncio.gather(*group_tasks)
                except BaseException:
                    for task in group_tasks:
                        task.cancel()
                    await asyncio.gather(*group_tasks, return_exceptions=True)
                    raise

                for items in outcomes:
                    for command_line, result in items:
                        if on_command_done is not None:
                            on_command_done(command_line, result)
                        yield command_line, result

                check_events()
    finally:
        if timeout_task is not None:
            timeout_task.cancel()
