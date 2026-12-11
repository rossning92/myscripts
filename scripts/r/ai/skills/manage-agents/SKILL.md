---
name: manage-agents
description: Start, list, or close interactive coding agent sessions in tmux, including Codex and Claude Code. Use when asked to spin up an agent, see running agents, or close a session.
---

- List: `agents list` (pane ID + title. ✓ idle, ⧗ working, ‽ waiting for you).
- Start: `agents new '<prompt>'` (configured default agent). Make the prompt self-contained. The new session has no memory of this one.
- Close: `agents close %<pane>`, or `agents close --current` after replying.
