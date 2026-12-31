"""Keep a KeePassXC CLI session open and approve script requests in a terminal."""

import argparse
import ctypes
import fcntl
import getpass
import json
import os
from pathlib import Path
import resource
import secrets
import shlex
import signal
import socket
import stat
import struct
import subprocess
import sys
import time


PR_SET_DUMPABLE = 4

DIRECTORY = Path.home() / ".cache" / "keepass-agent"
SOCKET = DIRECTORY / "socket"
DEFAULT_DATABASE = Path.home() / "vault/Passwords.kdbx"


def read_until(stream, suffix):
    data = bytearray()
    while not data.endswith(suffix):
        byte = stream.read(1)
        if not byte:
            raise RuntimeError("KeePassXC session closed")
        data.extend(byte)
    return bytes(data[:-len(suffix)])


def run_command(process, prompt, command):
    marker = secrets.token_hex(32).encode()
    process.stdin.write(command + b"\n" + marker + b"\n")
    process.stdin.flush()
    if read_until(process.stdout, b"\n") != command:
        raise RuntimeError("Unexpected KeePassXC response")
    return read_until(process.stdout, prompt + marker + b"\n" + prompt)


def search(process, prompt, query):
    # Keep user input out of the CLI and match only group and entry names.
    paths = run_command(process, prompt, b"ls -Rf").decode().split("\n")
    term = query.casefold()
    return "".join(
        f"{path}\n"
        for path in paths
        if not path.endswith("/") and term in path.casefold() and path.isprintable()
    ).encode()


def retrieve(process, prompt, entry):
    if isinstance(entry, list):
        values = {name: retrieve(process, prompt, name).decode() for name in entry}
        return json.dumps(values).encode()
    output = run_command(process, prompt, f'show -a Password -- "{entry}"'.encode())
    if not output.endswith(b"\n"):
        raise ValueError("Entry not found")
    return output[:-1]


def command_line(pid):
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return "unavailable"
    if not raw:
        return "unavailable"
    args = os.fsdecode(raw.removesuffix(b"\0")).split("\0")
    # Escape terminal controls before displaying client arguments.
    return " ".join(shlex.quote(arg) if arg.isprintable() else repr(arg) for arg in args)


def peer_pid(connection):
    credentials = struct.Struct("iII")
    peer = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size)
    pid, uid, _ = credentials.unpack(peer)
    if uid != os.getuid():
        raise ValueError("Access denied")
    return pid


def requester(connection):
    client_pid = peer_pid(connection)
    pid = client_pid
    process = "unknown"
    session = None
    # Follow parents only to identify the Codex session for timed grants.
    for _ in range(12):
        if pid <= 0:
            break
        proc = Path(f"/proc/{pid}")
        try:
            # The comm field can contain spaces and closing parentheses.
            stat_line = (proc / "stat").read_text(errors="replace")
            command, fields = stat_line.rsplit(")", 1)
            name = command.split("(", 1)[1]
            fields = fields.split()  # Starts at field 3 (state).
            parent, started = int(fields[1]), int(fields[19])
        except (OSError, ValueError, IndexError):
            break
        if pid == client_pid:
            process = name
        if name == "codex" and session is None:
            try:
                exe = proc / "exe"
                if exe.readlink().name == "codex":
                    info = exe.stat()
                    session = (pid, started, info.st_dev, info.st_ino)
                    break
            except OSError:
                pass
        pid = parent
    details = f"Process: {process!r} (PID {client_pid}, UID {os.getuid()})"
    return f"{details}\nCommand: {command_line(client_pid)}", session


def parse_request(payload):
    if isinstance(payload, str):  # Older clients send just the entry path.
        payload = {"entry": payload}
    if not isinstance(payload, dict) or ("search" in payload) == ("entry" in payload):
        raise ValueError("Expected one search term or entry path")
    searching = "search" in payload
    value = payload["search" if searching else "entry"]
    reason = payload.get("reason", "")
    if not isinstance(reason, str):
        raise ValueError("Invalid reason")
    entries = value if not searching and isinstance(value, list) else [value]
    if not entries:
        raise ValueError("Expected at least one entry")
    for name in entries:
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise ValueError("Invalid search term or entry path")
        if not searching and ('"' in name or '\\' in name):
            raise ValueError("Unsupported entry name")
    return searching, value, reason


def approve(connection, searching, value, reason, grants, terminal_input, terminal):
    details, session = requester(connection)
    now = time.clock_gettime(time.CLOCK_BOOTTIME)
    for key, expiry in list(grants.items()):
        if expiry <= now:
            del grants[key]
    key = (session, value) if session and not searching and isinstance(value, str) else None
    action = "Search entry paths for" if searching else "Password request for"
    terminal.write(f"\n{action} {value!r}\n{details}\n")
    if reason:
        terminal.write(f"Client reason: {reason!r}\n")
    if key in grants:
        print(f"Allowed by 15-minute grant for Codex PID {session[0]}.", file=terminal, flush=True)
        return None

    if key:
        terminal.write(f"y = once, 15 = allow this entry for Codex PID {session[0]} for 15 minutes, N = deny\n")
    choices = "y/15/N" if key else "y/N"
    terminal.write(f"\aAllow? [{choices}] ")
    terminal.flush()
    choice = terminal_input.readline().strip().lower()
    if choice == "15" and key:
        print("Approved for 15 minutes.", file=terminal, flush=True)
        return key
    if choice != "y":
        print("Access denied.", file=terminal, flush=True)
        raise ValueError("Access denied")
    print("Approved once.", file=terminal, flush=True)
    return None


