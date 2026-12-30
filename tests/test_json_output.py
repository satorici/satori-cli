import json

import pytest
from click.testing import CliRunner

from satori_cli.commands.issue import issues
from satori_cli.commands.job import job
from satori_cli.commands.monitor import monitor
from satori_cli.commands.organization import organization, organizations
from satori_cli.commands.parameters import parameters
from satori_cli.commands.scan import scan
from satori_cli.commands.secrets import secrets
from satori_cli.commands.settings import settings
from satori_cli.commands.stop import stop
from satori_cli.commands.webhook import webhook
from satori_cli.commands.whoami import whoami
from tests.ids import pid

JOB_ID = pid("job", 99)
EXECUTION_ID = pid("exec", 42)


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def _record(monkeypatch, module: str, method: str, payload=None) -> list:
    requests = []

    def call(path, **kwargs):
        requests.append((path, kwargs.get("json")))
        return _FakeResponse(payload(path) if callable(payload) else payload)

    monkeypatch.setattr(f"satori_cli.commands.{module}.client.{method}", call)
    return requests


@pytest.mark.parametrize(
    ("group", "module", "method", "action", "status"),
    [
        (scan, "scan", "patch", "pause", "PAUSED"),
        (scan, "scan", "patch", "stop", "CANCELED"),
        (scan, "scan", "delete", "delete", "DELETED"),
        (monitor, "monitor", "patch", "start", "RUNNING"),
        (monitor, "monitor", "patch", "pause", "PAUSED"),
        (monitor, "monitor", "patch", "cancel", "CANCELED"),
        (monitor, "monitor", "delete", "delete", "DELETED"),
    ],
)
def test_job_actions_print_json(monkeypatch, group, module, method, action, status):
    _record(monkeypatch, module, method, {})

    result = CliRunner().invoke(group, [JOB_ID, action, "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"id": JOB_ID, "status": status}


def test_stop_run_prints_json(monkeypatch):
    _record(monkeypatch, "stop", "get", {"type": "RUN"})
    requests = _record(monkeypatch, "stop", "patch", {})

    result = CliRunner().invoke(stop, ["run", JOB_ID, "--json"])

    assert result.exit_code == 0, result.output
    assert requests == [(f"/jobs/runs/{JOB_ID}", {"status": "CANCELED"})]
    assert json.loads(result.output) == {"id": JOB_ID, "status": "CANCELED"}


def test_job_prints_json_with_its_executions(monkeypatch):
    def payload(path):
        if path == "/executions":
            return {"items": [{"id": EXECUTION_ID}], "total": 1}
        return {"id": JOB_ID, "type": "RUN", "status": "FINISHED"}

    _record(monkeypatch, "job", "get", payload)

    result = CliRunner().invoke(job, [JOB_ID, "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "id": JOB_ID,
        "type": "RUN",
        "status": "FINISHED",
        "executions": [{"id": EXECUTION_ID}],
    }


def test_issues_json_with_no_results_is_json(monkeypatch):
    _record(monkeypatch, "issue", "get", {"items": [], "total": 0})

    result = CliRunner().invoke(issues, ["--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"items": [], "total": 0}


def test_whoami_prints_json(monkeypatch):
    _record(
        monkeypatch,
        "whoami",
        "get",
        {
            "github": {"token": {"configured": True}},
            "profile": {"name": "Ada", "email": "ada@example.com"},
        },
    )

    result = CliRunner().invoke(whoami, ["--json"])

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["name"] == "Ada"
    assert data["email"] == "ada@example.com"
    assert data["github_pat_configured"] is True


def test_settings_prints_json(monkeypatch):
    payload = {"profile": {"name": "Ada"}, "notify": {}}
    _record(monkeypatch, "settings", "get", payload)

    result = CliRunner().invoke(settings, ["--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == payload


@pytest.mark.parametrize(
    ("command", "module", "args", "payload"),
    [
        (
            organizations,
            "organization",
            [],
            [{"id": 7, "name": "Acme", "plan": "ENTERPRISE", "role": "OWNER"}],
        ),
        (
            organization,
            "organization",
            ["7", "members"],
            [{"user_id": 1, "name": "Ada", "email": None, "role": "OWNER"}],
        ),
        (parameters, "parameters", ["list"], [{"name": "HOST", "values": ["a"]}]),
        (
            secrets,
            "secrets",
            ["list"],
            [{"name": "TOKEN", "created_at": "2026-01-01T00:00:00Z"}],
        ),
        (
            webhook,
            "webhook",
            ["list"],
            [
                {
                    "name": "grok",
                    "url": "https://hooks.example.com/satori",
                    "headers": ["Authorization"],
                    "wrap": None,
                    "include_findings": False,
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ],
        ),
    ],
)
def test_lists_print_json(monkeypatch, command, module, args, payload):
    _record(monkeypatch, module, "get", payload)

    result = CliRunner().invoke(command, [*args, "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == payload
