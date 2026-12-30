# Satori CLI

## Install

### From PyPI

```
pip install satori-ci
```

or `uv tool install satori-ci`.

And use the CLI via the `satori` command.

### From local repository

You'll need [uv](https://docs.astral.sh/uv/) to install dependencies and run inside a virtual environment.

```
git clone https://github.com/satorici/cli-v2
cd cli-v2
uv sync
uv run satori
```

This method does not place a `satori` command in your `PATH`, you must be in the
repository directory to use the CLI.

## Authentication

Log in:

```
satori login
```

It opens the dashboard, where you approve a new API token for this computer. The dashboard
sends the token to the CLI, which checks it and saves it in `~/.satori_credentials.yml`. The
token is named `CLI (<hostname>)`; logging in again replaces it. You can revoke it in the
dashboard's API tokens page.

On a machine without a browser (or over SSH), create a token in the dashboard and run
`satori login --paste`, or pipe it: `pbpaste | satori login`.

`satori config token` also saves a token, without checking it first:

```
satori config token
```

It asks for the token without echoing it. When stdin is piped the CLI reads the token from
stdin instead, for example `pbpaste | satori config token -`. Either way the token stays out
of your shell history and the process list. In CI, set `SATORI_TOKEN` instead; it takes
precedence over the credentials file.

`satori config token YOUR_TOKEN` still works. If you use it, start the command with a space
so the shell doesn't save it to history. In zsh this needs `setopt HIST_IGNORE_SPACE`, and in
bash `HISTCONTROL=ignorespace`.

`satori config pat` sets your GitHub PAT the same way. The CLI never prints the token:
`satori config` shows it as `***`.

Use `--profile` to store tokens for different profiles (default is `default`).

A user token (`sat_...`, created in the dashboard's API tokens page) only does what its
scopes allow: `<resource>:read` to list and show, `<resource>:write` for everything else.
`settings` needs `settings:write` to change anything, and the `organization` commands
`organizations:read` and `organizations:write`. Tokens themselves are only managed in the
dashboard.

To verify, run:

```
satori config
```

It will display your current configuration, token included.

To act on an organization by default (ID or name; `none` goes back to your own account):

```
satori config organization Acme
satori config organization none
```

## Commands

### IDs

Jobs (runs, scans, monitors), executions (reports), findings (issues) and advisories are
identified by a 21-character ID of letters and digits, e.g. `V1StGXR8Z5jdHi6BmyT7k`. The
old numeric IDs are no longer accepted: the CLI rejects a malformed ID before calling the
API. Pass the ID right after the command, before its subcommand
(`satori report V1StGXR8Z5jdHi6BmyT7k output`). `scan ID` manages a scan; to scan every
repository of an owner whose name is 21 letters and digits, use `scan owner/*`.
`search --id-gt ID` / `--id-lt ID` keep executions created after / before execution ID.
Organization, user, comment and SSH session IDs are still numbers.

Running `satori` with no subcommand lists your jobs (dashboard). Use `--public` to list public jobs.

| Command | Description |
| --- | --- |
| *(default)* | List jobs (dashboard); supports `--page`, `--quantity`, `--public`, `--json` |
| `jobs` | List jobs (paginated); alias of the default action |
| `login` | Log in through the dashboard and save the token; `--paste` asks for a token instead, `--profile` picks the profile |
| `config [key] [value]` | View or set config values for a profile |
| `local` | Run a playbook locally against the Satori API |
| `upload <file>` | Upload the results that a local run kept because Satori did not take them |
| `run` | Submit and run a playbook job remotely |
| `scan` | Start a repository scan job, or manage one with `scan ID [status\|pause\|resume\|stop\|clean\|delete]` |
| `scans` | List scan jobs (paginated) |
| `monitor` | Create a monitor job with a cron expression |
| `monitors` | List monitor jobs (paginated) |
| `job` | Show job details and last 5 executions |
| `execution` | Group for execution management (see subcommands below) |
| `reports` | List executions/reports with filters |
| `report` | Show a single execution report (see subcommands below) |
| `issues` | List findings; supports `--execution-id`, `--status`, `--exploitability`, `--source`, `--severity`, `--order`, `--reported`/`--unreported` (a report published to GitHub or not), `--public-repo`/`--private-repo` (`--public-repo` leaves out findings with no repository), pagination, `--json`. The list is the active organization's, or only your own findings on your personal account. `--exploitability EXPLOITABLE --unreported --public-repo` is the queue of findings left to report |
| `issue` | Show or manage a finding (see subcommands below) |
| `advisories` | List external issues (e.g. GitHub security advisories) you created; supports `--execution-id`, `--kind`, `--provider`, `--order`, `--reported`/`--unreported`, `--state`, `--last-word`, `--order-by`, pagination, `--json`. Status, last comment and last word are GitHub's as of the last sync (opening the dashboard's issues page runs it) |
| `advisory` | Show or update an external issue by advisory id (see subcommands below) |
| `stop` | Group for stopping runs (see subcommands below) |
| `search` | Search executions; supports `--job-id`, `--id-gt`/`--id-lt` (created after/before an execution), bulk download/stop/delete |
| `update` | Reinstall the CLI from GitHub via pip |
| `output` | Show or stream raw output for an execution |
| `organizations` | List your organizations; `organizations create NAME`, `organizations personal` (act on your own account again) |
| `organization` | Show or manage an organization (see subcommands below) |
| `shell` | Group for interactive SSH shells (see subcommands below); with no subcommand, opens a shell for an execution or new session |
| `settings` | List, show, set or clear your personal settings, and connect OpenRouter (see below) |

