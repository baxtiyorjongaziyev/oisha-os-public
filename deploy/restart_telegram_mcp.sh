#!/usr/bin/env bash
# Wait for client shutdown while upstream can still handle MCP session DELETEs.
set -euo pipefail

clients=(oisha-telegram-mcp-gateway.service)
if [[ "${1:-}" == --remote ]] || systemctl is-active --quiet oisha-telegram-remote-mcp.service; then
    clients+=(oisha-telegram-remote-mcp.service)
fi

restore_clients() {
    sudo systemctl start "${clients[@]}"
}
trap restore_clients EXIT
sudo systemctl stop "${clients[@]}"
sudo systemctl restart telegram-mcp-upstream.service
# Restore explicitly on success so a failed start propagates to the deployment.
trap - EXIT
restore_clients
