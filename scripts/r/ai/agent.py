import argparse
import os
import subprocess
from typing import Collection

from _script import get_agents
from utils.jsonutil import load_json
from utils.script.path import get_data_dir


PROMPT_OPTIONS = {
    "codex": ["--"],
    "claude": ["--"],
    "coder": ["--prompt"],
}
DEFAULT_AGENT = "coder"
DEFAULT_AGENT_FILE = os.path.join(get_data_dir(), "default_agent.json")


def get_default_agent(agents: Collection[str]) -> str:
    agent = load_json(DEFAULT_AGENT_FILE, {"agent": DEFAULT_AGENT}).get("agent")
    return agent if agent in agents else DEFAULT_AGENT


def agent_command(agent=None, prompt=None, context=None, *, activate=False):
    """Resolve the registered agent and build its launcher command."""
    agents = get_agents()
    agent = agent or get_default_agent(agents)
    if agent not in agents:
        raise ValueError(f"Unknown agent {agent}. Choose from {', '.join(agents)}")
    if activate and not (context or prompt):
        return agent, ["start_script", "--instance-mode=activate", agents[agent]]

    command = ["run_script", agents[agent]]
    if context:
        command.extend(["--context", context])
    if prompt:
        command.extend([*PROMPT_OPTIONS.get(agent, []), prompt])
    return agent, command


def main() -> int:
    parser = argparse.ArgumentParser(description="Launch the default coding agent")
    parser.add_argument("--agent", help="agent name; omit for the default agent")
    parser.add_argument("--context", help="plain-text context")
    parser.add_argument("-p", "--prompt", help="initial user prompt")
    args = parser.parse_args()

    # The global hotkey may reuse an idle window. Explicit new sessions never do.
    try:
        _, command = agent_command(args.agent, args.prompt, args.context, activate=True)
    except ValueError as error:
        parser.error(str(error))
    return subprocess.run(command).returncode


if __name__ == "__main__":
    raise SystemExit(main())
