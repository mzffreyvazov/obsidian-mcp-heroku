import os
import tempfile
from collections.abc import Iterator
from pathlib import Path

from obsidian_mcp.config import IGNORED_DIRS, VAULT_PATH


def safe_path(rel_path: str) -> Path:
    cleaned = rel_path.strip().lstrip("/")
    target = (VAULT_PATH / cleaned).resolve()
    if target != VAULT_PATH and VAULT_PATH not in target.parents:
        raise ValueError("Access outside the vault directory is not allowed.")
    if ".obsidian" in target.relative_to(VAULT_PATH).parts:
        raise ValueError("Modifying .obsidian configuration files is blocked.")
    return target


def atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp_", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.remove(tmp_name)
        raise


def iter_markdown_files(base: Path | None = None) -> Iterator[Path]:
    root_dir = base or VAULT_PATH
    if not root_dir.exists():
        return
    for root, dirs, files in os.walk(root_dir):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_"))
        for f in sorted(files):
            if f.endswith(".md"):
                yield Path(root) / f