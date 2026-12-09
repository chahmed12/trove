"""Catalog subcommands."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.table import Table

from trove.core import catalog as catalog_mod
from trove.core.config import load_config
from trove.core.console import console
from trove.core.safety import expand_roots


def _write_json(path: Path | None, payload: object) -> None:
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError as exc:
        console.print(f"[red]Ecriture impossible[/red] : {exc}")
        raise typer.Exit(1) from None
    console.print(f"[green]JSON[/green] : {path}")


def _roots(paths: list[str] | None) -> list[Path]:
    if paths:
        return expand_roots(paths)
    cfg = load_config()
    return expand_roots(cfg["general"]["roots"])


def _render_stats(stats: catalog_mod.CatalogStats) -> None:
    if not stats.created:
        console.print(
            f"[yellow]Aucun changement[/yellow] : snapshot courant "
            f"{stats.snapshot_id or '-'} conserve."
        )
    else:
        console.print(
            f"[green]Snapshot {stats.snapshot_id}[/green] "
            f"(parent {stats.parent_id if stats.parent_id is not None else '-'})"
        )
    console.print(
        f"scannes {stats.scanned} · ajoutes {stats.added} · mis a jour {stats.updated} · "
        f"supprimes {stats.removed} · inchanges {stats.unchanged} · verifies {stats.verified}"
    )
    if stats.restored_from is not None:
        console.print(f"restaure depuis : {stats.restored_from}")
    for warning in stats.warnings:
        console.print(f"[yellow]{warning}[/yellow]")


def _render_snapshot(snapshot: catalog_mod.Snapshot) -> None:
    table = Table(title=f"Snapshot {snapshot.id}")
    table.add_column("Champ")
    table.add_column("Valeur")
    table.add_row("statut", snapshot.status)
    table.add_row("parent", str(snapshot.parent_id) if snapshot.parent_id is not None else "-")
    table.add_row(
        "restored_from",
        str(snapshot.restored_from) if snapshot.restored_from is not None else "-",
    )
    table.add_row("cree", snapshot.created_at)
    table.add_row("commite", snapshot.committed_at or "-")
    table.add_row("racines", ", ".join(snapshot.scope_roots) or "-")
    table.add_row("stats", json.dumps(snapshot.stats, ensure_ascii=False))
    console.print(table)


def _render_entries(entries: list[catalog_mod.CatalogEntry]) -> None:
    table = Table(title=f"Entrees actives ({len(entries)})")
    table.add_column("Taille", justify="right")
    table.add_column("Etat")
    table.add_column("Content")
    table.add_column("Chemin")
    for entry in entries:
        table.add_row(
            str(entry.size),
            entry.verification_state,
            str(entry.content_id) if entry.content_id is not None else "-",
            entry.path,
        )
    console.print(table)


def register(app: typer.Typer) -> None:
    catalog_app = typer.Typer(help="Manage catalog snapshots and content identity.")

    @catalog_app.command("build")
    def build(
        paths: list[str] | None = typer.Argument(None, help="Fichiers/dossiers a scanner."),
        recursive: bool = typer.Option(
            True, "--recursive/--no-recursive", help="Parcourir les sous-dossiers."
        ),
        verify: bool = typer.Option(False, "--verify", help="Forcer le hash complet des fichiers."),
        prune: bool = typer.Option(
            True, "--prune/--no-prune", help="Ignorer les dossiers techniques connus."
        ),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les statistiques JSON."),
    ) -> None:
        """Create a catalog snapshot from one or more roots."""
        roots = _roots(paths)
        if not roots:
            roots = [Path.cwd()]
        try:
            with catalog_mod.Catalog() as catalog:
                stats = catalog.build_snapshot(
                    roots, recursive=recursive, verify=verify, prune=prune
                )
        except catalog_mod.CatalogError as exc:
            console.print(f"[red]Catalogue impossible[/red] : {exc}")
            raise typer.Exit(1) from None
        _render_stats(stats)
        _write_json(json_out, stats.to_dict())

    @catalog_app.command("list")
    def list_snapshots(
        limit: int = typer.Option(catalog_mod.DEFAULT_LIMIT, "--limit", help="Snapshots affiches."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire la liste JSON."),
    ) -> None:
        """List recent snapshots."""
        if limit < 1:
            console.print("[red]--limit doit etre >= 1.[/red]")
            raise typer.Exit(1)
        with catalog_mod.Catalog() as catalog:
            snapshots = catalog.list_snapshots(limit)
        _write_json(json_out, [snapshot.to_dict() for snapshot in snapshots])
        table = Table(title="Snapshots")
        table.add_column("ID", justify="right")
        table.add_column("Parent", justify="right")
        table.add_column("Restored", justify="right")
        table.add_column("Statut")
        table.add_column("Cree")
        table.add_column("Racines")
        for snapshot in snapshots:
            table.add_row(
                str(snapshot.id),
                str(snapshot.parent_id) if snapshot.parent_id is not None else "-",
                str(snapshot.restored_from) if snapshot.restored_from is not None else "-",
                snapshot.status,
                snapshot.created_at,
                ", ".join(snapshot.scope_roots) or "-",
            )
        console.print(table)

    @catalog_app.command("show")
    def show(
        snapshot_id: int | None = typer.Argument(None, help="Snapshot (defaut: courant)."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le snapshot JSON."),
    ) -> None:
        """Show a snapshot."""
        with catalog_mod.Catalog() as catalog:
            snapshot = (
                catalog.current_snapshot()
                if snapshot_id is None
                else catalog.get_snapshot(snapshot_id)
            )
        if snapshot is None:
            console.print("[red]Snapshot introuvable.[/red]")
            raise typer.Exit(1)
        _write_json(json_out, snapshot.to_dict())
        _render_snapshot(snapshot)

    @catalog_app.command("current")
    def current(
        limit: int = typer.Option(100, "--limit", help="Entrees affichees (0 = toutes)."),
        root: str | None = typer.Option(None, "--root", help="Limiter a une racine."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les entrees JSON."),
    ) -> None:
        """Show active catalog entries."""
        if limit < 0:
            console.print("[red]--limit doit etre >= 0.[/red]")
            raise typer.Exit(1)
        with catalog_mod.Catalog() as catalog:
            entries = catalog.current_entries(
                limit=None if limit == 0 else limit,
                roots=[root] if root else None,
            )
        _write_json(json_out, [entry.to_dict() for entry in entries])
        _render_entries(entries)

    @catalog_app.command("diff")
    def diff(
        left: int = typer.Argument(..., help="Snapshot de reference."),
        right: int | None = typer.Argument(None, help="Snapshot compare (defaut: courant)."),
        limit: int = typer.Option(50, "--limit", help="Entrees affichees par categorie."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire le diff JSON."),
    ) -> None:
        """Compare two snapshots."""
        if limit < 0:
            console.print("[red]--limit doit etre >= 0.[/red]")
            raise typer.Exit(1)
        with catalog_mod.Catalog() as catalog:
            try:
                result = catalog.diff(left, right, limit=limit)
            except catalog_mod.CatalogError as exc:
                console.print(f"[red]Diff impossible[/red] : {exc}")
                raise typer.Exit(1) from None
        _write_json(json_out, result.to_dict())
        console.print(
            f"[bold]Diff {result.left} -> {result.right}[/bold] : "
            f"{result.added_count} ajoute(s), {result.removed_count} supprime(s), "
            f"{result.changed_count} modifie(s)"
        )
        for entry in result.added:
            console.print(f"  [green]+[/green] {entry.path}")
        for entry in result.removed:
            console.print(f"  [red]-[/red] {entry.path}")
        for change in result.changed:
            console.print(f"  [yellow]~[/yellow] {change.after.path}")

    @catalog_app.command("revert")
    def revert(
        snapshot_id: int = typer.Argument(..., help="Snapshot a restaurer."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les statistiques JSON."),
    ) -> None:
        """Restore a catalog view as a new snapshot; files are never touched."""
        try:
            with catalog_mod.Catalog() as catalog:
                stats = catalog.revert(snapshot_id)
        except catalog_mod.CatalogConflict as exc:
            console.print(f"[red]Conflit[/red] : {exc}")
            raise typer.Exit(1) from None
        except catalog_mod.CatalogError as exc:
            console.print(f"[red]Revert impossible[/red] : {exc}")
            raise typer.Exit(1) from None
        _render_stats(stats)
        console.print("[green]Fichiers non modifies.[/green]")
        _write_json(json_out, stats.to_dict())

    @catalog_app.command("hash")
    def hash_entries(
        paths: list[str] | None = typer.Argument(None, help="Fichiers/dossiers a hasher."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les statistiques JSON."),
    ) -> None:
        """Compute full content hashes and update content identity."""
        roots = expand_roots(paths) if paths else None
        try:
            with catalog_mod.Catalog() as catalog:
                stats = catalog.hash_entries(roots, verify=True)
        except catalog_mod.CatalogError as exc:
            console.print(f"[red]Hash impossible[/red] : {exc}")
            raise typer.Exit(1) from None
        _render_stats(stats)
        _write_json(json_out, stats.to_dict())

    @catalog_app.command("verify")
    def verify(
        paths: list[str] | None = typer.Argument(None, help="Fichiers/dossiers a verifier."),
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les statistiques JSON."),
    ) -> None:
        """Force full hashes and mark entries verified."""
        hash_entries(paths, json_out)

    @catalog_app.command("gc")
    def gc(
        json_out: Path | None = typer.Option(None, "--json", help="Ecrire les statistiques JSON."),
    ) -> None:
        """Remove abandoned snapshots and unreferenced content rows."""
        with catalog_mod.Catalog() as catalog:
            stats = catalog.gc()
        console.print(
            f"[green]GC catalogue[/green] : {stats.aborted_snapshots} snapshot(s) abandonne(s), "
            f"{stats.unreferenced_contents} contenu(s) non reference(s)."
        )
        _write_json(json_out, stats.to_dict())

    app.add_typer(catalog_app, name="catalog")
