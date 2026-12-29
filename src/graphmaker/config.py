"""Configuration and path helpers for GraphMaker."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        ".vs",
        ".vscode",
        ".idea",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
        "bower_components",
        "dist",
        "build",
        "out",
        "target",
        "bin",
        "obj",
        "Debug",
        "Release",
        "x64",
        "x86",
        "Win32",
        "ipch",
        ".graphmaker",
        "GeneratedFiles",
        "CMakeFiles",
        ".cache",
        "coverage",
        ".next",
        ".nuxt",
        "vendor",
    }
)

DEFAULT_IGNORE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".lib",
        ".a",
        ".o",
        ".obj",
        ".pdb",
        ".ilk",
        ".pch",
        ".idb",
        ".exp",
        ".ncb",
        ".suo",
        ".user",
        ".sdf",
        ".opensdf",
        ".db",
        ".db-wal",
        ".db-shm",
        ".sqlite",
        ".sqlite3",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".ico",
        ".webp",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".7z",
        ".rar",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".mp3",
        ".mp4",
        ".wav",
        ".avi",
        ".mov",
        ".qm",
        ".pyc",
        ".pyo",
        ".class",
        ".jar",
        ".war",
        ".wasm",
        ".min.js",
        ".min.css",
        ".map",
        ".lock",
    }
)

EXTENSION_TO_LANGUAGE: dict[str, str] = {
    # C / C++
    ".c": "c",
    ".h": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
    ".inl": "cpp",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".ipp": "cpp",
    # Qt
    ".ui": "qt_ui",
    ".qrc": "qt_qrc",
    # Visual Studio / .NET project files
    ".sln": "vs_sln",
    ".vcxproj": "vs_vcxproj",
    ".props": "vs_props",
    ".csproj": "vs_csproj",
    # Python
    ".py": "python",
    ".pyi": "python",
    # JavaScript / TypeScript
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    # C#
    ".cs": "csharp",
    # Go
    ".go": "go",
    # Rust
    ".rs": "rust",
    # Java
    ".java": "java",
}


def default_data_dir() -> Path:
    """Resolve persistent GraphMaker data directory from env or user home."""
    env_dir = os.environ.get("GRAPHMAKER_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".graphmaker").resolve()


@dataclass(slots=True)
class GraphMakerConfig:
    """Runtime configuration for GraphMaker."""

    data_dir: Path = field(default_factory=default_data_dir)
    max_file_size_bytes: int = 2 * 1024 * 1024  # 2 MiB per source file
    ignore_dirs: frozenset[str] = DEFAULT_IGNORE_DIRS
    ignore_extensions: frozenset[str] = DEFAULT_IGNORE_EXTENSIONS
    lsp_idle_timeout_seconds: int = 600

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir).expanduser().resolve()

    @property
    def db_path(self) -> Path:
        return self.data_dir / "graphmaker.db"

    @property
    def repos_cache_dir(self) -> Path:
        return self.data_dir / "repos_cache"

    @property
    def compdb_dir(self) -> Path:
        return self.data_dir / "compdb"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.repos_cache_dir.mkdir(parents=True, exist_ok=True)
        self.compdb_dir.mkdir(parents=True, exist_ok=True)
