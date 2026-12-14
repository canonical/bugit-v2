# Unreleased

## Fixed

- snap: armhf and riscv64 builds. `cffi` and, on riscv64, `cryptography` (pulled in by `mcp`) have no wheels there, so they are built from source with `libffi-dev`, `libssl-dev` and noble's Rust 1.75 (`cryptography` is capped below 47 on riscv64 for that); `env_wrapper.sh` knows `riscv64`

## Changed

- snap: `bugit.mcp` is a system daemon and no longer needs `snap set system experimental.user-daemons=true`; start it with `sudo snap start --enable bugit.mcp`
- MCP: like the Checkbox agent, the root daemon does unprivileged work as the DUT's normal user (`snap set bugit mcp.normal-user=<user>`, `--normal-user` or `BUGIT_MCP_NORMAL_USER`; guessed as `ubuntu`, uid 1000, then uid 1001). It runs `journalctl`/`snap list` through `sudo --user`, reads that user's Checkbox submissions, redacts that user, files `local` reports to that user's cache, and gives the Launchpad credentials it saves back to that user. `bugit-mcp` run as a normal user is unchanged
- `bugit` skill: `configure.sh` sets `mcp.normal-user` to the SSH user; `configure.sh`/`cleanup.sh` no longer use `--users=all`
- MCP: migrated to spec 2026-07-28. `confirm_submission` asks for the logs and the approval with input-required results (the client retries with its answers) for clients of that version, and still elicits directly for older ones; `server/discover`, `tools/list` and `prompts/list` carry cache hints
- `bugit` skill: `bugit_mcp.py` probes `server/discover` and speaks 2026-07-28, falling back to the `initialize` handshake for older snaps; the deprecated SSE transport is no longer supported (`configure.sh` only probes `/mcp`)

## Added

- MCP playbook/`bugit` skill: the user selects the failed tests first, then the severity (preselected from the chosen tests)
- `bugit-mcp` (`src/bugit_v2/apps/mcp_server.py`): headless MCP server (Streamable HTTP at `/mcp`, Bearer API key) that lets an AI agent triage Checkbox failures, collect and grep logs (PII-redacted) and file bugs after explicit human approval
- MCP drafts follow the bugit-v2 report format and fields; new read-only `get_draft` tool previews the final report
- `local` MCP tracker that files reports to a directory on the device without a login, plus a copy-paste quick start prompt in the README
- Socket-activated `bugit.mcp` snap daemon, configured with `snap set bugit mcp.bind-address=... mcp.api-key=...`

- MCP: `list_failed_tests` tool (failures with test plan and time); `draft_bug` accepts `cid`/`sku`; the playbook now asks the user only to select a failure and to approve the draft
- MCP: new `update_draft` tool to correct a draft after `get_draft`; the playbook now offers approve / edit / reject
- MCP: `draft_bug` defaults project, assignee, platform tags and tags from `bugit.dut-info`, and the daemon (root) now finds the dut-info saved by the DUT user
- `bugit` skill: credentials are stored with `credentials.sh` (hidden prompt, mode 600) instead of the chat; `BUGIT_PLATFORM_TAGS` in `configure.sh`

- MCP/`bugit` skill: `list_failed_tests` returns `cert_status` and `suggested_severity` (blocker: highest, non-blocker: high, as in the TUI) so the severity is chosen before drafting (`triage --severity`); `list_collected_logs` tags each file with its collector and `attach` prints the full grouped list; the full draft is always shown
- Log attachments are chosen right after the draft is approved: the playbook asks for them as a separate step, `confirm_submission` elicits the selection when supported, and the `bugit` skill gets `bugit_mcp.py attach` (submit is blocked until logs are chosen)
- `bugit` skill: `triage` collects sosreport by default (`--no-sosreport` to skip), so it can be attached; the sosreport group uploads only the original `sosreport-*.tar.xz` as-is (no re-packing, exempt from the 50 MB limit), never its unpacked copy
- `bugit` skill: `configure.sh --status --tracker local` no longer reports assignees as missing, and only `--tracker jira` shows `jira_credentials_cached`; clearer instructions to run `bugit_mcp.py`, list every failed test and paste the draft verbatim
- `bugit` skill: the attach form printed by `M attach` is used as-is (`ask_form.py attach` without `--group` now says so), and an empty `missing` list skips the settings form
- MCP: the root daemon no longer redacts the word "root" (e.g. "root cause" became `<USER>`); it redacts the DUT's login users instead
- `bugit` skill: `ask_form.py severity --from "<chosen line>"...` preselects the highest suggested severity itself, and `bugit_mcp.py attach` prints only the `Attached logs` line after the choice instead of the whole draft
- `bugit` skill: `configure.sh --tracker <t> <ip>` pushes the saved Jira credentials to the DUT only for `jira` (or when no tracker is given), and setup step 8 says it always runs, even with no values
- MCP: the draft's `Attached logs` line names at most 5 files per archive plus how many more, so a big checkbox session no longer makes it tens of KB
- `bugit` skill: the severity/stage form also asks whether to collect a sosreport (default yes); `no` runs `triage --no-sosreport`, skipping the ~10 minute wait; `SKILL.md` says to replace every `<...>` placeholder before running a command
- MCP: `draft_bug` logs a warning when no saved dut-info is found (CID/SKU stay blank); the daemon reads the dut-info saved by the DUT user
- `bugit` skill: `configure.sh` rejects an invalid Launchpad assignee, CID, SKU, project, Jira assignee or platform tag up front with a clear message and an example

