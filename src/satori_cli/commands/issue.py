import hashlib
import json
from pathlib import Path

import rich_click as click
from click_option_group import MutuallyExclusiveOptionGroup, optgroup
from httpx2 import HTTPStatusError

from ..api import client
from ..constants import advisory_url
from ..utils import options as opts
from ..utils.console import stderr, stdout
from ..utils.format import is_json_output
from ..utils.groups import IdGroup
from ..utils.public_id import EXECUTION_ID, FINDING_ID
from ..utils.verify_issue import verify_issue
from ..utils.wrappers import (
    ExternalIssueWrapper,
    IssueListWrapper,
    IssueWrapper,
    PagedWrapper,
)

ISSUE_STATUSES = [
    "OPEN",
    "INVESTIGATING",
    "TP",
    "FIXED",
    "FP",
    "ACCEPTED",
]
EXPLOITABILITY_VALUES = [
    "UNKNOWN",
    "EXPLOITABLE",
    "NOT_EXPLOITABLE",
    "INCONCLUSIVE",
]

# The position is the numeric severity: 0 = BLOCKER (worst) … 5 = INFO.
SEVERITY_ALIASES = ("BLOCKER", "CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")


def severity_name_to_int(name: str) -> int | None:
    """Map a severity name (case-insensitive) to 0–5, or None if unknown."""
    upper = name.upper()
    if upper not in SEVERITY_ALIASES:
        return None
    return SEVERITY_ALIASES.index(upper)


def normalize_severities(values: list[int | str]) -> list[int] | str:
    """Normalize ints/names to severity ints. Returns an error string on failure."""
    result: list[int] = []
    seen: set[int] = set()
    for value in values:
        if isinstance(value, int):
            if value < 0 or value > 5:
                return f"severity ints must be 0-5; got {value}."
            index = value
        elif isinstance(value, str):
            index = severity_name_to_int(value)
            if index is None:
                return (
                    f"Invalid severity {value!r}. "
                    f"Choose from {', '.join(SEVERITY_ALIASES)} or ints 0-5."
                )
        else:
            return (
                f"severity entries must be ints or names; got {type(value).__name__}."
            )
        if index not in seen:
            seen.add(index)
            result.append(index)
    return result


