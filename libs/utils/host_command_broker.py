"""Host command approvals and terminal panes in the originating tmux window."""

import codecs
import json
import os
from pathlib import Path
import re
import secrets
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time


OUTPUT_LIMIT = 1024 * 1024
MOUNT_PATH = "/run/host-command-broker"
CLIENT_PATH = MOUNT_PATH + "/host-command"
SOCKET_PATH = MOUNT_PATH + "/socket"
TERMINAL_SOCKET_PREFIX = "myscripts-terminal-"

# Copied before the sandbox starts. The pane lends only its own terminal.
TERMINAL_PANE = r'''
import os, socket, sys

with socket.socket(socket.AF_UNIX) as connection:
    connection.connect("\0" + sys.argv[1])
    terminal = os.open("/dev/tty", os.O_RDWR)
    try:
        socket.send_fds(connection, [b"T"], [terminal])
    finally:
        os.close(terminal)
    connection.recv(1)
'''


def _request_terminal_pane(token):
    with socket.socket(socket.AF_UNIX) as client:
        client.connect(SOCKET_PATH)
        client.sendall(json.dumps({"terminal_pane": token}).encode() + b"\n")
        with client.makefile("rb") as reply:
            result = json.loads(reply.readline())
    if result["returncode"]:
        raise OSError(result["stderr"].strip())
    return result.get("stdout", "").strip()


def _run_in_pane(connection, terminal, command):
    try:
        os.setsid()
        for fd in (0, 1, 2):
            os.dup2(terminal, fd)
        os.close(terminal)
        with subprocess.Popen(command, start_new_session=True) as process:
            while process.poll() is None:
                ready, _, _ = select.select([connection], [], [], 0.25)
                if ready and not connection.recv(1):
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    break
    finally:
        connection.close()
        os._exit(0)


def run_in_terminal_pane(command):
    """Run a sandbox command in a new host pane."""
    token = secrets.token_hex(16)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind("\0" + TERMINAL_SOCKET_PREFIX + token)
        listener.listen(1)
        listener.settimeout(5)
        pane = _request_terminal_pane(token)
        connection, _ = listener.accept()
    with connection:
        connection.settimeout(5)
        data, descriptors, _, _ = socket.recv_fds(connection, 1, 1)
        try:
            if data != b"T" or len(descriptors) != 1 or not os.isatty(descriptors[0]):
                raise OSError("Host pane did not send a terminal")
            connection.settimeout(None)
            if os.fork() == 0:
                _run_in_pane(connection, descriptors[0], command)
        finally:
            for fd in descriptors:
                os.close(fd)
    return pane


def approval_text(value):
    return "".join(char if " " <= char <= "~" else ascii(char)[1:-1] for char in value)


# Copied into a private host directory before the agent starts. The pane gets its
# own terminal; the sandboxed agent cannot approve through its stdin or tools.
APPROVAL = r'''
import json, os, pathlib, select, sys, termios, tty


def read_escape_suffix(fd):
    # Terminals send Escape as the first byte of arrows and other special keys.
    if not select.select([fd], [], [], 0.05)[0]:
        return b""
    suffix = os.read(fd, 1)
    if suffix in (b"[", b"O"):
        while select.select([fd], [], [], 0.05)[0]:
            byte = os.read(fd, 1)
            if not byte or 0x40 <= byte[0] <= 0x7e:
                break
    return suffix


def highlight(text):
    return f"\x1b[1;36m{text}\x1b[0m"


def render_field(label, value, width):
    text = f"{label} {value}"
    if len(text) > width:
        text = text[:max(0, width - 3)] + "..."[:width]
    return highlight(text[:len(label)]) + text[len(label):]


request = json.loads(pathlib.Path(sys.argv[1]).read_text())
fd = sys.stdin.fileno()
width = os.get_terminal_size(fd).columns - 1
reason = render_field("reason:", request["reason"], width)
command = render_field("command:", request["command"], width)
prompt = f"{highlight('enter')} approve  {highlight('esc')} cancel"

approved = False
settings = termios.tcgetattr(fd)
try:
    tty.setraw(fd)
    print("\r\n".join((reason, command, prompt)), end="", flush=True)
    while True:
        key = os.read(fd, 1)
        if key == b"\r":
            approved = True
            break
        if not key or (key == b"\x1b" and not read_escape_suffix(fd)):
            break
except KeyboardInterrupt:
    pass
finally:
    termios.tcsetattr(fd, termios.TCSADRAIN, settings)
    print()
receipt = pathlib.Path(sys.argv[2])
pending = receipt.with_suffix(".pending")
pending.write_text("approved" if approved else "denied")
pending.replace(receipt)
sys.exit(0 if approved else 1)
'''

