import hashlib
import json

from click.testing import CliRunner

from satori_cli.commands.issue import issue
from tests.ids import pid

FINDING_ID = pid("fnd", 12)
FINGERPRINT = "0123456789abcdef"


class _FakeResponse:
    def json(self):
        return {"id": FINDING_ID}


def _report(
    tmp_path, *, exploit="verified", fix="proven", diff="--- a/a.js\n+++ b/a.js"
):
    path = tmp_path / "report.json"
    path.write_text(
        json.dumps(
            {
                "findings": [
                    {
                        "fingerprint": FINGERPRINT,
                        "exploitation": {"outcome": exploit},
                        "fix": {"outcome": fix, "diff": diff, "strategy": "llm"},
                    }
                ]
            }
        )
    )
    return path


def _attestation(tmp_path, diff="--- a/a.js\n+++ b/a.js", **overrides):
    value = {
        "decision": "publish_fixed",
        "finding_fingerprint": FINGERPRINT,
        "fix": {
            "status": "verified",
            "diff_sha256": hashlib.sha256(diff.encode()).hexdigest(),
            "exploit_blocked": True,
            "legitimate_behavior_preserved": True,
        },
    }
    value.update(overrides)
    path = tmp_path / "verdict.json"
    path.write_text(json.dumps(value))
    return path


def test_imports_only_the_proven_fix_as_a_snapshot_patch(monkeypatch, tmp_path):
    request = {}

    def patch(path, json=None, timeout=None):
        request.update(path=path, json=json)
        return _FakeResponse()

    monkeypatch.setattr("satori_cli.commands.issue.client.patch", patch)
    monkeypatch.setattr("satori_cli.commands.issue.is_json_output", lambda: False)
    monkeypatch.setattr("satori_cli.commands.issue.stdout.print", lambda *_args: None)
    report = _report(tmp_path)
    attestation = _attestation(tmp_path)

    result = CliRunner().invoke(
        issue,
        [
            FINDING_ID,
            "import-fix",
            str(report),
            "--fingerprint",
            FINGERPRINT,
            "--attestation",
            str(attestation),
        ],
    )

    assert result.exit_code == 0, result.output
    assert request == {
        "path": f"/findings/{FINDING_ID}",
        "json": {
            "snapshot_patch": {
                "fix": {
                    "outcome": "proven",
                    "diff": "--- a/a.js\n+++ b/a.js",
                    "strategy": "llm",
                }
            }
        },
    }


def test_refuses_an_unproven_fix_without_mutating_satori(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "satori_cli.commands.issue.client.patch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("must not patch")
        ),
    )
    report = _report(tmp_path, fix="unproven", diff="")
    attestation = _attestation(tmp_path, diff="")

    result = CliRunner().invoke(
        issue,
        [
            FINDING_ID,
            "import-fix",
            str(report),
            "--fingerprint",
            FINGERPRINT,
            "--attestation",
            str(attestation),
        ],
    )

    assert result.exit_code != 0
    assert "no dynamically proven fix diff" in result.output


def test_refuses_a_verdict_for_a_different_diff(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "satori_cli.commands.issue.client.patch",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("must not patch")
        ),
    )
    report = _report(tmp_path)
    attestation = _attestation(tmp_path, diff="different")

    result = CliRunner().invoke(
        issue,
        [
            FINDING_ID,
            "import-fix",
            str(report),
            "--fingerprint",
            FINGERPRINT,
            "--attestation",
            str(attestation),
        ],
    )

    assert result.exit_code != 0
    assert "does not approve this exact proven fix" in result.output


def test_the_fix_names_the_tool_its_report_names(monkeypatch, tmp_path):
    request = {}

    def patch(path, json=None, timeout=None):
        request.update(path=path, json=json)
        return _FakeResponse()

    monkeypatch.setattr("satori_cli.commands.issue.client.patch", patch)
    monkeypatch.setattr("satori_cli.commands.issue.is_json_output", lambda: False)
    monkeypatch.setattr("satori_cli.commands.issue.stdout.print", lambda *_args: None)
    report = _report(tmp_path)
    value = json.loads(report.read_text())
    value["tool"] = {"name": "codeql", "version": "0.1.0"}
    report.write_text(json.dumps(value))

    result = CliRunner().invoke(
        issue,
        [
            FINDING_ID,
            "import-fix",
            str(report),
            "--fingerprint",
            FINGERPRINT,
            "--attestation",
            str(_attestation(tmp_path)),
        ],
    )

    assert result.exit_code == 0, result.output
    assert request["json"]["snapshot_patch"]["fix"]["tool"] == "codeql"
