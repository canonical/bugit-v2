from pathlib import Path
from typing import Any

import pytest

from bugit_v2.mcp_server.bugs import BugService, Draft


class FakeTracker:
    def __init__(self) -> None:
        self.submitted: list[tuple[Draft, Path | None]] = []

    def submit(self, draft: Draft, logs_dir: Path | None) -> dict[str, Any]:
        self.submitted.append((draft, logs_dir))
        return {"url": "http://x/2", "id": "2"}


@pytest.fixture
def parts(tmp_path: Path):
    lp, jira = FakeTracker(), FakeTracker()
    logs = tmp_path / "job1"
    logs.mkdir()

    def job_dir(job_id: str) -> Path:
        if job_id != "job1":
            raise ValueError("Unknown job_id")
        return logs

    clock = {"t": 1000.0}
    svc = BugService(
        {"launchpad": lp, "jira": jira},
        job_dir=job_dir,
        redact=lambda s: s.replace("alice", "<USER>"),
        default_tracker="launchpad",
        default_project="oem-priority",
        draft_ttl=60,
        now=lambda: clock["t"],
    )
    return svc, lp, jira, logs, clock


def test_draft_with_unknown_tracker_is_rejected(parts):
    svc, *_ = parts
    with pytest.raises(ValueError, match="tracker"):
        svc.draft_bug("Title", "Body", [], None, tracker="bugzilla")


def test_draft_id_never_starts_with_a_dash(parts, monkeypatch):
    svc, *_ = parts
    ids = iter(["-QGsic_RrO_vrsVe", "QGsic_RrO_vrsVe-"])
    monkeypatch.setattr(
        "bugit_v2.mcp_server.bugs.secrets.token_urlsafe", lambda n: next(ids)
    )
    assert svc.draft_bug("Title", "Body", [], None) == "QGsic_RrO_vrsVe-"


def test_filed_job_output_is_the_snapshot_taken_with_the_draft(tmp_path: Path):
    live = {"stdout": "first run"}
    lp = FakeTracker()
    svc = BugService(
        {"launchpad": lp},
        job_dir=lambda _: tmp_path,
        job_output=lambda sid, tc: dict(live) if (sid, tc) == ("s", "t") else None,
    )
    d = svc.draft_bug("T", "D", [], None, submission_id="s", test_case="t")
    approved = svc.get_draft(d)
    live["stdout"] = "retry overwrote the io-log"
    svc.confirm_submission(d, approved)
    assert lp.submitted[-1][0].job_output == {"stdout": "first run"}


def test_referenced_jobs_are_those_of_live_drafts(parts):
    svc, _, _, _, clock = parts
    svc.draft_bug("T", "D", [], "job1")
    svc.draft_bug("T", "D", [], None)
    assert svc.referenced_jobs() == {"job1"}
    clock["t"] += 61
    assert svc.referenced_jobs() == set()


def test_draft_rejects_oversized_attachments(parts, monkeypatch):
    from bugit_v2.mcp_server import collector

    svc, _, _, logs, _ = parts
    monkeypatch.setattr(collector, "MAX_ATTACHED_FILE_BYTES", 4)
    (logs / "big.log").write_text("12345")
    (logs / "sosreport-h.tar.xz").write_text("12345")
    with pytest.raises(ValueError, match=r"Cannot attach \['big.log'\]: over"):
        svc.draft_bug("T", "D", [], "job1", attach_logs=["big.log"])
    d = svc.draft_bug("T", "D", [], "job1", attach_logs=["sosreport-h.tar.xz"])
    with pytest.raises(ValueError, match="big.log"):
        svc.update_draft(d, attach_logs=["big.log"])


def test_draft_does_not_submit(parts):
    svc, lp, _, logs, _ = parts
    draft_id = svc.draft_bug("Title", "Body by alice", ["wifi"], "job1")
    assert isinstance(draft_id, str) and draft_id
    assert lp.submitted == []
    d = svc.get_draft(draft_id)
    assert d.description == "Body by <USER>"
    assert (
        d.additional_tags == ["wifi"]
        and d.project == "oem-priority"
        and d.tracker == "launchpad"
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"title": "", "description": "d", "tags": [], "logs_job_id": "job1"},
        {"title": "t" * 201, "description": "d", "tags": [], "logs_job_id": "job1"},
        {"title": "t", "description": " ", "tags": [], "logs_job_id": "job1"},
        {"title": "t", "description": "d", "tags": [""], "logs_job_id": "job1"},
        {"title": "t", "description": "d", "tags": ["has space"], "logs_job_id": "job1"},
        {"title": "t", "description": "d", "tags": [], "logs_job_id": "nope"},
    ],
)
def test_draft_validation(parts, kwargs):
    svc, *_ = parts
    with pytest.raises(ValueError):
        svc.draft_bug(**kwargs)


