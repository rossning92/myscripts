#!/usr/bin/env bash
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cache="$script_dir/tmp"

version=b13710
bin="$cache/llama-$version-cuda"
if [[ ! -x "$bin/llama-server" ]]; then
    mkdir -p "$cache"
    tmp="$(mktemp -d "$cache/llama.XXXXXX")"
    trap 'rm -rf "$tmp"' EXIT
    url="https://github.com/ggml-org/llama.cpp/releases/download/$version"
    for prefix in cudart- ""; do
        curl -fL --retry 3 "$url/${prefix}llama-$version-bin-ubuntu-cuda-13.5-x64.tar.gz" |
            tar -xz --strip-components=1 -C "$tmp"
    done
    mv -T "$tmp" "$bin"
    trap - EXIT
fi

export LD_LIBRARY_PATH="$bin${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$bin/llama-server" \
    --models-preset "$script_dir/llama_server.models.ini" \
    --models-max 1 \
    --host 127.0.0.1 \
    --port 8080
