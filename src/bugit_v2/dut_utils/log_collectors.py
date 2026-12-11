"""
Implement concrete log collectors here
--
Each log collector should be an instance of LogCollector. The big assumption
here is that each log collectors is a (slow-running) function and is *independent*
from all other collectors.
"""

import importlib.resources
import logging
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal

from bugit_v2.dut_utils.ai_log_collector import COMMAND_TIMEOUT as AI_COMMAND_TIMEOUT
from bugit_v2.dut_utils.ai_log_collector import MAX_ITERATIONS as AI_MAX_ITERATIONS
from bugit_v2.dut_utils.ai_log_collector import ai_collect
from bugit_v2.models.attachment_request import CollectorInput
from bugit_v2.models.bug_report import LogName
from bugit_v2.utils import host_is_ubuntu_core, is_snap
from bugit_v2.utils.ai_config import get_ai_config
from bugit_v2.utils.async_subprocess import asp_check_call, asp_check_output
from bugit_v2.utils.constants import HOST_FS, MAX_JOB_OUTPUT_LEN, NSENTER_PREFIX
from bugit_v2.utils.user_utils import as_normal_user

logger = logging.getLogger(__name__)

COMMAND_TIMEOUT = 10 * 60  # 10 minutes

# new_bug: the bug report editor, attach: attaching to an existing bug
CollectorMode = Literal["new_bug", "attach"]
ALL_COLLECTOR_MODES: Final[frozenset[CollectorMode]] = frozenset(("new_bug", "attach"))
NVIDIA_BUG_REPORT_PATH = (
    (HOST_FS / "usr/bin/nvidia-bug-report.sh")
    if is_snap()
    else Path("/usr/bin/nvidia-bug-report.sh")
)


@dataclass(slots=True, frozen=True)
class LogCollector:
    # internal name, alphanumeric or dashes only
    name: LogName
    # the function that actually collects the logs
    collect: Callable[
        [Path, CollectorInput, Callable[[str], None] | None],
        Awaitable[
            str | None
        ],  # (target_dir, bug_report, on_output) -> optional result string
        # `on_output`, if not None, should be called with every line of stdout
        # produced by any subprocess this collector spawns, as soon as it's
        # available, so the UI can stream progress for long-running commands.
        # if returns None, a generic success message is logged to the screen
        # errors should be raised as regular exceptions
    ]
    display_name: str  # the string to show in report collector
    # should this log be collected by default?
    # (set to false for ones that are uncommon or very slow)
    collect_by_default: bool = True
    # provide a way for the user to manually collect the logs if this collector
    # failed at runtime
    manual_collection_command: str | None = None
    # how long until this collector is expected to timeout
    # this is purely visual and doesn't change any behaviors
    # each collector, if specifies this, should actually implement a timeout
    advertised_timeout: int | None = None
    # whether to make this collector visible on screen
    # if true, then collect_by_default will dictate if this log collector is run
    hidden: bool = False
    # which editors can use this collector
    available_in: frozenset[CollectorMode] = field(default=ALL_COLLECTOR_MODES)


async def pack_checkbox_session(
    target_dir: Path,
    bug_report: CollectorInput,
    _on_output: Callable[[str], None] | None,
) -> str:
    if bug_report.checkbox_session is None:
        raise RuntimeError("Can't use this collector if there's no checkbox session")

    shutil.make_archive(
        str(target_dir / "checkbox_session"),
        root_dir=bug_report.checkbox_session.session_path,
        format="gztar",
    )

    return f"Added checkbox session to {target_dir}"


async def nvidia_bug_report(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
) -> str:
    return await asp_check_output(
        [
            *NSENTER_PREFIX,
            "nvidia-bug-report.sh",
            "--extra-system-data",
            "--output-file",
            str(target_dir / "nvidia-bug-report.log.gz"),
        ],
        on_line=on_output,
    )


