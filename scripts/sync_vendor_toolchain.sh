#!/usr/bin/env bash
# sync_vendor_toolchain.sh <NgpCraft_Toolchain checkout>
#
# Copies the NgpCraft toolchain (C compiler, assembler, linker, `ngpcraft` command line)
# from a checkout of the NgpCraft_Toolchain repository into vendor/ngpcraft_toolchain/,
# which the `ngpc_build` tool runs. Only what the command line needs is copied:
# ngpcraft.py, toolchain/, README.md, LICENSE (no tests, no release scripts).
#
#   bash scripts/sync_vendor_toolchain.sh ../NgpCraft_Toolchain
set -euo pipefail
SRC="${1:?usage: sync_vendor_toolchain.sh <NgpCraft_Toolchain checkout>}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
DST="$HERE/vendor/ngpcraft_toolchain"

if [ ! -f "$SRC/ngpcraft.py" ] || [ ! -d "$SRC/toolchain/v2/src" ]; then
  echo "not an NgpCraft_Toolchain checkout: $SRC" >&2
  exit 1
fi

rm -rf "$DST.tmp"
mkdir -p "$DST.tmp"
cp "$SRC/ngpcraft.py" "$SRC/README.md" "$SRC/LICENSE" "$DST.tmp/"
cp -r "$SRC/toolchain" "$DST.tmp/toolchain"
find "$DST.tmp" -name "__pycache__" -type d -prune -exec rm -r {} +
find "$DST.tmp" -name "*.pyc" -delete
rm -rf "$DST"
mv "$DST.tmp" "$DST"
echo "[sync] vendor/ngpcraft_toolchain <- $SRC ($(find "$DST" -type f | wc -l) files)"
