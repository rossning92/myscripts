#!/usr/bin/env bash
set -euo pipefail

if ! command -v rish >/dev/null 2>&1; then
    echo 'rish not found. Set up the Shizuku terminal integration and add rish to PATH.' >&2
    exit 1
fi

exec rish -c '/system/bin/top -d 1 -m 15 -o PID,RES,%CPU,TIME+,ARGS -s 3'
