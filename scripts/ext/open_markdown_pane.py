import argparse
import json
import socket
from pathlib import Path

from utils.host_command_broker import SOCKET_PATH


def main():
    parser = argparse.ArgumentParser(description="Open Markdown in a right-hand pane.")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    path = args.path.expanduser().absolute()
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(SOCKET_PATH)
            client.sendall(json.dumps({"markdown_path": str(path)}).encode() + b"\n")
            with client.makefile("rb") as reply:
                result = json.loads(reply.readline())
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not request Markdown pane: {error}\n")
    if result["returncode"]:
        parser.exit(result["returncode"], result["stderr"])


if __name__ == "__main__":
    main()