def serve_requests(process, prompt, terminal_input, terminal):
    grants = {}
    SOCKET.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(SOCKET))
        try:
            server.listen()
            print("Vault unlocked. Approve requests here. Ctrl+C to lock.", file=terminal, flush=True)
            while True:
                connection, _ = server.accept()
                with connection, connection.makefile("rb") as request:
                    connection.settimeout(5)
                    try:
                        line = request.readline(4096)
                        if not line:
                            continue
                        if not line.endswith(b"\n"):
                            raise ValueError("Invalid request")
                        searching, value, reason = parse_request(json.loads(line))
                        grant = approve(
                            connection, searching, value, reason, grants, terminal_input, terminal
                        )
                        lookup = search if searching else retrieve
                        connection.sendall(b"1" + lookup(process, prompt, value))
                        if grant:
                            grants[grant] = time.clock_gettime(time.CLOCK_BOOTTIME) + 15 * 60
                    except (ValueError, OSError) as error:
                        try:
                            connection.sendall(b"0" + str(error).encode())
                        except OSError:
                            pass
        finally:
            SOCKET.unlink(missing_ok=True)


def stop_agent(signum, frame):
    raise KeyboardInterrupt


def serve(database):
    os.umask(0o077)
    signal.signal(signal.SIGHUP, stop_agent)
    signal.signal(signal.SIGTERM, stop_agent)
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError(f"Expected a private directory: {DIRECTORY}")

    with open(DIRECTORY / "lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Agent already running") from None

        with open("/dev/tty", "r") as terminal_input, open("/dev/tty", "w") as terminal:
            password = getpass.getpass("Database password: ", stream=terminal)
            print("Unlocking vault...", file=terminal, flush=True)
            with subprocess.Popen(
                ["keepassxc-cli", "open", str(database)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            ) as process:
                try:
                    process.stdin.write(password.encode() + b"\n")
                    process.stdin.flush()
                    del password
                    try:
                        prompt = read_until(process.stdout, b"> ") + b"> "
                    except RuntimeError:
                        raise RuntimeError("Unable to unlock vault. Check the password and database file.") from None
                    serve_requests(process, prompt, terminal_input, terminal)
                finally:
                    process.kill()


def connect_agent(connection, *, wait=False):
    while True:
        try:
            connection.connect(str(SOCKET))
            break
        except (FileNotFoundError, ConnectionRefusedError):
            if not wait:
                raise RuntimeError(
                    "KeePass agent unavailable. Start it with `run_script r/linux/keepass_agent.py start`."
                ) from None
            time.sleep(0.2)
    peer_pid(connection)


def send_request(payload):
    with socket.socket(socket.AF_UNIX) as connection:
        connect_agent(connection)
        connection.sendall(json.dumps(payload).encode() + b"\n")
        with connection.makefile("rb") as response:
            success = response.read(1)
            if success != b"1":
                error = response.read().decode(errors="replace")
                if "search" in payload and error == "Unsupported entry name":
                    raise RuntimeError("Restart the KeePass agent to enable search")
                if isinstance(payload.get("entry"), list) and error == "Invalid search term or entry path":
                    raise RuntimeError("Restart the KeePass agent to request multiple entries")
                raise RuntimeError(error or "Agent disconnected")
            return response.read()


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Match KeePassXC: prevent same-user processes from reading secret memory.
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Unable to protect process memory")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start", help="Unlock and approve requests here until Ctrl+C")
    start.add_argument("database", nargs="?", type=Path, default=DEFAULT_DATABASE)
    commands.add_parser("wait-for-unlock", help="Wait until the agent is unlocked")
    lookup = commands.add_parser("get", help="Request one password and write it to stdout")
    lookup.add_argument("entry", help="Entry path, e.g. Scripts/My API")
    lookup.add_argument("--reason", help="Explain what needs the password. Omit secrets.")
    run = commands.add_parser("run", help="Run a command with approved environment variables")
    run.add_argument("--reason", required=True, help="Explain why the command needs these entries")
    run.add_argument("--env", nargs="+", required=True, metavar="ENTRY")
    run.add_argument("argv", nargs=argparse.REMAINDER, help="-- command [args...]")
    find = commands.add_parser("search", help="List matching entry paths without passwords")
    find.add_argument("query", help="Part of a group or entry name, ignoring case")
    find.add_argument("--reason", help="Explain the search. Omit secrets.")
    args = parser.parse_args()
    try:
        if args.command == "start":
            serve(args.database.expanduser().absolute())
        elif args.command == "wait-for-unlock":
            with socket.socket(socket.AF_UNIX) as connection:
                connect_agent(connection, wait=True)
        elif args.command == "run":
            if len(args.argv) < 2 or args.argv[0] != "--":
                run.error("Expected -- command [args...]")
            if any(not name.isidentifier() for name in args.env):
                run.error("Invalid environment variable name")
            values = json.loads(send_request({"entry": args.env, "reason": args.reason}))
            env = {name: values[name] for name in args.env}
            os.execvpe(args.argv[1], args.argv[1:], {**os.environ, **env})
        else:
            payload = {"search": args.query} if args.command == "search" else {"entry": args.entry}
            payload["reason"] = args.reason or ""
            sys.stdout.buffer.write(send_request(payload))
    except KeyboardInterrupt:
        if args.command != "start":
            parser.exit(130)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
