"""Launchpad / Jira / local trackers built on top of the existing bugit submitters"""

import dataclasses
import shutil
import tarfile
import tempfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any, final

from bugit_v2.bug_report_submitters.bug_report_submitter import BugReportSubmitter
from bugit_v2.bug_report_submitters.jira_submitter import JiraBasicAuth
from bugit_v2.mcp_server.bugs import Draft, PartialSubmission
from bugit_v2.mcp_server.collector import (
    collector_for_file,
    is_sosreport_archive,
    is_unpacked_sosreport,
    too_large_to_attach,
)
from bugit_v2.mcp_server.report import body_with_job_output
from bugit_v2.mcp_server.submitters import ReportsDirSubmitter, write_long_job_outputs
from bugit_v2.models.bug_report import BugReport


def _pack_logs(
    logs_dir: Path, out_dir: Path, only: Collection[str] | None = None
) -> list[Path]:
    """Packs the logs into one <collector>.tar.xz per collector (group) in out_dir.

    The sosreport tarball is returned as-is (no re-packing, no size limit) and
    its unpacked copy is never uploaded.
    """
    groups: dict[str, list[tuple[Path, str]]] = {}
    raw: list[Path] = []
    too_large: list[str] = []
    for p in sorted(logs_dir.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(logs_dir).as_posix()
        if only is not None and rel not in only:
            continue
        if is_unpacked_sosreport(rel):
            continue
        if is_sosreport_archive(rel):
            raw.append(p)
            continue
        if too_large_to_attach(rel, p.stat().st_size):
            too_large.append(rel)
            continue
        groups.setdefault(collector_for_file(rel), []).append((p, rel))
    if too_large:
        # the draft rejects them; a file can still grow before submission
        raise ValueError(f"Cannot attach {too_large}: over the size limit")
    archives: list[Path] = []
    for group, files in groups.items():
        archive = out_dir / f"{group}.tar.xz"
        with tarfile.open(archive, "w:xz") as tar:
            for p, rel in files:
                tar.add(p, arcname=rel, recursive=False)
        archives.append(archive)
    return archives + raw


def _report(
    draft: Draft, project: str | None, output: Mapping[str, str] | None
) -> BugReport:
    if not project:
        raise ValueError(
            "No project to file the bug in; pass project= to draft_bug() "
            "or configure a default project"
        )
    # no checkbox session/submission: the submitters would append the raw
    # (unredacted) output, so the approved [Job Output] goes in the description
    return dataclasses.replace(
        draft,
        description=body_with_job_output(draft.tracker, draft.description, output),
        project=project,
        checkbox_session=None,
        checkbox_submission=None,
        job_id=draft.job_id if output else None,
    )


def _stage_attachments(
    job_id: str | None,
    output: Mapping[str, str] | None,
    logs_dir: Path | None,
    only: Collection[str] | None,
    out_dir: Path,
) -> list[Path]:
    """Writes every attachment to out_dir before the issue exists, so a packing
    failure never leaves a half-filed bug"""
    files = write_long_job_outputs(out_dir, job_id, output)
    if logs_dir is not None:
        files += _pack_logs(logs_dir, out_dir, only)
    return files


class _SubmitterUploads:
    """Uploads still owed to an issue created by `submitter`; run() resumes them"""

    def __init__(
        self,
        submitter: BugReportSubmitter[Any],
        result: dict[str, Any],
        files: list[Path],
        staging: Path,
    ) -> None:
        self._submitter = submitter
        self.result = result
        self._files = files
        self._staging = staging
        self._finalized = False
        self.url: str = result["url"]

    def run(self) -> dict[str, Any]:
        try:
            if self._submitter.has_unfinished_submit():
                for _ in self._submitter.resume_submit():
                    pass
            while self._files:
                f = self._files[0]
                self._submitter.upload_attachment(f, f.name)
                self._files.pop(0)
            if not self._finalized:
                self._submitter.finalize()
                self._finalized = True
        except Exception as e:
            raise PartialSubmission(self.result, self, e) from e
        self.discard()
        return self.result

    def discard(self) -> None:
        shutil.rmtree(self._staging, ignore_errors=True)


type Result = Callable[[BugReport, str], dict[str, Any]]


@final
class SubmitterTracker:
    """Files a draft with one of bugit's BugReportSubmitters"""

    def __init__(
        self,
        submitter_factory: Callable[[], BugReportSubmitter[Any]],
        result: Result,
        *,
        default_project: str | None = None,
        prepare: Callable[[BugReportSubmitter[Any]], None] = lambda _: None,
    ) -> None:
        self._submitter_factory = submitter_factory
        self._result = result
        self._default_project = default_project
        self._prepare = prepare

    def submit(self, draft: Draft, logs_dir: Path | None) -> dict[str, Any]:
        # the redacted snapshot the user approved in the preview, never the live session
        output = draft.job_output
        report = _report(draft, draft.project or self._default_project, output)
        submitter = self._submitter_factory()
        self._prepare(submitter)
        staging = Path(tempfile.mkdtemp(prefix="bugit-mcp-upload-"))
        try:
            files = _stage_attachments(
                report.job_id, output, logs_dir, draft.attach_logs or None, staging
            )
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        try:
            for _ in submitter.submit(report):
                pass
        except Exception as e:
            if not submitter.has_unfinished_submit():
                shutil.rmtree(staging, ignore_errors=True)
                raise
            # the issue exists: a retry must finish it, not create a duplicate
            uploads = _SubmitterUploads(
                submitter, self._result(report, submitter.bug_url), files, staging
            )
            raise PartialSubmission(uploads.result, uploads, e) from e
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        result = self._result(report, submitter.bug_url)
        return _SubmitterUploads(submitter, result, files, staging).run()


def _last_segment(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def launchpad_tracker(
    submitter_factory: Callable[[], BugReportSubmitter[Any]],
    default_project: str | None = None,
) -> SubmitterTracker:
    return SubmitterTracker(
        submitter_factory,
        lambda _, url: {"url": url, "id": _last_segment(url), "tracker": "launchpad"},
        default_project=default_project,
    )


def jira_tracker(
    submitter_factory: Callable[[], BugReportSubmitter[Any]],
    default_project: str | None = None,
    credentials: Callable[[], JiraBasicAuth | None] = lambda: None,
) -> SubmitterTracker:
    def prepare(submitter: BugReportSubmitter[Any]) -> None:
        creds = credentials()
        if creds is None:
            raise RuntimeError(
                "No Jira credentials; call check_auth_status('jira') for how to set them"
            )
        submitter.auth = creds

    return SubmitterTracker(
        submitter_factory,
        lambda _, url: {"url": url, "id": _last_segment(url), "tracker": "jira"},
        default_project=default_project,
        prepare=prepare,
    )


def local_tracker(reports_dir: Path) -> SubmitterTracker:
    """Files reports as bugit-bug-report-<id>.tar.gz archives (bug-report.json plus
    the attachments, as bugit's local file submitter) in reports_dir; needs no account"""
    return SubmitterTracker(
        lambda: ReportsDirSubmitter(reports_dir),
        lambda report, path: {
            "url": Path(path).as_uri(),
            "id": str(report.report_id),
            "path": path,
            "tracker": "local",
        },
        # bug-report.json needs a project, the local tracker does not
        default_project="local",
    )
