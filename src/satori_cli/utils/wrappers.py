import json
import sys
from datetime import datetime, timedelta
from itertools import groupby
from math import floor
from typing import Generic, TypeVar

from rich.console import Console, ConsoleOptions, RenderResult
from rich.panel import Panel
from rich.segment import Segment
from rich.table import Column, Table

if sys.version_info < (3, 11):
    from typing_extensions import TypedDict
else:
    from typing import TypedDict

from ..constants import report_url
from ..utils.format import is_json_output
from ..utils.highlight import highlight_result, highlight_text

T = TypeVar("T")


# Public IDs of jobs, executions, findings and advisories are 21 characters
ID_COLUMN = {"min_width": 21, "no_wrap": True}


def _ref(public_id: str | None) -> str:
    """A reference to another row; null when the caller can't see that row."""
    return public_id or "N/A"


class Wrapper(Generic[T]):
    def __init__(self, obj: T):
        self.obj = obj

    def __rich_console__(
        self, console: Console, options: ConsoleOptions
    ) -> RenderResult:
        raise NotImplementedError


W = TypeVar("W", bound=Wrapper)


def has_json_output(cls: type[W]):
    orig = cls.__rich_console__

    def __rich_console__(self: W, console: Console, options: ConsoleOptions):
        if is_json_output():
            console.out(json.dumps(self.obj, indent=2))
        else:
            yield from orig(self, console, options)

    cls.__rich_console__ = __rich_console__

    return cls


def job_repository(job: dict) -> str | None:
    """The repository a job ran on: a scan keeps it in repository_data, others in repository."""
    if job["type"] == "SCAN":
        return (job.get("repository_data") or {}).get("repository")
    return job.get("repository")


def command_generator(job: dict):
    job_type: str = job["type"]

    if job_type == "MONITOR":
        return f"satori run {job['playbook_source']}"

    if job_type == "SCAN":
        repository = job["repository_data"]["repository"]
        command = ["satori", "scan"]
        if repository.endswith("/*"):
            command.append(f"'{repository}'")
        else:
            command.append(repository)
        # Wildcard scans without a playbook run each repository's own .satori.yml
        if job["playbook_source"] != "repo://.satori.yml":
            command.append(job["playbook_source"])
        if quantity := (job.get("criteria") or {}).get("quantity"):
            command.extend(["-q", str(quantity)])
        return " ".join(command)

    return f"satori {job_type.lower()} {job['playbook_source']}"


def _wildcard_scan_rows(job: dict) -> list[tuple[str, str]]:
    """Repositories scanned and left out by a wildcard (owner/*) scan."""
    data = job.get("repository_data") or {}
    if not data.get("wildcard"):
        return []

    rows = []
    if (repositories := data.get("repositories")) is not None:
        rows.append(("Repositories", str(len(repositories))))
    for skipped in data.get("skipped") or []:
        rows.append(("Skipped", f"{skipped.get('repository')}: {skipped.get('reason')}"))
    if truncated := data.get("truncated"):
        rows.append(("Not scanned", f"{truncated} more over the limit"))
    if error := data.get("error"):
        rows.append(("Error", str(error)))
    return rows


