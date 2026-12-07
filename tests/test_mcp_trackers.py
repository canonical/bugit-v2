import dataclasses
import json
import tarfile
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest

from bugit_v2.bug_report_submitters.bug_report_submitter import BugReportSubmitter
from bugit_v2.bug_report_submitters.jira_submitter import JiraBasicAuth
from bugit_v2.mcp_server.bugs import Draft
from bugit_v2.mcp_server.trackers import jira_tracker, launchpad_tracker, local_tracker
from bugit_v2.models.bug_report import BugReport, pretty_issue_file_times


def make_draft(
    project: str | None = "PROJ",
    logs: str | None = "j",
    attach_logs: list[str] | None = None,
) -> Draft:
    return Draft(
        draft_id="d1", title="Title", description="Body",
        additional_tags=["wifi", "regression"], logs_job_id=logs, tracker="x",
        project=project or "", created_at=0.0, attach_logs=attach_logs or [],
    )  # fmt: skip


class FakeSubmitter(BugReportSubmitter[JiraBasicAuth]):
    def __init__(self) -> None:
        self.report: BugReport | None = None
        self.uploads: list[tuple[str, list[str]]] = []
        self.finalized = False
        self.auth: JiraBasicAuth | None = None
        self.raw_uploads: list[tuple[str | None, str]] = []

    def submit(self, bug_report: BugReport) -> Generator[str, None, None]:
        self.report = bug_report
        yield "step"

    def upload_attachment(
        self, attachment_file: Path, filename: str | None = None
    ) -> None:
        with tarfile.open(attachment_file) as t:
            self.uploads.append((filename or attachment_file.name, t.getnames()))

    def finalize(self) -> None:
        self.finalized = True

    def bug_exists(self, bug_id: str) -> bool:
        return False

    def get_cached_credentials(self) -> JiraBasicAuth | None:
        return None

    @property
    def bug_url(self) -> str:
        return "https://bugs.example/123"


@pytest.fixture
def logs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "logs"
    d.mkdir()
    (d / "dmesg-of-boot-0.log").write_text("hello")
    return d


@pytest.fixture(autouse=True)
def _cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # bugit's local file submitter first writes its archive to the cwd
    monkeypatch.chdir(tmp_path)


def _archive(res: dict[str, Any]) -> dict[str, bytes]:
    """member name -> content of a local tracker's report archive"""
    path = Path(res["path"])
    assert res["url"] == path.as_uri() and path.parent.name == "reports"
    with tarfile.open(path) as tar:
        files = {}
        for m in tar.getmembers():
            if m.isfile():
                member = tar.extractfile(m)
                assert member is not None
                files[m.name.removeprefix("./")] = member.read()
        return files


def _tar_names(data: bytes) -> list[str]:
    import io

    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return tar.getnames()


def test_launchpad_submit_builds_report_and_uploads_logs(logs_dir: Path):
    sub = FakeSubmitter()
    t = launchpad_tracker(lambda: sub)
    out = t.submit(make_draft(), logs_dir)
    assert out == {
        "url": "https://bugs.example/123",
        "id": "123",
        "tracker": "launchpad",
    }
    r = sub.report
    assert r is not None
    assert (r.title, r.description, r.project) == ("Title", "Body", "PROJ")
    assert list(r.additional_tags) == ["wifi", "regression"]
    assert r.checkbox_session is None and r.job_id is None
    assert sub.uploads == [("dmesg.tar.xz", ["dmesg-of-boot-0.log"])]
    assert sub.finalized


def test_launchpad_submit_without_logs_or_project(logs_dir: Path):
    sub = FakeSubmitter()
    t = launchpad_tracker(lambda: sub)
    with pytest.raises(ValueError, match="project"):
        t.submit(make_draft(project=None), None)
    t.submit(make_draft(), None)
    assert sub.uploads == []


def test_jira_submit_sets_credentials(logs_dir: Path):
    sub = FakeSubmitter()
    t = jira_tracker(lambda: sub, credentials=lambda: JiraBasicAuth("e@x.io", "tok"))
    out = t.submit(make_draft(), logs_dir)
    assert sub.auth is not None
    assert sub.auth.email == "e@x.io" and sub.auth.token == "tok"
    assert out["url"] == "https://bugs.example/123"


