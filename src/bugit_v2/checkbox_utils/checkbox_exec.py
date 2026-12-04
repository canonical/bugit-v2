import logging
import os
import shutil
import subprocess as sp
from functools import lru_cache
from pathlib import Path
from subprocess import CalledProcessError, CompletedProcess
from typing import Literal, NamedTuple

from bugit_v2.utils import is_snap
from bugit_v2.utils.async_subprocess import asp_run
from bugit_v2.utils.constants import HOST_FS, NSENTER_PREFIX

logger = logging.getLogger(__name__)

_checkbox_bin_path_override: Path | None = None


def set_checkbox_bin_path_override(path: Path | None) -> None:
    """
    set the checkbox executable path override used by get_checkbox_info()
    **must be called before the first call to get_checkbox_info()**
    """
    global _checkbox_bin_path_override
    _checkbox_bin_path_override = path
    get_checkbox_info.cache_clear()


# variables that would make the (often root) child load or run arbitrary code;
# replayed session envs must not carry them
_UNSAFE_ENV_PREFIXES = ("PYTHON", "PATH", "LD_", "BASH_FUNC_", "PERL5", "RUBY")
_UNSAFE_ENV_NAMES = frozenset(
    (
        "BASH_ENV", "ENV", "IFS", "SHELLOPTS", "BASHOPTS", "PS4", "PROMPT_COMMAND",
        "GCONV_PATH", "NODE_OPTIONS", "LOCPATH", "NLSPATH", "GLIBC_TUNABLES",
    )
)  # fmt: skip


def _is_safe_env(name: str) -> bool:
    return (
        name.isidentifier()
        and not name.startswith(_UNSAFE_ENV_PREFIXES)
        and name not in _UNSAFE_ENV_NAMES
    )


class CheckboxInfo(NamedTuple):
    type: Literal["deb", "snap"]
    version: str
    bin_path: Path  # absolute path


async def checkbox_exec(
    checkbox_args: list[str],
    additional_env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> CompletedProcess[str]:
    """Run checkbox commands with already prepped environment

    :param args: the arguments to subprocess.run().
        **This should not include the checkbox command itself**
    :param additional_env: Additional environment variables
    :return: whatever subprocess.run returns
    """
    checkbox_info = get_checkbox_info()
    if not checkbox_info:
        raise RuntimeError("Unable to find checkbox on this DUT")

    logger.info(f"Checkbox args: {checkbox_args}")
    if additional_env:
        clean_additional_env = {
            k: v for k, v in additional_env.items() if _is_safe_env(k)
        }
        logger.info(f"Using additional env: {clean_additional_env}")

    else:
        clean_additional_env = {}

    final_cmd = [
        *NSENTER_PREFIX,
        "env",
        *(f"{k}={v}" for k, v in clean_additional_env.items()),
        # nsenter already chroot for us
        # and we inherit the PATH from normal user invocation
        # so we need to get rid of the host fs part
        str(
            Path("/") / checkbox_info.bin_path.relative_to(HOST_FS)
            if checkbox_info.bin_path.is_relative_to(HOST_FS)
            else checkbox_info.bin_path
        ),
        *checkbox_args,
    ]

    return await asp_run(
        final_cmd,
        timeout=timeout,
        # do not use env= to set env vars here
        # it will get absorbed by nsenter
    )


@lru_cache
def get_checkbox_info() -> CheckboxInfo | None:
    checkbox_path_override = _checkbox_bin_path_override
    try:
        if checkbox_path_override:
            if checkbox_path_override.exists():
                checkbox_path_override = checkbox_path_override.absolute()
                if checkbox_path_override.is_relative_to(
                    HOST_FS / "snap" / "bin"
                ) or checkbox_path_override.is_relative_to("/snap/bin"):
                    return CheckboxInfo(
                        "snap",
                        (
                            sp.check_output(
                                [
                                    checkbox_path_override,
                                    "--version",
                                ],
                                text=True,
                            )
                        ).strip(),
                        checkbox_path_override,
                    )
                else:
                    return CheckboxInfo(
                        "deb",
                        sp.check_output(
                            [checkbox_path_override, "--version"],
                            env={
                                "PYTHONPATH": "/var/lib/snapd/hostfs/usr/lib/python3/dist-packages"
                            },
                            text=True,
                        ).strip(),
                        checkbox_path_override,
                    )
            else:
                return None

        elif is_snap():
            if (HOST_FS / "usr" / "bin" / "checkbox-cli").exists():
                # host is using debian checkbox
                return CheckboxInfo(
                    "deb",
                    (
                        sp.check_output(
                            [
                                *NSENTER_PREFIX,
                                "/usr/bin/checkbox-cli",
                                "--version",
                            ],
                            text=True,
                        )
                    ).strip(),
                    Path("/usr/bin/checkbox-cli"),
                )
            else:
                # search through /snap/bin and see if a project checkbox is there
                for executable in os.listdir(HOST_FS / "snap" / "bin"):
                    if executable.endswith("checkbox-cli"):
                        return CheckboxInfo(
                            "snap",
                            (
                                sp.check_output(
                                    [
                                        *NSENTER_PREFIX,
                                        str(Path("/snap") / "bin" / executable),
                                        "--version",
                                    ],
                                    text=True,
                                )
                            ).strip(),
                            Path("/snap") / "bin" / executable,
                        )
        else:
            if (checkbox_bin := shutil.which("checkbox-cli")) is not None:
                return CheckboxInfo(
                    "deb",
                    (sp.check_output([checkbox_bin, "--version"], text=True)).strip(),
                    Path(checkbox_bin),
                )
            else:
                # search through /snap/bin and see if a project checkbox is there
                for executable in os.listdir("/snap/bin"):
                    if (
                        executable.endswith("checkbox-cli")
                        and "ce-oem" not in executable
                    ):
                        return CheckboxInfo(
                            "snap",
                            (
                                sp.check_output(
                                    [
                                        (f"/snap/bin/{executable}"),
                                        "--version",
                                    ],
                                    text=True,
                                )
                            ).strip(),
                            Path("/snap") / "bin" / executable,
                        )
    except CalledProcessError as e:
        logger.error("Failed to check checkbox version")
        logger.error(f"{e!r}")
        return None
