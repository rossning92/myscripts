#!/usr/bin/env bash
set -euo pipefail

served_model="${1-qwen3.8-27b}"
if [[ $# -gt 1 || ( "$served_model" != qwen3.8-27b && "$served_model" != qwen4-35b-a3b ) ]]; then
    echo "Usage: run_script r/ai/sglang_server.sh [qwen3.8-27b|qwen4-35b-a3b]" >&2
    exit 2
fi
port="${SGLANG_PORT:-30000}"

default_venv="$HOME/.venvs/sglang"
default_model_path="$HOME/models/Qwen3.8-27B-FP8"
default_model_repo="Qwen/Qwen3.8-27B-FP8"
sglang_package="sglang==0.5.22"

if [[ "$served_model" == qwen4-35b-a3b ]]; then
    default_venv="$HOME/.venvs/sglang-qwen4"
    default_model_path="$HOME/models/Qwen4-35B-A3B-FP8"
    default_model_repo="Qwen/Qwen4-35B-A3B-FP8"
    # Qwen4 source build from the SGLang cookbook (PR 55182).
    sglang_package="sglang @ git+https://github.com/sgl-project/sglang.git@9724424972f0271cefe6fa3ad7b3df9c6314140d#subdirectory=python"
fi

venv_dir="${SGLANG_VENV:-$default_venv}"
model_path="${SGLANG_MODEL_PATH:-$default_model_path}"
model_repo="${SGLANG_MODEL_REPO:-$default_model_repo}"

uv_bin="${UV_BIN:-}"
if [[ -z "$uv_bin" ]]; then
    uv_bin="$(command -v uv || true)"
fi
if [[ -z "$uv_bin" && -x "$HOME/.local/bin/uv" ]]; then
    uv_bin="$HOME/.local/bin/uv"
fi
if [[ -z "$uv_bin" ]]; then
    echo "uv is required: https://docs.astral.sh/uv/getting-started/installation/" >&2
    exit 1
fi

sglang_bin="${SGLANG_BIN:-$venv_dir/bin/sglang}"
if [[ ! -x "$sglang_bin" ]]; then
    if [[ ! -x "$venv_dir/bin/python" ]]; then
        "$uv_bin" venv --python 3.12 "$venv_dir"
    fi
    # This launcher serves HTTP and does not need the optional Rust extensions.
    SGLANG_BUILD_RUST_EXTS=none "$uv_bin" pip install \
        --python "$venv_dir/bin/python" \
        --prerelease=allow \
        "$sglang_package"
fi

if [[ ! -f "$model_path/model.safetensors.index.json" ]]; then
    "$venv_dir/bin/hf" download "$model_repo" --local-dir "$model_path"
fi

if [[ "$served_model" == qwen4-35b-a3b ]]; then
    model_args=(
        --trust-remote-code
        --ple-offload-embedding
        --qsa-indexer-dtype bfloat16
        --linear-attn-prefill-backend triton
        --linear-attn-decode-backend triton
        --context-length 8192
        --max-running-requests 1
        --mem-fraction-static 0.90
        --reasoning-parser qwen4
        --tool-call-parser qwen4
    )
else
    model_args=(
        --context-length 131072
        --max-running-requests 1
        --mem-fraction-static 0.96
        --kv-cache-dtype fp8_e4m3
        --mamba-ssm-dtype bfloat16
        --mamba-radix-cache-strategy extra_buffer_lazy
        --max-mamba-cache-size 4
        --chunked-prefill-size 2048
        --attention-backend flashinfer
        --reasoning-parser qwen3
        --tool-call-parser qwen3_coder
        --speculative-algorithm EAGLE
        --speculative-num-steps 3
        --speculative-eagle-topk 1
        --speculative-num-draft-tokens 4
        --enable-linear-replayssm-spec
    )
fi

exec "$sglang_bin" serve \
    --model-path "$model_path" \
    --served-model-name "$served_model" \
    --host 127.0.0.1 \
    --port "$port" \
    "${model_args[@]}"
