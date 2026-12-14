"""Adapters that let the MCP flow reuse bugit's checkbox session reader, log
collectors and submitters (the concrete ones are all @final, so they are
extended through their abstract bases and composition)"""

import asyncio
import dataclasses
import shutil
import uuid
from collections.abc import Generator, Mapping, Sequence
from pathlib import Path
from typing import cast, final, override

from bugit_v2.bug_report_submitters.bug_report_submitter import (
    AdvanceMessage,
    BugReportSubmitter,
)
from bugit_v2.bug_report_submitters.jira_submitter import JiraSubmitter
from bugit_v2.bug_report_submitters.launchpad_submitter import LaunchpadSubmitter
from bugit_v2.bug_report_submitters.local_file_submitter import LocalFileSubmitter
from bugit_v2.checkbox_utils.checkbox_session import (
    AbstractCheckboxSession,
    CheckboxSession,
    JobOutput,
)
from bugit_v2.checkbox_utils.models import JobOutcome, SimpleCheckboxSubmission
from bugit_v2.models.bug_report import BugReport, Severity, pretty_issue_file_times
from bugit_v2.utils.user_utils import give_to_normal_user

# what each tracker calls a severity, straight from bugit's submitters
SEVERITY_NAMES: Mapping[str, Mapping[Severity, str]] = {
    "launchpad": LaunchpadSubmitter.severity_name_map,
    "jira": JiraSubmitter.severity_name_map,
}


def collector_input(
    checkbox_session: CheckboxSession | None = None,
    checkbox_submission: SimpleCheckboxSubmission | None = None,
    job_id: str | None = None,
) -> BugReport:
    """A throwaway BugReport, only so bugit's log collectors can read the job"""
    return BugReport(
        report_id=uuid.uuid4(),
        title="",
        description="",
        project="",
        severity="medium",
        issue_file_time="later",
        checkbox_session=checkbox_session,
        checkbox_submission=checkbox_submission,
        job_id=job_id,
    )


@final
class StaticJobSession(AbstractCheckboxSession):
    """A checkbox 'session' of one job whose output is already known (e.g.
    PII-redacted), so bugit's job output collectors write exactly that output"""

    def __init__(self, job_id: str, output: Mapping[str, str], path: Path) -> None:
        self._job_id = job_id
        self._output = dict(output)
        self._path = path

    @property
    @override
    def testplan_id(self) -> str:
        return ""

    @property
    @override
    def session_path(self) -> Path:
        return self._path

    @override
    def get_job_output(self, job_id: str) -> JobOutput | None:
        if job_id != self._job_id:
            return None
        return cast(JobOutput, cast(object, dict(self._output)))

    @override
    def list_jobs(self, status_filter: Sequence[JobOutcome] | None = None) -> list[str]:
        return [self._job_id]


async def write_job_outputs(
    target: Path, job_id: str, output: Mapping[str, str], *, long_only: bool
) -> list[Path]:
    """Writes job_<name>.txt files into target with bugit's own collectors:
    only the outputs too long for a description (long_only), else every non-empty one"""
    from bugit_v2.dut_utils.log_collectors import job_outputs, long_job_outputs

    if not any(str(v).strip() for v in output.values()):
        return []
    session = StaticJobSession(job_id, output, target)
    # bugit's collectors take the real (final) session type; they only call
    # session_path and get_job_output on it
    report = collector_input(cast(CheckboxSession, cast(object, session)), job_id=job_id)
    await (long_job_outputs if long_only else job_outputs)(target, report, None)
    return [p for k in output if (p := target / f"job_{k}.txt").is_file()]


def write_long_job_outputs(
    target: Path, job_id: str | None, output: Mapping[str, str] | None
) -> list[Path]:
    """Synchronous write_job_outputs(long_only=True), for the tracker worker threads"""
    if not (job_id and output):
        return []
    return asyncio.run(write_job_outputs(target, job_id, output, long_only=True))


@final
class ReportsDirSubmitter(BugReportSubmitter[None]):
    """bugit's LocalFileSubmitter, with the archive moved into reports_dir
    (instead of the daemon's cwd/home) once it is finalized"""

    name = LocalFileSubmitter.name
    display_name = LocalFileSubmitter.display_name
    severity_name_map = LocalFileSubmitter.severity_name_map
    steps = LocalFileSubmitter.steps

    def __init__(self, reports_dir: Path) -> None:
        super().__init__()
        self._inner = LocalFileSubmitter()
        self._dir = reports_dir

    @override
    def submit(
        self, bug_report: BugReport
    ) -> Generator[str | AdvanceMessage, None, None]:
        # LP/Jira append [Stage] themselves; the local file submitter does not
        stage = f"[Stage]\n{pretty_issue_file_times[bug_report.issue_file_time]}"
        yield from self._inner.submit(
            dataclasses.replace(
                bug_report, description=f"{bug_report.description}\n\n{stage}"
            )
        )

    @override
    def upload_attachment(
        self, attachment_file: Path, filename: str | None = None
    ) -> str | None:
        return self._inner.upload_attachment(attachment_file, filename)

    @override
    def bug_exists(self, bug_id: str) -> bool:
        return False

    @override
    def get_cached_credentials(self) -> None:
        return None

    @property
    @override
    def bug_url(self) -> str:
        if not self._inner.archive_name:
            raise RuntimeError("The report has not been submitted yet")
        return str(self._dir / f"{self._inner.archive_name}.tar.gz")

    @override
    def finalize(self) -> str:
        self._inner.finalize()
        if self._inner.archive_path is None:
            raise RuntimeError("The report archive was not created")
        self._dir.mkdir(parents=True, exist_ok=True)
        shutil.move(self._inner.archive_path, self.bug_url)
        give_to_normal_user(Path(self.bug_url))
        return f"The bug report archive is at {self.bug_url}"