async def journal_logs(
    target_dir: Path,
    _: CollectorInput,
    on_output: Callable[[str], None] | None,
    num_days: int = 7,
) -> None:
    filepath = target_dir / f"journalctl_{num_days}_days.log"
    with open(filepath, "w") as f:
        try:
            await asp_check_call(
                as_normal_user(["journalctl", "--since", f"{num_days} days ago"]),
                stdout=f,
                timeout=COMMAND_TIMEOUT,
                on_line=on_output,
            )
        except TimeoutError:
            raise RuntimeError(
                "Journalctl didn't finish dumping the logs in 600 seconds"
            )

    bad = False
    with open(filepath) as f:
        first_line = f.readline()
        if "No entries" in first_line:
            # this happens when the the journalctl binary can't read the
            # journal file on the host
            # in `snap run --shell bugit.bugit-v2``, calling journalctl will
            # show more errors
            bad = True

    if bad:
        filepath.unlink(True)
        raise ValueError(
            "Not going to attach an empty journalctl file. "
            + "Is the DUT using a much newer version of journalctl?"
        )


async def acpidump(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
) -> None:
    await asp_check_call(
        [
            *NSENTER_PREFIX,
            str(Path(os.environ["SNAP"]) / "usr/bin/acpidump"),
            "-o",
            str(target_dir.absolute() / "acpidump.log"),
        ],
        on_line=on_output,
    )


async def dmesg_of_current_boot(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
) -> str:
    with open("/proc/sys/kernel/random/boot_id") as boot_id_file:
        boot_id = boot_id_file.read().strip().replace("-", "")
        with open(target_dir / f"dmesg-of-boot-{boot_id}.log", "w") as f:
            await asp_check_call(
                as_normal_user(["journalctl", "--dmesg"]),
                timeout=COMMAND_TIMEOUT,
                stdout=f,
                on_line=on_output,
            )
            return f"Saved dmesg logs of boot {boot_id} to {f.name}"


async def snap_list(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
):
    with open(target_dir / "snap_list.log", "w") as f:
        await asp_check_call(
            as_normal_user(["snap", "list", "--all"]),
            stdout=f,
            timeout=COMMAND_TIMEOUT,
            on_line=on_output,
        )


async def snap_debug(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
):
    script_path = importlib.resources.files("bugit_v2.dut_utils") / "snap_debug.sh"
    with open(target_dir / "snap_debug.log", "w") as f:
        await asp_check_call(
            [*NSENTER_PREFIX, "bash", str(script_path)],
            stdout=f,
            timeout=COMMAND_TIMEOUT,
            on_line=on_output,
        )


async def pack_checkbox_submission(
    target_dir: Path,
    bug_report: CollectorInput,
    _on_output: Callable[[str], None] | None,
):
    if bug_report.checkbox_submission is None:
        raise RuntimeError("Can't use this collector if there's no checkbox submission")
    submission_path = bug_report.checkbox_submission.submission_path
    if not submission_path.exists():
        raise RuntimeError(
            f"{submission_path} was deleted after the bug report was created!"
        )

    shutil.copyfile(submission_path, target_dir / os.path.basename(submission_path))

    return f"Added checkbox submission to {target_dir}"


async def long_job_outputs(
    target_dir: Path,
    bug_report: CollectorInput,
    _on_output: Callable[[str], None] | None,
):
    """
    Only used when the job's stdout is way too long for the description
    """

    if bug_report.checkbox_session is None:
        raise RuntimeError("Can't use this collector if there's no checkbox session")
    if bug_report.job_id is None:
        raise RuntimeError("Can't use this collector if there's no job id")
    if not bug_report.checkbox_session.session_path.exists():
        raise RuntimeError(
            f"{bug_report.checkbox_session.session_path} was deleted after the bug report was created!"
        )

    job_output = bug_report.checkbox_session.get_job_output(bug_report.job_id)

    if not job_output:
        raise RuntimeError(
            "This collector should not be called if there's no job output. Please report this bug to bugit's repo."
        )

    added_keys: list[str] = []
    for k, v in job_output.items():
        sv = str(v)
        if len(sv) >= MAX_JOB_OUTPUT_LEN:
            with open(target_dir / f"job_{k}.txt", "w") as f:
                f.write(sv)
                added_keys.append(k)

    if added_keys:
        return f"Added job {','.join(added_keys)} to {target_dir}"


