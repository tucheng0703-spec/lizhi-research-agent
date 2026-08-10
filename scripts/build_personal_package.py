from __future__ import annotations

import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
STAGING = DIST / "lizhi-personal-evaluation"
ARCHIVE = DIST / "lizhi-personal-evaluation.zip"

ROOT_FILES = (
    ".env.example",
    "pyproject.toml",
    "requirements.txt",
    "setup-portable.cmd",
    "start-personal-evaluation.cmd",
)
SOURCE_DIRECTORIES = ("backend", "frontend")


def safe_remove(path: Path) -> None:
    resolved = path.resolve()
    if resolved.parent != DIST.resolve():
        raise RuntimeError(f"Refusing to remove unexpected path: {resolved}")
    if resolved.exists():
        shutil.rmtree(resolved)


def ignored(_directory: str, names: list[str]) -> set[str]:
    return {
        name
        for name in names
        if name in {"__pycache__", ".pytest_cache"}
        or name.endswith((".pyc", ".pyo"))
    }


def main() -> None:
    DIST.mkdir(parents=True, exist_ok=True)
    safe_remove(STAGING)
    if ARCHIVE.exists():
        ARCHIVE.unlink()
    STAGING.mkdir()

    for filename in ROOT_FILES:
        shutil.copy2(ROOT / filename, STAGING / filename)
    for directory in SOURCE_DIRECTORIES:
        shutil.copytree(
            ROOT / directory,
            STAGING / directory,
            ignore=ignored,
        )

    documentation = STAGING / "使用说明"
    documentation.mkdir()
    shutil.copy2(
        ROOT / "docs" / "他人独立本地文献评测说明.md",
        documentation / "开始使用.md",
    )
    for directory in (
        "data",
        "data/raw",
        "data/parsed",
        "data/indexes",
        "data/downloads",
        "logs",
    ):
        (STAGING / directory).mkdir(parents=True, exist_ok=True)

    shutil.make_archive(
        str(ARCHIVE.with_suffix("")),
        "zip",
        root_dir=DIST,
        base_dir=STAGING.name,
    )
    print(f"Created: {ARCHIVE}")
    print("Excluded: .env, API keys, databases, documents, logs, .venv")


if __name__ == "__main__":
    main()
