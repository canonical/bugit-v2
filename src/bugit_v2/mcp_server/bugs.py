"""The draft -> confirm submission flow (human in the loop)"""

import re
import secrets
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from bugit_v2.checkbox_utils.checkbox_session import CheckboxSession
from bugit_v2.checkbox_utils.models import SimpleCheckboxSubmission
from bugit_v2.mcp_server.collector import too_large_to_attach
from bugit_v2.models.bug_report import (
    BUG_STATUSES,
    ISSUE_FILE_TIMES,
    SEVERITIES,
    BugReport,
    IssueFileTime,
    Severity,
)
from bugit_v2.utils.constants import MAX_ADDITIONAL_FILE_SIZE

MAX_TITLE_LEN = 200
MAX_TAGS = 20
_TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_ASSIGNEE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+@-]*")

_UPDATABLE = (
    "title", "description", "tags", "logs_job_id", "tracker", "project", "severity",
    "issue_file_time", "platform_tags", "impacted_features", "impacted_vendors",
    "assignee", "status", "series", "submission_id", "test_case", "parts", "attach_logs",
)  # fmt: skip


# draft_bug()/update_draft() argument -> Draft (BugReport) field
_FIELD_OF = {"tags": "additional_tags", "test_case": "job_id"}


@dataclass(slots=True, frozen=True, kw_only=True)
class Draft(BugReport):
    """A bugit BugReport awaiting the user's approval, plus what the MCP flow
    needs to finish it. job_id is the test case whose output (job_output) goes
    in the report; checkbox_session/checkbox_submission stay None (the output
    is redacted)"""

    draft_id: str
    tracker: str
    logs_job_id: str | None
    created_at: float
    report_id: uuid.UUID = field(default_factory=uuid.uuid4)
    severity: Severity = "highest"
    issue_file_time: IssueFileTime = "immediate"
    checkbox_session: CheckboxSession | None = None
    checkbox_submission: SimpleCheckboxSubmission | None = None
    job_id: str | None = None
    submission_id: str | None = None
    # inputs the description was rendered from, so update_draft can change one section
    parts: dict[str, str] | None = None
    # files of the logs job to upload with the bug (relative names); none by default
    attach_logs: list[str] = field(default_factory=list[str])
    # the redacted output of job_id, read once when the draft is built: the
    # preview and the filed bug both use it, so they always match
    job_output: dict[str, str] | None = None


def _new_draft_id() -> str:
    # A leading "-" makes command-line clients (argparse) read the id as an option
    while (draft_id := secrets.token_urlsafe(12)).startswith("-"):
        pass
    return draft_id


def _validate_attach_logs(logs_dir: Path, names: Sequence[str]) -> list[str]:
    root = logs_dir.resolve()
    out: list[str] = []
    too_large: list[str] = []
    for name in dict.fromkeys(names):
        path = logs_dir / name
        if (
            Path(name).is_absolute()
            or path.is_symlink()
            or not path.resolve().is_relative_to(root)
            or not path.is_file()
        ):
            raise ValueError(
                f"Cannot attach {name!r}: not a collected log file (see list_collected_logs())"
            )
        rel = Path(name).as_posix()
        if too_large_to_attach(rel, path.stat().st_size):
            too_large.append(rel)
        out.append(rel)
    if too_large:
        raise ValueError(
            f"Cannot attach {too_large}: over {MAX_ADDITIONAL_FILE_SIZE // 10**6} MB. "
            "Leave them out of attach_logs (quote what matters in the description)"
        )
    return out


class PendingUploads(Protocol):
    """What is left to do for an issue that already exists on the tracker"""

    url: str

    def run(self) -> dict[str, Any]: ...

    def discard(self) -> None: ...


class PartialSubmission(Exception):
    """The issue was created but its settings, attachments or finalization failed"""

    def __init__(
        self, result: dict[str, Any], pending: PendingUploads, error: BaseException
    ) -> None:
        super().__init__(f"{type(error).__name__}: {error}")
        self.result = result
        self.pending = pending


type JobOutputFor = Callable[[str, str], Mapping[str, str] | None]


class BugTracker(Protocol):
    def submit(self, draft: Draft, logs_dir: Path | None) -> dict[str, Any]: ...


