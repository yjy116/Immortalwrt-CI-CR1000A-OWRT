#!/bin/bash
set -euo pipefail

SOURCE=${1:?pass the Vantage package repository}
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
PATCH="$ROOT/Patches/vantage/010-software-bridge-fdb.patch"
MODULES="$SOURCE/luci-app-vantage/root/usr/share/ucode"
PLUGIN="$SOURCE/luci-app-vantage/root/usr/share/rpcd/ucode/luci.vantage"

CONSTANT_SUFFIX='[[:blank:]]*=[[:blank:]]*[0-9]+;[[:blank:]]*(//.*)?$'
for NAME in FDB_DUMP_S FDB_PARSE; do
	if [[ $(grep -Ec "^const[[:blank:]]+$NAME$CONSTANT_SUFFIX" "$PLUGIN") != 1 ]]; then
		echo "Vantage: expected exactly one old FDB declaration for $NAME" >&2
		exit 1
	fi
done

# Fail visibly on upstream drift instead of silently shipping the slow collector.
patch --batch --forward --fuzz=0 --dry-run -p1 -d "$SOURCE" < "$PATCH"
patch --batch --forward --fuzz=0 --no-backup-if-mismatch -p1 -d "$SOURCE" < "$PATCH"
sed -i -E "\~^const[[:blank:]]+(FDB_DUMP_S|FDB_PARSE)$CONSTANT_SUFFIX~d" "$PLUGIN"
install -Dm644 "$ROOT/Patches/vantage/vantage_bridge.uc" "$MODULES/vantage_bridge.uc"
echo 'Vantage wired collector: software bridge FDB; no hardware FDB dump'