def test_draft_without_logs_job_allowed(parts):
    svc, *_ = parts
    assert svc.draft_bug("t", "d", [], None)


def test_confirm_submits_once_with_logs(parts):
    svc, lp, _, logs, _ = parts
    (logs / "dmesg.log").write_text("x")
    draft_id = svc.draft_bug("T", "D", ["a"], "job1", attach_logs=["dmesg.log"])
    result = svc.confirm_submission(draft_id)
    assert result["url"] == "http://x/2"
    assert lp.submitted[0][0].title == "T" and lp.submitted[0][1] == logs
    with pytest.raises(ValueError, match="draft"):
        svc.confirm_submission(draft_id)


def test_confirm_unknown_draft(parts):
    svc, lp, *_ = parts
    with pytest.raises(ValueError, match="draft"):
        svc.confirm_submission("made-up")
    assert lp.submitted == []


def test_expired_draft(parts):
    svc, lp, _, _, clock = parts
    draft_id = svc.draft_bug("T", "D", [], None)
    clock["t"] += 61
    with pytest.raises(ValueError, match="expired|draft"):
        svc.confirm_submission(draft_id)
    assert lp.submitted == []


def test_failed_submission_keeps_draft_for_retry(parts):
    svc, lp, *_ = parts
    calls = {"n": 0}
    orig = lp.submit

    def flaky(draft, logs_dir):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("network down")
        return orig(draft, logs_dir)

    lp.submit = flaky
    draft_id = svc.draft_bug("T", "D", [], None)
    with pytest.raises(RuntimeError):
        svc.confirm_submission(draft_id)
    assert svc.confirm_submission(draft_id)["id"] == "2"


def _draft(svc, **kw):
    return svc.get_draft(svc.draft_bug("T", "D", [], None, **kw))


def test_draft_defaults_match_bugit_editor(parts):
    d = _draft(parts[0])
    assert (d.severity, d.issue_file_time, d.status) == ("highest", "immediate", "New")
    assert d.platform_tags == [] and d.assignee is None and d.series is None


def test_draft_carries_bugit_fields_and_redacts_free_text(parts):
    d = _draft(
        parts[0],
        severity="low",
        issue_file_time="after_reboot",
        platform_tags=["numbat-hello"],
        impacted_features=["wifi"],
        impacted_vendors=["intel"],
        assignee="alice",
        status="Confirmed",
        series="noble",
        submission_id="session:s",
        test_case="a::b",
    )
    assert (d.severity, d.issue_file_time, d.status, d.series) == (
        "low",
        "after_reboot",
        "Confirmed",
        "noble",
    )
    assert d.platform_tags == ["numbat-hello"] and d.impacted_vendors == ["intel"]
    assert d.assignee == "alice"  # identity, not free text: must stay exact
    assert (d.submission_id, d.job_id) == ("session:s", "a::b")


@pytest.mark.parametrize(
    "kw",
    [
        {"severity": "critical"},
        {"issue_file_time": "yesterday"},
        {"status": "Fixed"},
        {"platform_tags": ["has space"]},
        {"impacted_features": ["bad;tag"]},
        {"assignee": "no spaces allowed"},
    ],
)
def test_draft_rejects_invalid_bugit_fields(parts, kw):
    with pytest.raises(ValueError):
        _draft(parts[0], **kw)


def test_saved_dut_info_is_found_across_users(tmp_path, monkeypatch):
    import bugit_v2.models.dut_info as di

    snap_dir = tmp_path / "home/ubuntu/snap/bugit"
    f = snap_dir / "42" / di.DUT_INFO_DIR.name / "dut_info.json"
    f.parent.mkdir(parents=True)
    f.write_text(di.DutInfo(cid="202401-12345", project="p").model_dump_json())
    (snap_dir / "current").symlink_to("42")
    # a retained older revision's copy (cleared in the current one) is ignored
    old = snap_dir / "41" / di.DUT_INFO_DIR.name / "dut_info.json"
    old.parent.mkdir(parents=True)
    old.write_text(di.DutInfo(cid="201901-00000", project="old").model_dump_json())
    monkeypatch.setattr(di, "DUT_INFO_DIR", tmp_path / "nothing" / di.DUT_INFO_DIR.name)
    monkeypatch.setattr(di, "HOST_FS", tmp_path)
    assert di.get_saved_dut_info() is None
    info = di.get_saved_dut_info(search_other_users=True)
    assert info and info.cid == "202401-12345" and info.project == "p"

    # a selected user is read alone: no fallback to other users' files
    info = di.get_saved_dut_info(user_home=tmp_path / "home/ubuntu")
    assert info is not None
    assert info.cid == "202401-12345"
    assert di.get_saved_dut_info(user_home=tmp_path / "home/other") is None


