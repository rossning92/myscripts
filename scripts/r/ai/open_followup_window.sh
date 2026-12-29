#!/bin/bash
# Usage: open_followup_window.sh <window_title> <summary> <agent_context>
set -euo pipefail

# Shows the summary first so I decide before a tool-enabled session sees untrusted text.
# Window name follows the pane title (like start_script dynamicTitle), so the agent's title takes over once it starts.
# Context goes in the prompt, not --context (system prompt), so untrusted text gets no extra authority.
tmux new-window -d bash -c '
tmux set -w -t "$TMUX_PANE" allow-set-title on \; set -w -t "$TMUX_PANE" automatic-rename on \; set -w -t "$TMUX_PANE" automatic-rename-format "#{P:#{?#{==:#{pane_index},#{pane-base-index}},#{pane_title},}}" \; select-pane -t "$TMUX_PANE" -T "$3"
printf "%s\n\n" "$1"
read -r -e -p "Prompt for agent (empty to skip): " r
[[ -n $r ]] && exec run_script r/ai/agent.py --agent "$4" --prompt "$2

$r"
' _ "$2" "$3" "$1" "${FOLLOWUP_AGENT:-}"