CLIENT = r'''
import argparse, json, os, socket, sys
p = argparse.ArgumentParser(description="Request a host command; requires human approval.")
p.add_argument("--reason", required=True)
p.add_argument("--timeout", type=int, default=300)
p.add_argument("command", nargs=argparse.REMAINDER)
a = p.parse_args()
argv = a.command[1:] if a.command[:1] == ["--"] else a.command
if not argv:
    p.error("supply -- command [args...]")
request = {"argv": argv, "cwd": os.getcwd(), "reason": a.reason, "timeout": a.timeout}
with socket.socket(socket.AF_UNIX) as s:
    s.connect(BROKER_SOCKET)
    s.sendall(json.dumps(request).encode() + b"\n")
    with s.makefile("rb") as f:
        for line in f:
            result = json.loads(line)
            for name, stream in (("stdout", sys.stdout), ("stderr", sys.stderr)):
                stream.write(result.get(name, ""))
                stream.flush()
            if "returncode" in result:
                sys.exit(result["returncode"])
sys.exit("Host broker disconnected before returning an exit status.")
'''


class HostCommandBroker:
    """Mount endpoint read-only at MOUNT_PATH while this context is open.

    Agents invoke CLIENT_PATH with --reason TEXT -- command [args...].
    The host wrapper owns this context and waits for its sandboxed agent here.
    """

    def __enter__(self):
        self.origin_pane = os.environ.get("TMUX_PANE")
        self.tmux_executable = shutil.which("tmux")
        if not os.environ.get("TMUX") or not self.origin_pane or not self.tmux_executable:
            raise RuntimeError("Run the agent wrapper inside tmux for host approvals")
        self.temp = tempfile.TemporaryDirectory(prefix="host-command-broker-", dir="/tmp")
        self.root = Path(self.temp.name)
        self.endpoint = self.root / "endpoint"
        self.endpoint.mkdir(mode=0o700)
        self.approval = self.root / "approve.py"
        self.approval.write_text(APPROVAL)
        self.terminal_pane = self.root / "terminal_pane.py"
        self.terminal_pane.write_text(TERMINAL_PANE)
        client = self.endpoint / Path(CLIENT_PATH).name
        client.write_text(
            f"#!{sys.executable} -I\n"
            + "BROKER_SOCKET = " + repr(SOCKET_PATH) + "\n"
            + CLIENT
        )
        client.chmod(0o500)
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.bind(str(self.endpoint / "socket"))
        self.socket.listen(1)
        self.socket.settimeout(0.5)
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        return self

    def serve(self):
        while not self.closed.is_set():
            try:
                connection, _ = self.socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with connection:
                def send(result):
                    try:
                        connection.sendall(json.dumps(result).encode() + b"\n")
                    except OSError:
                        # A disconnected or stalled client must not stop the command.
                        try:
                            connection.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass

                try:
                    connection.settimeout(1)
                    with connection.makefile("rb") as reader:
                        raw = reader.readline(65537)
                    if len(raw) > 65536 or not raw.endswith(b"\n"):
                        raise ValueError("Request too large or incomplete")
                    result = self.handle(json.loads(raw), send)
                except Exception as error:
                    result = {"returncode": 1, "stderr": f"Host request failed: {error}\n"}
                send(result)

    def handle(self, request, send):
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object")
        if "terminal_pane" in request:
            return self.open_terminal_pane(request["terminal_pane"])
        argv = request.get("argv")
        cwd = request.get("cwd")
        reason = request.get("reason")
        timeout = request.get("timeout", 300)
        if (not isinstance(argv, list) or not argv or not argv[0]
                or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
                or not isinstance(cwd, str) or "\0" in cwd or not Path(cwd).is_absolute()
                or not isinstance(reason, str) or not reason.strip()
                or type(timeout) is not int or not 1 <= timeout <= 3600):
            raise ValueError("Invalid command, directory, reason, or timeout (1-3600 seconds)")
        approval_request = {
            "reason": approval_text(reason),
            "command": approval_text(shlex.join(argv)),
        }
        request_path = self.root / "request.json"
        request_path.write_text(json.dumps(approval_request))
        receipt = self.root / "approved"
        receipt.unlink(missing_ok=True)
        approval_command = shlex.join([
            sys.executable, "-I", str(self.approval), str(request_path), str(receipt),
        ])
        approved = self.ask_approval(approval_command, receipt)
        if not approved or self.closed.is_set():
            return {"returncode": 1, "stderr": "Host command denied.\n"}
        # No shell expansion, inherited stdin, or sandbox-supplied environment.
        # Output uses files so a noisy command cannot exhaust broker memory.
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL,
                                       stdout=stdout, stderr=stderr, start_new_session=True)
            streams = {
                name: (file, codecs.getincrementaldecoder("utf-8")(errors="replace"))
                for name, file in (("stdout", stdout), ("stderr", stderr))
            }
            offsets = dict.fromkeys(streams, 0)

            def drain_output(final=False):
                for name, (file, decoder) in streams.items():
                    remaining = OUTPUT_LIMIT + 1 - offsets[name]
                    if remaining:
                        # pread leaves the child process's write offset alone.
                        data = os.pread(file.fileno(), remaining, offsets[name])
                        text = decoder.decode(data[:OUTPUT_LIMIT - offsets[name]])
                        offsets[name] += len(data)
                        if text:
                            send({name: text})
                    if final:
                        text = decoder.decode(b"", final=True)
                        if text:
                            send({name: text})

            code, timed_out = self.wait(process, timeout, drain_output)
            drain_output(final=True)
        stderr_text = ""
        if max(offsets.values()) > OUTPUT_LIMIT:
            stderr_text += "\nOutput truncated.\n"
        if timed_out:
            stderr_text += "\nHost command timed out.\n"
        return {
            "returncode": code if code >= 0 else 128 - code,
            "stderr": stderr_text,
        }

    def open_terminal_pane(self, token):
        if not isinstance(token, str) or not re.fullmatch("[0-9a-f]{32}", token):
            raise ValueError("Invalid terminal pane token")
        result = self.tmux(
            "split-window", "-h", "-d", "-t", self.origin_pane, "-P", "-F", "#{pane_id}",
            sys.executable, "-I", str(self.terminal_pane), TERMINAL_SOCKET_PREFIX + token,
        )
        return {"returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr}

    def tmux(self, *args):
        return subprocess.run(
            [self.tmux_executable, *args], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=5,
        )

    def ask_approval(self, command, receipt):
        # Select the new pane within the originating window, without changing windows.
        result = self.tmux(
            "split-window", "-v", "-l", "3", "-t",
            self.origin_pane, "-P", "-F", "#{pane_id}", command,
        )
        pane = result.stdout.strip()
        if result.returncode or not pane.startswith("%") or not pane[1:].isdigit():
            return False
        deadline = time.monotonic() + 3600
        try:
            while not self.closed.is_set() and time.monotonic() < deadline:
                if receipt.exists():
                    return receipt.read_text() == "approved"
                panes = self.tmux("list-panes", "-a", "-F", "#{pane_id}")
                if panes.returncode or pane not in panes.stdout.splitlines():
                    # The UI can write its receipt just before the pane exits.
                    return receipt.exists() and receipt.read_text() == "approved"
                self.closed.wait(0.5)
            return False
        finally:
            self.tmux("kill-pane", "-t", pane)

    def wait(self, process, timeout, drain_output):
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            drain_output()
            if self.closed.wait(0.05) or time.monotonic() >= deadline:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                return 124, not self.closed.is_set()
        return process.returncode, False

    def __exit__(self, *exc):
        self.closed.set()
        self.socket.close()
        self.thread.join()
        self.temp.cleanup()
