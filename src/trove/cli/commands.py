"""Implementations of the trove CLI commands."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import typer
from rich.table import Table

from trove.core import cleaner, state
from trove.core.classify import classify_directory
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
from trove.core.safety import expand_roots
from trove.core.scanner import ScanResult, scan_roots

PROFILE_STYLE = {
    "minimal": "yellow",
    "cpu-low": "cyan",
    "cpu-ok": "green",
    "gpu-6gb": "magenta",
    "gpu-12gb+": "bright_magenta",
    "apple-metal": "blue",
}


def hsize(num: int) -> str:
    value = float(num)
    for unit in ("B", "Ko", "Mo", "Go", "To"):
        if value < 1024 or unit == "To":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{num} B"


def _roots_or_default(paths: list[str] | None, cfg: dict) -> list[Path]:
    raw = paths if paths else cfg["general"]["roots"]
    return expand_roots(raw)


def _render_report(report: EnvironmentReport, profile: Profile) -> None:
    console.print("[bold]trove doctor[/bold] : diagnostic materiel et outils\n")

    summary = Table(show_header=False, box=None, padding=(0, 2))
    summary.add_row("OS", f"{report.os_name} {report.os_version} ({report.arch})")
    summary.add_row("Python", report.python)
    cpu = report.cpu
    summary.add_row(
        "CPU", f"{cpu.model} | {cpu.cores or '?'} coeurs / {cpu.threads or '?'} threads"
    )
    summary.add_row(
        "RAM", f"{report.memory.total_gb} Go total | {report.memory.available_gb} Go dispo"
    )
    for index, gpu in enumerate(report.gpus, start=1):
        vram = f"{gpu.vram_gb} Go" if gpu.vram_gb else "VRAM inconnue"
        summary.add_row(f"GPU {index}", f"{gpu.name} ({gpu.vendor}, {vram})")
    console.print(summary)

    if report.disks:
        disks = Table(title="Disques")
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
        tools.add_row(tool.name, present, (tool.version or "-")[:40], tool.note or "")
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


def _render_scan(result: ScanResult) -> None:
    console.print(
        f"[bold]Scan[/bold] : {result.total_files} fichiers, "
        f"{result.total_dirs} dossiers, [bold]{hsize(result.total_size)}[/bold] "
        f"({result.errors} erreurs)"
    )
    for root in result.roots:
        path = Path(root)
        if path.exists():
            usage = shutil.disk_usage(path)
            console.print(f"  {root} : {hsize(usage.free)} libres / {hsize(usage.total)}")

    if result.by_category:
        table = Table(title="Par categorie")
        table.add_column("Categorie")
        table.add_column("Fichiers", justify="right")
        table.add_column("Taille", justify="right")
        for name, stat in result.by_category.items():
            table.add_row(name, str(stat.count), hsize(stat.size))
        console.print(table)

    top_ext = list(result.by_extension.items())[:15]
    if top_ext:
        table = Table(title="Top extensions")
        table.add_column("Extension")
        table.add_column("Fichiers", justify="right")
        table.add_column("Taille", justify="right")
        for ext, stat in top_ext:
            table.add_row(ext, str(stat.count), hsize(stat.size))
        console.print(table)

    if result.big_files:
        table = Table(title="Gros fichiers")
        table.add_column("Taille", justify="right")
        table.add_column("Chemin")
        for entry in result.big_files[:30]:
            table.add_row(hsize(entry.size), entry.path)
        console.print(table)

    if result.special_dirs:
        table = Table(title="Dossiers techniques (prunes)")
        table.add_column("Taille", justify="right")
        table.add_column("Type")
        table.add_column("Chemin")
        for special in result.special_dirs[:20]:
            table.add_row(hsize(special.size), special.name, special.path)
        console.print(table)


def register(app: typer.Typer) -> None:
    @app.command()
    def doctor() -> None:
        """Detect hardware and tools, then recommend a profile."""
        report = detect_environment()
        _render_report(report, recommend(report))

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
            console.print("  [yellow]Langues manquantes[/yellow] : " + ", ".join(missing))

        cfg = load_config()
        console.print(f"\nConfig : {config_path()} (profil actuel : {cfg['hardware']['profile']})")

    @app.command()
    def scan(
        paths: list[str] | None = typer.Argument(None, help="Dossiers a scanner."),
        big_mb: float = typer.Option(100.0, "--big-mb", help="Seuil gros fichiers (Mo)."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire un rapport JSON."),
        prune: bool = typer.Option(
            True, "--prune/--no-prune", help="Ignorer les dossiers techniques."
        ),
    ) -> None:
        """Inventory directories (read-only): sizes, categories, big files."""
        cfg = load_config()
        roots = _roots_or_default(paths, cfg)
        if not roots:
            console.print("[red]Aucun dossier a scanner.[/red]")
            raise typer.Exit(1)
        result = scan_roots(roots, big_threshold=int(big_mb * 1024 * 1024), prune=prune)
        _render_scan(result)
        if json_out:
            json_out.write_text(
                json.dumps(result.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            console.print(f"\n[green]Rapport JSON[/green] : {json_out}")

    @app.command()
    def classify(
        path: str | None = typer.Argument(None, help="Dossier a classer."),
        samples: int = typer.Option(5, "--samples", help="Exemples par categorie."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire un rapport JSON."),
    ) -> None:
        """Classify a directory's files into categories (no move, no delete)."""
        cfg = load_config()
        roots = _roots_or_default([path] if path else None, cfg)
        if not roots:
            console.print("[red]Aucun dossier a classer.[/red]")
            raise typer.Exit(1)
        target = roots[0]
        buckets = classify_directory(target, samples=samples)
        if not buckets:
            console.print("[yellow]Aucun fichier trouve.[/yellow]")
            return

        table = Table(title=f"Classification de {target}")
        table.add_column("Categorie")
        table.add_column("Fichiers", justify="right")
        table.add_column("Taille", justify="right")
        table.add_column("Exemples")
        payload: dict[str, dict] = {}
        for name, bucket in buckets.items():
            table.add_row(
                name,
                str(bucket.count),
                hsize(bucket.size),
                ", ".join(bucket.samples),
            )
            payload[name] = {
                "count": bucket.count,
                "size": bucket.size,
                "samples": bucket.samples,
            }
        console.print(table)
        if json_out:
            json_out.write_text(
                json.dumps(
                    {"root": str(target), "buckets": payload},
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            console.print(f"\n[green]Rapport JSON[/green] : {json_out}")

    @app.command()
    def clean(
        paths: list[str] | None = typer.Argument(None, help="Dossiers a nettoyer."),
        include: list[str] | None = typer.Option(
            None, "--include", help="Categories en plus (node_modules, build, dist)."
        ),
        apply: bool = typer.Option(False, "--apply", help="Executer (sinon dry-run)."),
        yes: bool = typer.Option(False, "--yes", help="Ne pas demander confirmation."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le plan en JSON."),
    ) -> None:
        """Find regenerable caches/build dirs; propose first, delete only on --apply."""
        cfg = load_config()
        roots = _roots_or_default(paths, cfg)
        if not roots:
            console.print("[red]Aucun dossier.[/red]")
            raise typer.Exit(1)

        categories = list(cleaner.DEFAULT_CATEGORIES)
        for extra in include or []:
            if extra in cleaner.ALL_CATEGORIES and extra not in categories:
                categories.append(extra)
            elif extra not in cleaner.ALL_CATEGORIES:
                console.print(f"[yellow]Categorie inconnue ignoree[/yellow] : {extra}")

        candidates = cleaner.find_candidates(roots, categories)
        if not candidates:
            console.print("[green]Rien a nettoyer.[/green]")
            return

        table = Table(title="Proposition de nettoyage (corbeille)")
        table.add_column("Taille", justify="right")
        table.add_column("Categorie")
        table.add_column("Fichiers", justify="right")
        table.add_column("Chemin")
        total = 0
        for candidate in candidates:
            total += candidate.size
            table.add_row(
                hsize(candidate.size),
                candidate.category,
                str(candidate.files),
                candidate.path,
            )
        console.print(table)
        console.print(
            f"Total recuperable : [bold]{hsize(total)}[/bold] sur {len(candidates)} dossiers"
        )

        if json_out:
            json_out.write_text(
                json.dumps(
                    [
                        {
                            "path": c.path,
                            "category": c.category,
                            "size": c.size,
                            "files": c.files,
                        }
                        for c in candidates
                    ],
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            console.print(f"[green]Plan JSON[/green] : {json_out}")

        if not apply:
            console.print(
                "\n[yellow]Dry-run[/yellow] : rien n'a ete touche. "
                "Relance avec [cyan]--apply[/cyan] pour envoyer a la corbeille."
            )
            return

        if not yes and not typer.confirm(
            f"Deplacer {len(candidates)} dossiers vers la corbeille ?"
        ):
            console.print("Annule.")
            raise typer.Exit(1)

        def on_done(candidate: cleaner.Candidate) -> None:
            state.record(
                "trash",
                candidate.path,
                candidate.category,
                candidate.size,
                f"{candidate.files} fichiers",
            )

        done, freed, failures = cleaner.apply(candidates, on_done=on_done)
        console.print(
            f"[green]{done} dossiers envoyes a la corbeille[/green], {hsize(freed)} liberes."
        )
        for path, reason in failures:
            console.print(f"[red]Echec[/red] {path} : {reason}")

    @app.command()
    def history(limit: int = typer.Option(20, "--limit", help="Nombre d'entrees.")) -> None:
        """Show the audit log of past actions."""
        rows = state.recent(limit)
        if not rows:
            console.print("[yellow]Aucune action enregistree.[/yellow]")
            return
        table = Table(title="Historique")
        table.add_column("Date")
        table.add_column("Action")
        table.add_column("Categorie")
        table.add_column("Taille", justify="right")
        table.add_column("Chemin")
        for row in rows:
            table.add_row(
                row.ts,
                row.action,
                row.category or "-",
                hsize(row.size),
                row.path,
            )
        console.print(table)
