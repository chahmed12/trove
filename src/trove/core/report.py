"""Self-contained HTML report for a local scan and the local AI state.

The report is a single static file: inline CSS, no scripts, no external fonts or
tracking. Every user-controlled string is HTML-escaped so arbitrary filenames
cannot inject markup.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from datetime import datetime, timezone

from trove.core.environment import EnvironmentReport
from trove.core.index import IndexInfo
from trove.core.scanner import ScanResult
from trove.core.state import Action

CSS = """
:root {
  --paper: #f7f2e7;
  --card: #fffdf8;
  --ink: #211d18;
  --muted: #6f675b;
  --line: #e4dccb;
  --gold: #b88424;
  --ember: #b4532a;
  --green: #2f6b4f;
  --red: #a33a32;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background:
    radial-gradient(1200px 500px at 10% -10%, #fff6d9 0%, transparent 55%),
    radial-gradient(900px 400px at 100% 0%, #f6e2cf 0%, transparent 50%),
    var(--paper);
  color: var(--ink);
  font-family: "Segoe UI", "Inter", system-ui, -apple-system, sans-serif;
  line-height: 1.55;
}
.wrap { max-width: 1120px; margin: 0 auto; padding: 42px 22px 64px; }
.hero {
  border: 1px solid var(--line);
  background: linear-gradient(135deg, #fffdf7 0%, #fbf1dc 100%);
  border-radius: 22px;
  padding: 30px 32px;
  box-shadow: 0 18px 50px rgba(70, 50, 10, .08);
}
.eyebrow {
  color: var(--gold);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: .18em;
  text-transform: uppercase;
}
h1 { margin: 8px 0 4px; font-size: clamp(30px, 5vw, 48px); line-height: 1.05; }
.hero p { margin: 8px 0 0; color: var(--muted); }
.meta { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 18px; }
.chip {
  border: 1px solid var(--line);
  background: rgba(255,255,255,.65);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 12px;
  color: var(--muted);
}
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 12px;
  margin: 22px 0 8px;
}
.card {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 16px;
  padding: 16px 18px;
}
.card .label {
  color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .09em;
}
.card .value { font-size: 26px; font-weight: 700; margin-top: 2px; }
.card .sub { color: var(--muted); font-size: 12px; }
section {
  background: var(--card);
  border: 1px solid var(--line);
  border-radius: 18px;
  padding: 22px 24px;
  margin-top: 16px;
}
h2 { margin: 0 0 14px; font-size: 18px; }
h3 {
  margin: 18px 0 8px; font-size: 14px; color: var(--muted);
  text-transform: uppercase; letter-spacing: .08em;
}
.grid2 {
  display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 18px;
}
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th {
  text-align: left; color: var(--muted); font-size: 11px;
  text-transform: uppercase; letter-spacing: .08em;
}
th, td { padding: 7px 8px; border-bottom: 1px solid var(--line); vertical-align: top; }
td.num, th.num { text-align: right; white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
.bar {
  background: #eee6d4; border-radius: 999px; height: 7px; min-width: 80px; overflow: hidden;
}
.bar span {
  display: block; height: 100%;
  background: linear-gradient(90deg, var(--gold), var(--ember));
}
.mono {
  font-family: "Cascadia Mono", "SFMono-Regular", Consolas, monospace;
  font-size: 12px; word-break: break-all;
}
.list { list-style: none; margin: 0; padding: 0; }
.list li {
  display: flex; justify-content: space-between; gap: 14px; padding: 7px 0;
  border-bottom: 1px solid var(--line);
}
.list li:last-child { border-bottom: 0; }
.list .size { white-space: nowrap; color: var(--muted); }
.tool {
  display: inline-flex; gap: 6px; align-items: center; margin: 0 8px 8px 0;
  padding: 4px 10px; border-radius: 999px; border: 1px solid var(--line);
  font-size: 12px;
}
.ok { color: var(--green); }
.no { color: var(--red); }
.muted { color: var(--muted); }
footer { margin-top: 26px; color: var(--muted); font-size: 12px; text-align: center; }
@media (max-width: 620px) {
  .wrap { padding: 22px 14px 40px; }
  .hero, section { padding: 18px; }
  .cards { grid-template-columns: repeat(2, 1fr); }
}
"""


def human_size(num: int) -> str:
    value = float(num)
    for unit in ("B", "Ko", "Mo", "Go", "To"):
        if value < 1024 or unit == "To":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{num} B"


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _bar(size: int, largest: int) -> str:
    width = 0 if largest <= 0 else max(2, round(size / largest * 100))
    return f'<div class="bar"><span style="width: {width}%"></span></div>'


def _stat_cards(scan: ScanResult, environment: EnvironmentReport | None) -> str:
    cards = [
        ("Fichiers", f"{scan.total_files:,}".replace(",", " "), f"{scan.total_dirs} dossiers"),
        ("Taille", human_size(scan.total_size), "inventaire local"),
        ("Gros fichiers", str(len(scan.big_files)), "seuil du rapport"),
        ("Erreurs", str(scan.errors), "lecture best-effort"),
    ]
    if environment and environment.disks:
        free = sum(disk.free_gb for disk in environment.disks)
        cards.append(("Espace libre", f"{free:.0f} Go", "disques detectes"))
    if environment:
        cards.append(("RAM", f"{environment.memory.total_gb:.0f} Go", "memoire totale"))
    return "".join(
        f'<div class="card"><div class="label">{_esc(label)}</div>'
        f'<div class="value">{_esc(value)}</div><div class="sub">{_esc(sub)}</div></div>'
        for label, value, sub in cards
    )


def _categories(scan: ScanResult) -> str:
    if not scan.by_category:
        return ""
    largest = max(stat.size for stat in scan.by_category.values())
    rows = "".join(
        f"<tr><td>{_esc(name)}</td><td class='num'>{stat.count}</td>"
        f"<td class='num'>{human_size(stat.size)}</td><td>{_bar(stat.size, largest)}</td></tr>"
        for name, stat in scan.by_category.items()
    )
    return (
        "<section><h2>Par categorie</h2><table><thead><tr><th>Categorie</th>"
        "<th class='num'>Fichiers</th><th class='num'>Taille</th><th>Part</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></section>"
    )


def _extensions(scan: ScanResult) -> str:
    items = list(scan.by_extension.items())[:15]
    if not items:
        return ""
    largest = max(stat.size for _, stat in items)
    rows = "".join(
        f"<tr><td class='mono'>{_esc(extension)}</td><td class='num'>{stat.count}</td>"
        f"<td class='num'>{human_size(stat.size)}</td><td>{_bar(stat.size, largest)}</td></tr>"
        for extension, stat in items
    )
    return (
        "<section><h2>Top extensions</h2><table><thead><tr><th>Extension</th>"
        "<th class='num'>Fichiers</th><th class='num'>Taille</th><th>Part</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></section>"
    )


def _big_files(scan: ScanResult) -> str:
    if not scan.big_files:
        return ""
    items = "".join(
        f"<li><span class='mono'>{_esc(entry.path)}</span>"
        f"<span class='size'>{human_size(entry.size)}</span></li>"
        for entry in scan.big_files[:50]
    )
    return f"<section><h2>Gros fichiers</h2><ul class='list'>{items}</ul></section>"


def _special_dirs(scan: ScanResult) -> str:
    if not scan.special_dirs:
        return ""
    items = "".join(
        f"<li><span class='mono'>{_esc(entry.path)}</span>"
        f"<span class='size'>{human_size(entry.size)} · {entry.files} fichiers</span></li>"
        for entry in scan.special_dirs[:30]
    )
    return (
        "<section><h2>Dossiers techniques</h2>"
        f"<p class='muted'>Caches et dossiers regenerables detectes pendant le scan.</p>"
        f"<ul class='list'>{items}</ul></section>"
    )


def _environment_section(environment: EnvironmentReport | None, profile: str) -> str:
    if environment is None and not profile:
        return ""
    parts = ["<section><h2>Machine et outils</h2>"]
    if environment is not None:
        gpu = (
            ", ".join(
                f"{gpu.name}" + (f" ({gpu.vram_gb:.0f} Go)" if gpu.vram_gb else "")
                for gpu in environment.gpus
            )
            or "aucun detecte"
        )
        parts.append(
            "<table><tbody>"
            f"<tr><th>Systeme</th><td>{_esc(environment.os_name)} {_esc(environment.os_version)} "
            f"({_esc(environment.arch)})</td></tr>"
            f"<tr><th>Python</th><td>{_esc(environment.python)}</td></tr>"
            f"<tr><th>CPU</th><td>{_esc(environment.cpu.model)}</td></tr>"
            f"<tr><th>RAM</th><td>{environment.memory.total_gb:.1f} Go</td></tr>"
            f"<tr><th>GPU</th><td>{_esc(gpu)}</td></tr>"
            f"<tr><th>Profil</th><td>{_esc(profile or 'non configure')}</td></tr>"
            "</tbody></table>"
        )
        tools = "".join(
            f"<span class='tool {'ok' if tool.found else 'no'}'>"
            f"{'●' if tool.found else '○'} {_esc(tool.name)}</span>"
            for tool in environment.tools
        )
        parts.append(f"<h3>Outils</h3><div>{tools}</div>")
        if environment.disks:
            disks = "".join(
                f"<li><span class='mono'>{_esc(disk.mount)}</span>"
                f"<span class='size'>{disk.free_gb:.0f} Go libres / "
                f"{disk.total_gb:.0f} Go</span></li>"
                for disk in environment.disks[:8]
            )
            parts.append(f"<h3>Disques</h3><ul class='list'>{disks}</ul>")
    elif profile:
        parts.append(f"<p>Profil : <strong>{_esc(profile)}</strong></p>")
    parts.append("</section>")
    return "".join(parts)


def _index_section(index: IndexInfo | None) -> str:
    if index is None:
        return ""
    if index.exists:
        body = (
            "<table><tbody>"
            f"<tr><th>Documents</th><td>{index.documents}</td></tr>"
            f"<tr><th>Blocs</th><td>{index.chunks}</td></tr>"
            f"<tr><th>Modele</th><td class='mono'>{_esc(index.model)}</td></tr>"
            f"<tr><th>Construit</th><td>{_esc(index.built_at)}</td></tr>"
            "</tbody></table>"
        )
    else:
        body = (
            "<p class='muted'>Aucun index local. Lancez "
            "<span class='mono'>trove index &lt;dossier&gt;</span> "
            "pour activer les reponses avec citations.</p>"
        )
    return f"<section><h2>Assistant local (RAG)</h2>{body}</section>"


def _history(history: Sequence[Action]) -> str:
    if not history:
        return ""
    rows = "".join(
        f"<tr><td>{_esc(action.ts)}</td><td>{_esc(action.action)}</td>"
        f"<td>{_esc(action.category or '-')}</td><td class='num'>{human_size(action.size)}</td>"
        f"<td class='mono'>{_esc(action.path)}</td></tr>"
        for action in list(history)[:12]
    )
    return (
        "<section><h2>Activite recente</h2><table><thead><tr><th>Date</th>"
        "<th>Action</th><th>Categorie</th><th class='num'>Taille</th><th>Chemin</th>"
        f"</tr></thead><tbody>{rows}</tbody></table></section>"
    )


def render_html(
    scan: ScanResult,
    *,
    version: str,
    environment: EnvironmentReport | None = None,
    index: IndexInfo | None = None,
    history: Sequence[Action] = (),
    profile: str = "",
    generated: str | None = None,
) -> str:
    """Render a complete standalone HTML report as a string."""
    created = generated or datetime.now(timezone.utc).isoformat(timespec="seconds")
    roots = "".join(f"<span class='chip mono'>{_esc(root)}</span>" for root in scan.roots)
    parts = [
        "<!doctype html>",
        "<html lang='fr'>",
        "<head>",
        "<meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>trove - rapport local</title>",
        f"<style>{CSS}</style>",
        "</head>",
        "<body>",
        "<div class='wrap'>",
        "<header class='hero'>",
        "<div class='eyebrow'>trove · rapport local</div>",
        "<h1>Votre disque, en clair.</h1>",
        f"<p>Genere le {_esc(created)} · trove v{_esc(version)} · "
        "aucune donnee envoyee sur le reseau.</p>",
        f"<div class='meta'>{roots}</div>",
        "</header>",
        f"<div class='cards'>{_stat_cards(scan, environment)}</div>",
        "<div class='grid2'>",
        _categories(scan),
        _extensions(scan),
        "</div>",
        _big_files(scan),
        _special_dirs(scan),
        "<div class='grid2'>",
        _environment_section(environment, profile),
        _index_section(index),
        "</div>",
        _history(history),
        "<footer>trove ne supprime rien sans validation, deplace via un manifeste "
        "réversible et journalise chaque action. Rapport autonome, sans script.</footer>",
        "</div>",
        "</body>",
        "</html>",
    ]
    return "\n".join(parts) + "\n"
