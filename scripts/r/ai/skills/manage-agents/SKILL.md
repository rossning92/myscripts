---
name: manage-agents
description: Start, list, or close my Claude Code sessions (agents), including this one. Use when I ask to start/spin up a new session or close/exit a session.
---

- List: `agents list` (pane id + title. `✓` idle, `⧗` working, `‽` waiting for me).
- Start: `agents new '<prompt>'`. The prompt must be self-contained - the new session has no memory of this one.
- Close another: `agents close %<pane>`. Close this one: `agents close --current` (finish the reply first).
