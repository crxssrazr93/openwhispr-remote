#!/usr/bin/env bash
# Apply the source patches in this folder to the installed OpenWhispr (app.asar).
#
#   sudo ./apply.sh            patch the installed app (backs up the stock app.asar first)
#   ./apply.sh --check         build the patched archive in a temp dir only, change nothing
#   sudo ./apply.sh --restore  put the stock app.asar back
#
# Safe to rerun and safe after updates: if the installed app already contains the change
# (for example upstream merged it) or a patch no longer applies, it leaves the app alone.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
RES=/opt/openwhispr/resources
ASAR="$HERE/node_modules/.bin/asar"
UNPACK='{node_modules/@napi-rs,node_modules/better-sqlite3,node_modules/ffmpeg-static,node_modules/onnxruntime-node,node_modules/ps-list,src/workers}'
MARK="openwhispr-remote-patched"
log() { echo "openwhispr-app-patch: $*"; }

[ -x "$ASAR" ] || { log "asar tool missing, run: npm i --prefix '$HERE' @electron/asar@3.2.17"; exit 1; }
[ -f "$RES/app.asar" ] || { log "no $RES/app.asar"; exit 1; }

if [ "${1:-}" = "--restore" ]; then
  [ -f "$RES/app.asar.stock" ] || { log "no stock backup"; exit 1; }
  cp "$RES/app.asar.stock" "$RES/app.asar"; rm -f "$RES/$MARK"; log "stock app restored"; exit 0
fi

if [ -f "$RES/$MARK" ] && cmp -s "$RES/$MARK" <(sha256sum "$RES/app.asar" | cut -d' ' -f1); then
  log "already patched"; exit 0
fi
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
cd "$TMP"
# The Arch package strips other platforms' native files from app.asar.unpacked but the
# archive index still lists them; asar reports those as missing. Allow only that case.
if ! "$ASAR" extract "$RES/app.asar" app 2>extract.err; then
  if grep -E "ENOENT.*app\.asar\.unpacked" extract.err | grep -vqE "/(darwin|win32)/|/arm64/"; then
    log "extract failed on a file this platform needs:"; grep ENOENT extract.err | grep -vE "/(darwin|win32)/|/arm64/" | head -3; exit 1
  fi
fi
[ -f app/package.json ] && [ -f app/src/helpers/ipcHandlers.js ] || { log "extract incomplete"; exit 1; }
ver=$(node -p "require('./app/package.json').version")

ok=0
for p in "$HERE"/*.diff; do
  if (cd app && patch -p1 -R --dry-run -s -f < "$p" >/dev/null 2>&1); then
    log "$(basename "$p"): already in this version, skipping"; continue
  fi
  if (cd app && patch -p1 --dry-run -s -f < "$p" >/dev/null 2>&1); then
    (cd app && patch -p1 -s -f --no-backup-if-mismatch < "$p"); ok=$((ok + 1)); log "$(basename "$p"): applied"
  else
    log "$(basename "$p"): does not apply to $ver, leaving the app unpatched"; exit 0
  fi
done
[ "$ok" -gt 0 ] || { log "nothing to apply"; exit 0; }

node --check app/src/helpers/ipcHandlers.js
"$ASAR" pack app app.asar --unpack-dir "$UNPACK"
n_new=$(find app.asar.unpacked -type f | wc -l); n_old=$(find "$RES/app.asar.unpacked" -type f | wc -l)
[ "$n_new" = "$n_old" ] || { log "unpacked file count differs ($n_new vs $n_old), aborting"; exit 1; }

if [ "${1:-}" = "--check" ]; then log "check OK: patched archive builds ($ver)"; exit 0; fi
[ "$(id -u)" = 0 ] || { log "run with sudo to install"; exit 1; }
cp "$RES/app.asar" "$RES/app.asar.stock"
cp app.asar "$RES/app.asar"
sha256sum "$RES/app.asar" | cut -d' ' -f1 > "$RES/$MARK"
log "installed patched app ($ver). Restart OpenWhispr."
