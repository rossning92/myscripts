# Install the font used by AwesomeWM status widgets.
set -e

font=JetBrainsMonoNerdFont-Regular.ttf
dest="${XDG_DATA_HOME:-$HOME/.local/share}/fonts/$font"
sha256=1c680e8cde9fcf8b88a5605ce8d1fb94dd3fb15841f7ca7bf4c55664855e5611
if [[ ! -f $dest ]] || ! echo "$sha256  $dest" | sha256sum --check --status; then
    tmp=$(mktemp)
    trap 'rm -f "$tmp"' EXIT
    curl -fsSL "https://raw.githubusercontent.com/ryanoasis/nerd-fonts/v3.5.1/patched-fonts/JetBrainsMono/Ligatures/$font" -o "$tmp"
    echo "$sha256  $tmp" | sha256sum --check
    install -Dm644 "$tmp" "$dest"
fi
fc-cache "$(dirname "$dest")"
fc-match "JetBrainsMono Nerd Font"
