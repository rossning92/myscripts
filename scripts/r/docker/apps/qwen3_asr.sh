#!/usr/bin/env bash
set -euo pipefail

container=$(docker container ls -aq --filter 'name=^/qwen3-asr$')
if [[ -n "$container" ]]; then
    docker start "$container"
else
    docker run -d --name qwen3-asr --gpus all \
        -p 127.0.0.1:8000:8000 \
        -v qwen-cache:/root/.cache/huggingface --shm-size=4gb \
        --entrypoint qwen-asr-serve qwenllm/qwen3-asr:latest \
        Qwen/Qwen3-ASR-1.7B --host 0.0.0.0 --port 8000 \
        --gpu-memory-utilization 0.11 --max-model-len 2048 --max-num-seqs 1
fi
printf 'Transcription API: http://127.0.0.1:8000/v1\n'
