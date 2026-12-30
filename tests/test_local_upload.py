"""The results of a local run reach Satori however long it took, or stay on the disk."""

import asyncio
import io
from types import SimpleNamespace

import httpx2
import pytest
from click.testing import CliRunner

from satori_cli import cli
from satori_cli.exceptions import SatoriError
from satori_cli.utils import local_run

from .ids import pid

JOB_ID = pid("job", 1)
FIRST = {"url": "https://bucket.example/first", "fields": {"key": "a"}}
FRESH = {"url": "https://bucket.example/fresh", "fields": {"key": "b"}}


def answer(status, url, **kwargs):
    response = httpx2.Response(status, request=httpx2.Request("POST", url), **kwargs)
    response.raise_for_status()
    return response


@pytest.fixture
def satori(monkeypatch, tmp_path):
    """Satori and its bucket: ``renews`` is whether the API gives fresh forms, ``takes`` which
    forms the bucket still accepts"""

    fake = SimpleNamespace(renews=True, takes={FIRST["url"], FRESH["url"]}, uploads=[])

    def api_post(path, **_):
        assert path == f"/jobs/locals/{JOB_ID}/results-upload"
        return answer(
            200 if fake.renews else 404, "https://api.example" + path, json=FRESH
        )

    def bucket_post(url, data, files):
        if url not in fake.takes:
            answer(403, url, text="<Error>Policy expired</Error>")
        fake.uploads.append((url, data, files["file"].read()))
        return answer(204, url)

    monkeypatch.setattr(local_run.client, "post", api_post)
    monkeypatch.setattr(local_run.httpx2, "post", bucket_post)
    monkeypatch.setattr(local_run, "KEPT_RESULTS", tmp_path / "results")
    monkeypatch.setattr(local_run, "UPLOAD_PAUSES", (0, 0))
    return fake


@pytest.fixture
def run_job(monkeypatch, satori):
    """A local run that prints one line, through the real ``run_local_job``"""
    job = {
        "id": JOB_ID,
        "recipe_url": "r",
        "settings_url": "s",
        "results_upload": FIRST,
    }
    renew = local_run.client.post

    def post(path, **kwargs):
        if path == "/jobs/locals":
            return httpx2.Response(201, json=job)
        return renew(path, **kwargs)

    async def commands(*_, **__):
        yield {"path": "test"}, {"stdout": b"hello"}

    monkeypatch.setattr(local_run.client, "post", post)
    monkeypatch.setattr(
        local_run.client,
        "get",
        lambda *_, **__: httpx2.Response(200, json={"items": [{"id": "e"}]}),
    )
    monkeypatch.setattr(
        local_run.httpx2, "get", lambda url: httpx2.Response(200, content=b"{}")
    )
    monkeypatch.setattr(local_run, "process_commands", commands)
    return lambda: asyncio.run(local_run.run_local_job("playbook", needs_report=False))


def test_a_run_that_outlives_its_form_asks_for_another(satori, run_job, monkeypatch):
    monkeypatch.setattr(local_run, "FORM_LASTS", -1)
    satori.takes = {FRESH["url"]}
    assert run_job().execution_id == "e"
    [(url, data, body)] = satori.uploads
    assert url == FRESH["url"]
    assert data == {"key": "b", "x-amz-meta-status": "FINISHED"}
    assert b"hello" in body


def test_a_short_run_uses_the_form_that_came_with_the_job(satori, run_job):
    satori.renews = False
    run_job()
    assert satori.uploads[0][0] == FIRST["url"]


def test_a_form_that_is_refused_is_changed_for_another(satori, run_job):
    satori.takes = {FRESH["url"]}
    run_job()
    assert satori.uploads[0][0] == FRESH["url"]


def test_results_that_nobody_takes_stay_on_the_disk(satori, run_job):
    satori.takes = set()
    with pytest.raises(SatoriError, match="satori upload") as error:
        run_job()
    [kept] = local_run.KEPT_RESULTS.iterdir()
    assert satori.uploads == []
    assert str(kept) in str(error.value)
    assert b"hello" in kept.read_bytes()
    assert kept.stat().st_mode & 0o777 == 0o600

    # Later the same file goes up, and is gone from the disk
    satori.takes = {FRESH["url"]}
    result = CliRunner().invoke(cli, ["upload", str(kept)])
    assert result.exit_code == 0, result.output
    [(_, data, body)] = satori.uploads
    assert data["x-amz-meta-status"] == "FINISHED"
    assert b"hello" in body
    assert not kept.exists()


