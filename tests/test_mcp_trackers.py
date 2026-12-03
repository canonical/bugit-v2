import dataclasses
import tarfile
from pathlib import Path

import pytest

from bugit_v2.bug_report_submitters.jira_submitter import JiraBasicAuth
from bugit_v2.mcp_server.bugs import Draft
from bugit_v2.mcp_server.trackers import JiraTracker, LaunchpadTracker
from bugit_v2.models.bug_report import BugReport


def make_draft(
    project: str | None = "PROJ",
    logs: str | None = "j",
    attach_logs: list[str] | None = None,
) -> Draft:
    return Draft(
        "d1", "Title", "Body", ["wifi", "regression"], logs, "x", project, 0.0,
        attach_logs=attach_logs or [],
    )  # fmt: skip


class FakeSubmitter:
    def __init__(self) -> None:
        self.report: BugReport | None = None
        self.uploads: list[tuple[str, list[str]]] = []
        self.finalized = False
        self.auth: JiraBasicAuth | None = None
        self.raw_uploads: list[tuple[str | None, str]] = []

    def submit(self, report):
        self.report = report
        yield "step"

    def upload_attachment(self, path: Path, filename: str | None = None):
        with tarfile.open(path) as t:
            self.uploads.append((filename or path.name, t.getnames()))

    def finalize(self):
        self.finalized = True

    @property
    def bug_url(self) -> str:
        return "https://bugs.example/123"


@pytest.fixture
def logs_dir(tmp_path: Path) -> Path:
    d = tmp_path / "logs"
    d.mkdir()
    (d / "dmesg-of-boot-0.log").write_text("hello")
    return d


def test_launchpad_submit_builds_report_and_uploads_logs(logs_dir: Path):
    sub = FakeSubmitter()
    t = LaunchpadTracker(lambda: sub)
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
    t = LaunchpadTracker(lambda: sub)
    with pytest.raises(ValueError, match="project"):
        t.submit(make_draft(project=None), None)
    t.submit(make_draft(), None)
    assert sub.uploads == []


def test_jira_submit_sets_credentials(logs_dir: Path):
    sub = FakeSubmitter()
    t = JiraTracker(lambda: sub, credentials=lambda: ("e@x.io", "tok"))
    out = t.submit(make_draft(), logs_dir)
    assert sub.auth is not None
    assert sub.auth.email == "e@x.io" and sub.auth.token == "tok"
    assert out["url"] == "https://bugs.example/123"


def test_jira_submit_without_credentials_fails():
    t = JiraTracker(FakeSubmitter, credentials=lambda: None)
    with pytest.raises(RuntimeError, match="credentials"):
        t.submit(make_draft(), None)


def _output(submission_id: str, test_case: str):
    assert (submission_id, test_case) == ("session:s1", "a::b")
    return {"stdout": "out"}


def test_submit_maps_every_bugit_field_and_job_context():
    sub = FakeSubmitter()
    t = LaunchpadTracker(lambda: sub, job_output=_output)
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
        test_case="a::b",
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
    t = JiraTracker(lambda: sub, credentials=lambda: ("e", "t"), job_output=_output)
    d = make_draft(logs=None)
    d = dataclasses.replace(d, submission_id="session:s1", test_case="a::b")
    t.submit(d, None)
    assert sub.report is not None
    assert sub.report.job_id == "a::b" and sub.report.severity == "highest"


def test_local_tracker_writes_report_and_logs(tmp_path: Path) -> None:
    from bugit_v2.mcp_server.trackers import LocalTracker

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "acpidump.log").write_text("hello")
    (logs / "snap_list.log").write_text("snaps")
    t = LocalTracker(tmp_path / "reports")
    res = t.submit(make_draft(), logs)
    assert res["tracker"] == "local"
    d = Path(res["path"])
    assert (d / "report.md").read_text().startswith("# Title")
    assert "Body" in (d / "report.md").read_text()
    assert sorted(f.name for f in d.glob("*.tar.xz")) == [
        "acpidump.tar.xz",
        "snap-list.tar.xz",
    ]
    with tarfile.open(d / "acpidump.tar.xz") as tar:
        assert tar.getnames() == ["acpidump.log"]
    assert res["id"] == d.name


def test_only_selected_logs_are_packed(tmp_path: Path) -> None:
    from bugit_v2.mcp_server.trackers import LocalTracker

    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "a.txt").write_text("a")
    (logs / "b.txt").write_text("b")
    res = LocalTracker(tmp_path / "reports").submit(
        make_draft(attach_logs=["b.txt"]), logs
    )
    with tarfile.open(Path(res["path"]) / "other.tar.xz") as tar:
        assert tar.getnames() == ["b.txt"]


