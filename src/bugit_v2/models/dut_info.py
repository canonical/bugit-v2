import os
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, EmailStr, StringConstraints

from bugit_v2.utils.constants import DUT_INFO_DIR, HOST_FS


class DutInfo(BaseModel):
    """DUT information like CID, SKU, project name, and platform tags"""

    cid: (
        Annotated[
            str,
            StringConstraints(
                pattern=r"\d{6}-\d{5}\b",  # 123456-12345
                strip_whitespace=True,
            ),
        ]
        | None
    ) = None
    sku: (
        Annotated[
            str,
            StringConstraints(
                pattern=r"^[a-zA-Z0-9\-_]+$",
                strip_whitespace=True,
            ),
        ]
        | None
    ) = None
    project: (
        Annotated[
            str,
            StringConstraints(
                pattern=r"^[a-zA-Z0-9]+$",  # no spaces in between
                strip_whitespace=True,
            ),
        ]
        | None
    ) = None
    platform_tags: list[
        Annotated[
            str,
            StringConstraints(
                pattern=r"^[a-zA-Z0-9\-]+$",  # no spaces in between
                to_lower=True,
                strip_whitespace=True,
            ),
        ]
    ] = []
    tags: list[
        Annotated[
            str,
            StringConstraints(
                pattern=r"^[a-zA-Z0-9\-]+$",  # no spaces in between
                strip_whitespace=True,
            ),
        ]
    ] = []
    jira_assignee: EmailStr | None = None
    lp_assignee: (
        Annotated[
            str,
            StringConstraints(
                # alphanumeric, no "lp:"
                pattern=r"^[a-zA-Z0-9]+$",
                strip_whitespace=True,
            ),
        ]
        | None
    ) = None


def get_saved_dut_info(
    search_other_users: bool = False, user_home: Path | None = None
) -> DutInfo | None:
    """
    :param search_other_users: if this user has no dut-info, use the newest
        one saved by any user. For the root MCP daemon, since `bugit.dut-info`
        writes under the invoking user's SNAP_USER_DATA
    :param user_home: read only this user's current-revision dut-info (the
        MCP daemon's selected normal user); no other user is searched
    """
    info_file = DUT_INFO_DIR / "dut_info.json"
    if user_home is not None:
        info_file = (
            user_home / "snap/bugit/current" / DUT_INFO_DIR.name / "dut_info.json"
        )
        if not info_file.is_file():
            return None
    elif not info_file.exists():
        if not search_other_users:
            return None
        homes: list[Path] = []
        if real_home := os.environ.get("SNAP_REAL_HOME"):
            homes.append(Path(real_home))
        for root in (Path("/"), HOST_FS):
            homes.extend(sorted((root / "home").glob("*")))
            homes.append(root / "root")
        # only the current revision: `bugit.dut-info clear` leaves older revisions' copies
        pattern = f"snap/bugit/current/{DUT_INFO_DIR.name}/dut_info.json"
        found = {f for home in homes for f in home.glob(pattern) if f.is_file()}
        if not found:
            return None
        info_file = max(found, key=lambda f: f.stat().st_mtime)

    with open(info_file) as f:
        return DutInfo.model_validate_json(f.read())
