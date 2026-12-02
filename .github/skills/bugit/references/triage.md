# Triage

Ask A, A2, B, C. Remember `tracker`, `draft_id`.

## Question A
T1. Run `M failures <ip>`. `choices` lists failed tests as
`submission | test case name | suggested severity` (`n/a` if none).
T2. Run `<skill-dir>/scripts/configure.sh --status --tracker <tracker> <ip>`; read `missing`.
Run `<skill-dir>/scripts/ask_form.py failures --line "<choice 1>" --line "<choice 2>" ... --missing <name> <name>`
with EVERY `choices` line (all submissions). Omit `--missing` if `[]`. Pass its JSON as `requestedSchema`.

T3. If `missing` values were given, run `setup.md` step 8.

## Question A2
Run `<skill-dir>/scripts/ask_form.py severity --from "<chosen line>"`, one `--from` per line chosen
in A. Pass its JSON as `requestedSchema`.

## Pipeline
All chosen tests make ONE bug.

T4. Run with `initial_wait` 600, quoting every chosen line; add `--no-sosreport` if A2 `sosreport` is `no`.
```sh
M triage <ip> --tracker <tracker> --severity <severity> --stage <stage> "<label 1>" "<label 2>"
```
It collects logs (sosreport ~10 min), drafts, prints warnings, `errors`/`logs`, the box.
T5. If exit code is not 0, read `triage-errors.md`.
T6. **Mandatory.** State each failure's root cause, not the exception text, then run
`M edit <ip> <draft_id> '{"title": "...", "summary": "...", "actual_result": "..."}'`.
Skip if `errors`/`logs` are empty.

T7. ALWAYS paste the whole box VERBATIM into YOUR OWN message, in a `text` block: never
shorten or reformat. List the warnings, then write exactly:
`Draft above. Choose approve, edit or reject.`

## Question B
If the user already chose, use it; else run
`<skill-dir>/scripts/ask_form.py approve`; pass its JSON as `requestedSchema`.

| Answer | Do this |
| --- | --- |
| approve | Go to Question C. |
| edit | Run `M edit <ip> <draft_id> '<JSON of changed fields>'`. Go to T7. |
| reject | Stop; file nothing. |

## Question C
Read `attach.md`.

Edit fields: `title`, `summary`, `steps_to_reproduce`, `expected_result`, `actual_result`,
`failure_rate`, `severity`, `issue_file_time` (stage).
