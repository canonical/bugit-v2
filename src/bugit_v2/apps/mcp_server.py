import os
from typing import Annotated

import typer

from bugit_v2.mcp_server.cli import resolve_config, run
from bugit_v2.utils import is_prod, is_snap

app = typer.Typer(
    context_settings={"help_option_names": ["-h", "--help"]},
    pretty_exceptions_enable=not is_prod(),
    pretty_exceptions_show_locals=not is_prod(),
    add_completion=not is_snap(),  # the built-in ones doesn't work in snap
)


@app.command(
    help="Run a headless MCP server (Streamable HTTP) so an AI agent can triage bugs"
)
def main(
    api_key: Annotated[
        str | None,
        typer.Option(help="Bearer API key clients must send. Env: BUGIT_MCP_API_KEY"),
    ] = None,
    bind_address: Annotated[
        str | None, typer.Option(help="Address to listen on (default 127.0.0.1)")
    ] = None,
    port: Annotated[
        int | None,
        typer.Option(help="Port to listen on (default 8000)", min=1, max=65535),
    ] = None,
    normal_user: Annotated[
        str | None,
        typer.Option(
            help="When run as root, the user to do unprivileged work as "
            + "(default: ubuntu, else uid 1000, else 1001). Env: BUGIT_MCP_NORMAL_USER"
        ),
    ] = None,
):
    try:
        cfg = resolve_config(
            os.environ,
            api_key=api_key,
            bind_address=bind_address,
            port=port,
            normal_user=normal_user,
        )
    except ValueError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2) from e
    run(cfg)


if __name__ == "__main__":
    app(prog_name="bugit.mcp" if is_snap() else "bugit-mcp")