def test_sosreport_tarball_is_uploaded_as_is_without_size_limit(
    tmp_path: Path, monkeypatch
) -> None:
    from bugit_v2.mcp_server import trackers

    monkeypatch.setattr(trackers, "MAX_ATTACHED_FILE_BYTES", 4)
    logs = tmp_path / "logs"
    (logs / "sosreport-h" / "sosreport-h").mkdir(parents=True)
    (logs / "sosreport-h.tar.xz").write_text("big tarball")
    (logs / "sosreport-h" / "sosreport-h" / "x").write_text("x")
    (logs / "dmesg-of-boot-0.log").write_text("d")
    names = ["sosreport-h.tar.xz", "sosreport-h/sosreport-h/x", "dmesg-of-boot-0.log"]
    res = trackers.LocalTracker(tmp_path / "reports").submit(
        make_draft(attach_logs=names), logs
    )
    out = Path(res["path"])
    assert sorted(f.name for f in out.iterdir() if f.name != "report.md") == [
        "dmesg.tar.xz",
        "sosreport-h.tar.xz",
    ]
    assert (out / "sosreport-h.tar.xz").read_text() == "big tarball"


def test_long_job_output_is_attached_as_a_file():
    sub = FakeSubmitter()
    sub.raw_uploads = []
    sub.upload_attachment = lambda path, filename=None: sub.raw_uploads.append(
        (filename, Path(path).read_text())
    )
    t = JiraTracker(
        lambda: sub,
        credentials=lambda: ("e", "t"),
        job_output=lambda *_: {"stdout": "x" * 5000, "stderr": "short", "comments": ""},
    )
    t.submit(dataclasses.replace(make_draft(logs=None), submission_id="session:s1", test_case="a::b"), None)  # fmt: skip
    assert sub.raw_uploads == [("job_stdout.txt", "x" * 5000)]


def _with_job(d: Draft, tracker: str = "x") -> Draft:
    return dataclasses.replace(d, tracker=tracker, submission_id="s", test_case="a::b")


def test_launchpad_long_output_uses_the_previewed_placeholder():
    from bugit_v2.mcp_server.report import format_preview

    out = {"stdout": "x" * 5000}
    sub = FakeSubmitter()
    sub.upload_attachment = lambda path, filename=None: None
    d = _with_job(make_draft(logs=None), "launchpad")
    LaunchpadTracker(lambda: sub, job_output=lambda *_: out).submit(d, None)
    assert sub.report is not None
    assert "x" * 5000 not in sub.report.description
    assert "It's in the job_stdout.txt file" in sub.report.description
    assert sub.report.description in format_preview(d, out)


def test_local_tracker_writes_the_previewed_report(tmp_path: Path) -> None:
    from bugit_v2.mcp_server.report import format_preview
    from bugit_v2.mcp_server.trackers import LocalTracker

    out = {"stdout": "<USER> failed", "stderr": "e" * 5000}
    d = _with_job(make_draft(logs=None), "local")
    res = LocalTracker(tmp_path, job_output=lambda *_: out).submit(d, None)
    report = (Path(res["path"]) / "report.md").read_text()
    body = report.split("\n\n", 2)[2].strip()
    assert format_preview(d, out).endswith(body)
    assert "[Job Output]" in body and "[Stage]" in body
    assert (Path(res["path"]) / "job_stderr.txt").read_text() == "e" * 5000


class FlakyUploads(FakeSubmitter):
    def __init__(self) -> None:
        super().__init__()
        self.created = 0
        self.fail_next_upload = True

    def submit(self, report):
        self.created += 1
        yield from super().submit(report)

    def upload_attachment(self, path: Path, filename: str | None = None):
        if self.fail_next_upload:
            self.fail_next_upload = False
            raise ConnectionError("upload failed")
        super().upload_attachment(path, filename)


def test_failed_upload_resumes_without_creating_another_issue(logs_dir: Path):
    from bugit_v2.mcp_server.bugs import PartialSubmission

    sub = FlakyUploads()
    t = LaunchpadTracker(lambda: sub)
    with pytest.raises(PartialSubmission) as exc:
        t.submit(make_draft(attach_logs=["dmesg-of-boot-0.log"]), logs_dir)
    assert exc.value.result["url"] == "https://bugs.example/123"
    assert not sub.finalized
    assert exc.value.pending.run()["id"] == "123"
    assert sub.created == 1
    assert sub.uploads == [("dmesg.tar.xz", ["dmesg-of-boot-0.log"])]
    assert sub.finalized
