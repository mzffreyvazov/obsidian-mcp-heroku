import uvicorn
from mcp.server.fastmcp import FastMCP

from obsidian_mcp.auth import TokenAuthMiddleware
from obsidian_mcp.config import MCP_TOKEN, PORT, SERVER_INSTRUCTIONS
from obsidian_mcp.media.letterboxd import get_letterboxd_metadata
from obsidian_mcp.media.serializd import get_serializd_metadata
from obsidian_mcp.vault.tools import (
    append_note,
    get_backlinks,
    get_vault_skills,
    list_files,
    patch_note_section,
    read_note,
    rename_note,
    search_notes,
    write_note,
)


def create_mcp_server() -> FastMCP:
    try:
        from mcp.server.transport_security import TransportSecuritySettings

        server = FastMCP(
            "Obsidian Vault",
            instructions=SERVER_INSTRUCTIONS,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
    except Exception:
        server = FastMCP("Obsidian Vault", instructions=SERVER_INSTRUCTIONS)

    for tool_fn in (
        get_vault_skills,
        list_files,
        read_note,
        write_note,
        append_note,
        patch_note_section,
        rename_note,
        search_notes,
        get_backlinks,
        get_letterboxd_metadata,
        get_serializd_metadata,
    ):
        server.add_tool(tool_fn)

    return server


def main() -> None:
    mcp = create_mcp_server()
    asgi_app = TokenAuthMiddleware(mcp.streamable_http_app(), MCP_TOKEN)
    uvicorn.run(asgi_app, host="0.0.0.0", port=PORT)