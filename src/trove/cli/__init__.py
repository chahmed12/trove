"""trove command-line interface."""

from __future__ import annotations

import importlib.metadata as metadata

import typer

from trove import __version__
from trove.cli.commands import register
from trove.core.banner import print_banner
from trove.core.console import console

app = typer.Typer(
    add_completion=False,
    invoke_without_command=True,
    no_args_is_help=False,
    help="Local-first file librarian: triage, dedupe, OCR, AI study. No cloud.",
)


def _version_callback(value: bool) -> None:
    if not value:
        return
    try:
        version = metadata.version("trove")
    except metadata.PackageNotFoundError:  # pragma: no cover - source checkout
        version = __version__
    typer.echo(f"trove {version}")
    raise typer.Exit()


@app.callback()
def _root(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Skip the banner."),
) -> None:
    """Manage, clean and understand your files locally."""
    if ctx.invoked_subcommand is None:
        if not quiet:
            print_banner(__version__, console)
        typer.echo(ctx.get_help())
        raise typer.Exit()


register(app)


def main() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
