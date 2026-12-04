import os
import pty
import subprocess
import time
from pathlib import Path

SCRIPTS = Path(__file__).parents[1] / ".github/skills/bugit/scripts"
CREDS = SCRIPTS / "credentials.sh"


def run(
    script: Path,
    *args: str,
    cred_file: Path,
    extra_env: dict[str, str] | None = None,
    **kw,
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("SSHPASS", "BUGIT_JIRA_EMAIL", "BUGIT_JIRA_TOKEN")
    }
    env["BUGIT_CRED_FILE"] = str(cred_file)
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", str(script), *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        **kw,
    )


def write(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o600)
    return path


def test_check_without_a_file_prints_the_command_to_run(tmp_path):
    result = run(CREDS, "--check", "--tracker", "jira", cred_file=tmp_path / "c")
    assert result.returncode == 6
    assert "SSH password, Jira email, Jira API token" in result.stderr
    assert f"Run {SCRIPTS}/credentials.sh --tracker jira in your terminal" in (
        result.stderr
    )


def test_check_needs_the_jira_token_only_for_jira(tmp_path):
    cred = write(tmp_path / "c", "SSHPASS=pw\n")
    assert run(CREDS, "--tracker", "local", "--check", cred_file=cred).returncode == 0
    result = run(CREDS, "--check", "--tracker", "jira", cred_file=cred)
    assert result.returncode == 6
    assert "pw" not in result.stdout + result.stderr


def test_check_rejects_a_readable_file(tmp_path):
    cred = write(tmp_path / "c", "SSHPASS=pw\n")
    cred.chmod(0o644)
    assert run(CREDS, "--check", cred_file=cred).returncode == 6


def test_clear_after_tracker_removes_the_file(tmp_path):
    cred = write(tmp_path / "c", "SSHPASS=pw\n")
    assert run(CREDS, "--tracker", "jira", "--clear", cred_file=cred).returncode == 0
    assert not cred.exists()


def test_configure_without_ssh_password_exits_6(tmp_path):
    result = run(
        SCRIPTS / "configure.sh",
        "--status",
        "--tracker",
        "jira",
        "1.2.3.4",
        cred_file=tmp_path / "c",
    )
    assert result.returncode == 6
    assert "credentials.sh --tracker jira" in result.stderr


def test_saving_for_local_keeps_the_jira_credentials(tmp_path):
    cred = write(
        tmp_path / "c",
        "SSHPASS=old\nBUGIT_JIRA_EMAIL=a@b.com\nBUGIT_JIRA_TOKEN=tok=1\n",
    )
    master, slave = pty.openpty()
    env = {**os.environ, "BUGIT_CRED_FILE": str(cred)}
    proc = subprocess.Popen(
        ["bash", str(CREDS), "--tracker", "local"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
    )
    os.close(slave)
    time.sleep(0.5)
    os.write(master, b"new\n")
    assert proc.wait(timeout=10) == 0
    os.close(master)
    assert cred.read_text() == (
        "SSHPASS=new\nBUGIT_JIRA_EMAIL=a@b.com\nBUGIT_JIRA_TOKEN=tok=1\n"
    )
    assert oct(cred.stat().st_mode & 0o777) == "0o600"


def test_status_lists_only_the_chosen_trackers_settings(tmp_path):
    import json

    info = {"cid": "202001-27667", "sku": "s", "project": "p", "platform_tags": ["t"]}
    fake = tmp_path / "bin" / "sshpass"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        'case "$*" in *"snap list"*) ;; *dut-info*) echo \''
        + json.dumps(info)
        + "' ;; *) exit 1 ;; esac\n"
    )
    fake.chmod(0o755)
    cred = write(
        tmp_path / "c", "SSHPASS=pw\nBUGIT_JIRA_EMAIL=a@b.c\nBUGIT_JIRA_TOKEN=t\n"
    )
    path = f"{fake.parent}:{os.environ['PATH']}"

    def status(tracker: str) -> dict[str, object]:
        result = run(
            SCRIPTS / "configure.sh",
            "--status",
            "--tracker",
            tracker,
            "1.2.3.4",
            cred_file=cred,
            extra_env={"PATH": path},
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    local = status("local")
    assert local["missing"] == [] and "jira_credentials_cached" not in local
    jira = status("jira")
    assert jira["missing"] == ["jira_assignee"]
    assert jira["jira_credentials_cached"] is False
    assert status("launchpad")["missing"] == ["lp_assignee"]


def test_configure_pushes_jira_credentials_only_for_jira(tmp_path):
    import json

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "ssh.log"
    (bin_dir / "sshpass").write_text(
        f'#!/bin/sh\necho "$*" >> {log}\ncat >/dev/null\n'
        'case "$*" in *mcp.api-key*) echo key ;; *mktemp*) echo /tmp/x ;; esac\n'
    )
    (bin_dir / "curl").write_text("#!/bin/sh\necho 200\n")
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    cred = write(
        tmp_path / "c", "SSHPASS=pw\nBUGIT_JIRA_EMAIL=a@b.c\nBUGIT_JIRA_TOKEN=t\n"
    )
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "COPILOT_MCP_CONFIG": str(tmp_path / "mcp.json"),
    }

    def configure(*tracker: str) -> list[str]:
        log.write_text("")
        result = run(
            SCRIPTS / "configure.sh",
            *tracker,
            "1.2.3.4",
            cred_file=cred,
            extra_env=env,
        )
        assert result.returncode == 0, result.stderr
        out = json.loads(result.stdout)
        assert out["notice"] == "Only the API key protects the server."
        return out["configured"]

    assert configure("--tracker", "local") == []
    assert "jira_submitter" not in log.read_text()
    assert configure("--tracker", "jira") == ["jira_credentials"]
    assert "jira_submitter" in log.read_text()
    assert configure() == ["jira_credentials"]


