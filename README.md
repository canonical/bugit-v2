# <img width="64" height="64" alt="image" src="https://github.com/user-attachments/assets/12c84f78-176e-498b-b52d-48e8c9712309" /> Bugit V2

<div align=center>

**Start Here 🡺** [User Guide](https://github.com/canonical/bugit-v2/wiki) | [Features](#features) | [Installation](#installation) | [Development](#development) | [Limitations](#limitations)

</div>

## Features

This is a new UI for [bugit](https://launchpad.net/bugit) implemented with the [textual](https://textual.textualize.io/) library.

- Complete mouse support provided by textual. Now you can click, drag and scroll like a real app!
- "Real" text editor. The bug description box is now a full-fledged editor that allows familiar keyboard shortcuts like Ctrl+C Ctrl+V Ctrl+Z Ctrl+Shift+Z, etc. To see all the bindings, click the `^p palette` button or use Control+P to bring up the command palette and click Help
- Fancy colors! Textual comes with a lot of themes and provides us with a nice framework to theme it ourselves.
- Works through SSH. If you are dealing with ubuntu server/core, textual will still give you a pretty UI as long as the terminal you are viewing it from is a graphical terminal like gnome-terminal
- **AI Log Collector (experimental)**: an opt-in log collector that uses an LLM (any OpenAI-compatible API) to analyze the bug description and decide how to collect the most relevant logs. It's hidden from the collector list until configured with:
  ```sh
  sudo snap set bugit ai-api-key=<key> ai-base-url=<url> ai-model=<model>
  ```
  Guardrails:
  - cap on the number of tool-call iterations
  - per-command timeout
  - blocklist of destructive commands
  - no LLM-initiated `sudo`.

  A `collection-manifest.txt` mapping output files to the commands that produced them is always written alongside the collected logs.

To see more about textual itself, [check out their docs](https://textual.textualize.io/)

## Installation

### Snap Store

[![Get it from the Snap Store](https://snapcraft.io/en/dark/install.svg)](https://snapcraft.io/bugit)

Use the edge channel for the latest commit on the main branch

```sh
sudo snap install bugit --edge --devmode
```

Or use the stable channel for point version releases

```sh
sudo snap install bugit --devmode
```

Run the app with `bugit.bugit-v2 jira`, `bugit.bugit-v2 lp`, or `bugit.bugit-v2 local`

> [!IMPORTANT] Sudo config during installation
> Bugit will put a password-less sudo config file at `/etc/sudoers.d/bugit-v2` during installation. You should NOT install bugit on your personal devices. Use bugit on devices-under-test only.

### Shell Completion

Bugit comes with shell completion for bash, zsh, and fish.

### Local Snap

1. Clone the repo
1. Install snapcraft `sudo snap install snapcraft --edge --classic`
1. `snapcraft clean && snapcraft pack`
1. Once snapcraft produces a `.snap` file, `sudo snap install ./bugit-v2_0.1_amd64.snap --dangerous --devmode` (replace the filename with the real one) to install it.
1. Run the app with `bugit.bugit-v2 jira` or `bugit.bugit-v2 lp`

To uninstall, `sudo snap remove bugit` or `sudo snap remove bugit --purge` to also delete any saved bug reports.

### Jira Server Configuration

The Jira server URL can be changed after install:

```sh
sudo snap set bugit jira-server=<your_url>
```

Run `sudo snap unset bugit jira-server` to revert to the default
(`https://warthogs.atlassian.net`).

The setting also applies to the [MCP server](#mcp-server-ai-agents); a running
`bugit.mcp` daemon is restarted automatically when the URL changes.

## MCP Server (AI agents)

`bugit-mcp` runs a headless [MCP](https://modelcontextprotocol.io) server over Streamable
HTTP (`/mcp`) for AI agents. Every request needs `Authorization: Bearer <api-key>`. It implements
the MCP spec 2026-07-28 (stateless requests, `server/discover`, multi round-trip elicitation for
`confirm_submission`) and still serves clients of earlier versions.

```bash
bugit-mcp --api-key SECRET --bind-address 127.0.0.1 --port 8000
# or via env: BUGIT_MCP_API_KEY, BUGIT_MCP_BIND_ADDRESS, BUGIT_MCP_PORT
```

As a snap, `bugit.mcp` is a system daemon (no experimental snapd features needed). It is
socket-activated on port 8000 and exits when idle. Like the Checkbox agent, it runs as root but
does unprivileged work as the DUT's *normal user*: it runs collectors via `sudo --user`, reads
that user's Checkbox submissions and dut-info, and gives shared credential files back to them.
The normal user is `mcp.normal-user` if set, otherwise the first of `ubuntu`, uid 1000, uid 1001.
Outside the snap, `bugit-mcp` run by a normal user uses password-less `sudo nsenter` only for
privileged log collectors.

```bash
sudo snap set bugit mcp.bind-address=0.0.0.0 mcp.api-key=SECRET  # key is generated if unset
sudo snap set bugit mcp.normal-user=ubuntu  # optional, guessed when unset
sudo snap start --enable bugit.mcp
```

Client config:

```json
{
  "mcpServers": {
    "bugit-v2": {
      "type": "http",
      "url": "http://<host>:8000/mcp",
      "headers": { "Authorization": "Bearer SECRET" }
    }
  }
}
```

Start with the `bug_triage_playbook` prompt. Logs returned to the model are redacted (emails,
IPs, MACs, username). `list_failed_tests()` lists failures grouped by submission (newest first).
Once logs are collected, `triage_failures()` is the primary path: in one call it finds the error
of every selected test and drafts ONE bug listing all of them under Affected Test Cases,
returning the redacted `errors`/`logs` of each test alongside the draft preview. The agent must
then read `errors`/`logs`, write a real root-cause explanation of *why* the tests failed (not a
restatement of the exception text), and call `update_draft()` with it before showing anything to
the user; `draft_bug()` remains available as a manual fallback for drafting a bug
section-by-section. Drafts use the same report layout as the TUI (`[Summary]`,
`[Steps to Reproduce]`, ..., `[Additional Information]`, then the redacted `[Job Output]` and
`[Stage]` on submit) and carry the same fields (severity, stage, platform tags, impacted features/vendors,
assignee, LP status/series). `get_draft()` previews exactly what will be filed. Nothing is filed
without an approved `confirm_submission()`; if the bug is created but an attachment upload fails,
calling it again with the same draft only retries the uploads. Log the user into Launchpad/Jira via
`check_auth_status()` / `get_login_url()`. Use `tracker="local"` to file without any login: it
writes the same `bugit-bug-report-<id>.tar.gz` as bugit's local submitter (`bug-report.json`,
`job_<name>.txt` for long job output and one `<collector>.tar.xz` per log group) to `reports/` in
the MCP work directory.

### Copilot CLI: `/bugit <ip>`

The `.github/skills/bugit` skill configures the MCP server on a DUT over SSH
(sets `mcp.bind-address`, stores project/assignee/CID/SKU with `bugit.dut-info set` and the Jira credentials in bugit's own cache,
reads the API key, detects port and transport: `/mcp`, or `/sse` on older snaps),
registers `bugit-<ip>` in `~/.copilot/mcp-config.json`, then runs the triage
workflow: pick a failure (listed as `[testplan @ time] test_id`, grouped by submission), then
approve the draft. The SSH password is prompted at runtime and never stored. Needs `sshpass`,
`jq` and `python3` (3.10+, standard library only, no `uv` or other dependencies).
The triage runs as shell commands through `scripts/bugit_mcp.py`, a dependency-free MCP client
that reads the server and key from `~/.copilot/mcp-config.json`: `failures` lists failed tests
grouped by submission, `triage` collects the logs and calls `triage_failures()` (errors/logs and
one draft for all selected tests, warning but still filing one bug if the chosen tests span more
than one submission), `edit` updates the draft, `submit --approved` files it, and `auth`/`call`
cover login status and any other MCP tool. The draft is always shown in full before the
approve/edit/reject decision is asked. Every question is asked with `ask_user`, and
`scripts/ask_form.py` prints the exact schema object so the form is never rejected.
To use it from any directory, copy it to `~/.copilot/skills/bugit`.

### Quick start prompt

Once the MCP server is configured in your agent, paste this to start:

```text
Use the bugit MCP server to help me file a bug for a failed Checkbox test.
Start by running its `bug_triage_playbook` prompt and follow it (if prompts
aren't supported, use the tools in order: list_checkbox_submissions,
get_failed_test_cases, start_log_collection, check_job_status, triage_failures,
then update_draft/get_draft as needed). Ask me which failure to investigate, and
which tracker/project to use (tracker "local" needs no login). Show me the full
get_draft preview and only call confirm_submission after I explicitly approve.
```

## How do I copy and paste?

This varies across different terminal emulators so I'll use gnome-terminal as the example here since it comes with ubuntu by default (and by extension Ptyxis that comes with 25.10 and later).

Copying from INSIDE the app to another place INSIDE the app: Use Ctrl+C like you would normally.

Copying from INSIDE the app to OUTSIDE the app: Hold shift to override textual's selection and drag over the text you want to copy, then use Ctrl+Shift+C to write to the system clipboard. This is the same as copying regular terminal output, which is rather ugly for this app since you would be selecting the UI elements too. The main description editor comes with a "Dump to text file" button to specifically handle this; it will dump the description into a plain text file for easy processing outside the app.

Copying from OUTSIDE the app to INSIDE the app: Use Ctrl+Shift+V to paste into the app. This is the same as pasting to any other terminal program.

For more details, check out [textual's explanation](https://textual.textualize.io/FAQ/#how-can-i-select-and-copy-text-in-a-textual-app)

## Fonts

The default font in gnome-terminal can cause some UI elements to clip a little bit. To fix this without downloading additional fonts, use one of these fonts:
- Monospace
- Liberation Mono
- DejaVu Sans Mono

## Development

### Dependencies

Dependencies are managed by uv. You can install uv by `pipx install uv` or use the official installer from [uv's website](https://docs.astral.sh/uv).

### Get started

```bash
git clone git@github.com:canonical/bugit-v2.git
cd bugit-v2
uv sync --python 3.12 # will download another python if sys python != 3.12
source .venv/bin/activate

# bugit needs password-less sudo
echo "%sudo ALL=(ALL:ALL) NOPASSWD: ALL" > /etc/sudoers.d/bugit-v2

python3 src/bugit_v2/app.py
```

Optionally install pre commit hooks:

```bash
# inside the virtual env and project root
pre-commit install
```

This will run some basic formatter and linter checks before allowing a commit. If you don't want this git behavior, `pre-commit run --all-files` will just run the checks.

If you are using VSCode's git panel, it might show something like this when the hooks didn't pass:

<img width="1466" height="350" alt="image" src="https://github.com/user-attachments/assets/4c5e91f8-719b-4da8-81c9-5b953f25eb2e" />

This basically says the automatic style fixes were not included. Do another `git add .` and you should be able to commit. If it still doesn't work, then some of the checks actually failed. Do `pre-commit run --all-files` manually and check the output.

### Type Checks

All the files should pass `basedpyright`'s checks. Run the `basedpyright` command at the project root with the virtual environment enabled. In vscode, there's the [basedpyright extension](https://marketplace.visualstudio.com/items?itemName=detachhead.basedpyright) that lets you catch these errors in the editor.

- Warnings are OK for now since some of the rules are very strict, but try to fix as many of them as possible
- Errors must be fixed because they indicate either something is guaranteed to fail at runtime or the type annotations are too incomplete for the type checker to do any meaningful analysis. To just check for errors, run `basedpyright --level error`.

### Debugging

Since the app runs inside the terminal, it covers up all the normal stdout and stderr outputs. Textual provides the `textual console` command to allows us to inspect what's going on in the app. To use this:

```sh
uv sync --python 3.12
source .venv/bin/activate
textual console
```

Then in another terminal run the app with the `--dev` flag:

```sh
uv sync --python 3.12
source .venv/bin/activate
textual run --dev src/bugit_v2/app.py
```

And the debug console should start printing events and `print()` messages:

```
(.venv) ❯ textual console -x EVENT

▌Textual Development Console v5.0.1
▌Run a Textual app with textual run --dev my_app.py to connect.
▌Press Ctrl+C to quit.
────────────────────────── Client '127.0.0.1' connected ──────────────────────────
[14:01:13] SYSTEM                                                      app.py:3148
Connected to devtools ( ws://127.0.0.1:8081 )
[14:01:13] SYSTEM                                                      app.py:3172
---
[14:01:13] SYSTEM                                                      app.py:3173
loop=<_UnixSelectorEventLoop running=True closed=False debug=False>
[14:01:13] SYSTEM                                                      app.py:3174
features=frozenset({'devtools', 'debug'})
[14:01:13] SYSTEM                                                      app.py:3206
STARTED FileMonitor(set())
[14:01:13] INFO                                                        app.py:3275
driver=<LinuxDriver BugitApp(title='BugitApp', classes={'-dark-mode'},
pseudo_classes={'dark', 'focus'})>
[14:01:13] SYSTEM                                                      app.py:3319
ready in 91 milliseconds
```

### REPL

You can also debug library functions without invoking the UI. In the virtual environment, run

```sh
DEBUG=1 APPORT_LAUNCHPAD_INSTANCE=production JIRA_SERVER=<your_url> BUGIT_APP_NAME=bugit python3 -m asyncio
```
Change bugit specific envs as needed. This will drop you into a asyncio REPL that allows top level `await`.

To check if this is working, import `bugit_v2`:

```py
import bugit_v2
```


## Limitations

This app only looks pretty when it's used through a graphical terminal such as:

- gnome-terminal
- kitty
- ptyxis
- alacritty
- ghostty
- ...

If it's run in a virtual terminal (like the one you get from ctrl+alt+f4), it will still work but none of the styles/special symbols would appear. In that case, run the app through SSH.