def test_an_upload_that_fails_again_leaves_the_file(satori, tmp_path):
    satori.takes = set()
    kept = tmp_path / f"{JOB_ID}.FINISHED.msgpack"
    kept.write_bytes(b"x")
    assert CliRunner().invoke(cli, ["upload", str(kept)]).exit_code != 0
    assert kept.exists()


def test_the_network_may_fail_once(satori, monkeypatch):
    bucket, calls = local_run.httpx2.post, []

    def once_away(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            raise httpx2.ConnectError("away")
        return bucket(url, **kwargs)

    monkeypatch.setattr(local_run.httpx2, "post", once_away)
    local_run.upload_results(JOB_ID, io.BytesIO(b"x"), "FINISHED", FIRST)
    assert satori.uploads[0][2] == b"x"


def test_a_run_that_is_interrupted_does_not_wait_forever(satori, run_job, monkeypatch):
    told = []
    monkeypatch.setattr(
        local_run.client,
        "patch",
        lambda path, json, **_: told.append((path, json)),
    )

    async def interrupted(*_, **__):
        yield {"path": "test"}, {"stdout": b"hello"}
        raise KeyboardInterrupt

    monkeypatch.setattr(local_run, "process_commands", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_job()
    assert told == [(f"/jobs/locals/{JOB_ID}", {"status": "CANCELED"})]
    assert satori.uploads == []


def test_ctrl_c_leaves_also_when_satori_does_not_answer(satori, run_job, monkeypatch):
    def nobody(path, **_):
        raise httpx2.ConnectError("no network")

    async def interrupted(*_, **__):
        raise KeyboardInterrupt
        yield

    monkeypatch.setattr(local_run.client, "patch", nobody)
    monkeypatch.setattr(local_run, "process_commands", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_job()


def test_an_interrupt_after_the_upload_keeps_the_results(satori, run_job, monkeypatch):
    told = []
    monkeypatch.setattr(local_run.client, "patch", lambda path, **_: told.append(path))

    def interrupted(*_, **__):
        raise KeyboardInterrupt

    monkeypatch.setattr(local_run.client, "get", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_job()
    assert len(satori.uploads) == 1
    assert told == []


@pytest.mark.parametrize(
    "words", ["stop run ID", "stop ID", "job ID stop", "job stop ID"]
)
@pytest.mark.parametrize("kind", ["run", "local", "scan"])
def test_the_id_is_enough_to_stop_a_job(monkeypatch, kind, words):
    from satori_cli.commands import stop

    asked = []
    url = "https://api.example"
    monkeypatch.setattr(
        stop.client, "get", lambda path: answer(200, url, json={"type": kind.upper()})
    )
    monkeypatch.setattr(stop.client, "patch", lambda path, json: asked.append(path))
    result = CliRunner().invoke(cli, words.replace("ID", JOB_ID).split())
    assert result.exit_code == 0, result.output
    assert asked == [f"/jobs/{kind}s/{JOB_ID}"]
    assert "Run stopped" in result.output


def test_a_monitor_is_not_stopped_by_accident(monkeypatch):
    from satori_cli.commands import stop

    monkeypatch.setattr(
        stop.client,
        "get",
        lambda path: answer(200, "https://api.example", json={"type": "MONITOR"}),
    )
    monkeypatch.setattr(stop.client, "patch", lambda *_, **__: pytest.fail("stopped"))
    result = CliRunner().invoke(cli, ["stop", JOB_ID])
    assert result.exit_code != 0
    assert "satori monitor" in str(result.exception)


def test_a_run_that_was_stopped_from_elsewhere_ends_here_too(
    satori, run_job, monkeypatch
):
    answers = iter(["WAITING_RESULTS", None, "CANCELED"])
    ended = []

    def job(path, **_):
        assert path == f"/jobs/{JOB_ID}"
        status = next(answers)
        if status is None:
            raise httpx2.ConnectError("no network for a moment")
        return httpx2.Response(200, json={"id": JOB_ID, "status": status})

    async def long(*_, **__):
        yield {"path": "test"}, {"stdout": b"hello"}
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            ended.append(True)
            raise

    monkeypatch.setattr(local_run.client, "get", job)
    monkeypatch.setattr(local_run.client, "patch", lambda *_, **__: pytest.fail("told"))
    monkeypatch.setattr(local_run, "process_commands", long)
    monkeypatch.setattr(local_run, "STOP_ASKED_EVERY", 0.01)
    with pytest.raises(SatoriError, match="the run was stopped"):
        run_job()
    assert ended == [True]
    assert satori.uploads == []