def test_configure_tells_ssh_failure_apart_from_a_missing_snap(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sshpass = bin_dir / "sshpass"
    cred = write(tmp_path / "c", "SSHPASS=pw\n")

    def configure(ssh_rc: int) -> subprocess.CompletedProcess[str]:
        sshpass.write_text(f"#!/bin/sh\ncat >/dev/null\nexit {ssh_rc}\n")
        sshpass.chmod(0o755)
        return run(
            SCRIPTS / "configure.sh",
            "--tracker",
            "local",
            "1.2.3.4",
            cred_file=cred,
            extra_env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
        )

    missing = configure(1)
    assert missing.returncode == 2
    assert "not installed" in missing.stderr
    for rc in (255, 5):
        unreachable = configure(rc)
        assert unreachable.returncode == 3
        assert "cannot reach ubuntu@1.2.3.4 over SSH" in unreachable.stderr
        assert "not installed" not in unreachable.stderr


def test_configure_keeps_secrets_off_command_lines(tmp_path: Path):
    import json
    import shutil

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    argv = tmp_path / "argv.log"
    # fake DUT: answers the commands configure.sh sends over ssh
    (bin_dir / "sshpass").write_text(
        f"""#!/bin/bash
printf '%s\\n' "sshpass $*" >> {argv}
cmd="${{@: -1}}"
case "$cmd" in
  *"snap get bugit mcp.bind-address"*) echo 0.0.0.0 ;;
  *"snap get bugit mcp.api-key"*) echo SECRETKEY ;;
  *mktemp*) echo /tmp/tmp.creds ;;
  *listen-stream*) echo 8000 ;;
  *) cat >/dev/null ;;
esac
"""
    )
    (bin_dir / "curl").write_text(
        f"#!/bin/bash\nprintf '%s\\n' \"curl $*\" >> {argv}\ncat >/dev/null\necho -n 200\n"
    )
    jq = shutil.which("jq")
    (bin_dir / "jq").write_text(
        f'#!/bin/bash\nprintf \'%s\\n\' "jq $*" >> {argv}\nexec {jq} "$@"\n'
    )
    for f in bin_dir.iterdir():
        f.chmod(0o755)
    config = tmp_path / "mcp-config.json"
    creds = write(
        tmp_path / "creds",
        "SSHPASS=pw\nBUGIT_JIRA_EMAIL=me@x.io\nBUGIT_JIRA_TOKEN=TOKEN123\n",
    )
    r = run(
        SCRIPTS / "configure.sh",
        "--tracker",
        "jira",
        "10.0.0.1",
        cred_file=creds,
        extra_env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "COPILOT_MCP_CONFIG": str(config),
        },
    )
    assert r.returncode == 0, r.stderr
    log = argv.read_text()
    assert "SECRETKEY" not in log and "TOKEN123" not in log and "pw" not in log.split()
    assert "install -m 600 -o ubuntu" in log
    server = json.loads(config.read_text())["mcpServers"]["bugit-10.0.0.1"]
    assert server["headers"] == {"Authorization": "Bearer SECRETKEY"}
