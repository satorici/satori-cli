import sys
import threading
import time
from typing import Optional

import rich_click as click
from rich import progress
from rich.live import Live
from rich.table import Table

from ..api import client
from ..constants import report_url
from ..exceptions import SatoriError
from ..models import Playbook
from ..utils import options as opts
from ..utils.arguments import Source, run_source_arg
from ..utils.console import (
    export_job_files,
    show_execution_output,
    show_raw_output,
    stderr,
    stdout,
    wait_job_until_finished,
)
from ..utils.format import is_json_output
from ..utils.misc import remove_none_values
from ..utils.notify import NotifySpecError, parse_notify_specs
from ..utils.repo import (
    MAX_WILDCARD_REPOSITORIES,
    is_wildcard_repo,
    normalize_repo_target,
)
from ..utils.verify_issue import list_finding_ids_for_execution
from ..utils.verify_issue import verify_findings as run_verify_findings
from ..utils.wrappers import (
    JobExecutionsWrapper,
    JobWrapper,
    PagedWrapper,
    ReportWrapper,
)
from .issue import list_issues


def _verify_executions(
    execution_ids: list[str], min_severity: str | None = None
) -> None:
    for execution_id in execution_ids:
        finding_ids = list_finding_ids_for_execution(execution_id)
        if not finding_ids:
            stderr.print(f"No findings to verify for execution {execution_id}.")
            continue
        stderr.print(
            f"Verifying {len(finding_ids)} finding(s) for execution {execution_id}…"
        )
        run_verify_findings(finding_ids, min_severity=min_severity)


def _require_first_execution_id(run_id) -> str:
    ids = _wait_execution_ids_for_job(run_id, quantity=1)
    if not ids:
        raise SatoriError(f"No executions found for run {run_id}")
    return ids[0]


def _execution_ids_for_job(job_id, quantity: int = 1) -> list[str]:
    items = client.get(
        "/executions", params={"job_id": job_id, "quantity": quantity}
    ).json()["items"]
    return [item["id"] for item in items]


def _wait_execution_ids_for_job(
    job_id, quantity: int = 1, attempts: int = 30, delay: float = 1.0
) -> list[str]:
    """Poll until executions exist; the backend creates them after the job is RUNNING."""
    ids: list[str] = []
    for _ in range(attempts):
        ids = _execution_ids_for_job(job_id, quantity)
        if len(ids) >= quantity:
            return ids
        time.sleep(delay)
    return ids


def _print_report_urls(execution_ids: list[str]) -> None:
    if is_json_output() or not execution_ids:
        return
    for execution_id in execution_ids:
        stdout.print(f"Report ID: {execution_id}")
        stdout.print(f"Report: {report_url(execution_id)}")


def _compact_job(job: dict, report_ids: list[str] | None = None) -> JobWrapper:
    return JobWrapper(job, compact=True, report_ids=report_ids or None)


def _print_skipped_repositories(job: dict) -> None:
    data = job.get("repository_data") or {}
    for skipped in data.get("skipped") or []:
        stderr.print(
            f"WARNING: skipped {skipped.get('repository')}: {skipped.get('reason')}"
        )
    if truncated := data.get("truncated"):
        stderr.print(
            f"WARNING: {truncated} more repositories were left out "
            f"(limit {MAX_WILDCARD_REPOSITORIES})"
        )
    if error := data.get("error"):
        stderr.print(f"WARNING: {error}")


def _show_execution(
    execution_id: str,
    *,
    show_stdout: bool,
    show_stderr: bool,
    show_output: bool,
    show_report: bool,
    show_issues: bool,
) -> None:
    if show_stdout:
        stderr.print(f"Execution {execution_id} stdout:")
        show_raw_output(execution_id, "stdout")

    if show_stderr:
        stderr.print(f"Execution {execution_id} stderr:")
        show_raw_output(execution_id, "stderr")

    if show_output:
        stderr.print(f"Execution {execution_id} output:")
        show_execution_output(execution_id)

    if show_report:
        res = client.get(f"/executions/{execution_id}")
        execution = res.json()
        if report := execution.get("report"):
            if detail := report.get("detail"):
                stdout.print(ReportWrapper(detail))
            else:
                stderr.print("No report detail available for this execution.")
        else:
            stderr.print("No report available for this execution.")

    if show_issues:
        list_issues(page=1, quantity=200, execution_id=execution_id)


def _reject_run_only_flags(flags: dict[str, bool], target: str) -> None:
    if used := [name for name, given in flags.items() if given]:
        raise click.UsageError(f"{', '.join(used)} not supported for {target}")


