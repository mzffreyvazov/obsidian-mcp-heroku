#!/usr/bin/env bash
set -euo pipefail

export VAULT_PATH="/tmp/vault"
mkdir -p "$VAULT_PATH" ~/.config/obsidian-headless ~/.obsidian-headless

printf "%s" "$OBSIDIAN_AUTH_TOKEN" > ~/.config/obsidian-headless/auth_token
printf "%s" "$OBSIDIAN_AUTH_TOKEN" > ~/.obsidian-headless/auth_token

SETUP_ARGS=(--vault "$OBSIDIAN_VAULT_NAME" --path "$VAULT_PATH" --device-name "heroku-mcp-agent")
if [ -n "${OBSIDIAN_E2EE_PASSWORD:-}" ]; then
  SETUP_ARGS+=(--password "$OBSIDIAN_E2EE_PASSWORD")
fi
ob sync-setup "${SETUP_ARGS[@]}"

ob sync-config --path "$VAULT_PATH" --configs "" --conflict-strategy merge
ob sync --path "$VAULT_PATH"

(
  ob sync --path "$VAULT_PATH" --continuous
  echo "ob sync exited unexpectedly; terminating container for Heroku restart" >&2
  kill -TERM $$
) &

exec python3 /usr/local/bin/server.py