### `execution` subcommands

| Subcommand | Description |
| --- | --- |
| `execution get <execution-id>` | Show execution details |
| `execution list` | List executions (paginated) |
| `execution delete <execution-id>` | Delete an execution |
| `execution stop <execution-id>` | Cancel a running execution (same as `report <execution-id> stop`) |
| `execution output <execution-id>` | Show execution output |
| `execution files <execution-id>` | Download execution files |

### `report` subcommands

| Subcommand | Description |
| --- | --- |
| `report <execution-id> stop` | Stop a running report (execution) |
| `report <execution-id> output` | Show the report output |
| `report <execution-id> files` | Download the files generated by the execution |
| `report <execution-id> issues` | List the issues of the report |
| `report <execution-id> visibility <PUBLIC\|PRIVATE\|UNLISTED\|CONTRIBUTORS>` | Set the report visibility. `CONTRIBUTORS` shares it with the GitHub contributors of its repository, which must be public |
| `report <execution-id> delete` | Delete the report |

### `issue` subcommands

| Subcommand | Description |
| --- | --- |
| `issue <finding-id>` | Show the finding and its timeline |
| `issue <finding-id> status <OPEN\|INVESTIGATING\|TP\|FIXED\|FP\|ACCEPTED>` | Set the finding status |
| `issue <finding-id> comment <body>` | Add a comment |
| `issue <finding-id> verify` | Verify the finding with Claude Code (comment + TP/FP) |
| `issue <finding-id> advisory` | Create a security advisory for the finding, or show the existing one |
| `issue <finding-id> advisory --publish` | Publish the draft advisory to GitHub |
| `issue <finding-id> publish-issue` | Report through a public GitHub issue, for repositories without private vulnerability reporting: the issue only says there is a security problem and links to the report on Satori (creates the draft if there is none) |
| `issue <finding-id> publish` | Report through the channel the repository takes: a security advisory when it accepts private vulnerability reports, else a public issue as in `publish-issue` (creates the draft if there is none; prints the channel and the link) |
| `issue <finding-id> channel` | Print which of the two the repository takes, `advisory` or `issue`, without publishing |
| `issue <finding-id> advisory --delete` | Delete the local advisory; best-effort close on GitHub (prints a WARNING if close fails) |
| `issue <finding-id> advisory --status` | Fetch remote GitHub advisory status |
| `issue <finding-id> advisory --improve` | Rewrite the draft's title and description into a comprehensive report with Claude Code |

### `advisory` subcommands

| Subcommand | Description |
| --- | --- |
| `advisory <advisory-id>` | Show the external issue and finding timeline |
| `advisory <advisory-id> edit --title <text> --body <text>` | Edit a draft's title or description before publishing |
| `advisory <advisory-id> visibility <PUBLIC\|PRIVATE\|UNLISTED\|CONTRIBUTORS>` | Set the advisory visibility. `CONTRIBUTORS` shares it with the GitHub contributors of its repository, which must be public. Publishing a report to GitHub sets it when the advisory was `PRIVATE` or `UNLISTED` |

