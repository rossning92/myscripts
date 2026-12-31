---
name: keepass-agent
description: Find KeePassXC entries and use stored passwords or API keys in authorized commands.
---

# KeePass agent

Leave approvals to the user. Keep secrets out of arguments, logs, chat, and tool output.

Use the exact entry path if known. Otherwise, search by group or title. Each search requires approval and returns paths only.

```bash
run_script r/linux/keepass_agent.py search openai --reason 'Find the OpenAI API key entry'
```

`get` writes the password to stdout. Capture it and pass it only to the intended program. Name the program and purpose in `--reason`.

```bash
(
  set +x
  key=$(run_script r/linux/keepass_agent.py get OPENAI_API_KEY --reason 'Authenticate my_command with OpenAI') || exit 1
  OPENAI_API_KEY="$key" my_command
)
```

Use `run --reason '...' --env KEY_A KEY_B -- command` to approve both entries once and pass them to the command as environment variables.
