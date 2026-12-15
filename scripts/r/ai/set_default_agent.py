import argparse

from _script import get_agents
from ai.agent import DEFAULT_AGENT_FILE, get_default_agent
from utils.jsonutil import save_json
from utils.menu import Menu


def main() -> int:
    parser = argparse.ArgumentParser(description="Set the default coding agent")
    parser.add_argument("agent", nargs="?", help="agent name; omit to pick from a menu")
    args = parser.parse_args()

    agents = list(get_agents())
    if args.agent:
        if args.agent not in agents:
            print(f"Unknown agent: {args.agent} (available: {', '.join(agents)})")
            return 1
        save_json(DEFAULT_AGENT_FILE, {"agent": args.agent})
        print(f"Default agent set to {args.agent}.")
        return 0

    current_agent = get_default_agent(agents)
    menu = Menu(
        prompt="select default agent",
        items=agents,
        selected_index=agents.index(current_agent),
        enable_command_palette=False,
        quick_select=True,
    )
    menu.exec()
    agent = menu.get_selected_item()
    if agent is None:
        return 0

    save_json(DEFAULT_AGENT_FILE, {"agent": agent})
    print(f"Default agent set to {agent}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