def test_logs_not_attached_unless_selected(parts):
    svc, lp, _, logs, _ = parts
    (logs / "dmesg.log").write_text("x")
    (logs / "sub").mkdir()
    (logs / "sub" / "a.log").write_text("y")
    d = svc.draft_bug("T", "D", [], "job1")
    assert svc.get_draft(d).attach_logs == []
    svc.confirm_submission(d)
    assert lp.submitted[-1][1] is None

    d = svc.draft_bug("T", "D", [], "job1")
    svc.update_draft(d, attach_logs=["sub/a.log", "sub/a.log"], severity="low")
    got = svc.get_draft(d)
    assert (got.attach_logs, got.severity) == (["sub/a.log"], "low")
    svc.update_draft(d, attach_logs=[])
    assert svc.get_draft(d).attach_logs == []


@pytest.mark.parametrize("name", ["missing.log", "../job1", "/etc/passwd", "sub"])
def test_attach_logs_rejects_bad_names(parts, name):
    svc, _, _, logs, _ = parts
    (logs / "sub").mkdir()
    with pytest.raises(ValueError, match="Cannot attach"):
        svc.draft_bug("T", "D", [], "job1", attach_logs=[name])


def test_attach_logs_needs_job(parts):
    with pytest.raises(ValueError, match="logs_job_id"):
        parts[0].draft_bug("T", "D", [], None, attach_logs=["a"])


def test_expired_drafts_do_not_keep_the_daemon_busy(parts):
    svc, _, _, _, clock = parts
    svc.draft_bug("T", "D", [], None)
    assert svc.has_drafts()
    clock["t"] += 61
    assert not svc.has_drafts()


def test_overlapping_confirmations_and_edits_are_rejected(parts):
    import threading

    svc, lp, *_ = parts
    entered, release = threading.Event(), threading.Event()
    orig = lp.submit

    def slow(draft, logs_dir):
        entered.set()
        release.wait(5)
        return orig(draft, logs_dir)

    lp.submit = slow
    draft_id = svc.draft_bug("T", "D", [], None)
    first = threading.Thread(target=svc.confirm_submission, args=(draft_id,))
    first.start()
    assert entered.wait(5)
    with pytest.raises(ValueError, match="already being submitted"):
        svc.confirm_submission(draft_id)
    with pytest.raises(ValueError, match="being submitted"):
        svc.update_draft(draft_id, title="T2")
    release.set()
    first.join(5)
    assert len(lp.submitted) == 1


def test_confirm_refuses_a_draft_changed_after_approval(parts):
    svc, lp, *_ = parts
    draft_id = svc.draft_bug("T", "D", [], None)
    approved = svc.get_draft(draft_id)
    svc.update_draft(draft_id, title="Changed")
    with pytest.raises(ValueError, match="changed"):
        svc.confirm_submission(draft_id, approved)
    assert lp.submitted == []


def test_partial_submission_retries_only_the_uploads(parts):
    from bugit_v2.mcp_server.bugs import PartialSubmission

    svc, lp, *_ = parts

    class Pending:
        url = "http://x/9"

        def __init__(self) -> None:
            self.runs = 0
            self.discarded = False

        def run(self):
            self.runs += 1
            return {"url": self.url, "id": "9"}

        def discard(self):
            self.discarded = True

    pending = Pending()

    def created_then_failed(draft, logs_dir):
        lp.submitted.append((draft, logs_dir))
        raise PartialSubmission({"url": pending.url}, pending, OSError("upload"))

    lp.submit = created_then_failed
    draft_id = svc.draft_bug("T", "D", [], None)
    with pytest.raises(RuntimeError, match="filed at http://x/9"):
        svc.confirm_submission(draft_id)
    assert svc.filed_url(draft_id) == "http://x/9"
    with pytest.raises(ValueError, match="already filed"):
        svc.update_draft(draft_id, title="T2")
    assert svc.confirm_submission(draft_id)["id"] == "9"
    assert len(lp.submitted) == 1 and pending.runs == 1
    assert not svc.has_drafts()
