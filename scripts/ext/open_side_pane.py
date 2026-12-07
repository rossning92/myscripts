import argparse
from pathlib import Path
import subprocess

from utils.host_command_broker import SOCKET_PATH, run_in_terminal_pane


def open_local_pane(command, replace_tag):
    caller = subprocess.check_output(
        ["run_script", "ext/get_caller_pane.sh"], text=True,
    ).strip()
    if not caller:
        raise OSError("Run from a tmux pane")
    pane = subprocess.check_output(
        ["tmux", "split-window", "-h", "-d", "-t", caller, "-P", "-F", "#{pane_id}", *command],
        text=True,
    ).strip()
    if replace_tag:
        option = "@side-pane-" + replace_tag
        panes = subprocess.check_output(
            ["tmux", "list-panes", "-t", caller, "-F", "#{pane_id} #{" + option + "}"],
            text=True,
        )
        subprocess.run(["tmux", "set-option", "-p", "-t", pane, option, "1"], check=True)
        for line in panes.splitlines():
            previous, _, marked = line.partition(" ")
            if marked == "1" and previous not in {caller, pane}:
                subprocess.run(["tmux", "kill-pane", "-t", previous], check=True)
    subprocess.run(["tmux", "select-layout", "-E", "-t", caller], check=True)
    return pane


def main():
    parser = argparse.ArgumentParser(description="Run a command in an unfocused right-hand pane.")
    parser.add_argument("--replace-tag", help="Replace an earlier local pane with this tag")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("Pass a command to run")
    try:
        if Path(SOCKET_PATH).is_socket():
            if len(command) == 1:
                command = ["/bin/sh", "-c", command[0]]
            pane = run_in_terminal_pane(command)
        else:
            pane = open_local_pane(command, args.replace_tag)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not open side pane: {error}\n")
    if pane:
        print(pane)


if __name__ == "__main__":
    main()
