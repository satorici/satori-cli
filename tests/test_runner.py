import asyncio
import os
from time import perf_counter

import pytest

from satori_cli.utils.execution import runner
from satori_cli.utils.execution.runner import TimedOut, process_commands, run_command
from satori_cli.utils.execution.models import ResultCache


class _Cache(ResultCache):
    def __init__(self):
        self.d = {}

    def store(self, path, result):
        self.d[path] = result

    def get(self, id):
        return self.d.get(id)

    def close(self):
        pass


def _lines(cmd):
    return [{"path": "cmd", "original": cmd, "testcase": {}}]


DATA = {"cmd": {"settings": {}}}


async def _run(cmd, **kw):
    return [
        r
        async for _, r in process_commands(_lines(cmd), DATA, cache_class=_Cache, **kw)
    ]


def test_timeout_does_not_leak_into_next_run():
    async def main():
        with pytest.raises(TimedOut):
            await _run("sleep 5", timeout=1)
        # A fresh call must not inherit the previous timeout.
        (res,) = await _run("echo hi")
        assert res["stdout"].strip() == b"hi"

    asyncio.run(main())


def test_cwd_is_honored(tmp_path):
    (res,) = asyncio.run(_run("pwd", cwd=str(tmp_path)))
    assert res["stdout"].decode().strip() == str(tmp_path.resolve())


def test_stdout_streams_before_command_exits():
    async def main():
        chunks: list[tuple[float, bytes]] = []
        start = perf_counter()

        def on_stdout(chunk: bytes) -> None:
            chunks.append((perf_counter() - start, chunk))

        stop = asyncio.Event()
        cmd_timeout = asyncio.Event()
        result = await run_command(
            stop,
            cmd_timeout,
            "printf 'hola\\n'; sleep 0.3; printf 'chaudate\\n'",
            shell=True,
            on_stdout=on_stdout,
        )

        assert result["stdout"] == b"hola\nchaudate\n"
        assert chunks, "expected live stdout chunks"
        joined = b"".join(c for _, c in chunks)
        assert joined == b"hola\nchaudate\n"

        first_hola = next(t for t, c in chunks if b"hola" in c)
        first_chaudate = next(t for t, c in chunks if b"chaudate" in c)
        assert first_hola < 0.2
        assert first_chaudate >= 0.25

    asyncio.run(main())


def test_stdout_callback_optional_still_accumulates():
    data = {"cmd": {"settings": {"setShell": True}}}

    async def run():
        return [
            r
            async for _, r in process_commands(
                _lines("printf 'hi\\n'"), data, cache_class=_Cache
            )
        ]

    (res,) = asyncio.run(run())
    assert res["stdout"] == b"hi\n"


def _groups(*groups: tuple[str, str], **settings):
    """Command lines and data for one command per group path."""
    lines = [{"path": path, "original": cmd, "testcase": {}} for path, cmd in groups]
    data = {path: {"settings": {"setShell": True, **settings}} for path, _ in groups}
    return lines, data


async def _timed(lines, data, **kw):
    start = perf_counter()
    items = [
        (cl["path"], r)
        async for cl, r in process_commands(lines, data, cache_class=_Cache, **kw)
    ]
    return items, perf_counter() - start


def test_set_parallel_runs_consecutive_groups_at_the_same_time():
    lines, data = _groups(
        ("a:run", "sleep 1; echo a"), ("b:run", "echo b"), setParallel=True
    )
    items, elapsed = asyncio.run(_timed(lines, data))
    assert elapsed < 1.5
    # Yielded in playbook order even though b finished first.
    assert [(p, r["stdout"]) for p, r in items] == [
        ("a:run", b"a\n"),
        ("b:run", b"b\n"),
    ]


def test_groups_without_set_parallel_still_run_one_after_another():
    lines, data = _groups(("a:run", "sleep 0.6"), ("b:run", "sleep 0.6"))
    _, elapsed = asyncio.run(_timed(lines, data))
    assert elapsed >= 1.2


def test_a_group_reading_a_sibling_output_runs_after_it():
    lines, data = _groups(
        ("a", "sleep 0.3; echo from-a"),
        ("b", "echo got ${{a.stdout}}"),
        setParallel=True,
    )
    items, _ = asyncio.run(_timed(lines, data))
    assert items[1][1]["stdout"] == b"got from-a\n"


def test_install_runs_before_the_parallel_groups(tmp_path):
    lines, data = _groups(
        ("install", "sleep 0.3; touch ready"),
        ("check:run", "test -f ready"),
        setParallel=True,
    )
    items, _ = asyncio.run(_timed(lines, data, cwd=str(tmp_path)))
    assert items[1][1]["return_code"] == 0


def test_global_timeout_stops_a_parallel_batch():
    lines, data = _groups(("a:run", "sleep 5"), ("b:run", "sleep 5"), setParallel=True)

    async def main():
        with pytest.raises(TimedOut):
            await _timed(lines, data, timeout=0.5)

    start = perf_counter()
    asyncio.run(main())
    assert perf_counter() - start < 2


@pytest.mark.parametrize("answer", ["exit", ":"])
def test_an_interrupted_command_is_told_to_end_and_ended(tmp_path, answer, monkeypatch):
    # Ctrl-C does not reach it: it runs in a session of its own
    ended = runner._end
    monkeypatch.setattr(runner, "_end", lambda p, group: ended(p, group, grace=1))
    told, pid = tmp_path / "told", tmp_path / "pid"
    command = (
        f"trap 'echo told > {told}; {answer}' TERM; echo $$ > {pid}; "
        "while :; do sleep 0.1; done"
    )

    async def interrupt():
        never = asyncio.Event()
        task = asyncio.create_task(run_command(never, never, command, shell=True))
        while not (pid.exists() and pid.read_text().strip()):
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(interrupt())
    assert told.read_text() == "told\n"
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)