class BugService:
    def __init__(
        self,
        trackers: Mapping[str, BugTracker],
        *,
        job_dir: Callable[[str], Path],
        redact: Callable[[str], str] = lambda s: s,
        job_output: JobOutputFor = lambda *_: None,
        default_tracker: str = "launchpad",
        default_project: str | None = None,
        draft_ttl: float = 3600,
        now: Callable[[], float] = time.time,
    ) -> None:
        self._trackers = trackers
        self._job_dir = job_dir
        self._redact = redact
        self._job_output = job_output
        self._default_tracker = default_tracker
        self._default_project = default_project
        self._ttl = draft_ttl
        self._now = now
        self._drafts: dict[str, Draft] = {}
        # MCP tools run in worker threads: guards the draft state below
        self._lock = threading.RLock()
        self._submitting: set[str] = set()
        # drafts whose issue exists but whose attachments still need uploading
        self._pending: dict[str, PendingUploads] = {}

    @property
    def default_tracker(self) -> str:
        return self._default_tracker

    def _tracker(self, name: str) -> BugTracker:
        try:
            return self._trackers[name]
        except KeyError:
            raise ValueError(
                f"Unknown tracker {name!r}; expected one of {sorted(self._trackers)}"
            ) from None

    def draft_bug(
        self,
        title: str,
        description: str,
        tags: Sequence[str],
        logs_job_id: str | None,
        tracker: str | None = None,
        project: str | None = None,
        *,
        severity: str = "highest",
        issue_file_time: str = "immediate",
        platform_tags: Sequence[str] = (),
        impacted_features: Sequence[str] = (),
        impacted_vendors: Sequence[str] = (),
        assignee: str | None = None,
        status: str = "New",
        series: str | None = None,
        submission_id: str | None = None,
        test_case: str | None = None,
        parts: Mapping[str, str] | None = None,
        attach_logs: Sequence[str] = (),
    ) -> str:
        draft = self._build(
            _new_draft_id(),
            self._now(),
            uuid.uuid4(),
            title=title,
            description=description,
            tags=tags,
            logs_job_id=logs_job_id,
            tracker=tracker,
            project=project,
            severity=severity,
            issue_file_time=issue_file_time,
            platform_tags=platform_tags,
            impacted_features=impacted_features,
            impacted_vendors=impacted_vendors,
            assignee=assignee,
            status=status,
            series=series,
            submission_id=submission_id,
            test_case=test_case,
            parts=parts,
            attach_logs=attach_logs,
        )
        with self._lock:
            self._drafts[draft.draft_id] = draft
        return draft.draft_id

    def update_draft(self, draft_id: str, **changes: Any) -> Draft:
        """Replace fields of an existing draft (same draft_id), with the same validation"""
        with self._lock:
            old = self.get_draft(draft_id)
            if draft_id in self._submitting:
                raise ValueError(
                    f"The draft {draft_id!r} is being submitted and cannot be changed"
                )
            if draft_id in self._pending:
                raise ValueError(
                    f"The bug of draft {draft_id!r} was already filed and cannot be "
                    "changed; call confirm_submission() to finish uploading its attachments"
                )
            unknown = set(changes) - set(_UPDATABLE)
            if unknown:
                raise ValueError(f"Cannot update {sorted(unknown)}")
            values = {f: getattr(old, _FIELD_OF.get(f, f)) for f in _UPDATABLE}
            values.update({k: v for k, v in changes.items() if v is not None})
            draft = self._build(old.draft_id, old.created_at, old.report_id, **values)
            self._drafts[draft_id] = draft
            return draft

    def _build(
        self,
        draft_id: str,
        created_at: float,
        report_id: uuid.UUID,
        *,
        title: str,
        description: str,
        tags: Sequence[str],
        logs_job_id: str | None,
        tracker: str | None,
        project: str | None,
        severity: str,
        issue_file_time: str,
        platform_tags: Sequence[str],
        impacted_features: Sequence[str],
        impacted_vendors: Sequence[str],
        assignee: str | None,
        status: str,
        series: str | None,
        submission_id: str | None,
        test_case: str | None,
        parts: Mapping[str, str] | None,
        attach_logs: Sequence[str],
    ) -> Draft:
        title, description = title.strip(), description.strip()
        if not title or len(title) > MAX_TITLE_LEN:
            raise ValueError(f"title must be 1-{MAX_TITLE_LEN} characters")
        if not description:
            raise ValueError("description must not be empty")
        if len(tags) > MAX_TAGS or not all(_TAG_RE.fullmatch(t) for t in tags):
            raise ValueError(
                f"tags must be at most {MAX_TAGS} items of letters, digits, '.', '_', '+', '-'"
            )
        if severity not in SEVERITIES:
            raise ValueError(f"severity must be one of {list(SEVERITIES)}")
        if issue_file_time not in ISSUE_FILE_TIMES:
            raise ValueError(f"issue_file_time must be one of {list(ISSUE_FILE_TIMES)}")
        if status not in BUG_STATUSES:
            raise ValueError(f"status must be one of {list(BUG_STATUSES)}")
        for name, values in (
            ("platform_tags", platform_tags),
            ("impacted_features", impacted_features),
            ("impacted_vendors", impacted_vendors),
        ):
            if len(values) > MAX_TAGS or not all(_TAG_RE.fullmatch(v) for v in values):
                raise ValueError(
                    f"{name} must be words without spaces or special characters"
                )
        if assignee is not None and not _ASSIGNEE_RE.fullmatch(assignee):
            raise ValueError(
                "assignee must be a Launchpad ID or a Jira email, without spaces"
            )
        tracker = tracker or self._default_tracker
        self._tracker(tracker)
        logs_dir = self._job_dir(logs_job_id) if logs_job_id is not None else None
        if attach_logs:
            if logs_dir is None:
                raise ValueError("attach_logs needs a logs_job_id")
            attach_logs = _validate_attach_logs(logs_dir, attach_logs)
        output = (
            self._job_output(submission_id, test_case)
            if submission_id and test_case
            else None
        )

        return Draft(
            report_id=report_id,
            draft_id=draft_id,
            title=self._redact(title),
            description=self._redact(description),
            additional_tags=list(tags),
            logs_job_id=logs_job_id,
            tracker=tracker,
            project=project or self._default_project or "",
            created_at=created_at,
            severity=severity,
            issue_file_time=issue_file_time,
            platform_tags=list(platform_tags),
            impacted_features=list(impacted_features),
            impacted_vendors=list(impacted_vendors),
            assignee=assignee or None,
            status=status,
            series=series or None,
            submission_id=submission_id,
            job_id=test_case,
            parts=dict(parts) if parts else None,
            attach_logs=list(attach_logs),
            job_output=dict(output) if output else None,
        )

    def _expired(self, draft: Draft) -> bool:
        return (
            draft.draft_id not in self._submitting
            and self._now() - draft.created_at > self._ttl
        )

    def _drop(self, draft_id: str) -> None:
        self._drafts.pop(draft_id, None)
        pending = self._pending.pop(draft_id, None)
        if pending is not None:
            pending.discard()

    def _drop_expired(self) -> None:
        for d in [d for d in self._drafts.values() if self._expired(d)]:
            self._drop(d.draft_id)

    def has_drafts(self) -> bool:
        with self._lock:
            self._drop_expired()
            return bool(self._drafts)

    def referenced_jobs(self) -> set[str]:
        """Logs jobs that live drafts (incl. unfinished submissions) still need"""
        with self._lock:
            self._drop_expired()
            return {d.logs_job_id for d in self._drafts.values() if d.logs_job_id}

    def get_draft(self, draft_id: str) -> Draft:
        with self._lock:
            draft = self._drafts.get(draft_id)
            if draft is None:
                raise ValueError(
                    f"Unknown draft_id {draft_id!r}; call draft_bug() first"
                )
            if self._expired(draft):
                self._drop(draft_id)
                raise ValueError(
                    f"The draft {draft_id!r} expired; call draft_bug() again"
                )
            return draft

    def filed_url(self, draft_id: str) -> str | None:
        """The URL of the bug already filed for this draft whose uploads are unfinished"""
        with self._lock:
            pending = self._pending.get(draft_id)
            return pending.url if pending else None

    def confirm_submission(
        self, draft_id: str, expected: Draft | None = None
    ) -> dict[str, Any]:
        """Files the draft. expected: the draft the user approved; refuse if it changed since"""
        with self._lock:
            draft = self.get_draft(draft_id)
            if draft_id in self._submitting:
                raise ValueError(
                    f"The draft {draft_id!r} is already being submitted; wait for it"
                )
            if expected is not None and draft != expected:
                raise ValueError(
                    f"The draft {draft_id!r} changed after it was approved; "
                    "show the new preview and ask again"
                )
            self._submitting.add(draft_id)
            pending = self._pending.get(draft_id)
        done = False
        try:
            if pending is not None:
                result = pending.run()
            else:
                logs_dir = (
                    self._job_dir(draft.logs_job_id)
                    if draft.logs_job_id and draft.attach_logs
                    else None
                )
                result = self._tracker(draft.tracker).submit(draft, logs_dir)
            done = True
            return result
        except PartialSubmission as e:
            with self._lock:
                self._pending[draft_id] = e.pending
            raise RuntimeError(
                f"The bug was filed at {e.result.get('url')} but finishing it failed "
                f"({e}). Call confirm_submission() with the same draft_id to retry "
                "only the remaining steps; do NOT draft it again."
            ) from e
        finally:
            with self._lock:
                self._submitting.discard(draft_id)
                # only consume the draft after success so a failure can be retried
                if done:
                    self._drafts.pop(draft_id, None)
                    self._pending.pop(draft_id, None)