- MCP: new `triage_failures` tool finds the error of every selected test and drafts one bug in a single call (proposed title/summary/actual result/failure rate, overridable); the playbook prefers it over `grep_log` + `draft_bug`
- MCP: a draft lists every selected test under Affected Test Cases
- `bugit` skill: new `scripts/bugit_mcp.py` (plain `python3` 3.10+, no dependencies) drives the triage from the shell (`failures`, `triage`, `edit`, `submit --approved`, `auth`, `call`); `/mcp reload` is no longer needed
- MCP: removed the duplicate search (`search_bugs` tool and tracker search); triage no longer needs a tracker query
- MCP: `triage_failures` now also returns `logs` (redacted, truncated stdout/stderr per selected test); `triage_failures`/the playbook now require the calling agent to analyze `errors`/`logs` and write a real root-cause `title`/`summary`/`actual_result` before showing the draft, instead of restating the raw exception text
- `bugit` skill: `M triage` prints `errors` and `logs` for every selected test before the draft box; `triage.md` makes the root-cause rewrite step mandatory
- MCP: `list_failed_tests` now groups failures by submission (`submission_id`/`testplan_id`/`modified` with a nested `tests` list) instead of a flat list
- `bugit` skill: `M failures` prints tests grouped by submission; `M triage` warns (but still files one bug) when the chosen tests span more than one submission; `triage.md`/`SKILL.md` make it explicit that the draft must be pasted verbatim into the agent's own chat response, not just referenced
- `bugit` skill: the approve form (`ask_form.py approve --draft <draft_id>`) shows the latest draft box itself, so the agent no longer pastes it; `bugit_mcp.py attach`/`submit` refuse to run until that form has shown the latest box (again after every `edit`); `ask_form.py --missing` may be repeated; `ask_form.py failures` without `--line` lists every choice the last `bugit_mcp.py failures` printed, and `configure.sh` prints the API-key `notice` itself

## Fixed

- `bugit` skill: `configure.sh` reports an unreachable DUT or a failed SSH login (exit 3) instead of saying the bugit snap is not installed
- `bugit` skill: every question now comes from `scripts/ask_form.py`, which prints the `ask_user` `requestedSchema` as a JSON object, so a hand-written schema no longer fails with `Expected object, received string`; `lint_skill.sh` flags a question that asks `ask_user` without it
- `bugit` skill: the draft is visible before approval again: the model pastes the whole box in chat (triage T7, and again after every edit) instead of relying on the approve form, where small models (e.g. Claude Haiku 5.5) replaced it with a placeholder
- MCP: draft ids never start with `-`, which made `bugit_mcp.py edit/attach/submit` and `ask_form.py approve --draft` read the id as an option (about 1 draft in 64)
- `bugit` skill: `bugit_mcp.py triage --no-sosreport` no longer warns that sosreport can take ~10 minutes
- MCP: a job's collected logs are no longer evicted while a draft still uses them; a new collection is refused when every kept collection is in use
- MCP: the job output filed with a bug is the redacted snapshot taken with the draft (what the user approved), not a later re-read of the session
- MCP/Launchpad: if saving a new bug's settings (assignee, series, status, importance) fails, `confirm_submission` retry finishes that bug instead of filing a duplicate
- MCP: files over 50 MB (except the sosreport tarball) are rejected when chosen instead of silently dropped at submit; `bugit_mcp.py attach` leaves them out and names them
- MCP: unpacking a log tarball stops at 1 GiB / 200k members, and `grep_log` bounds the length of each read line and match
- `bugit-mcp`: `--port` must be 1-65535; the local-address check also matches IPv4-mapped/zone-scoped IPv6 and any unspecified address
- dut-info fallback reads only the `current` snap revision; Checkbox env replay also drops loader/shell hook variables (`LD_*`, `BASH_ENV`, `BASH_FUNC_*`, `IFS`...); an `io_log` path outside the session dir is ignored
- `bugit` skill: `bugit_mcp.py edit <ip> <draft_id> -` reads the JSON from stdin; `triage.md` passes it with a quoted heredoc, so an apostrophe in the text no longer breaks the shell command


