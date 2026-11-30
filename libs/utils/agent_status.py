"""Agent status updates across the sandbox boundary."""

import json
import os
import socket
import threading
from pathlib import Path

from utils.term.title import clean_title

SOCKET_ENV = "AGENT_STATUS_SOCKET"
SOCKET_NAME = "agent-status.sock"
_MAX_PACKET_SIZE = 8192


def set_agent_status(*, title):
    relay = os.environ.get(SOCKET_ENV)
    if not relay:
        return

    update = {"type": "status", "title": clean_title(title)}
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as client:
        client.settimeout(0.5)
        client.sendto(json.dumps(update).encode("utf-8"), relay)


class AgentStatusRelay:
    """Update the host terminal title."""

    def __init__(self, socket_path, tty):
        self.socket_path = Path(socket_path)
        self.tty = tty

    def __enter__(self):
        self.fd = os.open(self.tty, os.O_WRONLY | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.socket.bind(str(self.socket_path))
            self.socket.settimeout(0.5)
        except BaseException:
            os.close(self.fd)
            if hasattr(self, "socket"):
                self.socket.close()
            raise
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        return self

    def serve(self):
        while not self.closed.is_set():
            try:
                data = self.socket.recv(_MAX_PACKET_SIZE + 1)
                if len(data) <= _MAX_PACKET_SIZE:
                    self._apply_update(data)
            except socket.timeout:
                continue
            except OSError:
                if self.closed.is_set():
                    break

    def _apply_update(self, data):
        try:
            update = json.loads(data)
        except (ValueError, RecursionError):
            return
        if not isinstance(update, dict) or update.get("type") != "status":
            return

        title = update.get("title")
        if isinstance(title, str):
            title = clean_title(title)
            os.write(self.fd, f"\033]0;{title}\007".encode("utf-8"))

    def __exit__(self, *exc):
        self.closed.set()
        self.thread.join()
        self.socket.close()
        os.close(self.fd)
        self.socket_path.unlink(missing_ok=True)
