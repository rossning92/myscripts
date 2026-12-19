#!/usr/bin/env bash
set -euo pipefail

if docker container inspect qwen3-asr >/dev/null 2>&1; then
    docker start qwen3-asr
else
    docker run -d --name qwen3-asr --gpus all \
        -p 127.0.0.1:8000:8000 \
        -v qwen-cache:/root/.cache/huggingface --shm-size=4gb \
        --entrypoint qwen-asr-serve qwenllm/qwen3-asr:latest \
        Qwen/Qwen3-ASR-1.7B --host 0.0.0.0 --port 8000 \
        --gpu-memory-utilization 0.15 --max-model-len 8192 --max-num-seqs 1
fi
printf 'Transcription API: http://127.0.0.1:8000/v1\n'
