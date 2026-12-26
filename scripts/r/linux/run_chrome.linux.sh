set -e

if [[ -x "$(command -v chromium)" ]]; then
    script_dir="$(dirname "${BASH_SOURCE[0]}")"
    browsercli_extension="$script_dir/../web/browsercli/extension"
    data_dir="${XDG_CONFIG_HOME:-$HOME/.config}/chromium"

    # Chromium shares external extensions across profiles in this data directory.
    extensions_dir="$data_dir/External Extensions"
    mkdir -p "$extensions_dir"
    extensions=(
        oboonakemofpalcgghocfoadofidjkkk # KeePassXC-Browser
        ddkjiahejlhfcafbddmgiahcphecmpfh # uBlock Origin Lite
        gebbhagfogifgggkldgodflihgfeippi # Return YouTube Dislike
        dbepggeogbaibhgnhhndojpepiihcmeb # Vimium
    )
    for id in "${extensions[@]}"; do
        echo '{"external_update_url":"https://clients2.google.com/service/update2/crx"}' > "$extensions_dir/$id.json"
    done

    nohup chromium \
        --user-data-dir="$data_dir" \
        --force-dark-mode \
        --disable-smooth-scrolling \
        --load-extension="$browsercli_extension" \
        >/dev/null 2>&1 &
fi
