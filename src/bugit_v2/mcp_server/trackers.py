"""Real Launchpad / Jira adapters built on top of the existing bugit submitters"""

import logging
import shutil
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from bugit_v2.mcp_server.bugs import Draft, PartialSubmission
from bugit_v2.mcp_server.collector import (
    collector_for_file,
    is_sosreport_archive,
    is_unpacked_sosreport,
)
from bugit_v2.mcp_server.report import (
    body_with_job_output,
    long_job_outputs,
    stage_block,
)
from bugit_v2.models.bug_report import BugReport

logger = logging.getLogger(__name__)

MAX_ATTACHED_FILE_BYTES = 50 * 10**6


def _pack_logs(
    logs_dir: Path, out_dir: Path, only: Collection[str] | None = None
) -> list[Path]:
    """Packs the logs into one <collector>.tar.xz per collector (group) in out_dir.

    The sosreport tarball is returned as-is (no re-packing, no size limit) and
    its unpacked copy is never uploaded.
    """
    groups: dict[str, list[tuple[Path, str]]] = {}
    raw: list[Path] = []
    skipped: list[str] = []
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
        if p.stat().st_size > MAX_ATTACHED_FILE_BYTES:
            skipped.append(rel)
            continue
        groups.setdefault(collector_for_file(rel), []).append((p, rel))
    archives: list[Path] = []
    for group, files in groups.items():
        archive = out_dir / f"{group}.tar.xz"
        with tarfile.open(archive, "w:xz") as tar:
            for p, rel in files:
                tar.add(p, arcname=rel, recursive=False)
        archives.append(archive)
    if skipped:
        logger.warning("Not attaching oversized files: %s", skipped)
    return archives + raw


type JobOutputFor = Callable[[str, str], Mapping[str, str] | None]


def _job_output(
    draft: Draft, job_output: JobOutputFor | None
) -> Mapping[str, str] | None:
    """The redacted output the user approved in the preview (never the raw session)"""
    if job_output is None or not (draft.submission_id and draft.test_case):
        return None
    return job_output(draft.submission_id, draft.test_case)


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
    return BugReport(
        report_id=uuid.uuid4(),
        title=draft.title,
        description=body_with_job_output(draft.tracker, draft.description, output),
        project=project,
        severity=draft.severity,
        issue_file_time=draft.issue_file_time,
        checkbox_session=None,
        checkbox_submission=None,
        job_id=draft.test_case if output else None,
        assignee=draft.assignee,
        platform_tags=list(draft.platform_tags),
        additional_tags=list(draft.tags),
        status=draft.status,
        series=draft.series,
        impacted_features=list(draft.impacted_features),
        impacted_vendors=list(draft.impacted_vendors),
    )


def _stage_attachments(
    output: Mapping[str, str] | None,
    logs_dir: Path | None,
    only: Collection[str] | None,
    out_dir: Path,
) -> list[Path]:
    """Writes every attachment to out_dir before the issue exists, so a packing
    failure never leaves a half-filed bug"""
    files: list[Path] = []
    for name, text in long_job_outputs(output).items():
        f = out_dir / name
        f.write_text(text)
        files.append(f)
    if logs_dir is not None:
        files += _pack_logs(logs_dir, out_dir, only)
    return files


class _SubmitterUploads:
    """Uploads still owed to an issue created by `submitter`; run() resumes them"""

    def __init__(
        self,
        submitter: Any,
        result: dict[str, Any],
        files: list[Path],
        staging: Path,
    ) -> None:
        self._submitter = submitter
        self._result = result
        self._files = files
        self._staging = staging
        self._finalized = False
        self.url: str = result["url"]

    def run(self) -> dict[str, Any]:
        try:
            while self._files:
                f = self._files[0]
                self._submitter.upload_attachment(f, f.name)
                self._files.pop(0)
            if not self._finalized:
                self._submitter.finalize()
                self._finalized = True
        except Exception as e:
            raise PartialSubmission(self._result, self, e) from e
        self.discard()
        return self._result

    def discard(self) -> None:
        shutil.rmtree(self._staging, ignore_errors=True)


