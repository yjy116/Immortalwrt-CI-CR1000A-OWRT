#!/bin/bash
set -euo pipefail

SOURCE=${1:?pass the Vantage package repository}
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
MODULES="$SOURCE/luci-app-vantage/root/usr/share/ucode"
PLUGIN="$SOURCE/luci-app-vantage/root/usr/share/rpcd/ucode/luci.vantage"

if [[ -d "$SOURCE/.git" ]]; then
	git -C "$SOURCE" log -1 --format='Vantage source: %H %s'
fi
python3 "$ROOT/Scripts/Vantage.py" "$PLUGIN"
install -Dm644 "$ROOT/Patches/vantage/vantage_bridge.uc" "$MODULES/vantage_bridge.uc"
echo 'Vantage wired collector: software bridge FDB; no hardware FDB dump'
