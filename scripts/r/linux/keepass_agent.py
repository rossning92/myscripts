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
import signal
import socket
import stat
import subprocess
import sys


PR_SET_DUMPABLE = 4

DIRECTORY = Path.home() / ".cache" / "keepass-agent"
SOCKET = DIRECTORY / "socket"


def read_until(stream, suffix):
    data = bytearray()
    while not data.endswith(suffix):
        byte = stream.read(1)
        if not byte:
            raise RuntimeError("KeePassXC session closed")
        data.extend(byte)
    return bytes(data[:-len(suffix)])


def retrieve(process, prompt, entry):
    command = f'show -a Password -- "{entry}"'.encode()
    marker = secrets.token_hex(32).encode()
    process.stdin.write(command + b"\n" + marker + b"\n")
    process.stdin.flush()
    if read_until(process.stdout, b"\n") != command:
        raise RuntimeError("Unexpected KeePassXC response")
    output = read_until(process.stdout, prompt + marker + b"\n" + prompt)
    if not output.endswith(b"\n"):
        raise ValueError("Entry not found")
    return output[:-1]


def serve_requests(process, prompt, terminal_input, terminal):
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
                        if not line.endswith(b"\n"):
                            raise ValueError("Invalid request")
                        entry = json.loads(line)
                        # Reject characters that can change CLI command parsing.
                        if not isinstance(entry, str) or not entry or any(
                            ord(char) < 32 or char in '"\\' for char in entry
                        ):
                            raise ValueError("Unsupported entry name")
                        terminal.write(f"\aAllow password access for {entry!r}? [y/N] ")
                        terminal.flush()
                        if terminal_input.readline().strip().lower() != "y":
                            raise ValueError("Access denied")
                        connection.sendall(b"1" + retrieve(process, prompt, entry))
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


def get(entry):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.connect(str(SOCKET))
        connection.sendall(json.dumps(entry).encode() + b"\n")
        with connection.makefile("rb") as response:
            success = response.read(1)
            if success != b"1":
                raise RuntimeError(response.read().decode(errors="replace") or "Agent disconnected")
            sys.stdout.buffer.write(response.read())


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Match KeePassXC: prevent same-user processes from reading secret memory.
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Unable to protect process memory")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start", help="Unlock the vault and approve requests")
    start.add_argument("database", nargs="?", type=Path, default=Path.home() / "vault/Passwords.kdbx")
    lookup = commands.add_parser("get", help="Request one password and write it to stdout")
    lookup.add_argument("entry", help="Entry path, e.g. Scripts/My API")
    args = parser.parse_args(sys.argv[1:] or ["start"])
    try:
        if args.command == "start":
            serve(args.database.expanduser().absolute())
        else:
            get(args.entry)
    except KeyboardInterrupt:
        if args.command == "get":
            parser.exit(130)
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
