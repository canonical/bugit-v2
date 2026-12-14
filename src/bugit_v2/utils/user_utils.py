"""
The DUT's normal (non-root) user, for code running as root.

Like the checkbox agent (checkbox_ng/user_utils.py), the root MCP daemon does
unprivileged work as a normal user: the configured one (`mcp.normal-user`) or
a guessed one. Nothing changes for processes that are not root, e.g. the TUI.
"""

import logging
import os
import pwd
import shutil
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)

_normal_user: str | None = None


def check_user_exists(user: str) -> bool:
    try:
        pwd.getpwnam(user)
        return True
    except KeyError:
        return False


def guess_normal_user() -> str | None:
    """`ubuntu`, else the user with uid 1000, else 1001 (as checkbox does)"""
    if check_user_exists("ubuntu"):
        return "ubuntu"
    for uid in (1000, 1001):
        with suppress(KeyError):
            return pwd.getpwuid(uid).pw_name
    return None


def resolve_normal_user(configured: str | None) -> str | None:
    """The user to drop to, or None when this process is not root (it already
    is a normal user) or no normal user exists

    :raises ValueError: the configured user doesn't exist
    """
    if configured and not check_user_exists(configured):
        raise ValueError(f"User '{configured}' doesn't exist")
    if os.geteuid() != 0:
        return None
    if configured:
        return configured
    user = guess_normal_user()
    if user is None:
        logger.warning("No normal user found, running everything as root")
    else:
        logger.warning("Using the guessed normal user '%s'", user)
    return user


def set_normal_user(user: str | None) -> None:
    global _normal_user
    _normal_user = user


def get_normal_user() -> str | None:
    """The normal user to drop to; only set when running as root"""
    if _normal_user is None or os.geteuid() != 0:
        return None
    return _normal_user


def normal_user_home(user: str) -> Path:
    return Path(pwd.getpwnam(user).pw_dir)


def as_normal_user(cmd: Sequence[str]) -> list[str]:
    """`cmd` run as the normal user (with that user's session env) when this
    process is root and a normal user is set, otherwise `cmd` as-is"""
    user = get_normal_user()
    if user is None:
        return list(cmd)
    entry = pwd.getpwnam(user)
    # sudo resets PATH to its secure_path, which doesn't know the snap's dirs
    exe = cmd[0] if "/" in cmd[0] else (shutil.which(cmd[0]) or cmd[0])
    run_dir = f"/run/user/{entry.pw_uid}"
    return [
        "sudo",
        "--non-interactive",
        "--user",
        user,
        "--",
        "env",
        f"HOME={entry.pw_dir}",
        f"USER={user}",
        f"LOGNAME={user}",
        f"XDG_RUNTIME_DIR={run_dir}",
        f"DBUS_SESSION_BUS_ADDRESS=unix:path={run_dir}/bus",
        exe,
        *cmd[1:],
    ]


def give_to_normal_user(*paths: Path) -> None:
    """chown files the root process made for the normal user (e.g. shared
    credentials, reports) so the user's own bugit can still read them"""
    user = get_normal_user()
    if user is None:
        return
    entry = pwd.getpwnam(user)
    for path in paths:
        try:
            # never follow a symlink the user may have swapped in
            os.chown(path, entry.pw_uid, entry.pw_gid, follow_symlinks=False)
        except OSError:
            logger.exception("Could not give %s to %s", path, user)


def mkdir_for_normal_user(path: Path) -> None:
    """mkdir -p, with every created directory owned by the normal user.

    Below the user's home, each component is opened relative to its parent's
    descriptor without following symlinks, and ownership is handed over through
    that descriptor, so the user can't redirect root's chown with a symlink.
    """
    user = get_normal_user()
    if user is None:
        path.mkdir(parents=True, exist_ok=True)
        return
    entry = pwd.getpwnam(user)
    home = Path(os.path.realpath(entry.pw_dir))
    # lexical on purpose: resolving `path` would follow user-controlled symlinks
    try:
        parts = path.relative_to(entry.pw_dir).parts
    except ValueError:
        try:
            parts = path.relative_to(home).parts
        except ValueError:
            logger.warning("%s is outside %s's home, creating it as root", path, user)
            path.mkdir(parents=True, exist_ok=True)
            return

    if ".." in parts:
        raise ValueError(f"Refusing to create {path}: '..' component")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(home, flags)
    try:
        for name in parts:
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                os.mkdir(name, dir_fd=fd)
                child = os.open(name, flags, dir_fd=fd)
                os.fchown(child, entry.pw_uid, entry.pw_gid)
            os.close(fd)
            fd = child
    finally:
        os.close(fd)