### `organization` subcommands

Organizations are accounts shared by their members (creating one needs an ENTERPRISE
plan). Commands act on your own account unless an organization is selected with
`config organization <id|name>` or `organization <id> use` (saved in the profile),
`--org <id|name>` at the end of any command
(e.g. `satori run ./ --org 7`, `satori report V1StGXR8Z5jdHi6BmyT7k --org Acme`) or `SATORI_ORGANIZATION`.

| Subcommand | Description |
| --- | --- |
| `organization <id>` | Show the organization and your role |
| `organization <id> use` | Act on it in the following commands (per `--profile`) |
| `organization <id> rename <name>` | Rename it (OWNER/ADMIN) |
| `organization <id> delete` | Delete it with all of its jobs, reports and findings (OWNER) |
| `organization <id> members` | List members and roles |
| `organization <id> add <email> [--role OWNER\|ADMIN\|MEMBER]` | Add a user who has logged in to Satori (default MEMBER); `add --github <username>` finds them by GitHub account |
| `organization <id> role <user-id> <role>` | Change a member's role |
| `organization <id> remove <user-id>` | Remove a member, or leave with your own user id |

### `stop` subcommands

| Subcommand | Description |
| --- | --- |
| `stop run <run-id>` | Stop a specific run |
| `stop all` | Stop all queued and running runs |

### `shell` subcommands

| Subcommand | Description |
| --- | --- |
| `shell sessions` | List SSH shell sessions (paginated); supports `--page`, `--quantity`, `--json` |

### `settings`

| Usage | Description |
| --- | --- |
| `settings` | List every setting (`--json` for the raw API answer) |
| `settings KEY` | Show one setting |
| `settings KEY VALUE` / `settings set KEY VALUE` | Set it |
| `settings KEY --clear` / `settings clear KEY` | Clear it |
| `settings connect openrouter [--no-browser]` | Connect OpenRouter with OAuth (see below) |

Keys: `name`, `github`, `fix_prs`, the notification keys (`default`, `email`,
`slack_workspace`, `slack_channel`, `discord`, `telegram`) and the AI keys:

| Key | Description |
| --- | --- |
| `ai.provider`, `ai.model_id` | The provider (`anthropic`, `openai`, `openrouter`) and model Satori's AI features use for you |
| `ai.anthropic`, `ai.openai` | Your API key for that provider (shown only as configured / not set) |
| `ai.openrouter` | Your OpenRouter connection: `settings ai.openrouter KEY` stores a pasted key, or connect with OAuth (`settings connect openrouter`). Either replaces the other. `settings clear ai.openrouter` disconnects it |
| `ai.playbooks.provider` | The one OpenRouter provider (the company whose servers run the model, e.g. `anthropic`) that official playbooks calling an LLM through Satori's proxy (their AI variants) must use; empty lets OpenRouter choose. Those playbooks pick their own model, or take the job's `MODEL` parameter |
| `ai.playbooks.budget` | Most those playbooks may spend per execution, in USD: more than 0 and at most 1000 (default 10) |

Clearing a playbooks key resets it to the default. When the API refuses a value, the CLI
prints its reason.

`settings connect openrouter` opens OpenRouter's consent page in your browser (`--no-browser`
only prints the URL) and waits up to 5 minutes for the connection. After you approve,
OpenRouter sends the browser to the Satori dashboard, which finishes the connection; if the
wait times out or you press Ctrl+C, the dashboard still finishes it, and
`settings ai.openrouter` shows whether it did. The settings list shows the connection's
source, state, cap, usage and expiry, and warns when OpenRouter rejects the key (reconnect)
or less than 10% of its cap is left. Disconnecting only makes Satori forget the key: to
revoke it on OpenRouter as well, delete it at https://openrouter.ai/settings/keys.

## MCP server (Cursor, Claude Code, Codex)

The MCP server moved to [satorici/satori-mcp](https://github.com/satorici/satori-mcp). It uses the
same credentials as this CLI (`satori login` or `SATORI_TOKEN`) and runs with
`npx -y github:satorici/satori-mcp`. See https://docs-v2.satori.ci/modes/mcp for agent setup.

## License

Apache License 2.0, see [LICENSE](LICENSE).
