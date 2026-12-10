"""Implementations of the trove CLI commands."""

from __future__ import annotations

import json
import shutil
import subprocess
import webbrowser
from pathlib import Path

import typer
from rich.markup import escape
from rich.table import Table

from trove import __version__
from trove.cli import catalog as catalog_cli
from trove.core import archive as archive_mod
from trove.core import catalog as catalog_mod
from trove.core import cleaner, state
from trove.core import dedupe as dedupe_mod
from trove.core import index as index_mod
from trove.core import ocr as ocr_mod
from trove.core import organize as organize_mod
from trove.core import report as report_mod
from trove.core import revise as revise_mod
from trove.core.classify import classify_directory
from trove.core.config import (
    config_from_hardware,
    config_path,
    data_dir,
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


def _is_restore_conflict(entry: archive_mod.ArchiveEntry) -> bool:
    return Path(entry.original).exists() and Path(entry.archived).exists()


def _restore_manifest(
    manifest: archive_mod.ArchiveManifest,
    overwrite: bool,
    apply: bool,
    yes: bool,
    action: str = "restore",
) -> None:
    total = manifest.total_size()
    conflicts = [entry for entry in manifest.entries if _is_restore_conflict(entry)]

    table = Table(title=f"Restauration {manifest.id} ({manifest.created})")
    table.add_column("Taille", justify="right")
    table.add_column("Original")
    table.add_column("Archive")
    for entry in manifest.entries:
        flag = " [red]conflit[/red]" if _is_restore_conflict(entry) else ""
        table.add_row(hsize(entry.size), entry.original, f"{entry.archived}{flag}")
    console.print(table)
    console.print(f"Total : [bold]{hsize(total)}[/bold] · {len(manifest.entries)} element(s)")

    if conflicts:
        if overwrite:
            console.print(
                f"[yellow]{len(conflicts)} destination(s) existent[/yellow] : "
                "elles seront envoyees a la corbeille avant restauration."
            )
        else:
            console.print(
                f"[yellow]{len(conflicts)} destination(s) existent[/yellow] : "
                "utilise [cyan]--overwrite[/cyan] pour les remplacer."
            )

    if not apply:
        console.print(
            "\n[yellow]Dry-run[/yellow] : rien n'a ete restaure. Relance avec [cyan]--apply[/cyan]."
        )
        return

    if conflicts and not overwrite:
        console.print("[red]Restauration refusee[/red] : utilise --overwrite.")
        raise typer.Exit(1)

    if not yes and not typer.confirm(f"Restaurer {len(manifest.entries)} element(s) ?"):
        console.print("Annule.")
        raise typer.Exit(1)

    done, failures = archive_mod.restore(manifest, overwrite=overwrite)
    state.record(
        action,
        str(archive_mod.session_dir(manifest.dest, manifest.id)),
        "archive",
        total,
        json.dumps({"id": manifest.id, "restored": done}),
    )
    console.print(f"[green]{done} element(s) restaures[/green].")
    for path, reason in failures:
        console.print(f"[red]Echec[/red] {path} : {reason}")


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
        if langs:
            missing = [lang for lang in ocr_mod.RECOMMENDED_LANGS if lang not in langs]
            if missing:
                console.print(
                    "  [yellow]Langues recommandees manquantes[/yellow] : " + ", ".join(missing)
                )
                console.print(f"  {ocr_mod.MISSING_HINT}")
        else:
            console.print(f"  {ocr_mod.MISSING_HINT}")

        cfg = load_config()
        console.print(f"\nConfig : {config_path()} (profil actuel : {cfg['hardware']['profile']})")

    @app.command()
    def status() -> None:
        """One-screen overview: config, local index, tools and recent actions."""
        cfg = load_config()
        env_report = detect_environment()
        info = index_mod.index_info()
        recent = state.recent(5)

        console.print(
            f"\n[bold]trove[/bold] [cyan]v{__version__}[/cyan] · "
            f"profil [bold]{cfg['hardware']['profile']}[/bold]"
        )
        config_table = Table(title="Configuration")
        config_table.add_column("Cle")
        config_table.add_column("Valeur")
        config_table.add_row("Config", str(config_path()))
        config_table.add_row("Racines", ", ".join(str(item) for item in cfg["general"]["roots"]))
        config_table.add_row("Archive", str(cfg["general"]["archive_dest"]))
        config_table.add_row("Ollama", str(cfg["ai"]["host"]))
        config_table.add_row("Embeddings", str(cfg["ai"]["embed_model"]))
        config_table.add_row("Chat", str(cfg["ai"]["chat_model"]))
        console.print(config_table)

        index_table = Table(title="Index local (RAG)")
        index_table.add_column("Etat")
        index_table.add_column("Valeur")
        index_table.add_row("Chemin", info.path)
        if info.exists:
            index_table.add_row("Documents", str(info.documents))
            index_table.add_row("Blocs", str(info.chunks))
            index_table.add_row("Vectorises", str(info.embedded_chunks))
            index_table.add_row("Couverture", f"{info.coverage:.0%}")
            index_table.add_row("Cache embeddings", str(info.cache_rows))
            index_table.add_row("Taille base", report_mod.human_size(info.db_size))
            index_table.add_row("Journal SQLite", info.journal_mode or "inconnu")
            index_table.add_row("Etapes", ", ".join(f"{k}={v}" for k, v in info.stages.items()))
            index_table.add_row("Modele", info.model or "inconnu")
            index_table.add_row("Construit", info.built_at or "inconnu")
            if info.optimized_at:
                index_table.add_row("Optimise", info.optimized_at)
        else:
            index_table.add_row("Etat", "aucun index - lance trove index <dossier>")
        console.print(index_table)

        tools_table = Table(title="Outils")
        tools_table.add_column("Outil")
        tools_table.add_column("Etat")
        tools_table.add_column("Note")
        for tool in env_report.tools:
            state_text = "[green]installe[/green]" if tool.found else "[yellow]absent[/yellow]"
            tools_table.add_row(escape(tool.name), state_text, escape(tool.note or ""))
        console.print(tools_table)

        if recent:
            history_table = Table(title="Activite recente")
            history_table.add_column("Date")
            history_table.add_column("Action")
            history_table.add_column("Chemin")
            for action in recent:
                history_table.add_row(action.ts, action.action, escape(action.path))
            console.print(history_table)
        else:
            console.print("[dim]Aucune action enregistree.[/dim]")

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
    def report(
        paths: list[str] | None = typer.Argument(None, help="Dossiers a scanner."),
        out: Path = typer.Option(
            Path("trove-report.html"), "--out", help="Fichier HTML de sortie."
        ),
        big_mb: float = typer.Option(100.0, "--big-mb", help="Seuil gros fichiers (Mo)."),
        prune: bool = typer.Option(
            True, "--prune/--no-prune", help="Ignorer les dossiers techniques."
        ),
        open_browser: bool = typer.Option(
            False, "--open", help="Ouvrir le rapport dans le navigateur."
        ),
    ) -> None:
        """Write a standalone HTML report of the scan and the local AI state."""
        cfg = load_config()
        roots = _roots_or_default(paths, cfg)
        if not roots:
            console.print("[red]Aucun dossier a scanner.[/red]")
            raise typer.Exit(1)
        result = scan_roots(roots, big_threshold=int(big_mb * 1024 * 1024), prune=prune)
        env_report = detect_environment()
        info = index_mod.index_info()
        page = report_mod.render_html(
            result,
            version=__version__,
            environment=env_report,
            index=info,
            history=state.recent(10),
            profile=str(cfg["hardware"]["profile"]),
        )
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(page, encoding="utf-8")
        except OSError as exc:
            console.print(f"[red]Ecriture impossible[/red] : {exc}")
            raise typer.Exit(1) from None

        console.print(
            f"[green]Rapport HTML[/green] : {out} "
            f"({result.total_files} fichiers, {report_mod.human_size(result.total_size)})"
        )
        state.record(
            "report",
            str(out),
            "report",
            len(page.encode("utf-8")),
            json.dumps({"files": result.total_files, "index": info.exists}),
        )
        if open_browser:
            opened = webbrowser.open(out.resolve().as_uri())
            if not opened:
                console.print("[yellow]Navigateur indisponible.[/yellow]")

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

    @app.command()
    def dedupe(
        paths: list[str] | None = typer.Argument(None, help="Dossiers a analyser."),
        keep: str = typer.Option("oldest", "--keep", help="oldest|newest|shortest|first"),
        min_bytes: int = typer.Option(1, "--min-bytes", help="Taille minimale (octets)."),
        prune: bool = typer.Option(
            True, "--prune/--no-prune", help="Ignorer les dossiers techniques."
        ),
        apply: bool = typer.Option(False, "--apply", help="Executer (sinon dry-run)."),
        yes: bool = typer.Option(False, "--yes", help="Ne pas demander confirmation."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le plan en JSON."),
    ) -> None:
        """Find byte-verified duplicates and propose one keeper per group."""
        keep = keep.lower()
        if keep not in dedupe_mod.KEEP_POLICIES:
            choices = ", ".join(dedupe_mod.KEEP_POLICIES)
            console.print(f"[red]Politique inconnue[/red] : {keep} (choix: {choices})")
            raise typer.Exit(1)

        cfg = load_config()
        roots = _roots_or_default(paths, cfg)
        if not roots:
            console.print("[red]Aucun dossier a analyser.[/red]")
            raise typer.Exit(1)

        report = dedupe_mod.find_duplicates(roots, min_size=min_bytes, prune=prune)
        if not report.groups:
            console.print(
                f"[green]Aucun doublon[/green] ({report.scanned} fichiers analyses, "
                f"{report.hashed} haches)."
            )
            return

        table = Table(title="Doublons verifies (octet par octet)")
        table.add_column("Taille", justify="right")
        table.add_column("Copies", justify="right")
        table.add_column("Economie", justify="right")
        table.add_column("Garde")
        table.add_column("Doublons")
        for group in report.groups[:50]:
            keeper = dedupe_mod.choose_keeper(group, keep)
            others = "\n".join(path for path in group.files if path != keeper)
            table.add_row(
                hsize(group.size),
                str(len(group.files) - 1),
                hsize(group.wasted),
                keeper,
                others,
            )
        console.print(table)
        if len(report.groups) > 50:
            console.print(f"[dim]... {len(report.groups) - 50} groupes supplementaires[/dim]")
        copies = report.duplicate_files
        label = "copie" if copies == 1 else "copies"
        console.print(
            f"[bold]{copies} {label} en double[/bold] · "
            f"[bold]{hsize(report.wasted())}[/bold] recuperables · "
            f"{report.scanned} analyses, {report.hashed} haches "
            f"({report.errors} erreurs)"
        )

        if json_out:
            json_out.write_text(
                json.dumps(report.to_dict(), indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            console.print(f"[green]Plan JSON[/green] : {json_out}")

        if not apply:
            console.print(
                "\n[yellow]Dry-run[/yellow] : rien n'a ete touche. "
                "Relance avec [cyan]--apply[/cyan] pour envoyer les copies a la corbeille."
            )
            return

        candidates = dedupe_mod.build_candidates(report.groups, keep)
        if not yes and not typer.confirm(
            f"Envoyer {len(candidates)} copies en double a la corbeille ?"
        ):
            console.print("Annule.")
            raise typer.Exit(1)

        done, freed, failures = cleaner.apply(
            candidates,
            on_done=lambda candidate: state.record(
                "dedupe", candidate.path, candidate.category, candidate.size, "doublon verifie"
            ),
        )
        console.print(
            f"[green]{done} copies envoyees a la corbeille[/green], {hsize(freed)} liberes."
        )
        for path, reason in failures:
            console.print(f"[red]Echec[/red] {path} : {reason}")

    @app.command()
    def archive(
        paths: list[str] = typer.Argument(..., help="Fichiers/dossiers a archiver."),
        dest: str | None = typer.Option(None, "--dest", help="Destination (defaut: config)."),
        apply: bool = typer.Option(False, "--apply", help="Executer (sinon dry-run)."),
        yes: bool = typer.Option(False, "--yes", help="Ne pas demander confirmation."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le plan en JSON."),
    ) -> None:
        """Move files/dirs to a reversible archive with a JSON manifest."""
        cfg = load_config()
        dest_path = Path(dest or cfg["general"]["archive_dest"]).expanduser()
        sources = [Path(path).expanduser() for path in paths]
        items, skipped = archive_mod.plan_sources(sources, dest_path)
        for path, reason in skipped:
            console.print(f"[yellow]Ignore[/yellow] {path} : {reason}")
        if not items:
            console.print("[red]Rien a archiver.[/red]")
            raise typer.Exit(1)

        total = sum(size for _source, size in items)
        table = Table(title=f"Archivage vers {dest_path}")
        table.add_column("Taille", justify="right")
        table.add_column("Source")
        for source, size in items:
            table.add_row(hsize(size), str(source))
        console.print(table)
        console.print(f"Total : [bold]{hsize(total)}[/bold] · {len(items)} element(s)")

        if json_out:
            payload = {
                "dest": str(dest_path),
                "items": [{"path": str(source), "size": size} for source, size in items],
            }
            json_out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            console.print(f"[green]Plan JSON[/green] : {json_out}")

        if not apply:
            console.print(
                "\n[yellow]Dry-run[/yellow] : rien n'a ete deplace. "
                "Relance avec [cyan]--apply[/cyan]."
            )
            return

        if not yes and not typer.confirm(f"Archiver {len(items)} element(s) vers {dest_path} ?"):
            console.print("Annule.")
            raise typer.Exit(1)

        manifest, failures = archive_mod.archive_items(items, dest_path)
        if manifest.entries:
            state.record(
                "archive",
                str(archive_mod.session_dir(manifest.dest, manifest.id)),
                "archive",
                manifest.total_size(),
                json.dumps(
                    {"id": manifest.id, "files": len(manifest.entries), "dest": manifest.dest}
                ),
            )
            console.print(
                f"[green]{len(manifest.entries)} element(s) archives[/green] dans "
                f"{archive_mod.session_dir(manifest.dest, manifest.id)}"
            )
            console.print(
                f"Session : [bold]{manifest.id}[/bold] · restaurer : "
                f"[cyan]trove restore {manifest.id} --apply[/cyan]"
            )
        for path, reason in failures:
            console.print(f"[red]Echec[/red] {path} : {reason}")
        if not manifest.entries:
            raise typer.Exit(1)

    @app.command()
    def restore(
        session: str = typer.Argument("latest", help="ID de session ou 'latest'."),
        overwrite: bool = typer.Option(
            False, "--overwrite", help="Remplacer les fichiers existants (corbeille)."
        ),
        apply: bool = typer.Option(False, "--apply", help="Executer (sinon dry-run)."),
        yes: bool = typer.Option(False, "--yes", help="Ne pas demander confirmation."),
    ) -> None:
        """Restore an archive session back to its original paths."""
        manifest = (
            archive_mod.latest_manifest()
            if session in (None, "latest")
            else archive_mod.load_manifest(session)
        )
        if manifest is None:
            console.print(f"[red]Session introuvable[/red] : {session}")
            raise typer.Exit(1)
        _restore_manifest(manifest, overwrite, apply, yes)

    @app.command()
    def undo(
        overwrite: bool = typer.Option(
            False, "--overwrite", help="Remplacer les fichiers existants (corbeille)."
        ),
        apply: bool = typer.Option(False, "--apply", help="Executer (sinon dry-run)."),
        yes: bool = typer.Option(False, "--yes", help="Ne pas demander confirmation."),
    ) -> None:
        """Reverse the most recent archive session."""
        manifest = archive_mod.latest_manifest()
        if manifest is None:
            console.print("[yellow]Rien a annuler (aucune session d'archive).[/yellow]")
            return
        _restore_manifest(manifest, overwrite, apply, yes, action="undo")

    @app.command()
    def archives(limit: int = typer.Option(20, "--limit", help="Nombre de sessions.")) -> None:
        """List reversible archive sessions."""
        items = archive_mod.list_manifests()
        if not items:
            console.print("[yellow]Aucune session d'archive.[/yellow]")
            return
        table = Table(title="Sessions d'archive")
        table.add_column("Date")
        table.add_column("ID")
        table.add_column("Elements", justify="right")
        table.add_column("Taille", justify="right")
        table.add_column("Destination")
        for manifest in items[:limit]:
            table.add_row(
                manifest.created,
                manifest.id,
                str(len(manifest.entries)),
                hsize(manifest.total_size()),
                manifest.dest,
            )
        console.print(table)

    @app.command()
    def ocr(
        paths: list[str] = typer.Argument(..., help="Fichiers/dossiers (images ou PDF)."),
        langs: str = typer.Option(
            "", "--langs", help="Langues Tesseract, ex: ara+fra+eng (defaut: config)."
        ),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", help="Parcourir les sous-dossiers."
        ),
        write: bool = typer.Option(
            False, "--write", help="Ecrire un .txt a cote de chaque source."
        ),
        out_dir: Path | None = typer.Option(None, "--out", help="Dossier des .txt."),
        overwrite: bool = typer.Option(False, "--overwrite", help="Remplacer un .txt existant."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les resultats en JSON."),
    ) -> None:
        """Extract text locally from images and PDFs with Tesseract."""
        cfg = load_config()
        requested = (
            ocr_mod.parse_languages(langs) if langs else [str(lang) for lang in cfg["ocr"]["langs"]]
        )
        targets = ocr_mod.collect_targets(paths, recursive=recursive)
        if not targets:
            console.print("[red]Aucune image ou PDF trouve.[/red]")
            raise typer.Exit(1)

        available = ocr_mod.available_languages()
        if not available:
            console.print("[red]Tesseract introuvable ou sans langue.[/red]")
            console.print(ocr_mod.MISSING_HINT)
            raise typer.Exit(1)

        chosen, missing = ocr_mod.resolve_languages(requested, available)
        if missing:
            console.print(
                f"[yellow]Langues non installees ignorees[/yellow] : {', '.join(missing)}"
            )
            console.print(f"  {ocr_mod.MISSING_HINT}")
        if not chosen:
            console.print(
                "[red]Aucune langue demandee n'est installee.[/red] "
                f"Disponibles : {', '.join(available)}"
            )
            raise typer.Exit(1)

        console.print(
            f"OCR de [bold]{len(targets)}[/bold] fichier(s) · langues : "
            f"[cyan]{'+'.join(chosen)}[/cyan]"
        )
        results = ocr_mod.ocr_paths(targets, chosen)

        table = Table(title="Extraction OCR")
        table.add_column("Fichier")
        table.add_column("Pages", justify="right")
        table.add_column("Caracteres", justify="right")
        table.add_column("Statut")
        for result in results:
            status = "[green]ok[/green]" if result.ok else f"[red]{result.error}[/red]"
            table.add_row(
                result.path,
                str(result.pages) if result.ok else "-",
                str(result.chars) if result.ok else "-",
                status,
            )
        console.print(table)

        ok_results = [result for result in results if result.ok]
        if write or out_dir is not None:
            written = 0
            for result in ok_results:
                target, reason = ocr_mod.write_result(result, out_dir, overwrite)
                if target is not None:
                    written += 1
                    state.record(
                        "ocr",
                        result.path,
                        "ocr",
                        result.chars,
                        json.dumps({"langs": chosen, "out": str(target)}),
                    )
                elif reason and reason != "existe deja":
                    console.print(f"[red]Echec[/red] {result.path} : {reason}")
            console.print(f"[green]{written} fichier(s) texte ecrit(s)[/green].")
        else:
            for result in ok_results:
                console.rule(result.path)
                if result.text:
                    console.print(result.text, markup=False)
                else:
                    console.print("[dim](texte vide)[/dim]")

        if json_out:
            payload = {
                "langs": chosen,
                "missing": missing,
                "results": [result.to_dict() for result in results],
            }
            json_out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            console.print(f"[green]Resultats JSON[/green] : {json_out}")

        if not ok_results:
            raise typer.Exit(1)

    @app.command()
    def organize(
        path: str = typer.Argument(..., help="Dossier a organiser."),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", help="Parcourir les sous-dossiers."
        ),
        threshold: float = typer.Option(
            organize_mod.DEFAULT_THRESHOLD, "--threshold", help="Similarite minimale (0-1)."
        ),
        model: str = typer.Option("", "--model", help="Modele d'embedding (defaut: config)."),
        lexical: bool = typer.Option(False, "--lexical", help="Forcer la similarite lexicale."),
        max_files: int = typer.Option(
            organize_mod.DEFAULT_MAX_FILES, "--max-files", help="Nombre max de documents."
        ),
        min_cluster: int = typer.Option(2, "--min-cluster", help="Taille minimale d'un groupe."),
        apply: bool = typer.Option(False, "--apply", help="Executer (sinon dry-run)."),
        yes: bool = typer.Option(False, "--yes", help="Accepter tous les groupes proposes."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le plan en JSON."),
    ) -> None:
        """Propose topic folders from local embeddings, with a review screen."""
        root = Path(path).expanduser()
        if not root.exists():
            console.print(f"[red]Introuvable[/red] : {root}")
            raise typer.Exit(1)

        cfg = load_config()
        documents = organize_mod.collect_documents(root, recursive=recursive, max_files=max_files)
        if len(documents) < 2:
            console.print("[yellow]Pas assez de documents texte (2 minimum).[/yellow]")
            return

        embed_model = model or str(cfg["ai"]["embed_model"])
        prefer = (not lexical) and bool(cfg["ai"].get("enabled", True))
        vectors, mode, warning = organize_mod.embed_documents(
            documents,
            model=embed_model,
            host=str(cfg["ai"]["host"]),
            cache_dir=Path(data_dir()) / "embeddings",
            prefer_embeddings=prefer,
        )
        if warning:
            console.print(f"[yellow]{warning}[/yellow]")
        console.print(f"Mode : [cyan]{mode}[/cyan] · {len(documents)} document(s)")

        plan = organize_mod.build_plan(
            documents, vectors, threshold=threshold, min_cluster=min_cluster
        )
        plan.root = str(root)
        plan.mode = mode

        if not plan.clusters:
            console.print("[green]Aucun groupe pertinent[/green] (essaie un --threshold plus bas).")
            if json_out:
                json_out.write_text(
                    json.dumps(plan.to_dict(), indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                console.print(f"[green]Plan JSON[/green] : {json_out}")
            return

        table = Table(title=f"Groupes proposes ({mode})")
        table.add_column("Dossier")
        table.add_column("Fichiers", justify="right")
        table.add_column("Cohesion", justify="right")
        table.add_column("Exemples")
        for cluster in plan.clusters:
            samples = [documents[member].path.name for member in cluster.members[:3]]
            table.add_row(
                cluster.name,
                str(len(cluster.members)),
                f"{cluster.cohesion:.0%}",
                ", ".join(samples),
            )
        console.print(table)
        console.print(f"{len(plan.edges)} relation(s) >= {threshold:.0%}")

        if json_out:
            json_out.write_text(
                json.dumps(plan.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
            )
            console.print(f"[green]Plan JSON[/green] : {json_out}")

        if not apply:
            console.print(
                "\n[yellow]Dry-run[/yellow] : rien n'a ete deplace. "
                "Relance avec [cyan]--apply[/cyan] pour revoir et ranger."
            )
            return

        decisions: dict[int, str | None] = {}
        if yes:
            for index, cluster in enumerate(plan.clusters):
                decisions[index] = cluster.name
        else:
            for index, cluster in enumerate(plan.clusters):
                console.rule(
                    f"{cluster.name} · {len(cluster.members)} fichier(s) · {cluster.cohesion:.0%}"
                )
                for member in cluster.members:
                    console.print(f"  {documents[member].path}", style="dim")
                choice = (
                    typer.prompt("a=accepter, r=renommer, s=ignorer", default="a").strip().lower()
                )
                if choice.startswith("s"):
                    decisions[index] = None
                elif choice.startswith("r"):
                    new_name = typer.prompt("Nom du dossier", default=cluster.name)
                    decisions[index] = organize_mod.sanitize_name(new_name) or cluster.name
                else:
                    decisions[index] = cluster.name

        manifest, failures = organize_mod.apply_plan(plan, decisions)
        for source_path, reason in failures:
            console.print(f"[red]Echec[/red] {source_path} : {reason}")
        if not manifest.entries:
            console.print("[yellow]Aucun fichier deplace.[/yellow]")
            return

        moved = len(manifest.entries)
        folders = len([name for name in decisions.values() if name])
        state.record(
            "organize",
            str(root),
            "organize",
            manifest.total_size(),
            json.dumps({"id": manifest.id, "mode": mode, "folders": folders}),
        )
        console.print(f"[green]{moved} fichier(s) ranges[/green] dans {folders} dossier(s).")
        console.print(
            f"Session : [bold]{manifest.id}[/bold] · annuler : "
            f"[cyan]trove restore {manifest.id} --apply[/cyan]"
        )

    @app.command()
    def revise(
        paths: list[str] = typer.Argument(..., help="Fichiers/dossiers a reviser."),
        cards: int = typer.Option(revise_mod.DEFAULT_CARDS, "--cards", help="Cartes par document."),
        quiz: int = typer.Option(
            revise_mod.DEFAULT_QUIZ, "--quiz", help="Questions QCM par document (0 = aucune)."
        ),
        lang: str = typer.Option("auto", "--lang", help="Langue: auto|fr|ar|en."),
        model: str = typer.Option("", "--model", help="Modele de chat (defaut: config)."),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", help="Parcourir les sous-dossiers."
        ),
        max_files: int = typer.Option(
            revise_mod.DEFAULT_MAX_FILES, "--max-files", help="Nombre max de documents."
        ),
        out: Path | None = typer.Option(None, "--out", help="Ecrire le deck Markdown."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le deck JSON."),
    ) -> None:
        """Generate flashcards and quizzes from local documents with Ollama."""
        lang = lang.lower()
        if cards < 1 or cards > revise_mod.MAX_CARDS:
            console.print(
                f"[red]--cards invalide[/red] : 1 a {revise_mod.MAX_CARDS} cartes par document."
            )
            raise typer.Exit(1)
        if quiz < 0 or quiz > revise_mod.MAX_QUIZ:
            console.print(
                f"[red]--quiz invalide[/red] : 0 a {revise_mod.MAX_QUIZ} questions par document."
            )
            raise typer.Exit(1)
        if max_files < 1:
            console.print("[red]--max-files doit etre >= 1.[/red]")
            raise typer.Exit(1)
        if lang not in revise_mod.LANGUAGES:
            console.print(f"[red]Langue inconnue[/red] : {lang} (choix: auto, fr, ar, en)")
            raise typer.Exit(1)

        cfg = load_config()
        documents, warnings = revise_mod.collect_sources(
            paths, recursive=recursive, max_files=max_files
        )
        for warning in warnings:
            console.print(f"[yellow]{warning}[/yellow]")
        if not documents:
            console.print("[red]Aucun document texte a reviser.[/red]")
            raise typer.Exit(1)

        chat_model = model or str(cfg["ai"]["chat_model"])
        suffix = f" · {quiz} question(s)/doc" if quiz else ""
        console.print(
            f"Revision avec [cyan]{chat_model}[/cyan] · {len(documents)} document(s) · "
            f"{cards} carte(s)/doc{suffix}"
        )

        try:
            deck = revise_mod.revise_documents(
                documents,
                model=chat_model,
                host=str(cfg["ai"]["host"]),
                cards=cards,
                quiz=quiz,
                lang=lang,
            )
        except revise_mod.ReviseError as exc:
            console.print(f"[red]Generation impossible[/red] : {exc}")
            console.print(
                "Verifie qu'Ollama tourne ([cyan]ollama serve[/cyan]) et que le modele "
                "est present ([cyan]trove models[/cyan])."
            )
            raise typer.Exit(1) from None

        for warning in deck.warnings:
            console.print(f"[yellow]{warning}[/yellow]")
        if not deck.cards and not deck.quiz:
            console.print("[red]Aucun contenu genere.[/red]")
            raise typer.Exit(1)

        markdown = revise_mod.render_markdown(deck)
        if out is not None:
            try:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(markdown, encoding="utf-8")
            except OSError as exc:
                console.print(f"[red]Ecriture impossible[/red] : {exc}")
                raise typer.Exit(1) from None
            console.print(f"[green]Deck Markdown[/green] : {out}")
        else:
            console.print(markdown, markup=False)

        if json_out is not None:
            try:
                json_out.parent.mkdir(parents=True, exist_ok=True)
                json_out.write_text(
                    json.dumps(deck.to_dict(), indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except OSError as exc:
                console.print(f"[red]Ecriture impossible[/red] : {exc}")
                raise typer.Exit(1) from None
            console.print(f"[green]Deck JSON[/green] : {json_out}")

        state.record(
            "revise",
            str(out or json_out or documents[0].path),
            "revise",
            sum(len(document.text) for document in documents),
            json.dumps(
                {
                    "model": deck.model,
                    "documents": len(documents),
                    "cards": len(deck.cards),
                    "quiz": len(deck.quiz),
                    "lang": lang,
                }
            ),
        )
        source_count = len(
            {card.source for card in deck.cards} | {item.source for item in deck.quiz}
        )
        console.print(
            f"[green]{len(deck.cards)} carte(s)[/green]"
            + (f" · [green]{len(deck.quiz)} question(s)[/green]" if deck.quiz else "")
            + f" · {source_count} source(s)"
        )

    @app.command()
    def index(
        paths: list[str] | None = typer.Argument(None, help="Fichiers/dossiers a indexer."),
        model: str = typer.Option("", "--model", help="Modele d'embedding (defaut: config)."),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", help="Parcourir les sous-dossiers."
        ),
        max_files: int = typer.Option(
            index_mod.DEFAULT_MAX_FILES, "--max-files", help="Nombre max de documents."
        ),
        rebuild: bool = typer.Option(False, "--rebuild", help="Reconstruire tout l'index."),
        semantic: bool = typer.Option(
            True, "--semantic/--no-semantic", help="Calculer les embeddings locaux."
        ),
        budget: float = typer.Option(
            0.0, "--budget", help="Secondes max pour l'etape semantique (0 = illimite)."
        ),
        cache_max_rows: int = typer.Option(
            index_mod.DEFAULT_CACHE_MAX_ROWS,
            "--cache-max-rows",
            help="Lignes max dans le cache d'embeddings (0 = illimite).",
        ),
        cache_max_age_days: int = typer.Option(
            0,
            "--cache-max-age-days",
            help="Purger les embeddings du cache inutilises depuis N jours (0 = desactive).",
        ),
        optimize: bool = typer.Option(
            False,
            "--optimize",
            help="Compacter l'index FTS et rafraichir les statistiques SQLite.",
        ),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les statistiques JSON."),
    ) -> None:
        """Index local text documents for retrieval with trove ask."""
        if max_files < 1:
            console.print("[red]--max-files doit etre >= 1.[/red]")
            raise typer.Exit(1)
        if budget < 0:
            console.print("[red]--budget doit etre >= 0.[/red]")
            raise typer.Exit(1)
        if cache_max_rows < 0:
            console.print("[red]--cache-max-rows doit etre >= 0.[/red]")
            raise typer.Exit(1)
        if cache_max_age_days < 0:
            console.print("[red]--cache-max-age-days doit etre >= 0.[/red]")
            raise typer.Exit(1)

        cfg = load_config()
        roots = _roots_or_default(paths, cfg)
        if not roots:
            roots = [Path.cwd()]

        catalog_status = ""
        catalog_detail: dict[str, object] = {}
        content_ids: dict[str, int | None] = {}
        content_hashes: dict[str, str | None] = {}
        try:
            with catalog_mod.Catalog() as catalog:
                catalog_stats = catalog.build_snapshot(roots, recursive=recursive, prune=True)
                refs = catalog.current_content_refs(roots)
            catalog_status = "ok"
            catalog_detail = {
                "snapshot": catalog_stats.snapshot_id,
                "created": catalog_stats.created,
                "scanned": catalog_stats.scanned,
            }
            for path, (content_id, content_hash) in refs.items():
                content_ids[path] = content_id
                content_hashes[path] = content_hash
            for warning in catalog_stats.warnings:
                console.print(f"[yellow]{warning}[/yellow]")
        except (catalog_mod.CatalogError, OSError) as exc:
            console.print(f"[yellow]Catalogue ignore[/yellow] : {exc}")
            catalog_status = "failed"
            catalog_detail = {"error": str(exc)}

        documents, warnings = index_mod.collect_files(
            roots, recursive=recursive, max_files=max_files
        )
        for warning in warnings:
            console.print(f"[yellow]{warning}[/yellow]")
        if not documents:
            console.print("[red]Aucun document texte a indexer.[/red]")
            raise typer.Exit(1)

        embed_model = model or str(cfg["ai"]["embed_model"])
        console.print(f"Indexation avec [cyan]{embed_model}[/cyan] · {len(documents)} document(s)")
        limit_hit = any("limite" in warning.lower() for warning in warnings)
        prune_missing = recursive and not limit_hit
        try:
            stats = index_mod.build_index(
                documents,
                model=embed_model,
                host=str(cfg["ai"]["host"]),
                rebuild=rebuild,
                semantic=semantic,
                budget=budget or None,
                roots=roots if prune_missing else None,
                content_ids=content_ids,
                content_hashes=content_hashes,
                cache_max_rows=cache_max_rows,
                cache_max_age_days=cache_max_age_days,
                optimize=optimize,
            )
        except organize_mod.EmbeddingError as exc:
            console.print(f"[red]Indexation impossible[/red] : {exc}")
            console.print(
                "Verifie qu'Ollama tourne ([cyan]ollama serve[/cyan]) et que le modele "
                "est present ([cyan]trove models[/cyan])."
            )
            raise typer.Exit(1) from None
        except index_mod.RagError as exc:
            console.print(f"[red]Indexation impossible[/red] : {exc}")
            raise typer.Exit(1) from None

        if catalog_status:
            index_mod.record_stage("catalog", catalog_status, catalog_detail)
            stats.stages = index_mod.index_info(Path(stats.path)).stages

        for warning in stats.warnings:
            console.print(f"[yellow]{warning}[/yellow]")
        if stats.resumed_documents:
            console.print(
                f"[cyan]Reprise[/cyan] : {stats.resumed_documents} document(s), "
                f"{stats.resumed_chunks} bloc(s) a completer."
            )
        coverage = f"{stats.coverage:.0%}"
        reuse = (
            f" · {stats.reused_chunks} reutilise(s) · {stats.chunks_embedded} calcule(s)"
            if stats.reused_chunks
            else ""
        )
        removed = f" · {stats.removed} retire(s)" if stats.removed else ""
        cache_removed = stats.cache_evicted + stats.cache_expired
        evicted = f" · {cache_removed} cache(s) evince(s)" if cache_removed else ""
        console.print(
            f"[green]{stats.chunks_indexed} bloc(s) indexes[/green]{reuse} · "
            f"{stats.added} ajoute(s) · {stats.updated} mis a jour{removed} · "
            f"{stats.skipped} ignore(s) · total {stats.chunks_total} bloc(s) · "
            f"couverture {coverage}{evicted}"
        )
        if stats.optimized:
            console.print("[green]Maintenance SQLite[/green] : FTS compacte, statistiques a jour.")
        console.print(
            "Etapes : " + " · ".join(f"{stage}={status}" for stage, status in stats.stages.items())
        )
        console.print(f"Index : {stats.path}")

        if json_out is not None:
            try:
                json_out.parent.mkdir(parents=True, exist_ok=True)
                json_out.write_text(
                    json.dumps(stats.to_dict(), indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except OSError as exc:
                console.print(f"[red]Ecriture impossible[/red] : {exc}")
                raise typer.Exit(1) from None
            console.print(f"[green]Statistiques JSON[/green] : {json_out}")

        state.record(
            "index",
            stats.path,
            "index",
            stats.chunks_total,
            json.dumps(
                {
                    "model": stats.model,
                    "documents": stats.documents_scanned,
                    "added": stats.added,
                    "updated": stats.updated,
                    "removed": stats.removed,
                    "skipped": stats.skipped,
                    "chunks": stats.chunks_total,
                    "reused": stats.reused_chunks,
                    "computed": stats.chunks_embedded,
                    "cache_evicted": stats.cache_evicted,
                    "cache_expired": stats.cache_expired,
                    "resumed_documents": stats.resumed_documents,
                    "resumed_chunks": stats.resumed_chunks,
                    "optimized": stats.optimized,
                    "coverage": round(stats.coverage, 4),
                    "semantic_skipped": stats.semantic_skipped,
                }
            ),
        )

    @app.command()
    def search(
        query: str = typer.Argument(..., help="Texte ou question a rechercher."),
        top: int = typer.Option(index_mod.DEFAULT_TOP, "--top", help="Passages recuperes."),
        mode: str = typer.Option("hybrid", "--mode", help="Mode: hybrid|lexical|semantic."),
        embed_model: str = typer.Option(
            "", "--embed-model", help="Modele d'embedding (doit correspondre a l'index)."
        ),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les resultats JSON."),
    ) -> None:
        """Search indexed passages without generating an answer."""
        if not query.strip():
            console.print("[red]Requete vide.[/red]")
            raise typer.Exit(1)
        if top < 1 or top > index_mod.MAX_TOP:
            console.print(f"[red]--top invalide[/red] : 1 a {index_mod.MAX_TOP} passages.")
            raise typer.Exit(1)
        mode = mode.lower()
        if mode not in index_mod.SEARCH_MODES:
            console.print(
                f"[red]Mode inconnu[/red] : {mode} (choix: {', '.join(index_mod.SEARCH_MODES)})"
            )
            raise typer.Exit(1)

        cfg = load_config()
        info = index_mod.index_info()
        if not info.exists:
            console.print("[red]Index introuvable.[/red]")
            console.print("Lance d'abord : [cyan]trove index <dossier>[/cyan]")
            raise typer.Exit(1)

        try:
            outcome = index_mod.search_index(
                query,
                model=embed_model or str(cfg["ai"]["embed_model"]),
                host=str(cfg["ai"]["host"]),
                top_k=top,
                mode=mode,
            )
        except (organize_mod.EmbeddingError, index_mod.RagError) as exc:
            console.print(f"[red]Recherche impossible[/red] : {exc}")
            raise typer.Exit(1) from None

        if outcome.warning:
            label = "lexicale" if outcome.mode == "lexical" else outcome.mode
            console.print(f"[yellow]Recherche {label}[/yellow] : {outcome.warning}")
        if not outcome.hits:
            console.print("Aucun passage trouve.")
        else:
            table = Table(title=f"Resultats ({outcome.mode})")
            table.add_column("#", justify="right")
            table.add_column("Source")
            table.add_column("Score", justify="right")
            table.add_column("Extrait")
            for position, hit in enumerate(outcome.hits, start=1):
                score = f"{hit.score:.0%}" if outcome.mode == "semantic" else f"{hit.score:.4f}"
                table.add_row(
                    str(position),
                    escape(hit.path),
                    score,
                    escape(hit.snippet()),
                )
            console.print(table)

        if json_out is not None:
            payload = outcome.to_dict()
            payload["index"] = info.to_dict()
            try:
                json_out.parent.mkdir(parents=True, exist_ok=True)
                json_out.write_text(
                    json.dumps(payload, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except OSError as exc:
                console.print(f"[red]Ecriture impossible[/red] : {exc}")
                raise typer.Exit(1) from None
            console.print(f"\n[green]Resultats JSON[/green] : {json_out}")

    @app.command()
    def ask(
        question: str = typer.Argument(..., help="Question en langage naturel."),
        top: int = typer.Option(index_mod.DEFAULT_TOP, "--top", help="Passages recuperes."),
        model: str = typer.Option("", "--model", help="Modele de chat (defaut: config)."),
        embed_model: str = typer.Option(
            "", "--embed-model", help="Modele d'embedding (doit correspondre a l'index)."
        ),
        lang: str = typer.Option("auto", "--lang", help="Langue: auto|fr|ar|en."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire la reponse JSON."),
    ) -> None:
        """Answer a question from the local index, with numbered sources."""
        if not question.strip():
            console.print("[red]Question vide.[/red]")
            raise typer.Exit(1)
        if top < 1 or top > index_mod.MAX_TOP:
            console.print(f"[red]--top invalide[/red] : 1 a {index_mod.MAX_TOP} passages.")
            raise typer.Exit(1)
        lang = lang.lower()
        if lang not in revise_mod.LANGUAGES:
            console.print(f"[red]Langue inconnue[/red] : {lang} (choix: auto, fr, ar, en)")
            raise typer.Exit(1)

        cfg = load_config()
        info = index_mod.index_info()
        if not info.exists:
            console.print("[red]Index introuvable.[/red]")
            console.print("Lance d'abord : [cyan]trove index <dossier>[/cyan]")
            raise typer.Exit(1)

        try:
            outcome = index_mod.search_index(
                question,
                model=embed_model or str(cfg["ai"]["embed_model"]),
                host=str(cfg["ai"]["host"]),
                top_k=top,
                mode="hybrid",
            )
        except (organize_mod.EmbeddingError, index_mod.RagError) as exc:
            console.print(f"[red]Recherche impossible[/red] : {exc}")
            console.print(
                "Lance : [cyan]trove index <dossier>[/cyan] pour construire l'index lexical."
            )
            raise typer.Exit(1) from None
        if outcome.warning:
            label = "lexicale" if outcome.mode == "lexical" else outcome.mode
            console.print(f"[yellow]Recherche {label}[/yellow] : {outcome.warning}")
        hits = outcome.hits
        if not hits:
            console.print("[red]Aucun passage ne correspond a la question.[/red]")
            raise typer.Exit(1)

        chat_model = model or str(cfg["ai"]["chat_model"])
        try:
            answer = index_mod.answer_question(
                question,
                hits,
                model=chat_model,
                host=str(cfg["ai"]["host"]),
                lang=lang,
            )
        except revise_mod.ReviseError as exc:
            console.print(f"[red]Reponse impossible[/red] : {exc}")
            console.print(
                "Verifie qu'Ollama tourne ([cyan]ollama serve[/cyan]) et que le modele "
                "est present ([cyan]trove models[/cyan])."
            )
            raise typer.Exit(1) from None
        except index_mod.RagError as exc:
            console.print(f"[red]Reponse impossible[/red] : {exc}")
            raise typer.Exit(1) from None

        console.print("\n[bold]Reponse[/bold]\n")
        console.print(answer.answer, markup=False)
        console.print("\n[bold]Sources[/bold]")
        for position, source in enumerate(answer.sources, start=1):
            console.print(f"{position}. {escape(source.path)} · {source.score:.0%}")
            if source.snippet():
                console.print(f"   {escape(source.snippet())}", style="dim")

        if json_out is not None:
            payload = answer.to_dict()
            payload["lang"] = lang
            payload["top"] = top
            payload["retrieval"] = {"mode": outcome.mode, "warning": outcome.warning}
            payload["index"] = info.to_dict()
            try:
                json_out.parent.mkdir(parents=True, exist_ok=True)
                json_out.write_text(
                    json.dumps(payload, indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
            except OSError as exc:
                console.print(f"[red]Ecriture impossible[/red] : {exc}")
                raise typer.Exit(1) from None
            console.print(f"\n[green]Reponse JSON[/green] : {json_out}")

    catalog_cli.register(app)