async def job_outputs(
    target_dir: Path,
    bug_report: CollectorInput,
    _on_output: Callable[[str], None] | None,
) -> str:
    """
    Write the selected job's stdout/stderr/comments to files.
    Used when attaching to an existing bug since there's no description to put
    the job output in
    """
    if bug_report.job_id is None:
        raise RuntimeError("Can't use this collector if there's no job id")

    outputs: dict[str, str] = {}
    if bug_report.checkbox_session is not None:
        if not bug_report.checkbox_session.session_path.exists():
            raise RuntimeError(
                f"{bug_report.checkbox_session.session_path} was deleted after the job was selected!"
            )
        job_output = bug_report.checkbox_session.get_job_output(bug_report.job_id)
        if job_output:
            outputs = {k: str(v) for k, v in job_output.items()}
    elif bug_report.checkbox_submission is not None:
        for result in bug_report.checkbox_submission.base.results:
            if result.full_id == bug_report.job_id:
                outputs = {
                    "output": result.io_log or "",
                    "comments": result.comments or "",
                }
                break
    else:
        raise RuntimeError(
            "Can't use this collector without a checkbox session or submission"
        )

    written: list[str] = []
    for k, v in outputs.items():
        if not v.strip():
            continue
        filename = f"job_{k}.txt"
        (target_dir / filename).write_text(v)
        written.append(filename)

    if not written:
        raise RuntimeError(f"Job {bug_report.job_id} has no output or comments")
    return f"Added {', '.join(written)} to {target_dir}"


