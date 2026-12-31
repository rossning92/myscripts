"""Host command approvals and sandbox terminals in the originating tmux session."""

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

# Copied before the sandbox starts. The pane lends only its own terminal.
TERMINAL_HELPER = r'''
import os, socket, sys

with socket.socket(socket.AF_UNIX) as connection:
    connection.connect(sys.argv[1])
    terminal = os.open("/dev/tty", os.O_RDWR)
    try:
        socket.send_fds(connection, [b"T"], [terminal])
    finally:
        os.close(terminal)
    connection.recv(1)
'''


def _terminal_request(client, request):
    client.connect(SOCKET_PATH)
    client.sendall(json.dumps(request).encode() + b"\n")
    # Leave the following descriptor message for recv_fds.
    with client.makefile("rb", buffering=0) as reply:
        result = json.loads(reply.readline())
    if result["returncode"]:
        raise OSError(result["stderr"].strip())
    return result["stdout"]


def _run_in_terminal(connection, terminal, command):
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


def _receive_fd(connection, marker):
    connection.settimeout(5)
    data, descriptors, _, _ = socket.recv_fds(connection, 1, 1)
    if data != marker or len(descriptors) != 1:
        for fd in descriptors:
            os.close(fd)
        raise OSError("Invalid terminal handoff")
    return descriptors[0]


def list_terminals():
    with socket.socket(socket.AF_UNIX) as client:
        return _terminal_request(client, {"list_terminals": True}).splitlines()


def read_terminal(terminal_id):
    with socket.socket(socket.AF_UNIX) as client:
        return _terminal_request(client, {"read_terminal": terminal_id})


def send_terminal(terminal_id, message):
    with socket.socket(socket.AF_UNIX) as client:
        _terminal_request(client, {"send_terminal": terminal_id, "message": message})


def close_terminal(terminal_id):
    with socket.socket(socket.AF_UNIX) as client:
        _terminal_request(client, {"close_terminal": terminal_id})


def run_in_terminal(kind, command):
    """Run a sandbox command in an unfocused pane or window."""
    with socket.socket(socket.AF_UNIX) as client:
        terminal_id = _terminal_request(client, {"open_terminal": kind})
        connection = socket.socket(fileno=_receive_fd(client, b"S"))
    with connection:
        terminal = _receive_fd(connection, b"T")
        try:
            if not os.isatty(terminal):
                raise OSError("Host did not send a terminal")
            connection.settimeout(None)
            if os.fork() == 0:
                os.environ["SANDBOX_TERMINAL_ID"] = terminal_id
                _run_in_terminal(connection, terminal, command)
        finally:
            os.close(terminal)
    return terminal_id


def approval_text(value):
    return "".join(char if " " <= char <= "~" else ascii(char)[1:-1] for char in value)


