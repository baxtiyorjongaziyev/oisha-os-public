#!/bin/sh
set -e

# Oisha-OS entrypoint — local SQLite primary (Hetzner VPS / persistent volume)

echo "Oisha-OS: boot sequence starting..."

if [ -n "$OISHA_SHARED_SQLITE_PATH" ] || [ -f /etc/oisha/primary-sqlite.path ]; then
    echo "[persistence] Local primary SQLite detected (restart-safe)."
elif [ -n "$TURSO_DATABASE_URL" ]; then
    echo "[persistence] Legacy remote libSQL URL detected."
else
    echo "[persistence] Local SQLite mode (data/bot.db)."
fi

echo "Oisha-OS: igniting agents..."
exec python -u src/main.py
