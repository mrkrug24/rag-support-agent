#!/usr/bin/env bash
# Проверенный профиль на случай, когда Metal недоступен из среды агента
# Распакованный Ollama остается во временном каталоге
set -euo pipefail
version=0.40.21
runtime="${NIMBUS_OLLAMA_RUNTIME:-${TMPDIR:-/tmp}/rag-support-agent-ollama-$version}"
cache="${NIMBUS_OLLAMA_CACHE:-$HOME/.ollama/models}"
expected=f6eb3742fafa6ed9bfe337ddcb8047a4fc369bb75f4eb4097761624e19c012ac
mkdir -p "$runtime"
if [[ ! -x "$runtime/ollama" ]]; then
    curl -fL --retry 2 "https://github.com/ollama/ollama/releases/download/v$version/ollama-darwin.tgz" -o "$runtime/ollama.tgz"
    printf '%s  %s\n' "$expected" "$runtime/ollama.tgz" | shasum -a 256 -c
    tar -xf "$runtime/ollama.tgz" -C "$runtime"
fi
mkdir -p "$runtime/models"
if [[ -d "$cache/manifests" && ! -d "$runtime/models/manifests" ]]; then
    cp -R "$cache/manifests" "$runtime/models/"
fi
if [[ -d "$cache/blobs" && ! -e "$runtime/models/blobs" ]]; then
    ln -s "$cache/blobs" "$runtime/models/blobs"
fi
export OLLAMA_HOST=127.0.0.1:${NIMBUS_OLLAMA_PORT:-11437} OLLAMA_MODELS="$runtime/models"
export OLLAMA_NUM_PARALLEL=4 OLLAMA_MAX_LOADED_MODELS=1 OLLAMA_NOPRUNE=1 OLLAMA_NO_CLOUD=1
export LLAMA_ARG_DEVICE=none LLAMA_ARG_FIT=off
exec "$runtime/ollama" serve
