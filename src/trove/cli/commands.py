"""Implementations of the trove CLI commands."""

from __future__ import annotations

import shutil
import subprocess

import typer
from rich.table import Table

from trove.core.config import (
    config_from_hardware,
    config_path,
    load_config,
    save_config,
)
from trove.core.console import console
from trove.core.environment import (
    EnvironmentReport,
    detect_environment,
    detect_tesseract_langs,
)
from trove.core.profiles import Profile, pull_commands, recommend

PROFILE_STYLE = {
    "minimal": "yellow",
    "cpu-low": "cyan",
    "cpu-ok": "green",
    "gpu-6gb": "magenta",
    "gpu-12gb+": "bright_magenta",
    "apple-metal": "blue",
}


def _render_report(report: EnvironmentReport, profile: Profile) -> None:
    console.print("[bold]trove doctor[/bold] : diagnostic materiel et outils\n")

    summary = Table(show_header=False, box=None, padding=(0, 2))
    summary.add_row("OS", f"{report.os_name} {report.os_version} ({report.arch})")
    summary.add_row("Python", report.python)
    cpu = report.cpu
    summary.add_row(
        "CPU",
        f"{cpu.model} | {cpu.cores or '?'} cœurs / {cpu.threads or '?'} threads",
    )
    summary.add_row(
        "RAM",
        f"{report.memory.total_gb} Go total | {report.memory.available_gb} Go dispo",
    )
    for index, gpu in enumerate(report.gpus, start=1):
        vram = f"{gpu.vram_gb} Go" if gpu.vram_gb else "VRAM inconnue"
        summary.add_row(f"GPU {index}", f"{gpu.name} ({gpu.vendor}, {vram})")
    console.print(summary)

    if report.disks:
        disks = Table(title="Disques", show_lines=False)
        disks.add_column("Montage")
        disks.add_column("Total (Go)", justify="right")
        disks.add_column("Libre (Go)", justify="right")
        disks.add_column("Alerte")
        for disk in report.disks:
            ratio = disk.free_gb / disk.total_gb if disk.total_gb else 0
            alert = "[red]critique[/red]" if ratio < 0.10 else ""
            disks.add_row(disk.mount, f"{disk.total_gb}", f"{disk.free_gb}", alert)
        console.print(disks)

    tools = Table(title="Outils")
    tools.add_column("Outil")
    tools.add_column("Present", justify="center")
    tools.add_column("Version")
    tools.add_column("Note")
    for tool in report.tools:
        present = "[green]oui[/green]" if tool.found else "[yellow]non[/yellow]"
        tools.add_row(
            tool.name,
            present,
            (tool.version or "-")[:40],
            tool.note or "",
        )
    console.print(tools)

    style = PROFILE_STYLE.get(profile.name, "white")
    console.print(
        f"\nProfil recommande : [{style} bold]{profile.name}[/] (contexte {profile.num_ctx})"
    )
    console.print(f"  {profile.notes}")
    commands = pull_commands(profile)
    if commands:
        console.print("  Modeles a installer :")
        for command in commands:
            console.print(f"    [cyan]{command}[/cyan]")
    else:
        console.print("  [yellow]IA desactivee[/yellow] : installe Ollama pour l'activer.")


def _ollama_models() -> list[str]:
    if not shutil.which("ollama"):
        return []
    try:
        result = subprocess.run(
            ["ollama", "list"],
            capture_output=True,
            text=True,
            timeout=15,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return []
    models = []
    for line in (result.stdout or "").splitlines():
        line = line.strip()
        if not line or line.lower().startswith("name"):
            continue
        models.append(line.split()[0])
    return models


def register(app: typer.Typer) -> None:
    @app.command()
    def doctor() -> None:
        """Detect hardware and tools, then recommend a profile."""
        report = detect_environment()
        profile = recommend(report)
        _render_report(report, profile)

    @app.command()
    def setup(
        force: bool = typer.Option(False, "--force", help="Overwrite existing config."),
        write: bool = typer.Option(True, "--write/--no-write", help="Persist the config."),
    ) -> None:
        """Detect the machine and write an adapted config.toml."""
        report = detect_environment()
        profile = recommend(report)
        target = config_path()

        if target.exists() and not force:
            console.print(
                f"[yellow]Config deja presente[/yellow] : {target}\n"
                "Utilise [cyan]--force[/cyan] pour la regenerer."
            )
            return

        if write:
            path = save_config(config_from_hardware(report, profile))
            console.print(f"[green]Config ecrite[/green] : {path}")
        else:
            console.print("[yellow]--no-write[/yellow] : aucune config ecrite.")

        console.print(f"Profil : [bold]{profile.name}[/bold] - {profile.notes}")
        for command in pull_commands(profile):
            console.print(f"  [cyan]{command}[/cyan]")

    @app.command()
    def models() -> None:
        """Show installed models, OCR languages and what the profile recommends."""
        report = detect_environment()
        profile = recommend(report)

        installed = _ollama_models()
        table = Table(title="Modeles Ollama installes")
        table.add_column("Modele")
        if installed:
            for model in installed:
                table.add_row(model)
        else:
            table.add_row("[yellow]aucun / Ollama absent[/yellow]")
        console.print(table)

        console.print("\nRecommandes pour ce profil :")
        for command in pull_commands(profile):
            console.print(f"  [cyan]{command}[/cyan]")

        langs = detect_tesseract_langs()
        console.print(
            "\nOCR Tesseract : " + (", ".join(langs) if langs else "[yellow]non installe[/yellow]")
        )
        missing = [lang for lang in ("ara", "fra") if langs and lang not in langs]
        if missing:
            console.print(
                "  [yellow]Langues manquantes[/yellow] : "
                + ", ".join(missing)
                + " (voir la doc Tesseract tessdata)"
            )

        cfg = load_config()
        console.print(f"\nConfig : {config_path()} (profil actuel : {cfg['hardware']['profile']})")
