"""Manage terminal panes and windows owned by this sandbox."""

import argparse
import os
from pathlib import Path

from utils.host_command_broker import (
    SOCKET_PATH,
    close_terminal,
    list_terminals as list_broker_terminals,
    read_terminal,
    run_in_terminal,
    send_terminal,
)


def _require_sandbox():
    if not Path(SOCKET_PATH).is_socket():
        raise OSError("Terminal commands require an agent sandbox")


def open_window(command):
    _require_sandbox()
    return run_in_terminal("window", command)


def open_pane(command):
    _require_sandbox()
    return run_in_terminal("pane", command)


def list_terminals():
    _require_sandbox()
    return list_broker_terminals()


def origin_id():
    _require_sandbox()
    return Path(SOCKET_PATH).with_name("origin").read_text()


def current_id():
    _require_sandbox()
    return os.environ.get("SANDBOX_TERMINAL_ID") or origin_id()


def read(terminal_id):
    _require_sandbox()
    return read_terminal(terminal_id).rstrip()


def send(terminal_id, message):
    _require_sandbox()
    send_terminal(terminal_id, message)


def close(terminal_id):
    _require_sandbox()
    close_terminal(terminal_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    launch = actions.add_parser("open")
    launch.add_argument("kind", choices=("pane", "window"))
    launch.add_argument("command", nargs=argparse.REMAINDER)
    actions.add_parser("list")
    actions.add_parser("current")
    for name in ("read", "send", "close"):
        action = actions.add_parser(name)
        action.add_argument("terminal_id")
        if name == "send":
            action.add_argument("message")
    args = parser.parse_args()

    try:
        if args.action == "open":
            command = args.command
            if command[:1] == ["--"]:
                command = command[1:]
            if not command:
                launch.error("Supply a command to run in the sandbox")
            print(open_pane(command) if args.kind == "pane" else open_window(command))
        elif args.action == "list":
            for row in list_terminals():
                print(row)
        elif args.action == "current":
            if terminal_id := current_id():
                print(terminal_id)
        elif args.action == "read":
            print(read(args.terminal_id))
        elif args.action == "send":
            send(args.terminal_id, args.message)
        else:
            close(args.terminal_id)
    except OSError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
