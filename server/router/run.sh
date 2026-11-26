#!/usr/bin/env bash
# Launch the speech router. Its venv needs faster-whisper (audio decoding) and fasttext-wheel. # check-clients: allow
V=${ROUTER_VENV:-$HOME/speech-serve/venv}
export LD_LIBRARY_PATH=$(ls -d $V/lib/python3*/site-packages/nvidia/*/lib 2>/dev/null | tr '\n' :)
export HF_HUB_OFFLINE=1
exec $V/bin/python "$(dirname "$0")/router.py" "$@"
