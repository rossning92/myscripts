---
name: terminal
description: Open, list, and close terminal panes and windows in the current sandbox.
---

Choose a right-hand pane or a background window.

```bash
run_script r/ai/skills/terminal/scripts/terminal.py open pane -- tail -f /path/to/log
run_script r/ai/skills/terminal/scripts/terminal.py open window -- top
run_script r/ai/skills/terminal/scripts/terminal.py list
run_script r/ai/skills/terminal/scripts/terminal.py close %12
run_script r/ai/skills/terminal/scripts/terminal.py close @4
```

`list` shows each ID and its current tmux window name. Panes in the same window share that name. Pass only the pane (`%`) or window (`@`) ID to `close`. Agents in one sandbox share these terminals. Commands run inside the sandbox. Each terminal closes when its command exits.
