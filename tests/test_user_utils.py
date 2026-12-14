import pwd
from pathlib import Path
from types import SimpleNamespace as U

import pytest

from bugit_v2.utils import user_utils

USERS = {
    "root": U(pw_name="root", pw_uid=0, pw_gid=0, pw_dir="/root"),
    "alice": U(pw_name="alice", pw_uid=1000, pw_gid=1000, pw_dir="/home/alice"),
    "bob": U(pw_name="bob", pw_uid=1001, pw_gid=1001, pw_dir="/home/bob"),
}


@pytest.fixture
def users(monkeypatch):
    table = dict(USERS)

    def getpwnam(name):
        return table[name]

    def getpwuid(uid):
        for u in table.values():
            if u.pw_uid == uid:
                return u
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwnam", getpwnam)
    monkeypatch.setattr(pwd, "getpwuid", getpwuid)
    monkeypatch.setattr(user_utils.os, "geteuid", lambda: 0)
    yield table
    user_utils.set_normal_user(None)


def test_guess_prefers_ubuntu_then_uid_1000_then_1001(users):
    assert user_utils.guess_normal_user() == "alice"
    del users["alice"]
    assert user_utils.guess_normal_user() == "bob"
    users["ubuntu"] = U(
        pw_name="ubuntu", pw_uid=1002, pw_gid=1002, pw_dir="/home/ubuntu"
    )
    assert user_utils.guess_normal_user() == "ubuntu"
    del users["ubuntu"], users["bob"]
    assert user_utils.guess_normal_user() is None


def test_resolve_normal_user(users, monkeypatch):
    assert user_utils.resolve_normal_user("bob") == "bob"
    assert user_utils.resolve_normal_user(None) == "alice"
    with pytest.raises(ValueError, match="carol"):
        user_utils.resolve_normal_user("carol")
    # not root: already a normal user, nothing to switch to
    monkeypatch.setattr(user_utils.os, "geteuid", lambda: 1000)
    assert user_utils.resolve_normal_user("bob") is None


def test_as_normal_user_wraps_only_as_root(users, monkeypatch):
    monkeypatch.setattr(user_utils.shutil, "which", lambda c: f"/usr/bin/{c}")
    assert user_utils.as_normal_user(["snap", "list"]) == ["snap", "list"]

    user_utils.set_normal_user("alice")
    assert user_utils.as_normal_user(["snap", "list"]) == [
        "sudo",
        "--non-interactive",
        "--user",
        "alice",
        "--",
        "env",
        "HOME=/home/alice",
        "USER=alice",
        "LOGNAME=alice",
        "XDG_RUNTIME_DIR=/run/user/1000",
        "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus",
        "/usr/bin/snap",
        "list",
    ]
    monkeypatch.setattr(user_utils.os, "geteuid", lambda: 1000)
    assert user_utils.as_normal_user(["snap", "list"]) == ["snap", "list"]


def test_mkdir_gives_only_the_created_dirs_to_the_normal_user(
    users, monkeypatch, tmp_path: Path
):
    users["bob"].pw_dir = str(tmp_path)
    (tmp_path / "a").mkdir()
    chowned: list[tuple[int, int]] = []
    monkeypatch.setattr(
        user_utils.os, "fchown", lambda fd, uid, gid: chowned.append((uid, gid))
    )
    user_utils.set_normal_user("bob")
    user_utils.mkdir_for_normal_user(tmp_path / "a" / "b" / "c")
    assert (tmp_path / "a" / "b" / "c").is_dir()
    assert chowned == [(1001, 1001), (1001, 1001)]


def test_mkdir_refuses_symlinked_components(users, monkeypatch, tmp_path: Path):
    users["bob"].pw_dir = str(tmp_path / "home")
    (tmp_path / "home").mkdir()
    (tmp_path / "secret").mkdir()
    (tmp_path / "home" / "a").symlink_to(tmp_path / "secret")
    chowned: list[int] = []
    monkeypatch.setattr(user_utils.os, "fchown", lambda *a: chowned.append(1))
    user_utils.set_normal_user("bob")
    with pytest.raises(OSError):
        user_utils.mkdir_for_normal_user(tmp_path / "home" / "a" / "b")
    assert not (tmp_path / "secret" / "b").exists()
    assert chowned == []
