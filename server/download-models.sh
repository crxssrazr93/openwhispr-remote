#!/usr/bin/env bash
# Download every model llama-swap uses into ~/speech-serve/models. Sequential on purpose.
set -euo pipefail
export HF_HUB_DISABLE_XET=1
M=~/speech-serve/models
dl() { echo; echo ">>> $1 :: $2"; hf download "$1" "$2" --local-dir "$3"; }

# Speech to text (~4.5 GB)
dl cstr/cohere-transcribe-03-2026-GGUF   cohere-transcribe-q8_0.gguf          "$M/asr"   # 2.4 GB  English
dl crxssrazr93/omniASR-CTC-3B-v2-GGUF    omniasr-ctc-3b-v2-q4_k.gguf          "$M/asr"   # 2.1 GB  every other language

# Text model for cleanup, agent, chat, translation and note formatting (~5 GB)
dl unsloth/gemma-4-E4B-it-qat-GGUF       gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf   "$M/llm"

# Router text language ID (fastText, 0.9 MB) and the router's Python packages
mkdir -p "$M/lid" && curl -sLo "$M/lid/lid.176.ftz" https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.ftz
V=${ROUTER_VENV:-$HOME/speech-serve/venv}
[ -x "$V/bin/python" ] || uv venv --python 3.12 "$V"
VIRTUAL_ENV="$V" uv pip install faster-whisper fasttext-wheel # check-clients: allow
echo; echo "ALL DONE"; ls -la "$M"/*
