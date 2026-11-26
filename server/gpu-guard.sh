#!/usr/bin/env bash
# gpu-guard.sh NEED_MB -- command...
# Run before a llama-swap model loads. If the GPU has less than NEED_MB free, optionally stop
# another GPU service that is idle with its model loaded, then wait up to GPU_GUARD_WAIT_S for
# memory. The command is exec'd either way, so llama-swap never hangs on a full GPU.
#
# Optional eviction (off unless GPU_GUARD_EVICT_HEALTH is set), written for a socket activated
# whisper-server (github.com/crxssrazr93/whisper-server) that restarts on its next request: # check-clients: allow
#   GPU_GUARD_EVICT_HEALTH=http://127.0.0.1:9000/health   health URL reporting model_loaded and max_parallel_now # check-clients: allow
#   GPU_GUARD_EVICT_UNIT=whisper-server.service           systemd user unit to stop (never stopped mid job) # check-clients: allow
need=$1; shift; [ "$1" = "--" ] && shift
WAIT_S=${GPU_GUARD_WAIT_S:-20}
EVICT_HEALTH=${GPU_GUARD_EVICT_HEALTH:-}
EVICT_UNIT=${GPU_GUARD_EVICT_UNIT:-whisper-server.service} # check-clients: allow
free_mb() { nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | head -1; }
log() { echo "gpu-guard: $*" >&2; }
f=$(free_mb)
if [ "${f:-0}" -lt "$need" ]; then
  if [ -n "$EVICT_HEALTH" ]; then
    h=$(curl -s -m 2 "$EVICT_HEALTH")
    if echo "$h" | grep -q '"model_loaded":true' && echo "$h" | grep -q '"max_parallel_now":0'; then # check-clients: allow
      log "free ${f} MB < ${need} MB; $EVICT_UNIT idle with model loaded, stopping it"
      systemctl --user stop "$EVICT_UNIT"
    fi
  fi
  for i in $(seq "$WAIT_S"); do f=$(free_mb); [ "$f" -ge "$need" ] && break; sleep 1; done
  [ "$f" -lt "$need" ] && log "still only ${f} MB free (need ${need}); starting anyway"
fi
exec "$@"
