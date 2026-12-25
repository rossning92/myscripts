#!/usr/bin/env bash
set -euo pipefail

export HOME="$MYSCRIPT_ROOT/repos/strata-local"
strata="$HOME/.local/bin/strata"

if [[ ! -x "$strata" ]]; then
    mkdir -p "$HOME"
    curl -fsSL --retry 3 --connect-timeout 15 --max-time 120 \
        https://github.com/Niko1221/Strata/releases/latest/download/install.sh \
        -o "$HOME/install.sh"
    sh "$HOME/install.sh"
fi

# First setup downloads Flash-Next Q4 and its MTP draft layer (116.5 GB).
profile="$HOME/.local/share/strata/install/strata-unsloth-ud-q4_k_xl.json"
if [[ ! -f "$profile" ]]; then
    "$strata" install -- --setup --yes --no-start \
        --family unsloth --model UD-Q4_K_XL \
        --context 262144 --kv int8 --vision no --mtp on
fi

exec "$strata" serve --profile "$profile" --host 127.0.0.1 --port 8081 --parallel 1