def test_jira_submit_without_credentials_fails():
    t = jira_tracker(FakeSubmitter, credentials=lambda: None)
    with pytest.raises(RuntimeError, match="credentials"):
        t.submit(make_draft(), None)


def test_submit_maps_every_bugit_field_and_job_context():
    sub = FakeSubmitter()
    t = launchpad_tracker(lambda: sub)
    d = make_draft(logs=None)
    d = dataclasses.replace(
        d,
        severity="low",
        issue_file_time="after_reboot",
        platform_tags=["numbat"],
        impacted_features=["wifi"],
        impacted_vendors=["intel"],
        assignee="alice",
        status="Confirmed",
        series="noble",
        submission_id="session:s1",
        job_id="a::b",
        job_output={"stdout": "out"},
    )
    t.submit(d, None)
    r = sub.report
    assert r is not None
    assert (r.severity, r.issue_file_time, r.status, r.series) == (
        "low",
        "after_reboot",
        "Confirmed",
        "noble",
    )
    assert list(r.platform_tags) == ["numbat"] and r.assignee == "alice"
    assert list(r.impacted_features) == ["wifi"] and list(r.impacted_vendors) == [
        "intel"
    ]
    # the approved [Job Output] is in the description; the submitter must not
    # reread (and append) the raw session output
    assert r.checkbox_session is None and r.checkbox_submission is None
    assert r.job_id == "a::b"
    assert r.description == "Body\n\n[Job Output]\n\nJob stdout\n----\nout"


def test_jira_gets_the_same_mapping():
    sub = FakeSubmitter()
    t = jira_tracker(lambda: sub, credentials=lambda: JiraBasicAuth("e", "t"))
    d = make_draft(logs=None)
    d = dataclasses.replace(
        d, submission_id="session:s1", job_id="a::b", job_output={"stdout": "out"}
    )
    t.submit(d, None)
    assert sub.report is not None
    assert sub.report.job_id == "a::b" and sub.report.severity == "highest"


def test_local_tracker_files_a_bugit_report_archive(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "acpidump.log").write_text("hello")
    (logs / "snap_list.log").write_text("snaps")
    res = local_tracker(tmp_path / "reports").submit(make_draft(), logs)
    assert res["tracker"] == "local"
    assert Path(res["path"]).name == f"bugit-bug-report-{res['id']}.tar.gz"
    files = _archive(res)
    assert sorted(files) == ["acpidump.tar.xz", "bug-report.json", "snap-list.tar.xz"]
    report = json.loads(files["bug-report.json"])
    stage = pretty_issue_file_times["immediate"]
    assert report["title"] == "Title"
    assert report["description"] == f"Body\n\n[Stage]\n{stage}"
    assert report["checkbox_session"] is None and report["report_id"] == res["id"]
    assert _tar_names(files["acpidump.tar.xz"]) == ["acpidump.log"]


def test_only_selected_logs_are_packed(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "a.txt").write_text("a")
    (logs / "b.txt").write_text("b")
    res = local_tracker(tmp_path / "reports").submit(
        make_draft(attach_logs=["b.txt"]), logs
    )
    assert _tar_names(_archive(res)["other.tar.xz"]) == ["b.txt"]


def test_sosreport_tarball_is_uploaded_as_is_without_size_limit(
    tmp_path: Path, monkeypatch
) -> None:
    from bugit_v2.mcp_server import collector

    monkeypatch.setattr(collector, "MAX_ATTACHED_FILE_BYTES", 4)
    logs = tmp_path / "logs"
    (logs / "sosreport-h" / "sosreport-h").mkdir(parents=True)
    (logs / "sosreport-h.tar.xz").write_text("big tarball")
    (logs / "sosreport-h" / "sosreport-h" / "x").write_text("x")
    (logs / "dmesg-of-boot-0.log").write_text("d")
    names = ["sosreport-h.tar.xz", "sosreport-h/sosreport-h/x", "dmesg-of-boot-0.log"]
    res = local_tracker(tmp_path / "reports").submit(make_draft(attach_logs=names), logs)
    files = _archive(res)
    assert sorted(f for f in files if f != "bug-report.json") == [
        "dmesg.tar.xz",
        "sosreport-h.tar.xz",
    ]
    assert files["sosreport-h.tar.xz"] == b"big tarball"


