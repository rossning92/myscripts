---
name: terminal
description: Open, list, read, send input to, and close terminal panes and windows in the current sandbox.
---

Choose a right-hand pane or a background window. A new window follows its original pane's title. Opening a side pane leaves the window name alone.

```bash
run_script r/ai/skills/terminal/scripts/terminal.py open pane -- tail -f /path/to/log
run_script r/ai/skills/terminal/scripts/terminal.py open window -- bash
run_script r/ai/skills/terminal/scripts/terminal.py list
run_script r/ai/skills/terminal/scripts/terminal.py read @4
run_script r/ai/skills/terminal/scripts/terminal.py send @4 'pwd'
run_script r/ai/skills/terminal/scripts/terminal.py close %12
run_script r/ai/skills/terminal/scripts/terminal.py close @4
```

`current` prints the calling terminal’s ID, including the starting window’s ID. Only terminals opened by this sandbox support `read`, `send` and `close`. Use their pane (`%`) or window (`@`) ID from `open` or `list`.

`read` returns the screen and up to 100 lines of scrollback. Check the prompt before using `send`, which types one printable line (up to 4000 UTF-8 bytes) and presses Enter. Never answer approval prompts or interrupt manual input.
