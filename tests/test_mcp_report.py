from dataclasses import replace

from bugit_v2.mcp_server.bugs import Draft
from bugit_v2.mcp_server.report import SECTION_NAMES, format_preview, render_description


def test_section_order_matches_bugit_editor():
    assert SECTION_NAMES == (
        "Summary",
        "Steps to Reproduce",
        "Expected Result",
        "Actual Result",
        "Failure Rate",
        "Affected Test Cases",
        "Additional Information",
    )


def test_render_matches_bugit_template_layout():
    text = render_description(
        {"Summary": "s", "Actual Result": "boom"},
        test_case="com.x::acpi/oem_osi",
        cid="202401-1",
        sku="sku9",
        machine_info={"Image": "img", "GPU": "nv"},
        extra_info="note",
    )
    assert text == (
        "[Summary]\ns\n\n"
        "[Steps to Reproduce]\n\n"
        "[Expected Result]\n\n"
        "[Actual Result]\nboom\n\n"
        "[Failure Rate]\n\n"
        "[Affected Test Cases]\ncom.x::acpi/oem_osi\n\n"
        "[Additional Information]\nCID: 202401-1\nSKU: sku9\nImage: img\nGPU: nv\nnote\n"
    )


def test_render_without_context_keeps_empty_cid_sku():
    text = render_description({}, test_case=None, cid=None, sku=None, machine_info={})
    assert "[Affected Test Cases]\n\n" in text
    assert text.endswith("[Additional Information]\nCID: \nSKU: \n")


def make_draft(**kw) -> Draft:
    base = Draft(
        draft_id="d",
        title="T",
        description="[Summary]\nbody\n",
        additional_tags=["a"],
        logs_job_id=None,
        tracker="launchpad",
        project="somerville",
        created_at=0.0,
    )
    return replace(base, **kw)


def test_preview_shows_what_will_be_submitted_for_launchpad():
    out = format_preview(
        make_draft(
            severity="highest", issue_file_time="immediate", platform_tags=["numbat"]
        ),
        {"stdout": "out", "stderr": "", "comments": ""},
    )
    assert "Tracker: launchpad" in out and "Project: somerville" in out
    assert "Severity: Critical\n" in out
    assert "Platform tags: numbat" in out
    assert "Title: T" in out
    assert "[Summary]\nbody" in out
    assert "[Stage]\nRight after it happened" in out
    assert "[Job Output]\n" in out and "Job stdout\n----\nout" in out
    # same order as filed: the submitter appends [Stage] after the description
    assert out.index("[Job Output]") < out.index("[Stage]")


def test_preview_names_highest_severity_per_tracker():
    assert "Severity: Highest\n" in format_preview(make_draft(tracker="jira"), None)
    local = format_preview(make_draft(tracker="local"), None)
    assert "Severity: Highest / Critical\n" in local
    assert "Severity: Low\n" in format_preview(
        make_draft(tracker="jira", severity="low"), None
    )


def test_preview_lists_one_tar_xz_per_log_group():
    out = format_preview(
        make_draft(
            attach_logs=["dmesg-of-boot-0.log", "acpidump.log", "dmesg-of-boot-1.log"]
        ),
        None,
    )
    assert (
        "Attached logs (tar.xz): dmesg.tar.xz (dmesg-of-boot-0.log, dmesg-of-boot-1.log); "
        "acpidump.tar.xz (acpidump.log)"
    ) in out
    assert "Attached logs (tar.xz): none" in format_preview(make_draft(), None)
    sos = ["sosreport-h.tar.xz", "sosreport-h/sosreport-h/x", "acpidump.log"]
    assert (
        "Attached logs (tar.xz): acpidump.tar.xz (acpidump.log); "
        "sosreport-h.tar.xz (as-is)\n"
    ) in format_preview(make_draft(attach_logs=sos), None)
    many = [f"dmesg-of-boot-{i}.log" for i in range(781)]
    line = format_preview(make_draft(attach_logs=many), None).splitlines()
    attached = next(x for x in line if x.startswith("Attached logs"))
    assert attached == (
        "Attached logs (tar.xz): dmesg.tar.xz (781 files: dmesg-of-boot-0.log, "
        "dmesg-of-boot-1.log, dmesg-of-boot-2.log, dmesg-of-boot-3.log, "
        "dmesg-of-boot-4.log, +776 more)"
    )


def test_preview_jira_uses_noformat_blocks():
    out = format_preview(make_draft(tracker="jira"), {"stdout": "out"})
    assert "*Job stdout*\n{noformat}out{noformat}" in out


def test_preview_without_job_output_has_no_block():
    assert "[Job Output]" not in format_preview(make_draft(), None)


def test_preview_marks_long_job_output_as_attached():
    out = format_preview(make_draft(), {"stdout": "x" * 10000})
    assert "job_stdout.txt" in out and "xxxx" not in out


def test_section_names_stay_in_sync_with_the_tui_template():
    import re
    from pathlib import Path

    import bugit_v2.screens.bug_report_screen as screen

    src = Path(screen.__file__).read_text()
    block = re.search(r"self\.initial_report = \{(.*?)\}", src, re.S)
    assert block is not None
    assert tuple(re.findall(r'"([^"]+)":', block.group(1))) == SECTION_NAMES
