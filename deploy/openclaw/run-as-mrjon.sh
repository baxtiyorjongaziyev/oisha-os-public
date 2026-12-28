#!/usr/bin/env bash
# Buyruqni Mr.Jon xizmati bilan bir xil cheklovda bajaradi (root kerak). Masalan:
#   sudo bash deploy/openclaw/run-as-mrjon.sh openclaw models status
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "[XATO] sudo bilan ishga tushiring." >&2; exit 1; }
exec systemd-run --quiet --pipe --wait --collect --service-type=exec \
  -p User=mrjon -p Group=mrjon -p ProtectHome=tmpfs -p "TemporaryFileSystem=/var/lib:ro /opt:ro" \
  -p BindPaths=/var/lib/mrjon:/home/deploy -p ReadWritePaths=/home/deploy \
  -p WorkingDirectory=/home/deploy -p UMask=0077 -p NoNewPrivileges=yes -p CapabilityBoundingSet= \
  -p EnvironmentFile=-/etc/oisha-ai/mrjon \
  -p ProtectSystem=strict -p PrivateTmp=yes -p MemoryMax=1200M \
  -E HOME=/home/deploy -E USER=mrjon -E PATH=/usr/bin:/usr/local/bin:/bin -- "$@"