def parse_severity_csv(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> list[int] | None:
    if value is None:
        return None
    parts = [part.strip() for part in value.split(",")]
    if not parts or any(not part for part in parts):
        raise click.BadParameter(
            f"Expected comma-separated severities from {', '.join(SEVERITY_ALIASES)}."
        )
    normalized = normalize_severities(parts)
    if isinstance(normalized, str):
        raise click.BadParameter(normalized)
    return normalized


def list_issues(
    page: int,
    quantity: int,
    execution_id: str | None = None,
    status: str | None = None,
    exploitability: str | None = None,
    source: str | None = None,
    severity: list[int] | None = None,
    order: str | None = None,
    reported: bool | None = None,
    public_repository: bool | None = None,
):
    params = {
        k: v
        for k, v in {
            "page": page,
            "quantity": quantity,
            "execution_id": execution_id,
            "status": status.upper() if status else None,
            "exploitability": exploitability.upper() if exploitability else None,
            "source": source.upper() if source else None,
            "severity": severity,
            "order": order.upper() if order else None,
            "reported": reported,
            "public_repository": public_repository,
        }.items()
        if v is not None
    }
    # The first listing of an execution parses its findings inside the request.
    res = client.get("/findings", params=params, timeout=60)
    data = res.json()
    if order is None:
        data["items"] = sorted(
            data["items"],
            key=lambda f: f["severity"] if f.get("severity") is not None else 6,
        )
    if data["total"] == 0 and not is_json_output():
        stdout.print("[bold blue]No issues found[/bold blue]")
        return
    stdout.print(PagedWrapper(data, page, quantity, IssueListWrapper))


@click.command("issues")
@click.argument(
    "execution_id_arg", metavar="EXECUTION-ID", type=EXECUTION_ID, required=False
)
@click.option("--execution-id", "execution_id_opt", type=EXECUTION_ID)
@click.option(
    "--status",
    type=click.Choice(ISSUE_STATUSES, case_sensitive=False),
)
@click.option(
    "--exploitability",
    type=click.Choice(EXPLOITABILITY_VALUES, case_sensitive=False),
)
@click.option(
    "--source",
    type=click.Choice(["ASSERT", "TOOL"], case_sensitive=False),
)
@click.option(
    "--severity",
    callback=parse_severity_csv,
    metavar="|".join(SEVERITY_ALIASES),
    help="Comma-separated severities, e.g. high,low,medium",
)
@click.option(
    "--order",
    type=click.Choice(["ASC", "DESC"], case_sensitive=False),
)
@click.option(
    "--reported/--unreported",
    default=None,
    help="Only the ones with a report published to GitHub, or only the ones without",
)
@click.option(
    "--public-repo/--private-repo",
    "public_repository",
    default=None,
    help="Only the ones with a public repository, or only in a known private one",
)
@opts.json_opt
@opts.pagination_opts(default=200)
def issues(
    page: int,
    quantity: int,
    execution_id_arg: str | None,
    execution_id_opt: str | None,
    status: str | None,
    exploitability: str | None,
    source: str | None,
    severity: list[int] | None,
    order: str | None,
    reported: bool | None,
    public_repository: bool | None,
    **kwargs,
):
    if (
        execution_id_arg is not None
        and execution_id_opt is not None
        and execution_id_arg != execution_id_opt
    ):
        raise click.UsageError(
            "Conflicting EXECUTION-ID argument and --execution-id option."
        )
    list_issues(
        page,
        quantity,
        execution_id=execution_id_arg
        if execution_id_arg is not None
        else execution_id_opt,
        status=status,
        exploitability=exploitability,
        source=source,
        severity=severity,
        order=order,
        reported=reported,
        public_repository=public_repository,
    )


@click.group(cls=IdGroup, id_type=FINDING_ID, invoke_without_command=True)
@opts.json_opt
@click.pass_context
def issue(ctx, **kwargs):
    if ctx.invoked_subcommand is None:
        if ctx.obj is None:
            raise click.UsageError("Missing argument 'FINDING-ID'.")
        res = client.get(f"/findings/{ctx.obj}")
        timeline = client.get(f"/findings/{ctx.obj}/timeline")
        stdout.print(IssueWrapper(res.json(), history=timeline.json()))


@issue.command(name="status")
@click.argument("value", type=click.Choice(ISSUE_STATUSES, case_sensitive=False))
@opts.json_opt
@click.pass_obj
def issue_status(finding_id: str, value: str, **kwargs):
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")
    res = client.patch(f"/findings/{finding_id}", json={"status": value.upper()})
    if is_json_output():
        stdout.print_json(data=res.json())
    else:
        stdout.print(f"Issue {finding_id} status set to {value.upper()}")


@issue.command(name="exploitability")
@click.argument("value", type=click.Choice(EXPLOITABILITY_VALUES, case_sensitive=False))
@click.option("--reason", help="Reason recorded in the finding timeline")
@opts.json_opt
@click.pass_obj
def issue_exploitability(finding_id: str, value: str, reason: str | None, **kwargs):
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")
    normalized = value.upper()
    if normalized != "UNKNOWN" and not (reason or "").strip():
        raise click.UsageError("--reason is required unless exploitability is UNKNOWN.")
    res = client.patch(
        f"/findings/{finding_id}",
        json={
            "exploitability": normalized,
            "exploitability_reason": (reason or "").strip() or None,
        },
    )
    if is_json_output():
        stdout.print_json(data=res.json())
    else:
        stdout.print(f"Issue {finding_id} exploitability set to {normalized}")


@issue.command(name="import-fix")
@click.argument(
    "report",
    type=click.Path(path_type=Path, exists=True, dir_okay=False, readable=True),
)
@click.option(
    "--fingerprint",
    required=True,
    help="Exact fingerprint of the finding to import from REPORT.",
)
@click.option(
    "--attestation",
    type=click.Path(path_type=Path, exists=True, dir_okay=False, readable=True),
    required=True,
    help="Validated peer-review verdict approving this exact fix.",
)
@opts.json_opt
@click.pass_obj
def issue_import_fix(
    finding_id: str,
    report: Path,
    fingerprint: str,
    attestation: Path,
    **kwargs,
):
    """Attach one dynamically proven fix from a verifier's report to an existing finding.

    REPORT is a spector report: the JSON a verifier prints, whose `tool` names it. This is
    intentionally narrower than a generic snapshot mutation: the report must contain the
    exact fingerprint, a verified exploit and a non-empty proven diff. Backfill automation can
    therefore update an existing Satori finding without creating a duplicate execution. The
    peer-review verdict must approve the same fingerprint and exact diff.
    """
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")
    try:
        value = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise click.ClickException(f"Could not read the report: {error}") from error
    findings = value.get("findings") if isinstance(value, dict) else None
    if not isinstance(findings, list):
        raise click.ClickException("The report has no findings array.")
    matches = [
        item
        for item in findings
        if isinstance(item, dict) and item.get("fingerprint") == fingerprint
    ]
    if len(matches) != 1:
        raise click.ClickException(
            f"Expected exactly one finding with fingerprint {fingerprint}; found {len(matches)}."
        )
    finding = matches[0]
    exploitation = finding.get("exploitation")
    fix = finding.get("fix")
    if not isinstance(exploitation, dict) or exploitation.get("outcome") != "verified":
        raise click.ClickException(
            "The selected finding has no verified exploit proof."
        )
    if (
        not isinstance(fix, dict)
        or fix.get("outcome") != "proven"
        or not isinstance(fix.get("diff"), str)
        or not fix["diff"].strip()
    ):
        raise click.ClickException(
            "The selected finding has no dynamically proven fix diff."
        )
    try:
        verdict = json.loads(attestation.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise click.ClickException(
            f"Could not read the peer-review verdict: {error}"
        ) from error
    reviewed_fix = verdict.get("fix") if isinstance(verdict, dict) else None
    diff_sha256 = hashlib.sha256(fix["diff"].encode()).hexdigest()
    if (
        not isinstance(verdict, dict)
        or verdict.get("decision") != "publish_fixed"
        or verdict.get("finding_fingerprint") != fingerprint
        or not isinstance(reviewed_fix, dict)
        or reviewed_fix.get("status") != "verified"
        or reviewed_fix.get("diff_sha256") != diff_sha256
        or reviewed_fix.get("exploit_blocked") is not True
        or reviewed_fix.get("legitimate_behavior_preserved") is not True
    ):
        raise click.ClickException(
            "The peer-review verdict does not approve this exact proven fix."
        )
    # The fix names the tool that wrote and proved it, as Satori's parser stores it.
    tool = value.get("tool") if isinstance(value.get("tool"), dict) else {}
    name = tool.get("name")
    if isinstance(name, str) and name:
        fix = {**fix, "tool": name}
    res = client.patch(
        f"/findings/{finding_id}",
        json={"snapshot_patch": {"fix": fix}},
    )
    if is_json_output():
        stdout.print_json(data=res.json())
    else:
        stdout.print(f"Imported proven fix into issue {finding_id}")


@issue.command(name="comment")
@click.argument("body")
@opts.json_opt
@click.pass_obj
def issue_comment(finding_id: str, body: str, **kwargs):
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")
    res = client.post(f"/findings/{finding_id}/comments", json={"body": body})
    if is_json_output():
        stdout.print_json(data=res.json())
    else:
        data = res.json()
        stdout.print(f"Comment {data['id']} added to issue {finding_id}")


@issue.command(name="verify")
@click.pass_obj
def issue_verify(finding_id: str):
    """Verify a finding with Claude Code (3-agent majority → comment + TP/FP)."""
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")
    verify_issue(finding_id)


CHANNEL_NAMES = {"SECURITY_ADVISORY": "advisory", "ISSUE": "issue"}


def _publish(finding_id: str, path: str) -> dict:
    """Publish the finding's report through `path`, creating its draft first."""
    body = {"finding_id": finding_id}
    try:
        client.post("/external_issues/security_advisory", json=body, timeout=10)
    except HTTPStatusError as e:
        # 409: the finding already has its draft
        if e.response.status_code != 409:
            raise
    return client.post(path, json=body, timeout=30).json()


@issue.command(name="publish-issue")
@opts.json_opt
@click.pass_obj
def issue_publish_issue(finding_id: str, **kwargs):
    """Report the finding through a public GitHub issue that links to Satori.

    For repositories without private vulnerability reporting: the issue only says
    there is a security problem, and the details stay in the linked report.
    """
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")

    data = _publish(finding_id, "/external_issues/issue/publish")
    if is_json_output():
        stdout.print_json(data=data)
    else:
        stdout.print(data.get("external_url") or data["external_id"])


@issue.command(name="publish")
@opts.json_opt
@click.pass_obj
def issue_publish(finding_id: str, **kwargs):
    """Report the finding to GitHub through the channel its repository takes.

    A security advisory when the repository accepts private vulnerability reports,
    else a public issue that only links to the report on Satori.
    """
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")

    data = _publish(finding_id, "/external_issues/publish")
    if is_json_output():
        stdout.print_json(data=data)
    else:
        url = data.get("external_url") or data["external_id"]
        stdout.print(f"{CHANNEL_NAMES[data['kind']]}: {url}")


@issue.command(name="channel")
@opts.json_opt
@click.pass_obj
def issue_channel(finding_id: str, **kwargs):
    """Show how the finding's repository takes a report: advisory or issue."""
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")

    data = client.get(
        "/external_issues/report-channel", params={"finding_id": finding_id}
    ).json()
    if is_json_output():
        stdout.print_json(data=data)
    else:
        stdout.print(CHANNEL_NAMES[data["channel"]])


@issue.command(name="advisory")
@optgroup.group(cls=MutuallyExclusiveOptionGroup)
@optgroup.option("--publish", is_flag=True, help="Publish the draft advisory to GitHub")
@optgroup.option("--delete", is_flag=True, help="Delete the advisory")
@optgroup.option("--status", is_flag=True, help="Fetch remote GitHub advisory status")
@optgroup.option(
    "--improve",
    is_flag=True,
    help="Rewrite the draft's title/description into a comprehensive report with Claude Code",
)
@opts.json_opt
@click.pass_obj
def issue_advisory(
    finding_id: str, publish: bool, delete: bool, status: bool, improve: bool, **kwargs
):
    if finding_id is None:
        raise click.UsageError("Missing argument 'FINDING-ID'.")

    body = {"finding_id": finding_id}

    if improve:
        from ..utils.improve_report import UsageLimitError as ImproveUsageLimitError
        from ..utils.improve_report import improve_advisory

        try:
            report = improve_advisory(finding_id)
        except ImproveUsageLimitError as error:
            raise click.ClickException(
                "Claude usage limit reached; re-run to continue."
            ) from error
        if report is None:
            raise click.ClickException("Could not improve this advisory (see warnings above).")
        if is_json_output():
            stdout.print_json(data=report)
        else:
            stdout.print("Advisory improved")
            stdout.print(f"New title: {report['title']}")
        return

    if delete:
        res = client.request("DELETE", "/external_issues/security_advisory", json=body)
        data = res.json()
        if is_json_output():
            stdout.print_json(data=data)
        else:
            stdout.print("Advisory deleted")
            if warning := data.get("warning"):
                stderr.print(f"WARNING: {warning}")
        return

    if publish:
        try:
            res = client.post(
                "/external_issues/security_advisory/publish",
                json=body,
                timeout=30,
            )
        except HTTPStatusError as e:
            if (
                e.response.status_code == 409
                and "Private vulnerability reporting" in e.response.text
            ):
                raise click.ClickException(
                    "This repository does not take private vulnerability reports, "
                    "so it has no advisories. Publish the report as an issue with: "
                    f"satori issue {finding_id} publish"
                ) from e
            raise
        data = res.json()
        if is_json_output():
            stdout.print_json(data=data)
        else:
            stdout.print(data.get("external_url") or data["external_id"])
        return

    if status:
        list_res = client.get(
            "/external_issues",
            params={
                "finding_id": finding_id,
                "quantity": 1,
            },
        )
        items = list_res.json().get("items") or []
        if not items:
            raise click.UsageError("No security advisory found for this issue.")
        res = client.get(f"/external_issues/{items[0]['id']}/status")
        data = res.json()
        if is_json_output():
            stdout.print_json(data=data)
        else:
            stdout.print(data["status"])
        return

    try:
        res = client.post(
            "/external_issues/security_advisory",
            json=body,
            timeout=10,
        )
        data = res.json()
    except HTTPStatusError as e:
        if e.response.status_code != 409:
            raise
        list_res = client.get(
            "/external_issues",
            params={
                "finding_id": finding_id,
                "quantity": 1,
            },
        )
        items = list_res.json().get("items") or []
        if not items:
            raise
        data = items[0]

    timeline = client.get(f"/findings/{finding_id}/timeline").json()
    stdout.print(ExternalIssueWrapper(data, history=timeline))
    if not is_json_output():
        stdout.print(f"View on web: {advisory_url(data['id'])}")
        if not data.get("external_id"):
            stderr.print(
                "WARNING: Draft is not published yet. "
                f"Publish with: satori issue {finding_id} advisory --publish"
            )
