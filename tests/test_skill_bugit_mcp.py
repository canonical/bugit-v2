import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[1] / ".github/skills/bugit/scripts/bugit_mcp.py"
_spec = importlib.util.spec_from_file_location("bugit_mcp", _PATH)
assert _spec and _spec.loader
bugit_mcp = importlib.util.module_from_spec(_spec)
sys.modules["bugit_mcp"] = bugit_mcp
_spec.loader.exec_module(bugit_mcp)

ROWS = [
    {
        "submission_id": "session:new",
        "testplan_id": "ns::plan",
        "failed_at": "2026-01-02T03:04:05.1+00:00",
        "test_id": "ns::gfx/a",
    },
    {
        "submission_id": "session:old",
        "testplan_id": "ns::plan",
        "failed_at": "2026-01-01T00:00:00+00:00",
        "test_id": "ns::gfx/a",
    },
]


GROUPS = [
    {
        "submission_id": "session:new",
        "testplan_id": "ns::plan",
        "modified": "2026-01-02T03:04:05",
        "tests": [
            {
                "test_id": "ns::gfx/a",
                "outcome": "fail",
                "failed_at": "2026-01-02T03:04:05.1+00:00",
            }
        ],
    },
    {
        "submission_id": "session:old",
        "testplan_id": "ns::plan",
        "modified": "2026-01-01T00:00:00",
        "tests": [
            {
                "test_id": "ns::gfx/a",
                "outcome": "fail",
                "failed_at": "2026-01-01T00:00:00+00:00",
            }
        ],
    },
]


def test_labels_round_trip_to_test_and_submission():
    labels = [bugit_mcp.label(r) for r in ROWS]
    assert labels[1] == "[plan @ 2026-01-01T00:00:00] gfx/a (session:old)"
    assert bugit_mcp.parse_tests(labels[1:], ROWS) == [("ns::gfx/a", "session:old")]
    # a bare id picks the newest run; duplicates collapse
    assert bugit_mcp.parse_tests(["gfx/a", "ns::gfx/a"], ROWS) == [
        ("ns::gfx/a", "session:new")
    ]
    with pytest.raises(bugit_mcp.Usage, match="not a failed test"):
        bugit_mcp.parse_tests(["gfx/zzz"], ROWS)


def test_flatten_groups_reconstructs_flat_rows_for_parse_tests():
    flat = bugit_mcp.flatten_groups(GROUPS)
    assert [
        (r["submission_id"], r["testplan_id"], r["test_id"], r["failed_at"])
        for r in flat
    ] == [
        (r["submission_id"], r["testplan_id"], r["test_id"], r["failed_at"])
        for r in ROWS
    ]
    # the flattened rows keep working with parse_tests, unchanged
    assert bugit_mcp.parse_tests(["gfx/a"], flat) == [("ns::gfx/a", "session:new")]


