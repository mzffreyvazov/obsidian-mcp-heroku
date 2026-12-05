import os
import tempfile
from pathlib import Path
import uvicorn
from mcp.server.fastmcp import FastMCP

VAULT_PATH = Path(os.environ.get("VAULT_PATH", "/tmp/vault")).resolve()
MCP_TOKEN = os.environ.get("VAULT_MCP_TOKEN", "").strip()
IGNORED_DIRS = {".obsidian", ".git", ".trash"}
SKILL_DIRS = [".github/skills", "skills", "_skills"]

SERVER_INSTRUCTIONS = (
    "You are connected to the user's personal Obsidian vault. "
    "MANDATORY WORKFLOW: Whenever the user asks to add, create, update, or organize notes "
    "(such as movies, people, or full notes), you MUST call `get_vault_skills` first before "
    "calling `write_note` or `append_note`. Follow the matching skill's exact folder path, "
    "filename format, and YAML frontmatter template."
)

try:
    from mcp.server.transport_security import TransportSecuritySettings
    mcp = FastMCP(
        "Obsidian Vault",
        instructions=SERVER_INSTRUCTIONS,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
except Exception:
    mcp = FastMCP("Obsidian Vault", instructions=SERVER_INSTRUCTIONS)


def _safe_path(rel_path: str) -> Path:
    cleaned = rel_path.strip().lstrip("/")
    target = (VAULT_PATH / cleaned).resolve()
    if target != VAULT_PATH and VAULT_PATH not in target.parents:
        raise ValueError("Access outside the vault directory is not allowed.")
    if ".obsidian" in target.relative_to(VAULT_PATH).parts:
        raise ValueError("Modifying .obsidian configuration files is blocked.")
    return target


@mcp.tool()
def get_vault_skills() -> dict:
    """Fetch all available vault skills and their full instructions/templates.
    ALWAYS call this tool first before creating or modifying any note in the vault.
    """
    found_skills = []
    seen_names = set()

    for rel_dir in SKILL_DIRS:
        base = VAULT_PATH / rel_dir
        if not base.is_dir():
            continue
        for skill_file in sorted(base.rglob("*.md")):
            skill_name = skill_file.parent.name if skill_file.name.lower() == "skill.md" else skill_file.stem
            if skill_name in seen_names:
                continue
            seen_names.add(skill_name)
            found_skills.append({
                "skill": skill_name,
                "path": skill_file.relative_to(VAULT_PATH).as_posix(),
                "instructions": skill_file.read_text(encoding="utf-8"),
            })

    if not found_skills:
        return {
            "skills": [],
            "note": (
                "No skill files were found in .github/skills or skills/. "
                "Note that Official Obsidian Sync skips dot-folders like .github, "
                "so mirror your skills into a visible 'skills/' folder in your vault."
            ),
        }

    return {"skills": found_skills}


@mcp.tool()
def list_files(folder: str = "") -> list[str]:
    """List Markdown files in the vault or inside a specific subfolder."""
    base = _safe_path(folder) if folder.strip() else VAULT_PATH
    if not base.exists():
        return []
    results = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
        for f in sorted(files):
            if f.endswith(".md"):
                full = Path(root) / f
                results.append(full.relative_to(VAULT_PATH).as_posix())
    return sorted(results)


@mcp.tool()
def read_note(path: str) -> str:
    """Read the full content of a Markdown note by its relative path in the vault."""
    target = _safe_path(path)
    if not target.is_file():
        raise FileNotFoundError(f"Note not found: {path}")
    return target.read_text(encoding="utf-8")


@mcp.tool()
def write_note(path: str, content: str, overwrite: bool = True) -> str:
    """Atomically create or update a Markdown note in the vault.
    IMPORTANT: Call `get_vault_skills` first to ensure the folder path, filename, and YAML template match the user's skills.
    """
    if not path.endswith(".md"):
        path = f"{path}.md"
    target = _safe_path(path)
    if target.exists() and not overwrite:
        raise FileExistsError(f"Note already exists and overwrite=False: {path}")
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
    return f"Saved: {target.relative_to(VAULT_PATH).as_posix()}"


@mcp.tool()
def append_note(path: str, content: str) -> str:
    """Atomically append text to an existing note (or create it if missing).
    IMPORTANT: Call `get_vault_skills` first if formatting rules apply.
    """
    if not path.endswith(".md"):
        path = f"{path}.md"
    target = _safe_path(path)
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    sep = "\n" if existing and not existing.endswith("\n") else ""
    return write_note(path, f"{existing}{sep}{content}", overwrite=True)


@mcp.tool()
def search_notes(query: str, folder: str = "") -> list[dict]:
    """Search note filenames and contents (case-insensitive) across the vault or a subfolder."""
    q = query.strip().lower()
    if not q:
        return []
    base = _safe_path(folder) if folder.strip() else VAULT_PATH
    if not base.exists():
        return []
    matches = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".tmp_")]
        for f in sorted(files):
            if not f.endswith(".md"):
                continue
            full = Path(root) / f
            rel = full.relative_to(VAULT_PATH).as_posix()
            text = full.read_text(encoding="utf-8", errors="ignore")
            if q in rel.lower() or q in text.lower():
                snippet = next((line.strip() for line in text.splitlines() if q in line.lower()), "")
                matches.append({"path": rel, "snippet": snippet[:200]})
                if len(matches) >= 25:
                    return matches
    return matches


class TokenAuthMiddleware:
    def __init__(self, app, token: str):
        self.app = app
        self.token = token
        self.prefix = f"/mcp/{token}"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.token:
            path = scope.get("path", "")
            auth = ""
            for k, v in scope.get("headers", []):
                if k.lower() == b"authorization":
                    auth = v.decode("latin-1")
                    break
            if path == self.prefix or path.startswith(self.prefix + "/"):
                new_path = "/mcp" + path[len(self.prefix):]
                scope = dict(scope, path=new_path, raw_path=new_path.encode("utf-8"))
            elif auth == f"Bearer {self.token}":
                pass
            else:
                body = b'{"error":"Unauthorized"}'
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8420))
    asgi_app = TokenAuthMiddleware(mcp.streamable_http_app(), MCP_TOKEN)
    uvicorn.run(asgi_app, host="0.0.0.0", port=port)