def test_long_job_output_is_attached_as_a_file():
    sub = FakeSubmitter()
    sub.raw_uploads = []
    sub.upload_attachment = (
        lambda attachment_file, filename=None: sub.raw_uploads.append(
            (filename, Path(attachment_file).read_text())
        )
    )
    t = jira_tracker(lambda: sub, credentials=lambda: JiraBasicAuth("e", "t"))
    out = {"stdout": "x" * 5000, "stderr": "short", "comments": ""}
    t.submit(dataclasses.replace(make_draft(logs=None), submission_id="session:s1", job_id="a::b", job_output=out), None)  # fmt: skip
    assert sub.raw_uploads == [("job_stdout.txt", "x" * 5000)]


def _with_job(d: Draft, tracker: str = "x", out: dict[str, str] | None = None) -> Draft:
    return dataclasses.replace(
        d, tracker=tracker, submission_id="s", job_id="a::b", job_output=out
    )


def test_launchpad_long_output_uses_the_previewed_placeholder():
    from bugit_v2.mcp_server.report import format_preview

    out = {"stdout": "x" * 5000}
    sub = FakeSubmitter()
    sub.upload_attachment = lambda attachment_file, filename=None: None
    d = _with_job(make_draft(logs=None), "launchpad", out)
    launchpad_tracker(lambda: sub).submit(d, None)
    assert sub.report is not None
    assert "x" * 5000 not in sub.report.description
    assert "It's in the job_stdout.txt file" in sub.report.description
    assert sub.report.description in format_preview(d, out)


def test_local_tracker_writes_the_previewed_report(tmp_path: Path) -> None:
    from bugit_v2.mcp_server.report import format_preview

    out = {"stdout": "<USER> failed", "stderr": "e" * 5000}
    d = _with_job(make_draft(logs=None), "local", out)
    res = local_tracker(tmp_path / "reports").submit(d, None)
    files = _archive(res)
    description = json.loads(files["bug-report.json"])["description"]
    assert "[Job Output]" in description and "[Stage]" in description
    assert format_preview(d, out).endswith(f"\n\n{description}")
    assert files["job_stderr.txt"] == b"e" * 5000


class FlakyUploads(FakeSubmitter):
    def __init__(self) -> None:
        super().__init__()
        self.created = 0
        self.fail_next_upload = True

    def submit(self, bug_report: BugReport) -> Generator[str, None, None]:
        self.created += 1
        yield from super().submit(bug_report)

    def upload_attachment(
        self, attachment_file: Path, filename: str | None = None
    ) -> None:
        if self.fail_next_upload:
            self.fail_next_upload = False
            raise ConnectionError("upload failed")
        super().upload_attachment(attachment_file, filename)


def test_failed_upload_resumes_without_creating_another_issue(logs_dir: Path):
    from bugit_v2.mcp_server.bugs import PartialSubmission

    sub = FlakyUploads()
    t = launchpad_tracker(lambda: sub)
    with pytest.raises(PartialSubmission) as exc:
        t.submit(make_draft(attach_logs=["dmesg-of-boot-0.log"]), logs_dir)
    assert exc.value.result["url"] == "https://bugs.example/123"
    assert not sub.finalized
    assert exc.value.pending.run()["id"] == "123"
    assert sub.created == 1
    assert sub.uploads == [("dmesg.tar.xz", ["dmesg-of-boot-0.log"])]
    assert sub.finalized