@has_json_output
class JobWrapper(Wrapper[dict]):
    def __init__(
        self,
        obj: dict,
        *,
        compact: bool = False,
        report_ids: list[str] | None = None,
    ):
        super().__init__(obj)
        self.compact = compact
        self.report_ids = report_ids

    def __rich_console__(self, console, options):
        job = self.obj
        job_type = job["type"]

        job_grid = Table.grid(Column(style="bold"), Column(), padding=(0, 2))

        if not self.compact:
            if job_type != "GITHUB":
                job_grid.add_row("Command", highlight_text(command_generator(job)))

            job_grid.add_row("Type", highlight_text(job_type.capitalize()))
            job_grid.add_row("Playbook source", highlight_text(job["playbook_source"]))

        job_grid.add_row("Visibility", highlight_text(job["visibility"].capitalize()))
        if repository := job_repository(job):
            job_grid.add_row("Repository", highlight_text(repository))
        job_grid.add_row("Created at", ISODateTime(job["created_at"]))

        if status := job.get("status"):
            finished_job = job_type in ("RUN", "SCAN") and status == "FINISHED"

            if finished_job and job["finished_at"]:
                job_grid.add_row("Finished at", ISODateTime(job["finished_at"]))

            job_grid.add_row(
                "Status", highlight_text(status.capitalize().replace("_", " "))
            )

            if finished_job:
                result = highlight_text("Fail" if job["failed_reports"] else "Pass")
            else:
                result = highlight_text("N/A")

            if job["type"] == "RUN":
                job_grid.add_row("Execution count", highlight_text(str(job["count"])))
                job_grid.add_row("Result", result)

            if job["type"] == "SCAN" and not self.compact:
                for label, value in _wildcard_scan_rows(job):
                    job_grid.add_row(label, highlight_text(value))

            if job["type"] == "MONITOR":
                job_grid.add_row(
                    "Schedule expression", highlight_text(str(job["expression"]))
                )

        if estimated_cost := job.get("estimated_cost"):
            job_grid.add_row(
                "Estimated cost", highlight_text(f"USD {estimated_cost:.6f}")
            )

        if self.report_ids:
            for report_id in self.report_ids:
                job_grid.add_row("Report ID", highlight_text(str(report_id)))
                job_grid.add_row("Report", highlight_text(report_url(report_id)))

        yield Panel(job_grid, title=f"Job {job['id']}", title_align="left")


