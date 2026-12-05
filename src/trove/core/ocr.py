"""Local OCR for images and PDFs.

Images are read directly by the Tesseract CLI (no Pillow needed); PDF pages are
rendered to temporary PNGs with PyMuPDF when the optional ``ocr`` extra is
installed. Nothing leaves the machine and the source files are never modified:
sidecar ``.txt`` files are written only on request.
"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".tif",
    ".tiff",
    ".bmp",
    ".webp",
    ".pnm",
    ".gif",
}
PDF_EXTENSIONS = {".pdf"}
SUPPORTED_EXTENSIONS = IMAGE_EXTENSIONS | PDF_EXTENSIONS
RECOMMENDED_LANGS = ("ara", "fra", "eng")
DEFAULT_LANGS = list(RECOMMENDED_LANGS)
MISSING_HINT = (
    "Donnees de langue: https://tesseract-ocr.github.io/tessdoc/Data-Files "
    "(traineddata ara, fra, eng)"
)
PSM = "3"

RunFn = Callable[[Sequence[str]], str]


class OcrError(RuntimeError):
    """Raised when Tesseract (or the PDF renderer) cannot process a file."""


def _default_run(cmd: Sequence[str]) -> str:
    try:
        result = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OcrError(str(exc)) from exc
    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise OcrError(message or f"tesseract: code {result.returncode}")
    return result.stdout or ""


def available_languages(run: RunFn | None = None) -> list[str]:
    runner = run or _default_run
    try:
        output = runner(["tesseract", "--list-langs"])
    except OcrError:
        return []
    langs: list[str] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of available") or ":" in line:
            continue
        langs.append(line)
    return sorted(set(langs))


def parse_languages(spec: str | Iterable[str] | None) -> list[str]:
    if spec is None:
        return list(DEFAULT_LANGS)
    if isinstance(spec, str):
        parts = spec.replace("+", ",").split(",")
        parsed = [part.strip() for part in parts if part.strip()]
        return parsed or list(DEFAULT_LANGS)
    return [str(item).strip() for item in spec if str(item).strip()]


def resolve_languages(
    requested: Sequence[str],
    available: Sequence[str],
) -> tuple[list[str], list[str]]:
    installed = set(available)
    chosen: list[str] = []
    missing: list[str] = []
    for lang in requested:
        if lang in installed:
            if lang not in chosen:
                chosen.append(lang)
        elif lang not in missing:
            missing.append(lang)
    return chosen, missing


def ocr_image(path: str | Path, langs: Sequence[str], run: RunFn | None = None) -> str:
    if not langs:
        raise OcrError("aucune langue OCR disponible")
    runner = run or _default_run
    cmd = [
        "tesseract",
        str(path),
        "stdout",
        "-l",
        "+".join(langs),
        "--psm",
        PSM,
    ]
    return runner(cmd).strip()


def ocr_pdf(
    path: str | Path,
    langs: Sequence[str],
    run: RunFn | None = None,
    dpi: int = 200,
) -> tuple[str, int]:
    try:
        import fitz
    except ImportError as exc:  # pragma: no cover - optional extra
        raise OcrError("PDF: installez l'extra OCR (uv sync --extra ocr)") from exc

    pages: list[str] = []
    with tempfile.TemporaryDirectory(prefix="trove-ocr-") as tmp:
        document = fitz.open(str(path))
        try:
            for index, page in enumerate(document, start=1):
                pixmap = page.get_pixmap(dpi=dpi)
                image = Path(tmp) / f"page-{index:04d}.png"
                pixmap.save(str(image))
                try:
                    text = ocr_image(image, langs, run)
                except OcrError as exc:
                    text = f"[erreur OCR: {exc}]"
                pages.append(f"--- page {index} ---\n{text}")
        finally:
            document.close()
    return "\n\n".join(pages), len(pages)


@dataclass
class OcrResult:
    path: str
    ok: bool
    text: str = ""
    pages: int = 0
    langs: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def chars(self) -> int:
        return len(self.text)

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "ok": self.ok,
            "pages": self.pages,
            "chars": self.chars,
            "langs": self.langs,
            "text": self.text,
            "error": self.error,
        }


def ocr_file(
    path: str | Path,
    langs: Sequence[str],
    run: RunFn | None = None,
) -> OcrResult:
    target = Path(path)
    suffix = target.suffix.lower()
    try:
        if suffix in PDF_EXTENSIONS:
            text, pages = ocr_pdf(target, langs, run)
        elif suffix in IMAGE_EXTENSIONS:
            text, pages = ocr_image(target, langs, run), 1
        else:
            return OcrResult(
                path=str(target),
                ok=False,
                langs=list(langs),
                error="format non supporte",
            )
    except OcrError as exc:
        return OcrResult(path=str(target), ok=False, langs=list(langs), error=str(exc))
    return OcrResult(path=str(target), ok=True, text=text, pages=pages, langs=list(langs))


def ocr_paths(
    targets: Sequence[str | Path],
    langs: Sequence[str],
    run: RunFn | None = None,
) -> list[OcrResult]:
    return [ocr_file(path, langs, run) for path in targets]


def collect_targets(paths: Sequence[str | Path], recursive: bool = True) -> list[Path]:
    targets: list[Path] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        if key in seen or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            return
        seen.add(key)
        targets.append(path)

    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_file():
            add(path)
        elif path.is_dir():
            iterator = path.rglob("*") if recursive else path.glob("*")
            for child in iterator:
                if child.is_file():
                    add(child)
    return sorted(targets)


def output_path_for(source: str | Path, out_dir: str | Path | None = None) -> Path:
    target = Path(source)
    name = target.name + ".txt"
    if out_dir is not None:
        return Path(out_dir) / name
    return target.with_name(name)


def write_result(
    result: OcrResult,
    out_dir: str | Path | None = None,
    overwrite: bool = False,
) -> tuple[Path | None, str | None]:
    if not result.ok:
        return None, "aucun texte"
    target = output_path_for(result.path, out_dir)
    if target.exists() and not overwrite:
        return None, "existe deja"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(result.text + ("\n" if result.text else ""), encoding="utf-8")
    return target, None
