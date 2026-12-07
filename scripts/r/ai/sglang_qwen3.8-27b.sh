#!/usr/bin/env bash
set -euo pipefail

exec run_script r/ai/sglang_server.sh qwen3.8-27b "$@"