class JobExecutionsWrapper(Wrapper[list]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("Report id", **ID_COLUMN)
        table.add_column("Created at")
        table.add_column("Region")
        table.add_column("Status")
        table.add_column("Visibility")
        table.add_column("Result")

        for execution in self.obj:
            if report := execution["data"].get("report"):
                result = highlight_text("Fail" if report["fails"] else "Pass")
            else:
                result = highlight_text("N/A")

            table.add_row(
                str(execution["id"]),
                ISODateTime(execution["created_at"]),
                execution["data"].get("region", "N/A"),
                highlight_text(execution["status"].capitalize().replace("_", " ")),
                execution["visibility"].capitalize(),
                result,
            )

        yield table


class JobListWrapper(Wrapper[list]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("Id", **ID_COLUMN)
        table.add_column("Playbook source")
        table.add_column("Schedule")
        table.add_column("Repository")
        table.add_column("Status")
        table.add_column("Visibility")
        table.add_column("Created at")

        for job in self.obj:
            job_type = job["type"]
            schedule = job.get("expression", "N/A") if job_type == "MONITOR" else "N/A"
            repository = job_repository(job) or "N/A"

            table.add_row(
                str(job["id"]),
                job["playbook_source"],
                schedule,
                repository,
                job["status"].capitalize().replace("_", " "),
                job["visibility"].capitalize(),
                ISODateTime(job["created_at"]),
            )

        yield table


class SshSessionsListWrapper(Wrapper[list]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("Id")
        table.add_column("Status")
        table.add_column("Region")
        table.add_column("Image")
        table.add_column("Host")
        table.add_column("Created at")
        table.add_column("Finished at")

        for session in self.obj:
            region = session.get("region")
            if region is None and session.get("regions"):
                region = ", ".join(session["regions"])

            table.add_row(
                str(session["id"]),
                session["status"].capitalize().replace("_", " "),
                region or "N/A",
                session["container_settings"]["image"],
                session.get("host") or "N/A",
                ISODateTime(session["created_at"]),
                ISODateTime(session["finished_at"])
                if session.get("finished_at")
                else "N/A",
            )

        yield table


class RepoListWrapper(Wrapper[list]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("Full name")
        table.add_column("Visibility")
        table.add_column("Playbook")
        table.add_column("Status")
        table.add_column("Result")

        for repo in self.obj:
            last = repo.get("last_execution")
            playbook = last["playbook_source"] if last else "N/A"
            status = (
                last["status"].capitalize().replace("_", " ") if last else "N/A"
            )
            if not last or last.get("total_fails") is None:
                result = highlight_text("N/A")
            else:
                fails = last["total_fails"]
                result = highlight_text("Pass" if fails == 0 else f"Fail({fails})")

            table.add_row(
                repo["full_name"],
                "Private" if repo["private"] else "Public",
                playbook,
                status,
                result,
            )

        yield table


_RISK_LABELS = {
    0: "Blocker",
    1: "Critical",
    2: "High",
    3: "Medium",
    4: "Low",
    5: "Info",
}


def _exploitability_text(value: object) -> str:
    if not isinstance(value, str):
        return "N/A"
    return value.capitalize().replace("_", " ")


class IssueListWrapper(Wrapper[list]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("ID", **ID_COLUMN)
        table.add_column("Title", ratio=6, no_wrap=True, overflow="ellipsis")
        table.add_column("Status", min_width=6, max_width=7)
        table.add_column("Source", min_width=6, max_width=7)
        table.add_column("Risk", min_width=6, max_width=7)
        # Only the findings listing names the repository
        with_repository = any(finding.get("repository") for finding in self.obj)
        if with_repository:
            table.add_column("Repo", ratio=3, no_wrap=True, overflow="ellipsis")
        table.add_column("Exploitability", min_width=11, max_width=16)
        table.add_column("Created at", ratio=2, no_wrap=True)

        for finding in self.obj:
            severity = finding.get("severity")
            if severity is None:
                risk = "N/A"
            else:
                label = _RISK_LABELS.get(severity, str(severity))
                style = _SEVERITY_STYLE.get(label.upper(), "")
                risk = f"[{style}]{label}[/{style}]" if style else label

            table.add_row(
                str(finding["id"]),
                finding["title"],
                finding["status"],
                finding["source"].capitalize(),
                risk,
                *([finding.get("repository") or ""] if with_repository else []),
                _exploitability_text(finding.get("exploitability")),
                ISODateTime(finding["created_at"]),
            )

        yield table


_EXTERNAL_ISSUE_KINDS = {"SECURITY_ADVISORY": "Advisory", "ISSUE": "Issue"}
_LAST_WORDS = {"OTHER": "They replied", "REPORTER": "We replied"}


def _external_issue_status(item: dict) -> str:
    """GitHub's state as of the last sync; a report never synced is just published."""
    if not item.get("external_id"):
        return "Unpublished"
    return (item.get("remote_state") or "published").capitalize()


def _last_comment(item: dict) -> str | None:
    if not (at := item.get("last_comment_at")):
        return None
    when = to_datetime(at).strftime("%Y-%m-%d %H:%M")
    return f"{item.get('last_comment_by') or 'someone'}, {when}"


class ExternalIssueListWrapper(Wrapper[list]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("ID", **ID_COLUMN)
        table.add_column("Created")
        table.add_column("Execution", **ID_COLUMN)
        table.add_column("Repo")
        table.add_column("Title")
        table.add_column("Kind")
        table.add_column("Severity")
        table.add_column("Status")
        table.add_column("Last comment")
        table.add_column("Last word")

        for item in self.obj:
            severity = item.get("severity")
            if severity is None:
                severity_text = "N/A"
            else:
                label = str(severity).capitalize()
                style = _SEVERITY_STYLE.get(label.upper(), "")
                severity_text = f"[{style}]{label}[/{style}]" if style else label

            table.add_row(
                str(item["id"]),
                ISODateTime(item["created_at"]),
                _ref(item["execution_id"]),
                item.get("repository") or "N/A",
                item["title"],
                _EXTERNAL_ISSUE_KINDS.get(item.get("kind"), "N/A"),
                severity_text,
                _external_issue_status(item),
                _last_comment(item) or "",
                _LAST_WORDS.get(item.get("last_word"), ""),
            )

        yield table


@has_json_output
class ExternalIssueWrapper(Wrapper[dict]):
    def __init__(self, obj: dict, *, history: list[dict] | None = None):
        data = dict(obj)
        data["history"] = history if history is not None else []
        super().__init__(data)

    def __rich_console__(self, console, options):
        item = self.obj
        grid = Table.grid(padding=(0, 2))

        severity = item.get("severity")
        if severity is None:
            severity_text = "N/A"
        else:
            label = str(severity).capitalize()
            style = _SEVERITY_STYLE.get(label.upper(), "")
            severity_text = f"[{style}]{label}[/{style}]" if style else label

        grid.add_row("Title", item["title"])
        grid.add_row("Kind", item["kind"].capitalize().replace("_", " "))
        grid.add_row("Provider", item["provider"].capitalize())
        grid.add_row("Severity", severity_text)
        grid.add_row("Visibility", item["visibility"].capitalize())
        grid.add_row("Execution", _ref(item["execution_id"]))
        grid.add_row("Finding", _ref(item["finding_id"]))
        grid.add_row("External ID", item.get("external_id") or "N/A")
        grid.add_row("External URL", item.get("external_url") or "N/A")
        grid.add_row("Created at", ISODateTime(item["created_at"]))
        if item.get("external_id"):
            grid.add_row("GitHub state", _external_issue_status(item))
        if reported_at := item.get("reported_at"):
            grid.add_row("Reported at", ISODateTime(reported_at))
        if last_comment := _last_comment(item):
            last_word = _LAST_WORDS.get(item.get("last_word"))
            grid.add_row(
                "Last comment", f"{last_comment} ({last_word})" if last_word else last_comment
            )
        if synced_at := item.get("remote_synced_at"):
            grid.add_row("Synced at", ISODateTime(synced_at))

        yield Panel(grid, title=f"Advisory {item['id']}", title_align="left")

        if description := item.get("description"):
            yield Panel(description, title="Description", title_align="left")

        if history := item.get("history"):
            history_grid = Table.grid()
            for entry in history:
                history_grid.add_row(_format_history_entry(entry))
            yield Panel(history_grid, title="History", title_align="left")


@has_json_output
class IssueWrapper(Wrapper[dict]):
    def __init__(self, obj: dict, *, history: list[dict] | None = None):
        data = dict(obj)
        data["history"] = history if history is not None else []
        super().__init__(data)

    def __rich_console__(self, console, options):
        finding = self.obj
        grid = Table.grid(padding=(0, 2))

        severity = finding.get("severity")
        if severity is None:
            risk = "N/A"
        else:
            label = _RISK_LABELS.get(severity, str(severity))
            style = _SEVERITY_STYLE.get(label.upper(), "")
            risk = f"[{style}]{label}[/{style}]" if style else label

        grid.add_row("Title", finding["title"])
        grid.add_row("Status", finding["status"])
        exploitability = finding.get("exploitability")
        grid.add_row(
            "Exploitability",
            _exploitability_text(exploitability),
        )
        grid.add_row("Risk", risk)
        grid.add_row("Source", finding["source"].capitalize())
        grid.add_row("Execution", _ref(finding["execution_id"]))
        grid.add_row("Created at", ISODateTime(finding["created_at"]))

        if assignee_id := finding.get("assignee_id"):
            grid.add_row("Assignee", str(assignee_id))

        yield Panel(grid, title=f"Issue {finding['id']}", title_align="left")

        if snapshot := finding.get("snapshot"):
            snapshot_grid = Table.grid(padding=(0, 2))
            if isinstance(snapshot, dict):
                for key, value in snapshot.items():
                    if value is None:
                        rendered = "N/A"
                    elif key == "asserts" and isinstance(value, list):
                        lines = [
                            _format_assert_snapshot_item(item) for item in value
                        ]
                        rendered = "\n".join(line for line in lines if line) or "N/A"
                    elif isinstance(value, (dict, list)):
                        rendered = json.dumps(value)
                    else:
                        rendered = str(value)
                    snapshot_grid.add_row(f"{key}:", rendered)
            else:
                snapshot_grid.add_row(str(snapshot))
            yield Panel(snapshot_grid, title="Snapshot", title_align="left")

        if history := finding.get("history"):
            history_grid = Table.grid()
            for entry in history:
                history_grid.add_row(_format_history_entry(entry))
            yield Panel(history_grid, title="History", title_align="left")


def _format_history_entry(entry: dict) -> str:
    when = to_datetime(entry["created_at"]).strftime("%Y-%m-%d %H:%M")
    return f"{when} {_history_phrase(entry)}"


def _format_assert_snapshot_item(item: object) -> str:
    if not isinstance(item, dict):
        return str(item)
    name = item.get("assert")
    if not isinstance(name, str) or not name.strip():
        return json.dumps(item)
    expected = item.get("expected")
    status = item.get("status")
    expected_text = (
        expected.strip()
        if isinstance(expected, str) and expected.strip()
        else str(expected) if expected is not None else "?"
    )
    status_text = (
        status.strip()
        if isinstance(status, str) and status.strip()
        else "Fail"
    )
    line = f"{name.strip()}: expected {expected_text} ({status_text})"
    count = item.get("count")
    if isinstance(count, int) and count > 1:
        line = f"{line} ×{count}"
    return line


def _history_phrase(entry: dict) -> str:
    who = entry.get("display_name")
    who = who.strip() if isinstance(who, str) and who.strip() else None
    prefix = f"{who} " if who else ""

    if entry.get("kind") == "comment":
        return f'{prefix}said "{entry["body"]}"'

    event_type = entry.get("type") or ""
    payload = entry.get("payload") or {}

    if event_type == "STATUS_CHANGED":
        status = str(payload.get("to", "")).lower()
        return f"{prefix}changed the status to {status}"
    if event_type == "SEVERITY_CHANGED":
        return f"{prefix}changed the severity to {payload.get('to')}"
    if event_type == "ASSIGNED":
        assignee = payload.get("to")
        if assignee is None:
            return f"{prefix}unassigned the issue"
        return f"{prefix}changed the assignee to {assignee}"
    if event_type == "CREATED":
        return f"{prefix}created the issue" if who else "created the issue"
    if event_type == "AI_ANALYSIS_ADDED":
        return f"{prefix}added an AI analysis"

    return f"{prefix}{event_type.lower().replace('_', ' ')}".rstrip()


def to_datetime(s: str):
    orig = s if s.endswith(("Z", "+00:00")) else s + "Z"

    try:
        return datetime.strptime(orig, "%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        return datetime.strptime(orig, "%Y-%m-%dT%H:%M:%S%z")


class ISODateTime(Wrapper[str]):
    def __rich_console__(self, console, options):
        yield highlight_text(to_datetime(self.obj).strftime("%Y-%m-%d %H:%M:%S"))


@has_json_output
class ExecutionWrapper(Wrapper[dict]):
    def __rich_console__(self, console, options):
        job = self.obj["job"]
        data = self.obj["data"]
        report = self.obj["report"]

        grid = Table.grid(Column(ratio=1), Column(ratio=1), expand=True)

        execution_grid = Table.grid(Column(style="bold"), Column(), padding=(0, 2))
        execution_grid.add_row(
            "Status", highlight_text(self.obj["status"].capitalize())
        )
        execution_grid.add_row(
            "Visibility", highlight_text(self.obj["visibility"].capitalize())
        )
        execution_grid.add_row("Report URL", highlight_text(report_url(self.obj["id"])))

        if region := data.get("region"):
            execution_grid.add_row("Region", highlight_text(region))

        execution_grid.add_row("Created at", ISODateTime(self.obj["created_at"]))

        if started_at := data.get("timestamps", {}).get("startedAt"):
            execution_grid.add_row("Started at", ISODateTime(started_at))
        if stopped_at := data.get("timestamps", {}).get("executionStoppedAt"):
            execution_grid.add_row("Stopped at", ISODateTime(stopped_at))

        job_grid = Table.grid(Column(style="bold"), Column(), padding=(0, 2))
        job_grid.add_row("Type", highlight_text(job["type"].capitalize()))
        job_grid.add_row("Visibility", highlight_text(job["visibility"].capitalize()))
        job_grid.add_row("Created at", ISODateTime(job["created_at"]))
        job_grid.add_row("Playbook source", highlight_text(job["playbook_source"]))

        grid.add_row(
            execution_grid,
            Panel(job_grid, title=f"Job {job['id']}", title_align="left"),
        )

        yield Panel(grid, title=f"Execution {self.obj['id']}", title_align="left")

        if report and report.get("detail"):
            yield ReportWrapper(report["detail"])


class PagedResponse(Generic[T], TypedDict):
    total: int
    items: list[T]


@has_json_output
class PagedWrapper(Wrapper[PagedResponse[W]]):
    def __init__(self, obj, page: int, quantity: int, items_wrapper: type[W]):
        self._wrapper = items_wrapper
        self.page = page
        self.quantity = quantity
        super().__init__(obj)

    def __rich_console__(self, console, options):
        yield self._wrapper(self.obj["items"])
        yield f"Page {self.page} of {floor(self.obj['total'] / self.quantity)} | Total: {self.obj['total']}"


class ExecutionListWrapper(Wrapper[dict]):
    def __rich_console__(self, console, options):
        table = Table(expand=True)
        table.add_column("Id", **ID_COLUMN)
        table.add_column("Playbook source")
        table.add_column("Parameters")
        table.add_column("Status")
        table.add_column("Visibility")
        table.add_column("Job type")
        table.add_column("Result")
        table.add_column("Run time")
        table.add_column("Created at")

        for execution in self.obj:
            if report := execution["report"]:
                result = highlight_text("Fail" if report["total_fails"] else "Pass")
            else:
                result = highlight_text("N/A")

            job = execution["job"]

            timestamps: dict[str, int] = execution["data"].get("timestamps", {})
            run_time = "N/A"

            if timestamps.get("execution_started_at") and timestamps.get(
                "execution_finished_at"
            ):
                run_time = str(
                    timedelta(
                        seconds=max(
                            0,
                            timestamps["execution_finished_at"]
                            - timestamps["execution_started_at"],
                        )
                    )
                )

            if job["type"] == "LOCAL" and "results_uploaded_at" in timestamps:
                run_time = str(
                    timedelta(
                        seconds=max(
                            0,
                            timestamps["results_uploaded_at"]
                            - to_datetime(job["created_at"]).timestamp(),
                        )
                    )
                )

            parameters = ""

            if job["parameters"] is not None:
                parameters = " ".join(
                    f"{k}={','.join(v)}" for k, v in job["parameters"].items()
                )

            table.add_row(
                str(execution["id"]),
                job["playbook_source"],
                parameters,
                execution["status"].capitalize().replace("_", " "),
                execution["visibility"].capitalize(),
                job["type"].capitalize(),
                result,
                run_time,
                ISODateTime(execution["created_at"]),
            )

        yield table


@has_json_output
class ReportWrapper(Wrapper[list[dict]]):
    def __rich_console__(self, console, options):
        has_asserts = any(detail.get("asserts") for detail in self.obj)

        if has_asserts:
            table = Table(
                Column("Test", ratio=1),
                Column("Assert", ratio=1),
                Column("Assert value", ratio=1),
                Column("Result", ratio=1),
                expand=True,
            )

            for detail in self.obj:
                check = "✅" if detail["test_status"] == "Pass" else "❌"
                test_name = check + " " + ":".join(detail["test"].split(" > "))
                asserts = detail.get("asserts") or []

                if not asserts:
                    table.add_row(
                        test_name,
                        "",
                        "",
                        highlight_result(detail["test_status"]),
                    )
                    table.add_section()
                    continue

                grouped_asserts = groupby(asserts, lambda x: x["assert"])
                for name, valresults in grouped_asserts:
                    values = list(valresults)
                    expected = "\n".join([str(val["expected"]) for val in values])
                    status = highlight_result(
                        "\n".join([str(val["status"]) for val in values])
                    )

                    table.add_row(test_name, name.lstrip("assert"), expected, status)
                    test_name = ""

                table.add_section()

            yield table
            return

        # No asserts: show the Satori tests summary (mirrors the web Tests tab).
        table = Table(
            Column("Test", ratio=3),
            Column("Status", ratio=1),
            Column("Testcases", ratio=1, justify="right"),
            Column("Fails", ratio=1, justify="right"),
            expand=True,
        )

        for detail in self.obj:
            check = "✅" if detail["test_status"] == "Pass" else "❌"
            test_name = check + " " + ":".join(detail["test"].split(" > "))
            table.add_row(
                test_name,
                highlight_result(detail["test_status"]),
                str(detail.get("testcases", "")),
                str(detail.get("total_fails", "")),
            )

        yield table


FINDING_CAP = 50

_SEVERITY_STYLE = {
    "BLOCKER": "bold red",
    "CRITICAL": "bold red",
    "HIGH": "red",
    "MEDIUM": "yellow",
    "LOW": "cyan",
    "INFO": "dim",
}


def _finding_title(finding) -> str:
    """Prefer a readable title; fall back to description when title is just the id."""
    title = finding.title or ""
    if finding.description and (not title or title == finding.id):
        return finding.description
    return title


def _finding_location(finding) -> str:
    location = finding.location or ""
    if finding.line is not None and location:
        return f"{location}:{finding.line}"
    if finding.line is not None:
        return str(finding.line)
    return location


def _finding_detail(finding) -> str:
    """Secondary detail for the row: description (if not used as title) + key fields."""
    parts: list[str] = []
    title = _finding_title(finding)
    if finding.description and finding.description != title:
        parts.append(finding.description)
    if finding.url:
        parts.append(finding.url)
    # Prefer a few high-signal leftover fields over dumping everything.
    preferred = ("cwe", "remediation", "confidence", "rule", "category")
    extras: list[str] = []
    if finding.fields:
        for key in preferred:
            if key in finding.fields:
                extras.append(f"{key}={finding.fields[key]}")
        if not extras:
            for key, value in list(finding.fields.items())[:2]:
                extras.append(f"{key}={value}")
    if extras:
        parts.append(" · ".join(extras))
    return "\n".join(parts)


class DynamicFindingsWrapper(Wrapper[list[tuple[str, list]]]):
    """Rich display of dynamically parsed findings, grouped by test path.

    ``obj`` is a list of ``(test_path, findings)`` pairs.
    """

    def __rich_console__(self, console, options):
        from .parsers.dynamic import dynamic_severity_to_template

        yield ""
        yield "[b]Parsed findings[/b] [dim](auto)[/dim]"

        for test_path, findings in self.obj:
            visible = findings[:FINDING_CAP]
            table = Table(
                Column("Severity", no_wrap=True),
                Column("Id", no_wrap=True),
                Column("Location", ratio=2, overflow="fold"),
                Column("Finding", ratio=4, overflow="fold"),
                title=test_path,
                title_justify="left",
                expand=True,
                show_lines=True,
            )

            for finding in visible:
                mapped = dynamic_severity_to_template(finding.severity)
                style = _SEVERITY_STYLE.get(mapped or "", "")
                severity = finding.severity or ""
                title = _finding_title(finding)
                detail = _finding_detail(finding)
                finding_cell = title
                if detail:
                    finding_cell = f"{title}\n[dim]{detail}[/dim]"

                table.add_row(
                    f"[{style}]{severity}[/{style}]" if style and severity else severity,
                    finding.id or "",
                    _finding_location(finding),
                    finding_cell,
                )

            yield table

            if len(findings) > FINDING_CAP:
                yield f"[dim]… and {len(findings) - FINDING_CAP} more findings[/dim]"

            yield ""


class OutputWrapper(Wrapper[dict]):
    def __init__(
        self,
        obj: dict,
        *,
        include_streams: bool = True,
        include_command: bool = True,
    ):
        super().__init__(obj)
        self.include_streams = include_streams
        self.include_command = include_command

    def __rich_console__(self, console, options):
        output = self.obj
        result = output["output"]

        grid = Table.grid("", "", padding=(0, 2))
        if self.include_command:
            grid.add_row("[green]Command:[/green]", output["original"])

        if result["return_code"] is not None:
            grid.add_row("Return code:", str(result["return_code"]))

        if output["testcase"]:
            testcase = Table(
                Column(style="b"),
                Column(),
                show_header=False,
                show_edge=False,
                pad_edge=False,
            )

            for key, value in output["testcase"].items():
                testcase.add_row(key, value.decode(errors="ignore"))

            grid.add_row("Testcase:", testcase)

        if error := result["os_error"]:
            grid.add_row("Error:", error)

        if result["time"] is not None:
            grid.add_row("Time:", str(timedelta(seconds=result["time"])))

        yield grid

        if not self.include_streams:
            return

        yield "Stdout:"
        if stdout := result["stdout"]:
            yield Segment(stdout.decode(errors="ignore"))
            yield ""

        yield "Stderr:"
        if stderr := result["stderr"]:
            yield Segment(stderr.decode(errors="ignore"))
            yield ""


@has_json_output
class PlaybookCatalogWrapper(Wrapper[dict]):
    def __rich_console__(self, console, options):
        yield f"[b]Playbooks[/b] ({self.obj['count']}) — synced {self.obj['synced_at']} @ {self.obj['commit'][:7]}"

        table = Table(expand=True)
        table.add_column("Id")
        table.add_column("Name")
        table.add_column("Category")
        table.add_column("Image")
        # table.add_column("Description")

        for playbook in self.obj["playbooks"]:
            table.add_row(
                "satori://" + playbook["id"],
                playbook["name"],
                playbook["category"],
                playbook.get("image") or "",
                # playbook.get("description") or "",
            )

        yield table


@has_json_output
class PlaybookDetailWrapper(Wrapper[dict]):
    def __rich_console__(self, console, options):
        grid = Table.grid("", "", padding=(0, 2))
        grid.add_row("[b]Id[/b]", self.obj["id"])
        grid.add_row("[b]Name[/b]", self.obj["name"])
        grid.add_row("[b]URI[/b]", self.obj["uri"])
        grid.add_row("[b]Category[/b]", self.obj["category"])
        grid.add_row("[b]Image[/b]", self.obj.get("image") or "")
        grid.add_row("[b]Description[/b]", self.obj.get("description") or "")

        if parameters := self.obj.get("parameters"):
            grid.add_row("[b]Parameters[/b]", ", ".join(parameters))

        if authors := self.obj.get("author"):
            grid.add_row("[b]Author[/b]", ", ".join(authors))

        if example := self.obj.get("example"):
            grid.add_row("[b]Example[/b]", example)

        yield grid

        if content := self.obj.get("content"):
            yield Panel(content, title="Content", border_style="dim")
