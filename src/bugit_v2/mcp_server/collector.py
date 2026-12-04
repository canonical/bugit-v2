"""Glue between the async job manager and bugit's existing LogCollectors"""

import logging
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol

from bugit_v2.mcp_server.jobs import CollectContext, Collector, Progress
from bugit_v2.mcp_server.submitters import write_job_outputs
from bugit_v2.utils.async_subprocess import asp_check_call
from bugit_v2.utils.constants import NSENTER_PREFIX

logger = logging.getLogger(__name__)

DEFAULT_LOGS: tuple[str, ...] = (
    "dmesg",
    "journalctl-3-days",
    "snap-list",
    "checkbox-session",
    "checkbox-submission",
)
ALL = "all"
# not meaningful in the MCP flow (need a new bug's text or an attach editor)
_NOT_FOR_MCP = frozenset(("ai-log-collector", "job-outputs", "long-job-outputs"))
_SESSION_ONLY = "checkbox-session"
_SUBMISSION_ONLY = "checkbox-submission"


class CheckboxLike(Protocol):
    def get_job_output(
        self, submission_id: str, test_id: str
    ) -> dict[str, str] | None: ...
    def describe(self, submission_id: str) -> dict[str, Any]: ...
    def collector_input(self, submission_id: str) -> Any: ...


def describe_collectors(collectors: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The collectors an agent may request through `log_names`"""
    return [
        {
            "name": name,
            "description": getattr(c, "display_name", name),
            "default": name in DEFAULT_LOGS,
        }
        for name, c in collectors.items()
        if name not in _NOT_FOR_MCP and not getattr(c, "hidden", False)
    ]


_CONTEXT_FILES = ("context.txt", "collector-errors.txt")


def collector_for_file(name: str) -> str:
    """Which collector produced a file of a log job ('context' for the
    bookkeeping files, 'other' when unknown)"""
    top = name.split("/", 1)[0]
    if top == "checkbox_session" or top.startswith("checkbox_session."):
        return "checkbox-session"
    if top.startswith("dmesg-of-boot-"):
        return "dmesg"
    if top.startswith("journalctl_") and top.endswith("_days.log"):
        return "journalctl-" + top.split("_")[1] + "-days"
    if top.startswith("nvidia-bug-report"):
        return "nvidia-bug-report"
    if top.startswith("sosreport"):
        return "sosreport"
    if top.startswith("oemlogs-"):
        return "oem-getlogs"
    if top.endswith(".tar.xz"):
        return "checkbox-submission"
    simple = {
        "acpidump.log": "acpidump",
        "snap_list.log": "snap-list",
        "snap_debug.log": "snap-debug",
    }
    if top in simple:
        return simple[top]
    if top in _CONTEXT_FILES or (top.startswith("job_") and top.endswith(".txt")):
        return "context"
    return "other"


def is_sosreport_archive(name: str) -> bool:
    """The original sosreport tarball (and its checksum), uploaded as-is"""
    return "/" not in name and collector_for_file(name) == "sosreport"


def is_unpacked_sosreport(name: str) -> bool:
    """A file of the unpacked sosreport copy: readable, never uploaded"""
    return "/" in name and collector_for_file(name) == "sosreport"


MAX_ATTACHED_FILE_BYTES = 50 * 10**6


def too_large_to_attach(name: str, size: int) -> bool:
    """Collected files over the limit cannot be attached; the sosreport
    tarball is uploaded as-is, whatever its size"""
    return size > MAX_ATTACHED_FILE_BYTES and not is_sosreport_archive(name)


def resolve_names(
    requested: Sequence[str], collectors: Mapping[str, Any], base: Sequence[str]
) -> list[str]:
    if ALL in requested:
        extra = [d["name"] for d in describe_collectors(collectors)]
    else:
        extra = list(requested)
    return list(dict.fromkeys([*base, *extra]))


Reclaim = Callable[[Path], Awaitable[None]]


async def reclaim_ownership(target: Path) -> None:
    """Privileged collectors run as root through NSENTER_PREFIX and leave
    root-owned files (e.g. the 0600 sosreport tarball); hand them back to the
    (non-root) daemon so it can read, unpack, upload and delete them"""
    uid, gid = os.getuid(), os.getgid()
    if uid == 0:
        return
    await asp_check_call(
        [*NSENTER_PREFIX, "chown", "-R", f"{uid}:{gid}", str(target)], timeout=120
    )


def make_collector(
    checkbox: CheckboxLike,
    collectors: Mapping[str, Any],
    names: Sequence[str] = DEFAULT_LOGS,
    reclaim: Reclaim | None = None,
) -> Collector:
    async def run(target: Path, ctx: CollectContext, progress: Progress) -> None:
        info: dict[str, Any] = {}
        collector_input: Any = None
        selected = resolve_names(ctx.log_names, collectors, names)
        if ctx.submission_id:
            info = checkbox.describe(ctx.submission_id)
            collector_input = checkbox.collector_input(ctx.submission_id)
        kind = info.get("kind")
        if kind != "session":
            selected = [n for n in selected if n != _SESSION_ONLY]
        if kind != "submission":
            selected = [n for n in selected if n != _SUBMISSION_ONLY]

        (target / "context.txt").write_text(
            "\n".join(
                [
                    f"test_case: {ctx.context_test_case}",
                    f"submission_id: {ctx.submission_id}",
                    f"failed_at: {info.get('failed_at')}",
                ]
            )
            + "\n"
        )
        if ctx.submission_id and ctx.context_test_case:
            out = checkbox.get_job_output(ctx.submission_id, ctx.context_test_case)
            await write_job_outputs(
                target, ctx.context_test_case, out or {}, long_only=False
            )

        errors: list[str] = []
        succeeded = 0
        try:
            for name in selected:
                collector = collectors.get(name)
                if collector is None:
                    continue
                progress(f"starting {name}")
                try:
                    await collector.collect(
                        target,
                        collector_input,
                        lambda line, n=name: progress(f"{n}: {line.strip()}"),
                    )
                    succeeded += 1
                    progress(f"finished {name}")
                except Exception as e:
                    logger.exception("collector %s failed", name)
                    errors.append(f"{name}: {type(e).__name__}: {e}")
                    progress(f"{name} failed: {e}")
        finally:
            if reclaim is not None:
                try:
                    await reclaim(target)
                except Exception as e:
                    logger.exception("could not reclaim the ownership of %s", target)
                    errors.append(f"reclaim-ownership: {type(e).__name__}: {e}")

        if errors:
            (target / "collector-errors.txt").write_text("\n".join(errors) + "\n")
        if succeeded == 0:
            raise RuntimeError("No logs could be collected: " + "; ".join(errors))

    return run