async def oem_getlogs(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
):
    if not target_dir.exists():
        raise RuntimeError(f"Target directory {target_dir} does not exist")
    dump_coef_path = Path("/sys/module/snd_hda_codec/parameters/dump_coef")
    if dump_coef_path.exists():
        try:
            subprocess.run(
                [*NSENTER_PREFIX, "tee", str(dump_coef_path)],
                input="1",
                text=True,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            logger.info(f"Wrote 1 to {dump_coef_path} before calling oem-getlogs")
        except (OSError, subprocess.CalledProcessError):
            pass
    await asp_check_output(
        [
            *(NSENTER_PREFIX[:-1]),  # remove the '--' first
            # must switch cwd after entering namespace
            f"--wdns={target_dir.absolute()}",
            "--",
            "env",
            f"PYTHONPATH={os.environ['PYTHONPATH']}",
            str(Path(os.environ["SNAP"]) / "usr/bin/oem-getlogs"),
        ],
        on_line=on_output,
    )


async def sosreport(
    target_dir: Path, _: CollectorInput, on_output: Callable[[str], None] | None
):
    if host_is_ubuntu_core():
        raise RuntimeError("SOS Report cannot run on ubuntu core")
    if not target_dir.exists():
        raise RuntimeError(f"Target directory {target_dir} does not exist")
    await asp_check_call(
        [
            *NSENTER_PREFIX,
            "env",
            "HWLOC_COMPONENTS=-gl",
            "/snap/bin/sosreport.sos",
            "report",
            "--batch",
            "--tmp-dir",
            str(target_dir),
        ],
        timeout=COMMAND_TIMEOUT,
        on_line=on_output,
    )


async def slow(
    target_dir: Path,
    bug_report: CollectorInput,
    on_output: Callable[[str], None] | None,
    secs: int,
):
    await asp_check_call(["sleep", "10"], on_line=on_output)


mock_collectors: Sequence[LogCollector] = (
    LogCollector("slow2", lambda p, b, o: slow(p, b, o, 30), "Slow2"),
    LogCollector("slow1", lambda p, b, o: slow(p, b, o, 10), "Slow1"),
    LogCollector("fast1", lambda p, b, o: slow(p, b, o, 2), "Fast1"),
)


real_collectors: Sequence[LogCollector] = (
    LogCollector(
        "acpidump",
        acpidump,
        "ACPI Dump",
        # acpi dump is not applicable to ubuntu core
        os.uname().machine in ("x86_64", "x86", "amd64"),
        "sudo acpidump -o acpidump.log",
    ),
    LogCollector(
        "dmesg",
        dmesg_of_current_boot,
        "dmesg Logs of This Boot",
        True,
        "sudo dmesg",
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "checkbox-session",
        pack_checkbox_session,
        "Checkbox Session",
    ),
    LogCollector(
        "checkbox-submission",
        pack_checkbox_submission,
        "Checkbox Submission",
        True,
    ),
    LogCollector(
        "nvidia-bug-report",
        nvidia_bug_report,
        "NVIDIA Bug Report",
        False,
        "nvidia-bug-report.sh --extra-system-data",
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "journalctl-7-days",
        lambda target_dir, bug_report, on_output: journal_logs(
            target_dir, bug_report, on_output, 7
        ),
        "Journal Logs of This Week",
        False,
        'journalctl --since="1 week ago"',
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "journalctl-3-days",
        lambda target_dir, bug_report, on_output: journal_logs(
            target_dir, bug_report, on_output, 3
        ),
        "Journal Logs of the Last 3 Days",
        False,
        'journalctl --since="3 days ago"',
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "snap-list",
        snap_list,
        "List of Snaps in This System",
        True,
        "snap list --all",
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "snap-debug",
        snap_debug,
        "snapd team's snap-debug.sh (has apparmor logs and gadget snap info)",
        # can be very big because it tries to get journal logs
        # only run this by default on ubuntu core
        host_is_ubuntu_core(),
        "curl -fsSL https://raw.githubusercontent.com/canonical/snapd/refs/heads/master/debug-tools/snap-debug-info.sh | sudo bash",
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "oem-getlogs",
        oem_getlogs,
        "OEM Get Logs (oem-getlogs)",
        True,
        "sudo -E oem-getlogs",
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "sosreport",
        sosreport,
        "SOS Report (long runtime)",
        not host_is_ubuntu_core(),  # sosreport doesn't run on core
        "sudo sos report --batch --tmp-dir ~",
        advertised_timeout=COMMAND_TIMEOUT,
    ),
    LogCollector(
        "ai-log-collector",
        ai_collect,
        "AI Log Collector (experimental)",
        collect_by_default=False,
        manual_collection_command=None,
        advertised_timeout=AI_MAX_ITERATIONS * AI_COMMAND_TIMEOUT,
        # hidden entirely unless an OpenAI-compatible API has been configured
        # via 'sudo snap set bugit ai-api-key=... ai-base-url=... ai-model=...'
        hidden=get_ai_config() is None,
        # needs the title and description of a new bug
        available_in=frozenset(("new_bug",)),
    ),
    LogCollector(
        "job-outputs",
        job_outputs,
        "Job Outputs (stdout, stderr, comments)",
        # pre-selection is decided by the attach editor based on the job
        collect_by_default=False,
        # new bugs put the job output in the description
        available_in=frozenset(("attach",)),
    ),
    # hidden collectors
    LogCollector(
        # only invoked when job outputs are too long
        "long-job-outputs",
        long_job_outputs,
        "Long Job Outputs",
        collect_by_default=True,
        hidden=True,
        # superseded by job-outputs in attach mode
        available_in=frozenset(("new_bug",)),
    ),
)

LOG_NAME_TO_COLLECTOR: Mapping[LogName, LogCollector] = {
    collector.name: collector
    for collector in real_collectors  # replace mock_collectors with others
}
