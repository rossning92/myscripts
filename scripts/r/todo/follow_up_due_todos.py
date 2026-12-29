import json
import os
import subprocess
import time

# Each run picks only todos that became due since the last one, so long-overdue ones don't pop again.
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".config", "follow_up_due_todos.last")


def main():
    now = time.time()
    try:
        with open(STATE_FILE) as f:
            last = float(f.read())
    except FileNotFoundError:
        last = now

    with open(os.environ["TODO_DATA_FILE"]) as f:
        todos = json.load(f)
    for t in todos:
        if t.get("status") != "closed" and last < t.get("due_ts", 0) <= now:
            item = f"Todo #{t['id']} is due: {t['description']}"
            if t.get("progress"):
                item += f"\nProgress: {t['progress']}"
            subprocess.run(
                ["run_script", "r/ai/open_followup_window.sh", f"todo‽ #{t['id']}", item,
                 f"{item}\n\nHelp me follow up on it, then update the todo."],
                check=True,
            )

    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        f.write(str(int(now)))


if __name__ == "__main__":
    main()