# Copied into a private host directory before the agent starts. The pane gets its
# own terminal; the sandboxed agent cannot approve through its stdin or tools.
APPROVAL = r'''
import json, os, pathlib, re, select, sys, termios, tty


def read_escape_suffix(fd):
    # Terminals send Escape as the first byte of arrows and other special keys.
    if not select.select([fd], [], [], 0.05)[0]:
        return b""
    suffix = os.read(fd, 1)
    if suffix in (b"[", b"O"):
        while select.select([fd], [], [], 0.05)[0]:
            byte = os.read(fd, 1)
            suffix += byte
            if not byte or 0x40 <= byte[0] <= 0x7e:
                break
    return suffix


def wrap(request, width):
    # The broker escapes non-ASCII and control characters before wrapping.
    for index, text in enumerate(request):
        for start in range(0, len(text), width):
            line = text[start:start + width]
            yield f"\x1b[38;5;214m{line}\x1b[0m" if index == 0 else line


def draw(lines, top, rows, width):
    visible = lines[top:top + rows]
    prompt = "enter approve  esc cancel"
    if len(lines) > rows:
        position = f"{top + 1}-{top + len(visible)}/{len(lines)}"
        prompt += f"  up/down scroll  {position}"
        if len(prompt) > width:
            prompt = "enter yes  esc no  up/down"
    if len(prompt) > width:
        prompt = "enter yes  esc no"
    prompt = re.sub(r"enter|esc|up/down", lambda m: f"\x1b[1;36m{m[0]}\x1b[0m", prompt[:width])
    print("\x1b[H\x1b[J" + "\r\n".join(visible + [prompt]),
          end="", flush=True)


request = json.loads(pathlib.Path(sys.argv[1]).read_text())
fd = sys.stdin.fileno()
top = 0
size = None
approved = False
settings = termios.tcgetattr(fd)
try:
    tty.setraw(fd)
    while True:
        current = os.get_terminal_size(fd)
        if current != size:
            size = current
            width = max(1, size.columns)
            rows = max(1, size.lines - 1)
            lines = list(wrap(request, width))
            top = 0
            draw(lines, top, rows, width)
        if not select.select([fd], [], [], 0.25)[0]:
            continue
        key = os.read(fd, 1)
        if key == b"\r":
            approved = True
            break
        if not key:
            break
        if key == b"\x1b":
            key = read_escape_suffix(fd)
            if not key:
                break
            delta = {b"[A": -1, b"[B": 1, b"OA": -1, b"OB": 1,
                     b"[5~": -rows, b"[6~": rows}.get(key, 0)
            if delta:
                top = max(0, min(top + delta, len(lines) - rows))
                draw(lines, top, rows, width)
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
        origin = self.tmux("display-message", "-p", "-t", self.origin_pane, "#{window_id}")
        if origin.returncode or not re.fullmatch(r"@\d+", origin.stdout.strip()):
            raise RuntimeError("Cannot find the originating tmux window")
        self.temp = tempfile.TemporaryDirectory(prefix="host-command-broker-", dir="/tmp")
        self.root = Path(self.temp.name)
        self.endpoint = self.root / "endpoint"
        self.endpoint.mkdir(mode=0o700)
        (self.endpoint / "origin").write_text(origin.stdout.strip())
        self.approval = self.root / "approve.py"
        self.approval.write_text(APPROVAL)
        self.terminal_helper = self.root / "terminal_helper.py"
        self.terminal_helper.write_text(TERMINAL_HELPER)
        self.terminals = {}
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
                    request = json.loads(raw)
                    if isinstance(request, dict) and "open_terminal" in request:
                        self.open_terminal(connection, request["open_terminal"])
                        continue
                    result = self.handle(request, send)
                except Exception as error:
                    result = {"returncode": 1, "stderr": f"Host request failed: {error}\n"}
                send(result)

    def handle(self, request, send):
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object")
        if "list_terminals" in request:
            titles = self.refresh_terminals()
            rows = [f"{terminal_id}\t{title}" for terminal_id, title in titles.items()]
            return {"returncode": 0, "stdout": "\n".join(rows)}
        for action in ("read_terminal", "send_terminal", "close_terminal"):
            if action in request:
                output = self.terminal_action(action, request[action], request.get("message"))
                return {"returncode": 0, "stdout": output}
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
        approval_request = [
            f"Run outside sandbox? ({approval_text(reason.strip())})",
            approval_text(shlex.join(argv)),
        ]
        request_path = self.root / "request.json"
        request_path.write_text(json.dumps(approval_request))
        receipt = self.root / "approved"
        receipt.unlink(missing_ok=True)
        approval_command = shlex.join([
            sys.executable, "-I", str(self.approval), str(request_path), str(receipt),
        ])
        approved = self.ask_approval(approval_command, receipt, approval_request)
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

    def open_terminal(self, client, kind):
        if kind not in ("pane", "window"):
            raise ValueError("Expected pane or window")
        self.refresh_terminals()
        # Only the host helper sees this path. Pass the connected socket to
        # the requesting sandbox through its private broker connection.
        path = self.root / secrets.token_hex(16)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            try:
                listener.listen(1)
                listener.settimeout(5)
                terminal_id, pane_id = self._create_terminal(kind, path)
                connection, _ = listener.accept()
                with connection:
                    reply = {"returncode": 0, "stdout": terminal_id}
                    client.sendall(json.dumps(reply).encode() + b"\n")
                    socket.send_fds(client, [b"S"], [connection.fileno()])
            finally:
                path.unlink(missing_ok=True)

        self.terminals[terminal_id] = (pane_id, str(path))

    def _create_terminal(self, kind, path):
        if kind == "pane":
            target = ["split-window", "-h", "-d", "-t", self.origin_pane]
        else:
            session = self.tmux("display-message", "-p", "-t", self.origin_pane, "#{session_id}")
            if session.returncode or not re.fullmatch(r"\$\d+", session.stdout.strip()):
                raise ValueError("Cannot find the originating terminal session")
            target = ["new-window", "-d", "-t", session.stdout.strip() + ":"]
        result = self.tmux(
            *target, "-P", "-F", "#{window_id} #{pane_id}",
            sys.executable, "-I", str(self.terminal_helper), str(path),
        )
        if result.returncode:
            raise OSError(result.stderr.strip())
        window_id, pane_id = result.stdout.split()
        if kind == "window":
            # Follow the original pane's title, even when a side pane has focus.
            # The foreground host process is always the Python terminal helper.
            title = "#{P:#{?#{==:#{pane_id}," + pane_id + "},#{pane_title},}}"
            result = self.tmux(
                "set-option", "-p", "-t", pane_id, "allow-rename", "on", ";",
                "set-option", "-p", "-t", pane_id, "allow-set-title", "on", ";",
                "set-window-option", "-t", window_id, "automatic-rename-format", title, ";",
                "set-window-option", "-t", window_id, "automatic-rename", "on",
            )
            if result.returncode:
                raise OSError(result.stderr.strip())
        return (window_id if kind == "window" else pane_id), pane_id

    def refresh_terminals(self):
        """Prune closed terminals and return each live ID's tmux window name."""
        if not self.terminals:
            return {}
        result = self.tmux(
            "list-panes", "-a", "-f", f"#{{m:*{self.terminal_helper} *,#{{pane_start_command}}}}",
            "-F", "#{pane_id}\t#{window_id}\t#{pane_start_command}\t#{window_name}",
        )
        if result.returncode:
            raise OSError(result.stderr.strip())
        active = {}
        for line in result.stdout.rstrip("\n").split("\n"):
            fields = line.split("\t", 3)
            if len(fields) == 4:
                pane_id, window_id, command, title = fields
                active[pane_id] = (window_id, command, title)
        titles = {}
        for terminal_id, (pane_id, path) in list(self.terminals.items()):
            window_id, command, title = active.get(pane_id, ("", "", ""))
            if terminal_id not in (pane_id, window_id) or not command.endswith(path):
                del self.terminals[terminal_id]
            else:
                titles[terminal_id] = "".join(c if c.isprintable() else " " for c in title)
        return titles

    def terminal_action(self, action, terminal_id, message):
        if not isinstance(terminal_id, str) or terminal_id not in self.terminals:
            raise ValueError("Unknown terminal for this sandbox")
        pane_id, path = self.terminals[terminal_id]
        # Check ownership and act on the exact helper pane in one tmux command.
        condition = f"#{{m:*{path},#{{pane_start_command}}}}"
        if terminal_id.startswith("@"):
            condition = f"#{{&&:{condition},#{{==:#{{window_id}},{terminal_id}}}}}"
        if action == "read_terminal":
            command = f"capture-pane -p -J -S -100 -t {pane_id}"
        elif action == "send_terminal":
            if not isinstance(message, str) or not message or not message.isprintable():
                raise ValueError("Expected one line of printable text")
            # Octal quoting keeps text out of tmux syntax. Leave room for the
            # ownership check in tmux's 16 KiB command message.
            data = message.encode()
            if len(data) > 4000:
                raise ValueError("Send at most 4000 UTF-8 bytes per line")
            literal = "".join(f"\\{byte:03o}" for byte in data)
            condition = f"#{{&&:{condition},#{{==:#{{pane_in_mode}},0}}}}"
            command = f'send-keys -l -t {pane_id} -- "{literal}" ; send-keys -t {pane_id} Enter'
        elif action == "close_terminal":
            command = f"kill-pane -t {pane_id}"
        else:
            raise ValueError("Unknown terminal action")
        result = self.tmux(
            "if-shell", "-F", "-t", pane_id, condition,
            command, f"display-message -p {path}",
        )
        if result.returncode or result.stdout == path + "\n":
            raise ValueError("Terminal is no longer available")
        if action == "close_terminal":
            del self.terminals[terminal_id]
        return result.stdout

    def tmux(self, *args):
        return subprocess.run(
            [self.tmux_executable, *args], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=5,
        )

    def ask_approval(self, command, receipt, request):
        size = self.tmux("display-message", "-p", "-t", self.origin_pane,
                         "#{pane_width} #{pane_height}")
        if size.returncode:
            return False
        width, height = map(int, size.stdout.split())
        rows = 1 + sum((len(text) + width - 1) // width for text in request)
        rows = min(rows, max(3, height // 2))
        # Select the new pane within the originating window, without changing windows.
        result = self.tmux(
            "split-window", "-v", "-l", str(rows), "-t",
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