# 0.2.8

## Added

- Experimental oem-getlogs log collector

## Fixed

- Problem with the certification status getter using too much memory
- Hanging checkbox subprocesses not getting cleaned up
- Tab completion
- Issue where the `long-job-stdout` collector always runs even if the job stdout is not long


# 0.2.7

## Added

- Subcommand `visual-config` to save user color theme preference
- Subcommand `dut-info` to set DUT info reusable by the main bugit program
- Ability to give up log collection if there's any running log collector
  - Use the `Give Up` button during submission to cancel all running collectors and immediately start uploading whatever was collected
- Ability to detect certification status of the current test case
- Asynchronous execution of all subprocesses


## Fixed

- Autosave not working when -s is specified
- Missing snap-debug.sh file in pipx version
- list-sessions crashing when there's an invalid session
- "Return to Editor" button not immediately returning to the editor
- Unable to open bugs when stdout/stderr of the job output is way too long.
  - Logs are now put into files if they are longer than 10k characters
- Issue where empty log files were rejected by jira

## Changed

- Autosave timer has been changed to 0.5s to save more frequently
- Upgraded textual to v7
- Word wrapping in submission progress screen's log window

# 0.2.6

## Added

- Ability to open bugs based on a checkbox submission tarball. Use the `-s` option to specify a submission tar and bugit will let you choose from the failed jobs in that file instead of reading /var/tmp/checkbox-ng/sessions
- Boosted snap version start time by 1.89x by pre-compiling pycache
- Standard info now shows checkbox type (deb/snap)
- Job selection now includes crashed jobs
- `--version` flag
- New logo during loading screens

## Fixed

- Relative timestamp showing weird minute values
- Missing checkbox session when recovering from an autosave file
- Autosave files were lost after a reboot
- NVIDIA log collector crashing the entire app when an NVIDIA card is present but the driver utils were not installed on the system


# 0.2.5

## Added

- Autosave functionality: Now the editor saves your progress as you type. It utilizes the [debounce](https://medium.com/@jamischarles/what-is-debouncing-2505c0648ff1) pattern to ensure performance while editing and only saves the progress to disk when the user hasn't been typing for 1 second.
- Recovery from autosave: If autosave files exist on the system, bugit will show a recovery screen asking the user whether they want to use any of the previous saved files.
- Added a clear button for the log selection list
- New commands bugit.list-sessions and bugit.dump-standard-info
  - Both supports plain json output with `--json`
- Fixed incorrect method of getting NVIDIA driver info
- Fixed the issue where 1 upload failure in the LP submitter will cause everything else to not be submitted

# 0.2.4

## Added

- CLI arguments to pre-fill values like CID, SKU, tags, etc. Bugit will hold on to these values and fill them in at the bug report screen. **Note that any human-entered value has higher precedence than CLI values.** So if a submission failed and bugit returned to the editor, the CLI values will be overridden by the values entered by the user.
- Log collector progress watchers. Now there's a progress message every 30 seconds for very slow log collectors
- Experimental reopen editor implemented, locked until 0.2.5 for now
- Upgraded to textual 6.1
- New header style
- Not specifying any subcommand will now show a help page instead of just an error

## Fixed
- Checkbox version not appearing in the header
- Nvidia log collector not getting all the information (lots of missing command or .so files)
- Missing bug status chooser in the editor when using th launchpad submitted

# 0.2.3

- Added the "No Session" and "No Job" options
- Removed oem-getlogs and sosreport collectors since running them in a snap environment produces inaccurate logs
- Added a journalctl collector that has been manually verified to work on 25.04 and older
- Fixed an issue where all the content in the description was lost after returning from the error prompt in the submission progress screen [#34](https://github.com/canonical/bugit-v2/issues/34)
- Moved to core24 and python 3.12
- Fixed bad path for the nvidia-bug-report.sh command

# 0.2.2

- Added bash completion to the snap
- Added a `bugit.dump-standard-info` command to quickly dump a bugit-style info block in either json or human readable format
- Fixed [#21](https://github.com/canonical/bugit-v2/issues/21)
