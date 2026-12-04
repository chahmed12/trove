"""trove command-line interface."""

from __future__ import annotations

import importlib.metadata as metadata

import typer

from trove import __version__
from trove.cli.commands import register

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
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
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    """Manage, clean and understand your files locally."""


register(app)


def main() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