@click.command()
@run_source_arg
@opts.playbook_opt
@click.option("--count", default=1, show_default=True)
@opts.sync_opt
@opts.region_filter_opt
@opts.input_opt
@opts.split_opt
@opts.data_file_opt
@opts.env_opt
@click.option("--tag", "-t", "tags", multiple=True, type=(str, str))
@click.option("--output", "-o", "show_output", is_flag=True)
@click.option("--live-output", is_flag=True)
@click.option("--repository", "--repo", "repository")
@click.option("--report", "show_report", is_flag=True)
@click.option("--issues", "show_issues", is_flag=True)
@click.option(
    "--verify",
    "verify_findings",
    is_flag=True,
    help="After the run finishes, verify every finding with Claude Code (TP/FP).",
)
@click.option(
    "--min-severity",
    "min_severity",
    default=None,
    help="With --verify, only verify findings at or above this severity (e.g. High).",
)
@click.option("--stdout", "show_stdout", is_flag=True)
@click.option("--stderr", "show_stderr", is_flag=True)
@click.option("--save-files", is_flag=True)
@click.option("--delete-report", is_flag=True)
@click.option(
    "--save-report",
    type=bool,
    deprecated="--save-report is deprecated, use --delete-report instead",
)
@click.option("--delete-output", is_flag=True)
@click.option(
    "--save-output",
    type=bool,
    deprecated="--save-output is deprecated, use --delete-output instead",
)
@click.option("--files", "-f", "get_files", is_flag=True)
@opts.timeout_opt
@click.option("--expire")
@click.option(
    "--notify",
    "notify_specs",
    multiple=True,
    help=(
        "Notification rule replacing playbook settings.notify. "
        "Repeatable. Format: result=fail,severity=high,critical,to=slack://W:C "
        "or to=email://user@example.com or to=discord://CHANNEL "
        "or to=telegram://CHAT_ID or to=webhook://NAME (see `webhook add`) "
        "(status= is accepted but ignored). watch=issue-status,finish picks when "
        "it fires: on True Positive (TP) and/or execution finish (default)."
    ),
)
@opts.cpu_opt
@opts.memory_opt
@opts.image_opt
@opts.os_opt
@opts.json_opt
@opts.visibility_opt
def run(
    source: Optional[Source],
    playbook: Optional[Playbook],
    region_filter: tuple[str],
    count: int,
    sync: bool,
    show_output: bool,
    live_output: bool,
    show_report: bool,
    show_issues: bool,
    verify_findings: bool,
    min_severity: str | None,
    show_stdout: bool,
    show_stderr: bool,
    delete_report: bool,
    save_report: bool | None,
    delete_output: bool,
    save_output: bool | None,
    save_files: bool,
    get_files: bool,
    input: Optional[dict[str, list[str]]],
    split: Optional[dict[str, str]],
    data_file: Optional[tuple[str]],
    repository: Optional[str],
    env: Optional[dict[str, str]],
    cpu: Optional[int],
    memory: Optional[int],
    image: Optional[str],
    os_: str | None,
    visibility: Optional[str],
    tags: Optional[tuple[tuple[str, str]]],
    timeout: Optional[int],
    expire: str | None,
    notify_specs: tuple[str, ...],
    **kwargs,
):
    """Run a playbook remotely.

    SOURCE may be a regular source, a playbook alias (codeql, jsspector,
    pyspector or semgrep; aliases run against the current directory, and
    ./codeql is a folder of that name), or owner/repo when that path does not
    exist locally. For owner/repo without --playbook / -p, the API uses the
    repository root .satori.yml. SOURCE may be omitted when --repo is given
    (same scan behavior).

    --repo owner/* (or --repo owner) scans the HEAD of every repository of
    owner in one job, each with its own root .satori.yml unless a playbook is
    given. Wildcards are only accepted through --repo.
    """
    if source is None and not repository:
        raise click.UsageError("Missing argument 'SOURCE'. Provide SOURCE or --repo.")
    if repository:
        repository = normalize_repo_target(repository)

    try:
        notify = parse_notify_specs(notify_specs)
    except NotifySpecError as exc:
        raise click.BadParameter(str(exc), param_hint="--notify") from exc
    input = opts.apply_splits(input, split)
    input = opts.apply_data_files(input, data_file)
    # Overwrite delete_report and delete_output with save_report and save_output
    if save_report is not None:
        delete_report = not save_report
        save_report = None
    if save_output is not None:
        delete_output = not save_output
        save_output = None

    if (show_output or live_output) and count > 1:
        stderr.print("WARNING: Only first execution output will be shown")

    if source is not None and source.type == "REPO":
        if repository and repository != source._arg:
            raise click.UsageError(
                f"Conflicting repositories: SOURCE is {source._arg!r} "
                f"but --repo is {repository!r}"
            )
        repository = source._arg

    container_settings = {}

    if local_playbook := playbook or (source.playbook if source else None):
        input = local_playbook.get_inputs_from_env(input)
        container_settings = remove_none_values(local_playbook.container_settings)

        if timeout is None:
            timeout = local_playbook.execution_timeout

    container_settings.update(
        remove_none_values(
            {
                "cpu": cpu,
                "memory": memory,
                "image": image,
                "os": os_.lower() if os_ else None,
                "environment_variables": env,
            }
        )
    )

    # Only a run job takes these; a scan or a monitor would drop them silently
    run_only_flags = {
        "--count": count > 1,
        "--notify": bool(notify),
        "--expire": expire is not None,
        "--save-files": save_files,
        "--delete-report": delete_report,
        "--delete-output": delete_output,
        "--files": get_files,
    }
    # Checked before the playbook is uploaded
    if local_playbook and local_playbook.monitor_expression:
        _reject_run_only_flags(
            run_only_flags, "a playbook with a cron or rate schedule"
        )
    elif repository:
        _reject_run_only_flags(run_only_flags, "a repository scan")

    if playbook:
        playbook_data = playbook.playbook_data()
    elif source is None or source.type == "REPO":
        playbook_data = None
    else:
        playbook_data = source.playbook_data()

    if tags:
        tags_obj = {k: v for k, v in tags}
    else:
        tags_obj = {}

    if (local_playbook := playbook or (source.playbook if source else None)) and (
        expression := local_playbook.monitor_expression
    ):
        monitor_body = {
            "playbook_source": playbook_data,
            "parameters": input,
            "regions": list(region_filter),
            "expression": expression,
            "container_settings": remove_none_values(container_settings),
            "with_files": bool(source and source.type in ("DIR", "SCRIPT")),
            "visibility": visibility or "PRIVATE",
            "tags": tags_obj,
            "execution_timeout": timeout,
        }

        monitor = client.post("/jobs/monitors", json=monitor_body).json()

        if files_upload := monitor.get("files_upload"):
            if source is None:
                raise SatoriError("Files upload requires a SOURCE")
            source.upload_files(files_upload)

        stdout.print(JobWrapper(monitor))
        sys.exit(0)

    if repository:
        scan_body = {
            "parameters": input,
            "regions": list(region_filter),
            "repository_data": {"repository": repository},
            "criteria": {"quantity": 1},
            "container_settings": remove_none_values(container_settings),
            "visibility": visibility or "PRIVATE",
            "tags": tags_obj,
            "execution_timeout": timeout,
        }
        if playbook_data is not None:
            scan_body["playbook_source"] = playbook_data
        scan_job = client.post("/jobs/scans", json=scan_body).json()
        wildcard = is_wildcard_repo(repository)
        # A wildcard scan resolves its repositories in the background, so its
        # executions only show up once it is RUNNING
        report_ids = (
            [] if wildcard else _wait_execution_ids_for_job(scan_job["id"], quantity=1)
        )
        stdout.print(_compact_job(scan_job, report_ids))

        needs_execution = (
            show_stdout
            or show_stderr
            or show_output
            or show_report
            or show_issues
            or verify_findings
        )
        if sync or needs_execution:
            wait_job_until_finished(scan_job["id"])

        if wildcard and (sync or needs_execution):
            _print_skipped_repositories(client.get(f"/jobs/{scan_job['id']}").json())
            report_ids = _execution_ids_for_job(
                scan_job["id"], quantity=MAX_WILDCARD_REPOSITORIES
            )

        if needs_execution:
            if wildcard:
                if not report_ids:
                    raise SatoriError(f"No executions found for scan {scan_job['id']}")
                execution_ids = report_ids
            else:
                execution_ids = [
                    report_ids[0]
                    if report_ids
                    else _require_first_execution_id(scan_job["id"])
                ]

            for execution_id in execution_ids:
                _show_execution(
                    execution_id,
                    show_stdout=show_stdout,
                    show_stderr=show_stderr,
                    show_output=show_output,
                    show_report=show_report,
                    show_issues=show_issues,
                )

            if verify_findings:
                _verify_executions(report_ids or execution_ids, min_severity)
        return

    body = {
        "playbook_source": playbook_data,
        "parameters": input,
        "regions": list(region_filter),
        "count": count,
        "save_files": get_files or save_files,
        "save_report": not delete_report,
        "save_output": not delete_output,
        "container_settings": remove_none_values(container_settings),
        "with_files": source.type in ("DIR", "SCRIPT"),
        "repository": repository,
        "visibility": visibility or "PRIVATE",
        "tags": tags_obj,
        "execution_timeout": timeout,
        "expire": expire,
        "notify": notify,
    }

    run = client.post("/jobs/runs", json=body).json()

    if files_upload := run["files_upload"]:
        source.upload_files(files_upload)

    run_id = run["id"]
    report_ids = _wait_execution_ids_for_job(run_id, quantity=count)
    # announce the report id(s) as soon as the executions exist -- before a --sync run blocks on
    # completion -- so the run can be opened while it is still going
    _print_report_urls(report_ids)

    if (
        sync
        or show_output
        or get_files
        or show_report
        or show_issues
        or verify_findings
        or show_stderr
        or show_stdout
        or live_output
    ):
        live_console = (
            stderr
            if show_output
            or show_report
            or show_issues
            or verify_findings
            or show_stderr
            or show_stdout
            else stdout
        )

        p = progress.Progress(
            progress.SpinnerColumn("dots2"),
            progress.TimeElapsedColumn(),
            console=stderr,
        )
        p.add_task("")

        grid = Table.grid("")
        grid.add_row(_compact_job(run, report_ids))
        grid.add_row(p)

        with Live(grid, console=live_console, refresh_per_second=10) as live:

            def show_live_output():
                execution_id = report_ids[0] if report_ids else None

                while execution_id is None:
                    res = client.get(
                        "/executions", params={"job_id": run_id, "quantity": 1}
                    )

                    if items := res.json()["items"]:
                        execution_id = items[0]["id"]
                        break

                    time.sleep(5)

                show_execution_output(execution_id, live.console)

            if live_output:
                output_thread = threading.Thread(target=show_live_output, daemon=True)
                output_thread.start()

            with client.sse(f"jobs/runs/{run_id}/status", timeout=None) as es:
                for sse in es:
                    if sse.event == "ping":
                        continue

                    run["status"] = sse.data

                    grid = Table.grid("")
                    grid.add_row(_compact_job(run, report_ids))
                    grid.add_row(p)

                    live.update(grid)

                    if run["status"] in ("FINISHED", "CANCELED"):
                        break
    else:
        stdout.print(_compact_job(run, report_ids))
        sys.exit(0)

    needs_execution = (
        show_stdout
        or show_stderr
        or show_output
        or (show_report and count == 1)
        or (show_issues and count == 1)
    )

    execution_id = report_ids[0] if report_ids else None

    if needs_execution:
        if execution_id is None:
            execution_id = _require_first_execution_id(run_id)

        if show_stdout:
            stderr.print(f"Execution {execution_id} stdout:")
            show_raw_output(execution_id, "stdout")

        if show_stderr:
            stderr.print(f"Execution {execution_id} stderr:")
            show_raw_output(execution_id, "stderr")

        if show_output:
            stderr.print(f"Execution {execution_id} output:")
            show_execution_output(execution_id)

    if get_files:
        export_job_files(run_id)

    if show_report:
        if count == 1:
            if execution_id is None:
                execution_id = _require_first_execution_id(run_id)
            res = client.get(f"/executions/{execution_id}")
            execution = res.json()
            if report := execution.get("report"):
                if detail := report.get("detail"):
                    stdout.print(ReportWrapper(detail))
                else:
                    stderr.print("No report detail available for this execution.")
            else:
                stderr.print("No report available for this execution.")
        else:
            res = client.get("/executions", params={"job_id": run_id})
            executions = res.json()
            _print_report_urls([item["id"] for item in executions["items"]])
            stdout.print(
                PagedWrapper(
                    executions, 1, len(executions["items"]), JobExecutionsWrapper
                )
            )

    if show_issues and count == 1:
        if execution_id is None:
            execution_id = _require_first_execution_id(run_id)
        list_issues(page=1, quantity=200, execution_id=execution_id)

    if verify_findings:
        ids = report_ids
        if not ids:
            ids = _wait_execution_ids_for_job(run_id, quantity=count)
        if not ids:
            raise SatoriError(f"No executions found for run {run_id}")
        _verify_executions(ids, min_severity)
