"""Start a Codex session to coordinate interactive agents."""

from pathlib import Path
import subprocess

from ai.agent import agent_command


def main():
    context = (Path(__file__).parent / "prompts/supervisor.md").read_text(encoding="utf-8")
    _, command = agent_command("codex", context=context)
    return subprocess.call(command)


if __name__ == "__main__":
    raise SystemExit(main())
