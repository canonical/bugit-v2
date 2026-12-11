"""Best-effort PII masking applied to every log string returned to the LLM"""

import getpass
import ipaddress
import pwd
import re

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_MAC = re.compile(
    r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}([:-]))(?:[0-9A-Fa-f]{2}\1){4}"
    r"[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])"
)
_IPV6_CANDIDATE = re.compile(
    r"(?<![0-9A-Za-z:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Za-z:])"
)
_IPV4_CANDIDATE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")


def _mask_if_valid(version: int, token: str) -> str:
    try:
        ipaddress.ip_address(token)
    except ValueError:
        return token
    return "<IPv4>" if version == 4 else "<IPv6>"


def _login_users() -> list[str]:
    """Regular accounts with a home under /home (the DUT users, seen from root)"""
    return sorted(
        u.pw_name
        for u in pwd.getpwall()
        if 1000 <= u.pw_uid < 65534 and u.pw_dir.startswith("/home/")
    )


class Redactor:
    def __init__(
        self, username: str | None = None, usernames: list[str] | None = None
    ) -> None:
        # "root" is never redacted: it is mostly the English word ("root cause")
        names = [n for n in [username, *(usernames or [])] if n and n != "root"]
        self._username_re = (
            re.compile(
                r"(?<![A-Za-z0-9_])(?:"
                + "|".join(
                    re.escape(n) for n in sorted(set(names), key=len, reverse=True)
                )
                + r")(?![A-Za-z0-9_])"
            )
            if names
            else None
        )

    @classmethod
    def for_current_user(cls, normal_user: str | None = None) -> "Redactor":
        """The current user; for the root daemon, its normal user and the DUT's
        login users instead"""
        try:
            user = getpass.getuser()
        except (KeyError, OSError):
            user = None
        if user not in (None, "root"):
            return cls(user)
        try:
            return cls(normal_user, usernames=_login_users())
        except OSError:
            return cls(normal_user)

    def redact(self, text: str) -> str:
        text = _EMAIL.sub("<EMAIL>", text)
        text = _MAC.sub("<MAC>", text)
        text = _IPV6_CANDIDATE.sub(lambda m: _mask_if_valid(6, m.group(0)), text)
        text = _IPV4_CANDIDATE.sub(lambda m: _mask_if_valid(4, m.group(0)), text)
        if self._username_re:
            text = self._username_re.sub("<USER>", text)
        return text
