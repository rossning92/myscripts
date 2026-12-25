"""Manage terminal panes and windows owned by this sandbox."""

import argparse

from utils.host_command_broker import close_terminal, list_terminals, run_in_terminal


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    launch = actions.add_parser("open")
    launch.add_argument("kind", choices=("pane", "window"))
    launch.add_argument("command", nargs=argparse.REMAINDER)
    actions.add_parser("list")
    close = actions.add_parser("close")
    close.add_argument("terminal_id")
    args = parser.parse_args()

    try:
        if args.action == "open":
            command = args.command
            if command[:1] == ["--"]:
                command = command[1:]
            if not command:
                launch.error("Supply a command to run in the sandbox")
            print(run_in_terminal(args.kind, command))
        elif args.action == "list":
            for row in list_terminals():
                print(row)
        else:
            close_terminal(args.terminal_id)
    except OSError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
