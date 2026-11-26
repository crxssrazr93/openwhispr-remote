#!/usr/bin/env bash
# Wrap OpenWhispr's whisper-server binaries with whisper-proxy.py. # check-clients: allow
# Idempotent: re-run after any OpenWhispr update (the pacman hook does this for /opt).
#   ./install.sh            wrap the user Vulkan binary (no root needed)
#   sudo ./install.sh       also wrap the packaged /opt CPU binary
#   ./install.sh --uninstall  (sudo for /opt) restore the real binaries
set -euo pipefail

USER_HOME="${OWR_HOME:-$(getent passwd "${SUDO_USER:-$USER}" | cut -d: -f6)}"
PROXY="$(cd "$(dirname "$0")" && pwd)/whisper-proxy.py"
MARK="# openwhispr-remote wrapper"
TARGETS=(
  "$USER_HOME/.config/open-whispr/bin/whisper-vulkan/whisper-server-linux-x64-vulkan" # check-clients: allow
  "$USER_HOME/.config/open-whispr/bin/whisper-cuda/whisper-server-linux-x64-cuda" # check-clients: allow
  "/opt/openwhispr/resources/bin/whisper-server-linux-x64" # check-clients: allow
)

is_wrapper() { [ -f "$1" ] && head -c 4096 "$1" 2>/dev/null | grep -q "$MARK"; }

wrap() {
  local t="$1"
  [ -e "$t" ] || return 0
  if [ ! -w "$(dirname "$t")" ]; then echo "skip (needs sudo): $t"; return 0; fi
  if is_wrapper "$t"; then echo "already wrapped: $t"; return 0; fi
  local owner; owner=$(stat -c %U:%G "$t")
  mv -f "$t" "$t.real"
  cat > "$t" <<EOF
#!/bin/sh
$MARK
exec /usr/bin/python3 -I "$PROXY" --real "$t.real" "\$@"
EOF
  chmod 755 "$t"; chown "$owner" "$t"
  echo "wrapped: $t"
}

unwrap() {
  local t="$1"
  [ -e "$t.real" ] || return 0
  if [ ! -w "$(dirname "$t")" ]; then echo "skip (needs sudo): $t"; return 0; fi
  is_wrapper "$t" && mv -f "$t.real" "$t" && echo "restored: $t"
}

for t in "${TARGETS[@]}"; do
  if [ "${1:-}" = "--uninstall" ]; then unwrap "$t"; else wrap "$t"; fi
done
