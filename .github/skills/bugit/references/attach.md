# Attach logs (Question C)

1. Run `M attach <ip> <draft_id>`. It prints one line per log group, then a JSON form.
2. Paste every group line into your own message. Do not list single files.
3. Pass the JSON form printed by step 1, unchanged, as `requestedSchema` to `ask_user`.
   Do NOT run `ask_form.py attach` yourself. Preselect nothing. A chosen group means all its files.
4. Run `M attach <ip> <draft_id> --groups "<group>,<group>"` with the chosen group names,
   or `--none` if nothing was chosen. Never pass group names to `--select`.
5. It prints the `Attached logs` line, the file count and `draft_id`, not the whole draft.
   Paste the `Attached logs` line verbatim.
   Chosen files are always uploaded as one `<group>.tar.xz` per group. The `sosreport` group
   (listed only if collected) is the original `sosreport-*.tar.xz`, uploaded as-is.
6. Run `M submit <ip> <draft_id> --approved`. Show the id or URL. If it says the bug was filed
   but finishing it failed, run the same command again: only the uploads are retried.

A Job Output (stdout, stderr or comments) of 3000 characters or more is too big for the
description. `submit` uploads it as its own `job_<name>.txt` attachment, and the draft box
shows a placeholder for it. Nothing to choose here; tell the user which files were attached.