def _run_submitter(
    submitter: Any,
    report: BugReport,
    output: Mapping[str, str] | None,
    logs_dir: Path | None,
    only: Collection[str] | None,
    result: Callable[[str], dict[str, Any]],
) -> dict[str, Any]:
    staging = Path(tempfile.mkdtemp(prefix="bugit-mcp-upload-"))
    try:
        files = _stage_attachments(output, logs_dir, only, staging)
        for _ in submitter.submit(report):
            pass
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return _SubmitterUploads(submitter, result(submitter.bug_url), files, staging).run()


class LaunchpadTracker:
    def __init__(
        self,
        submitter_factory: Callable[[], Any],
        default_project: str | None = None,
        job_output: JobOutputFor | None = None,
    ) -> None:
        self._submitter_factory = submitter_factory
        self._default_project = default_project
        self._job_output = job_output

    def submit(self, draft: Draft, logs_dir: Path | None) -> dict[str, Any]:
        output = _job_output(draft, self._job_output)
        report = _report(draft, draft.project or self._default_project, output)
        return _run_submitter(
            self._submitter_factory(),
            report,
            output,
            logs_dir,
            draft.attach_logs or None,
            lambda url: {
                "url": url,
                "id": url.rstrip("/").rsplit("/", 1)[-1],
                "tracker": "launchpad",
            },
        )


class JiraTracker:
    def __init__(
        self,
        submitter_factory: Callable[[], Any],
        default_project: str | None = None,
        credentials: Callable[[], tuple[str, str] | None] = lambda: None,
        job_output: JobOutputFor | None = None,
    ) -> None:
        self._job_output = job_output
        self._submitter_factory = submitter_factory
        self._default_project = default_project
        self._credentials = credentials

    def submit(self, draft: Draft, logs_dir: Path | None) -> dict[str, Any]:
        creds = self._credentials()
        if creds is None:
            raise RuntimeError(
                "No Jira credentials; call check_auth_status('jira') for how to set them"
            )
        from bugit_v2.bug_report_submitters.jira_submitter import JiraBasicAuth

        output = _job_output(draft, self._job_output)
        report = _report(draft, draft.project or self._default_project, output)
        submitter = self._submitter_factory()
        submitter.auth = JiraBasicAuth(*creds)
        return _run_submitter(
            submitter,
            report,
            output,
            logs_dir,
            draft.attach_logs or None,
            lambda url: {"url": url, "id": url.rsplit("/", 1)[-1], "tracker": "jira"},
        )


class LocalTracker:
    """Files reports as directories on disk (report.md + one <collector>.tar.xz per log group); needs no account"""

    def __init__(
        self, reports_dir: Path, job_output: JobOutputFor | None = None
    ) -> None:
        self._dir = reports_dir
        self._job_output = job_output

    def submit(self, draft: Draft, logs_dir: Path | None) -> dict[str, Any]:
        output = _job_output(draft, self._job_output)
        self._dir.mkdir(parents=True, exist_ok=True)
        bug_id = uuid.uuid4().hex[:8]
        target = self._dir / bug_id
        target.mkdir()
        meta = [
            f"Project: {draft.project or '-'}",
            f"Severity: {draft.severity}",
            f"Tags: {', '.join([*draft.platform_tags, *draft.tags])}",
        ]
        body = body_with_job_output(draft.tracker, draft.description, output)
        (target / "report.md").write_text(
            f"# {draft.title}\n\n"
            + "\n".join(meta)
            + f"\n\n{body}\n\n{stage_block(draft)}\n"
        )
        for name, text in long_job_outputs(output).items():
            (target / name).write_text(text)
        if logs_dir is not None:
            for f in _pack_logs(logs_dir, target, draft.attach_logs or None):
                if f.parent != target:
                    shutil.copy2(f, target / f.name)
        return {
            "url": target.as_uri(),
            "id": bug_id,
            "path": str(target),
            "tracker": "local",
        }