def test_cmd_failures_prints_tests_grouped_by_submission(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1")

    class FakeClient:
        def call(self, tool, **args):
            assert tool == "list_failed_tests"
            return GROUPS

    assert bugit_mcp.cmd_failures(FakeClient(), argparse.Namespace()) == 0
    out = json.loads(capsys.readouterr().out)
    assert [g["submission_id"] for g in out] == ["session:new", "session:old"]
    assert out[0]["tests"] == ["[plan @ 2026-01-02T03:04:05] gfx/a (session:new)"]
    assert out[0]["choices"] == ["session:new | gfx/a | n/a"]
    assert out[0]["severity_hints"] == {
        out[0]["tests"][0]: {"cert_status": None, "suggested_severity": None}
    }
    # every choice is saved for `ask_form.py failures`; drafts are kept
    state = bugit_mcp.load_state()
    assert state["_failures"]["choices"] == [ch for g in out for ch in g["choices"]]
    assert state["d1"] == {"job_id": "job1"}


LOGS = [
    {
        "name": "dmesg-of-boot-1.log",
        "size": 3,
        "collector": "dmesg",
        "collector_description": "dmesg Logs of This Boot",
    },
    {
        "name": "snap_list.log",
        "size": 5,
        "collector": "snap-list",
        "collector_description": "List of Snaps",
    },
    {"name": "snap_info.log", "size": 7, "collector": "snap-list"},
]


def test_attach_summary_prints_groups_and_a_groups_only_form(capsys):
    bugit_mcp.print_log_summary(LOGS)
    out = capsys.readouterr().out
    assert "- dmesg: dmesg Logs of This Boot (1 files, 3 bytes)" in out
    assert "- snap-list: List of Snaps (2 files, 12 bytes)" in out
    assert "snap_info.log" not in out
    schema = json.loads(out[out.index("{") :])
    assert schema["properties"]["groups"]["items"]["enum"] == ["dmesg", "snap-list"]
    assert "files" not in schema["properties"]


def test_attach_files_flag_lists_every_file_grouped(capsys):
    bugit_mcp.print_log_list(LOGS)
    out = capsys.readouterr().out
    assert "## snap-list: List of Snaps (2 files)" in out
    assert "snap_info.log  (7 bytes)" in out


def test_cmd_triage_warns_on_cross_submission_selection(capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    calls: list[str] = []
    triage_args: dict[str, object] = {}
    start_args: dict[str, object] = {}

    class FakeClient:
        def call(self, tool, **args):
            calls.append(tool)
            if tool == "check_auth_status":
                return {"authenticated": True}
            if tool == "list_failed_tests":
                return GROUPS
            if tool == "start_log_collection":
                start_args.update(args)
                return "job1"
            if tool == "check_job_status":
                return {"status": "completed"}
            if tool == "triage_failures":
                triage_args.update(args)
                return {
                    "draft_id": "d1",
                    "preview": "P",
                    "errors": {},
                    "logs": {},
                    "warnings": [],
                }
            raise AssertionError(f"unexpected tool {tool}")

    a = argparse.Namespace(
        tracker="local",
        logs="",
        keyword=None,
        override=None,
        stage="later",
        tests=[bugit_mcp.label(r) for r in bugit_mcp.flatten_groups(GROUPS)],
    )
    assert bugit_mcp.cmd_triage(FakeClient(), a) == 0
    assert triage_args["issue_file_time"] == "later"
    assert start_args["log_names"] == ["sosreport"]
    err = capsys.readouterr().err
    assert "WARNING: selected tests span 2 different submissions" in err
    assert "~10 minutes" in err
    a.no_sosreport = True
    assert bugit_mcp.cmd_triage(FakeClient(), a) == 0
    assert start_args["log_names"] is None
    assert "~10 minutes" not in capsys.readouterr().err


def test_submit_needs_approval_and_config(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    assert bugit_mcp.main(["submit", "1.2.3.4", "d1"]) == 1
    assert "--approved" in capsys.readouterr().err
    (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": {}}))
    assert bugit_mcp.main(["failures", "1.2.3.4"]) == 1
    assert "run configure.sh 1.2.3.4" in capsys.readouterr().err


def test_iter_sse_parses_events_and_skips_pings():
    stream = [b": ping\r\n", b"event: endpoint\n", b"data: /messages/?s=1\n", b"\n"]
    stream += [b'data: {"a":\n', b"data: 1}\n", b"\n", b"event: message\n", b"data:x"]
    assert list(bugit_mcp.iter_sse(stream)) == [
        ("endpoint", "/messages/?s=1"),
        ("message", '{"a":\n1}'),
        ("message", "x"),
    ]


@pytest.fixture
def mcp_url(tmp_path, monkeypatch):
    import socket
    import threading
    import time

    import uvicorn
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    mcp = MCPServer("t")

    @mcp.tool()
    def echo(text: str) -> dict[str, str]:
        return {"echo": text}

    @mcp.tool()
    def boom() -> str:
        raise ToolError("it broke")

    app = mcp.streamable_http_app()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    config = {
        "type": "http",
        "url": f"http://127.0.0.1:{port}/mcp",
        "headers": {},
    }
    (tmp_path / "mcp.json").write_text(json.dumps({"mcpServers": {"bugit-dut": config}}))
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    yield
    server.should_exit = True
    thread.join(5)


def test_client_speaks_mcp_with_the_standard_library(mcp_url, capsys):
    assert bugit_mcp.with_client("dut", lambda c: c.call("echo", text="hi")) == {
        "echo": "hi"
    }
    with pytest.raises(bugit_mcp.ToolError, match="it broke"):
        bugit_mcp.with_client("dut", lambda c: c.call("boom"))
    # a server without the new tools is reported as too old
    assert bugit_mcp.main(["call", "dut", "triage_failures", "{}"]) == 3
    assert "too old" in capsys.readouterr().err


def test_client_is_stateless_on_a_2026_07_28_server(mcp_url):
    def modes(c):
        return c._rpc.modern, c._rpc.session_id

    assert bugit_mcp.with_client("dut", modes) == (True, None)


def test_client_falls_back_to_the_handshake_for_older_servers(mcp_url, monkeypatch):
    monkeypatch.setattr(bugit_mcp, "PROTOCOL_VERSION", "2099-01-01")

    def probe(c):
        return c._rpc.modern, c._rpc.session_id, c.call("echo", text="hi")

    modern, session_id, echoed = bugit_mcp.with_client("dut", probe)
    assert (modern, echoed) == (False, {"echo": "hi"})
    assert session_id


def test_retired_sse_config_asks_to_run_configure_again(mcp_url, tmp_path):
    path = tmp_path / "mcp.json"
    config = json.loads(path.read_text())
    config["mcpServers"]["bugit-dut"]["type"] = "sse"
    path.write_text(json.dumps(config))
    with pytest.raises(bugit_mcp.Usage, match="configure.sh dut"):
        bugit_mcp.with_client("dut", lambda c: None)


def test_submit_is_blocked_until_logs_are_chosen(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=False)
    assert bugit_mcp.main(["submit", "1.2.3.4", "d1", "--approved"]) == 1
    assert "attach 1.2.3.4 d1" in capsys.readouterr().err


def test_attach_and_submit_wait_for_the_approve_form(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    monkeypatch.setattr(bugit_mcp, "with_client", lambda ip, fn: 0)
    attach = ["attach", "1.2.3.4", "d1", "--none"]
    submit = ["submit", "1.2.3.4", "d1", "--approved"]
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=True, box="BOX 1")
    for argv in (attach, submit):
        assert bugit_mcp.main(argv) == 1
        assert "ask_form.py approve --draft d1" in capsys.readouterr().err
    bugit_mcp.save_state("d1", approve_shown="BOX 1")
    assert bugit_mcp.main(attach) == 0
    assert bugit_mcp.main(submit) == 0
    # an edit draws a new box, which the user has not seen yet
    bugit_mcp.save_state("d1", box="BOX 2")
    assert bugit_mcp.main(submit) == 1


def test_edit_saves_the_latest_box(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=False)

    class FakeClient:
        def call(self, tool, **args):
            return "[Summary]\nNEW TEXT"

    a = argparse.Namespace(draft_id="d1", changes='{"summary": "NEW TEXT"}')
    assert bugit_mcp.cmd_edit(FakeClient(), a) == 0
    state = bugit_mcp.load_state()["d1"]
    assert state["job_id"] == "job1"
    assert "NEW TEXT" in state["box"]
    assert state["box"] in capsys.readouterr().out


def test_attach_lists_then_applies_selection(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=False)
    calls = []

    class FakeClient:
        def call(self, tool, **args):
            calls.append((tool, args))
            if tool == "list_collected_logs":
                return LOGS
            return "PREVIEW"

    def ns(**kw):
        base = dict(
            ip="i", draft_id="d1", files=False, groups=None, select=None, all=False
        )
        return argparse.Namespace(**{**base, "none": False, **kw})

    assert bugit_mcp.cmd_attach(FakeClient(), ns()) == 0
    assert "- dmesg:" in capsys.readouterr().out
    with pytest.raises(bugit_mcp.Usage, match="--groups dmesg,snap-list"):
        bugit_mcp.cmd_attach(FakeClient(), ns(select="dmesg"))
    with pytest.raises(bugit_mcp.Usage, match="unknown log group"):
        bugit_mcp.cmd_attach(FakeClient(), ns(groups="nope"))
    assert bugit_mcp.cmd_attach(FakeClient(), ns(select="snap_list.log")) == 0
    assert (
        "update_draft",
        {"draft_id": "d1", "attach_logs": ["snap_list.log"]},
    ) in calls
    assert bugit_mcp.cmd_attach(FakeClient(), ns(groups="snap-list")) == 0
    assert (
        "update_draft",
        {"draft_id": "d1", "attach_logs": ["snap_list.log", "snap_info.log"]},
    ) in calls
    assert bugit_mcp.load_state()["d1"]["attach_chosen"] is True


def test_attach_prints_only_the_attached_logs_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=False)
    preview = (
        "Tracker: local\nAttached logs (tar.xz): dmesg.tar.xz (x)\n\nTitle: T\n"
        + ("long description\n" * 5000)
    )

    class FakeClient:
        def call(self, tool, **args):
            return LOGS if tool == "list_collected_logs" else preview

    a = argparse.Namespace(
        ip="i", draft_id="d1", files=False, groups="dmesg", select=None, all=False
    )
    a.none = False
    assert bugit_mcp.cmd_attach(FakeClient(), a) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "Attached logs (tar.xz): dmesg.tar.xz (x)"
    assert "long description" not in out and "attached: " in out


def test_attach_sosreport_group_is_only_the_original_tarball(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=False)
    sos = [
        {"name": "sosreport-h.tar.xz", "size": 9, "collector": "sosreport"},
        {"name": "sosreport-h.tar.xz.sha256", "size": 1, "collector": "sosreport"},
        {"name": "sosreport-h/sosreport-h/x", "size": 99, "collector": "sosreport"},
    ]
    calls = []

    class FakeClient:
        def call(self, tool, **args):
            calls.append((tool, args))
            return [*LOGS, *sos] if tool == "list_collected_logs" else "PREVIEW"

    a = argparse.Namespace(
        ip="i", draft_id="d1", files=False, groups=None, select=None, all=False
    )
    a.none = False
    assert bugit_mcp.cmd_attach(FakeClient(), a) == 0
    assert "- sosreport: sosreport (2 files, 10 bytes)" in capsys.readouterr().out
    a.groups = "sosreport"
    assert bugit_mcp.cmd_attach(FakeClient(), a) == 0
    assert calls[-2] == (
        "update_draft",
        {
            "draft_id": "d1",
            "attach_logs": ["sosreport-h.tar.xz", "sosreport-h.tar.xz.sha256"],
        },
    )


def test_attach_leaves_out_files_too_large_to_attach(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    bugit_mcp.save_state("d1", job_id="job1", attach_chosen=False)
    big = {
        "name": "journal.log",
        "size": 60 * 10**6,
        "collector": "dmesg",
        "attachable": False,
    }
    calls = []

    class FakeClient:
        def call(self, tool, **args):
            calls.append((tool, args))
            return [*LOGS, big] if tool == "list_collected_logs" else "PREVIEW"

    a = argparse.Namespace(
        ip="i", draft_id="d1", files=False, groups="dmesg", select=None, all=False
    )
    a.none = False
    assert bugit_mcp.cmd_attach(FakeClient(), a) == 0
    assert (
        "not attachable (too large, tell the user): journal.log"
        in capsys.readouterr().out
    )
    assert "journal.log" not in calls[-2][1]["attach_logs"]
    a.groups, a.select = None, "journal.log"
    with pytest.raises(bugit_mcp.Usage, match="too large"):
        bugit_mcp.cmd_attach(FakeClient(), a)


def test_edit_reads_the_changes_from_stdin(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setenv("COPILOT_MCP_CONFIG", str(tmp_path / "mcp.json"))
    monkeypatch.setattr("sys.stdin", io.StringIO('{"title": "shouldn\'t fail"}'))
    calls = []

    class FakeClient:
        def call(self, tool, **args):
            calls.append((tool, args))
            return "PREVIEW"

    a = argparse.Namespace(draft_id="d1", changes="-")
    assert bugit_mcp.cmd_edit(FakeClient(), a) == 0
    assert calls[0] == ("update_draft", {"draft_id": "d1", "title": "shouldn't fail"})
