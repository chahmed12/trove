"""File category mapping shared by scan, classify and clean."""

from __future__ import annotations

from pathlib import Path

CATEGORY_EXTS: dict[str, set[str]] = {
    "video": {
        ".mp4",
        ".mkv",
        ".mov",
        ".avi",
        ".wmv",
        ".webm",
        ".flv",
        ".m4v",
        ".ts",
        ".mpg",
        ".mpeg",
    },
    "audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aac", ".wma", ".opus"},
    "image": {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
        ".svg",
        ".heic",
        ".ico",
    },
    "pdf": {".pdf"},
    "document": {
        ".doc",
        ".docx",
        ".odt",
        ".rtf",
        ".txt",
        ".md",
        ".tex",
        ".ppt",
        ".pptx",
        ".xls",
        ".xlsx",
        ".csv",
        ".epub",
        ".pages",
        ".key",
    },
    "archive": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".tgz", ".iso", ".cab"},
    "installer": {".exe", ".msi", ".deb", ".rpm", ".dmg", ".pkg", ".appimage", ".apk"},
    "code": {
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".html",
        ".css",
        ".scss",
        ".json",
        ".xml",
        ".yml",
        ".yaml",
        ".toml",
        ".sh",
        ".bat",
        ".ps1",
        ".ipynb",
        ".sql",
        ".r",
        ".kt",
        ".swift",
    },
    "data": {
        ".npy",
        ".npz",
        ".parquet",
        ".pkl",
        ".pickle",
        ".h5",
        ".hdf5",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".dbf",
        ".mdx",
        ".accdb",
        ".accdt",
        ".mdb",
        ".feather",
        ".arrow",
    },
}

EXT_TO_CATEGORY: dict[str, str] = {
    ext: category for category, exts in CATEGORY_EXTS.items() for ext in exts
}

CATEGORIES = [*CATEGORY_EXTS, "other"]
OTHER = "other"


def category_for_suffix(suffix: str) -> str:
    return EXT_TO_CATEGORY.get(suffix.lower(), OTHER)


def category_for_path(path: str | Path) -> str:
    return category_for_suffix(Path(path).suffix)