class FailsAfterCreating(FakeSubmitter):
    def __init__(self) -> None:
        super().__init__()
        self.created = 0
        self.settings_saved = False

    def submit(self, bug_report: BugReport) -> Generator[str, None, None]:
        self.created += 1
        yield from super().submit(bug_report)
        raise ConnectionError("saving the settings failed")

    def has_unfinished_submit(self) -> bool:
        return self.created > 0 and not self.settings_saved

    def resume_submit(self) -> Generator[str, None, None]:
        self.settings_saved = True
        yield "saved"


def test_failure_after_the_issue_exists_resumes_it_instead_of_refiling(
    logs_dir: Path,
):
    from bugit_v2.mcp_server.bugs import PartialSubmission

    sub = FailsAfterCreating()
    with pytest.raises(PartialSubmission) as exc:
        launchpad_tracker(lambda: sub).submit(
            make_draft(attach_logs=["dmesg-of-boot-0.log"]), logs_dir
        )
    assert sub.uploads == [] and not sub.finalized
    assert exc.value.pending.run()["id"] == "123"
    assert sub.created == 1 and sub.settings_saved and sub.finalized
    assert sub.uploads == [("dmesg.tar.xz", ["dmesg-of-boot-0.log"])]


def test_failure_before_the_issue_exists_is_a_plain_error(logs_dir: Path):
    class FailsEarly(FakeSubmitter):
        def submit(self, bug_report: BugReport) -> Generator[str, None, None]:
            raise ConnectionError("login failed")
            yield ""

    with pytest.raises(ConnectionError):
        launchpad_tracker(FailsEarly).submit(make_draft(), logs_dir)


def test_launchpad_settings_resume_without_a_second_series_nomination():
    from unittest.mock import MagicMock
    from uuid import uuid4

    from bugit_v2.bug_report_submitters.launchpad_submitter import LaunchpadSubmitter

    sub = LaunchpadSubmitter()
    sub.lp_client = MagicMock()
    sub.lp_client.people.__getitem__.side_effect = lambda name: f"person:{name}"
    sub.lp_client.project.getSeries.side_effect = lambda name: f"series:{name}"
    bug = MagicMock()
    task = bug.bug_tasks[0]
    task.lp_save.side_effect = [ConnectionError("timeout"), None]
    sub.lp_bug_object = bug
    sub._unsaved_report = BugReport(  # pyright: ignore[reportPrivateUsage]
        report_id=uuid4(),
        title="t",
        description="d",
        project="p",
        severity="high",
        issue_file_time="immediate",
        checkbox_session=None,
        checkbox_submission=None,
        job_id=None,
        assignee="me",
        status="Confirmed",
        series="noble",
    )
    with pytest.raises(ConnectionError):
        list(sub._save_settings())  # pyright: ignore[reportPrivateUsage]
    assert sub.has_unfinished_submit()
    list(sub.resume_submit())
    assert not sub.has_unfinished_submit()
    bug.addNomination.assert_called_once_with(target="series:noble")
    assert task.lp_save.call_count == 2
    assert (task.assignee, task.status, task.importance) == (
        "person:me",
        "Confirmed",
        "High",
    )


def test_submitters_never_see_raw_checkbox_data(logs_dir: Path) -> None:
    sub = FakeSubmitter()
    d = dataclasses.replace(
        make_draft(),
        checkbox_session=object(),  # type: ignore[arg-type]
        checkbox_submission=object(),  # type: ignore[arg-type]
    )
    launchpad_tracker(lambda: sub).submit(d, logs_dir)
    assert sub.report is not None
    assert sub.report.checkbox_session is None
    assert sub.report.checkbox_submission is None


def test_oversized_file_fails_before_the_issue_is_created(tmp_path: Path, monkeypatch):
    from bugit_v2.mcp_server import collector

    monkeypatch.setattr(collector, "MAX_ATTACHED_FILE_BYTES", 4)
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "dmesg-of-boot-0.log").write_text("grew after the draft")
    sub = FakeSubmitter()
    with pytest.raises(ValueError, match="size limit"):
        launchpad_tracker(lambda: sub).submit(
            make_draft(attach_logs=["dmesg-of-boot-0.log"]), logs
        )
    assert sub.report is None
