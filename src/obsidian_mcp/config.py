import os
from pathlib import Path

VAULT_PATH = Path(os.environ.get("VAULT_PATH", "/tmp/vault")).resolve()
MCP_TOKEN = os.environ.get("VAULT_MCP_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", 8420))

IGNORED_DIRS = {".obsidian", ".git", ".trash"}
SKILL_DIRS = ["skills", ".github/skills", "_skills"]

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

SERVER_INSTRUCTIONS = (
    "You are connected to the user's personal Obsidian vault. "
    "MANDATORY WORKFLOW: Whenever the user asks to add, create, update, or organize notes "
    "(such as movies, TV series, people, or full notes), you MUST call `get_vault_skills` first before "
    "calling `write_note` or `append_note`. Follow `OBSIDIAN.md` and the matching skill's exact "
    "folder path, filename format, and YAML frontmatter template. "
    "When creating or updating a movie note, ALWAYS call `get_letterboxd_metadata` with the film's "
    "Letterboxd slug or URL to obtain the exact JSON-LD `cover` URL and page metadata. "
    "When creating or updating a TV series note, ALWAYS call `get_serializd_metadata` with the "
    "canonical Serializd show URL (https://www.serializd.com/show/<slug>-<id>) to obtain normalized show metadata."
)