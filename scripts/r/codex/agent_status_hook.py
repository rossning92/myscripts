#!/usr/bin/env python3

import json
import os
import re
import sys
import tempfile
from pathlib import Path

from utils.agent_status import set_agent_status
from utils.host_command_broker import SOCKET_PATH

if len(sys.argv) < 2 or not sys.argv[1]:
    raise SystemExit(2)

status = sys.argv[1]

try:
    hook_input = json.load(sys.stdin)
except (json.JSONDecodeError, OSError):
    raise SystemExit(0)

session_id = hook_input.get("session_id")
# Codex's own title-generation thread fires hooks too, without a transcript. Its prompt is not ours.
if not isinstance(session_id, str) or not hook_input.get("transcript_path"):
    raise SystemExit(0)

if (
    hook_input.get("hook_event_name") == "UserPromptSubmit"
    and not hook_input.get("agent_id")
    and Path(SOCKET_PATH).is_socket()
):
    from ai.agent_mail import register_codex

    try:
        register_codex(session_id)
    except (OSError, ValueError) as error:
        print(f"Could not register Codex thread: {error}", file=sys.stderr)

state_file = Path(tempfile.gettempdir()) / "codex-terminal-title-v2" / session_id
state_file.parent.mkdir(parents=True, exist_ok=True)

try:
    title = state_file.read_text(encoding="utf-8")
except OSError:
    title = hook_input.get("prompt")
    if isinstance(title, str) and title.strip():
        state_file.write_text(title, encoding="utf-8")

# Prefer the title Codex summarized for this session, once it exists.
codex_home = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
try:
    with (codex_home / "session_index.jsonl").open(encoding="utf-8") as index:
        for line in index:
            entry = json.loads(line)
            if entry.get("id") == session_id and entry.get("thread_name"):
                title = entry["thread_name"]
except (OSError, json.JSONDecodeError):
    pass

terminal_title = None
if isinstance(title, str) and title.strip():
    title = re.sub(r"[\s\x00-\x1f\x7f]+", " ", title).strip()[:120]
    terminal_title = f"{status} {title}"

if "--print-title" in sys.argv[2:]:
    # Keep the transport ASCII so Windows pipe encodings preserve Unicode.
    if terminal_title is not None:
        sys.stdout.write(json.dumps({"terminal_title": terminal_title}))
    raise SystemExit(0)

if terminal_title is not None:
    try:
        set_agent_status(title=terminal_title)
    except OSError:
        # The status relay may have closed.
        pass

# Hooks should not add their output to the model context.
sys.stdout.write("{}")
