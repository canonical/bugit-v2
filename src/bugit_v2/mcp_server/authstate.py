"""Authentication state of the issue trackers, plus a headless Launchpad login"""

import logging
import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from bugit_v2.bug_report_submitters.jira_submitter import JiraBasicAuth
from bugit_v2.utils.user_utils import give_to_normal_user

logger = logging.getLogger(__name__)

JIRA_TOKEN_URL = "https://id.atlassian.com/manage-profile/security/api-tokens"
SERVICES = ("launchpad", "jira", "local")


class LaunchpadLoginFlow(Protocol):
    def begin(self) -> str:
        """Start a login, return the URL the human must open"""
        ...

    def complete(self, auth_file: Path) -> bool:
        """Save the credentials to auth_file if the human has approved. Never blocks"""
        ...


class RealLaunchpadLoginFlow:
    """Browser-based Launchpad OAuth without needing a TTY or a TUI.

    Not bugit's GraphicalAuthorizeRequestTokenWithURL: that engine blocks
    until the user approves and reports through a TUI modal, while an MCP
    tool must return the URL at once and check for approval later"""

    def __init__(self, app_name: str, service_root: str) -> None:
        self._app_name = app_name
        self._service_root = service_root
        self._credentials: Any | None = None
        self._lock = threading.Lock()

    def begin(self) -> str:
        from launchpadlib.credentials import Credentials

        with self._lock:
            self._credentials = Credentials(consumer_name=self._app_name)
            url = self._credentials.get_request_token(web_root=self._service_root)
            return url + "&allow_permission=WRITE_PRIVATE"

    def complete(self, auth_file: Path) -> bool:
        from lazr.restfulclient.errors import HTTPError

        with self._lock:
            if self._credentials is None:
                return False
            try:
                self._credentials.exchange_request_token_for_access_token(
                    self._service_root
                )
            except HTTPError:
                return False  # the human hasn't approved it yet
            self._credentials.save_to_path(str(auth_file))
            # shared with the TUI, which runs as the normal user
            give_to_normal_user(auth_file)
            self._credentials = None
            return True


class _LaunchpadLogin(Protocol):
    def _login(self) -> object: ...


def default_validate_lp(
    submitter_factory: Callable[[], _LaunchpadLogin],
) -> Callable[[Path], None]:
    """Logs in exactly like bugit's Launchpad submitter (which reads
    LP_AUTH_FILE_PATH and deletes it when it expired)"""

    def validate(_auth_file: Path) -> None:
        submitter_factory()._login()  # pyright: ignore[reportPrivateUsage]

    return validate


def default_validate_jira(server: str) -> Callable[[str, str], None]:
    def validate(email: str, token: str) -> None:
        from jira import JIRA

        JIRA(server=server.rstrip("/"), basic_auth=(email, token), validate=True)

    return validate


class AuthService:
    def __init__(
        self,
        *,
        lp_auth_file: Path,
        cached_jira: Callable[[], JiraBasicAuth | None],
        env: Mapping[str, str] = os.environ,
        lp_flow: LaunchpadLoginFlow,
        validate_lp: Callable[[Path], None],
        validate_jira: Callable[[str, str], None],
    ) -> None:
        self._lp_file = lp_auth_file
        self._cached_jira = cached_jira
        self._env = env
        self._flow = lp_flow
        self._validate_lp = validate_lp
        self._validate_jira = validate_jira
        self._lp_pending = False

    def jira_credentials(self) -> JiraBasicAuth | None:
        """BUGIT_JIRA_EMAIL/BUGIT_JIRA_TOKEN, else the credentials bugit's Jira
        submitter cached"""
        email, token = self._env.get("BUGIT_JIRA_EMAIL"), self._env.get(
            "BUGIT_JIRA_TOKEN"
        )
        if email and token:
            return JiraBasicAuth(email, token)
        return self._cached_jira()

    def check_auth_status(self, service: str) -> dict[str, Any]:
        if service == "launchpad":
            return self._check_lp()
        if service == "jira":
            return self._check_jira()
        if service == "local":
            return self._result("local", True, "Local file tracker, no login needed")
        raise ValueError(f"Unknown service {service!r}; expected one of {SERVICES}")

    def _result(self, service: str, ok: bool, detail: str) -> dict[str, Any]:
        return {"service": service, "authenticated": ok, "detail": detail}

    def _check_lp(self) -> dict[str, Any]:
        if self._lp_pending:
            if self._flow.complete(self._lp_file):
                self._lp_pending = False
            else:
                return self._result(
                    "launchpad",
                    False,
                    "Login pending: the user has not approved the URL from "
                    "get_login_url('launchpad') yet. Ask them, then check again.",
                )
        if not self._lp_file.exists():
            return self._result(
                "launchpad",
                False,
                "No Launchpad credentials. Call get_login_url('launchpad') "
                "and ask the user to open it.",
            )
        try:
            self._validate_lp(self._lp_file)
        except Exception as e:
            return self._result("launchpad", False, f"Credentials are invalid: {e}")
        return self._result("launchpad", True, "Launchpad credentials are valid")

    def _check_jira(self) -> dict[str, Any]:
        creds = self.jira_credentials()
        if creds is None:
            return self._result(
                "jira",
                False,
                "No Jira credentials. Call get_login_url('jira') for how to set them up.",
            )
        email, token = creds.email, creds.token
        try:
            self._validate_jira(email, token)
        except Exception as e:
            msg = str(e).replace(token, "***")
            return self._result("jira", False, f"Credentials are invalid: {msg}")
        return self._result("jira", True, f"Jira credentials for {email} are valid")

    def get_login_url(self, service: str) -> str:
        if service == "launchpad":
            self._lp_pending = True
            return self._flow.begin()
        if service == "jira":
            return JIRA_TOKEN_URL
        if service == "local":
            return "The local tracker needs no login."
        raise ValueError(f"Unknown service {service!r}; expected one of {SERVICES}")
