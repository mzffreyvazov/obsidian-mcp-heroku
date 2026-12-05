FROM node:22-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    ripgrep \
    ca-certificates \
  && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

RUN npm install -g obsidian-headless \
  && UV_TOOL_BIN_DIR=/usr/local/bin uv tool install obsidian-web-mcp

COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
