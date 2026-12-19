"""Run a foreground GUI command on a fresh X11 display with loopback-only VNC."""

import argparse
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
from contextlib import ExitStack, closing, contextmanager

from Xlib import X, display, error


@contextmanager
def virtual_display(size, env):
    # Closing the pipe lets xvfb-run remove its cookie and stop Xvfb, even on Ctrl+C.
    command = [
        "xvfb-run", "-n", "200", "-a", "-s", f"-screen 0 {size}x24 -dpi 96 +extension GLX",
        "sh", "-c", "printenv DISPLAY XAUTHORITY && cat >/dev/null",
    ]
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as xvfb:
        name = xvfb.stdout.readline().strip()
        auth = xvfb.stdout.readline().strip()
        if not name.startswith(":") or not auth:
            sys.exit("Failed to start Xvfb.")
        env.update(DISPLAY=name, XAUTHORITY=auth)
        previous_auth = os.environ.get("XAUTHORITY")
        try:
            os.environ["XAUTHORITY"] = auth
            x = display.Display(name)
        finally:
            if previous_auth is None:
                os.environ.pop("XAUTHORITY", None)
            else:
                os.environ["XAUTHORITY"] = previous_auth
        with closing(x):
            x.screen().root.change_attributes(event_mask=X.SubstructureNotifyMask)
            x.sync()
            yield x


@contextmanager
def launch(command, **kwargs):
    process = subprocess.Popen(command, start_new_session=True, **kwargs)
    try:
        yield process
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def fit_windows(x):
    """Fill the display with normal windows, leaving menus and transient dialogs alone."""
    screen = x.screen()
    normal = x.intern_atom("_NET_WM_WINDOW_TYPE_NORMAL")
    kind = x.intern_atom("_NET_WM_WINDOW_TYPE")
    while x.pending_events():
        event = x.next_event()
        if event.type not in (X.MapNotify, X.UnmapNotify):
            continue
        try:
            if event.type == X.MapNotify:
                if event.override:
                    continue
                window = event.window
                types = window.get_full_property(kind, X.AnyPropertyType)
                if (not types or types.value[0] == normal) and not window.get_wm_transient_for():
                    window.configure(
                        x=0, y=0, border_width=0,
                        width=screen.width_in_pixels, height=screen.height_in_pixels,
                    )
            # Focus the window underneath a dismissed dialog.
            for window in reversed(screen.root.query_tree().children):
                attrs = window.get_attributes()
                if attrs.map_state == X.IsViewable and not attrs.override_redirect:
                    window.set_input_focus(X.RevertToPointerRoot, X.CurrentTime)
                    break
        except error.BadWindow:
            pass  # A short-lived window already closed.
    x.flush()


def run_in_vnc(command, *, port=None, size="1024x768", title=None):
    """Run one foreground command. The session ends when the command exits."""
    if not re.fullmatch(r"[1-9]\d{0,3}x[1-9]\d{0,3}", size):
        sys.exit("--size must be WIDTHxHEIGHT")
    if port is not None and not 1 <= port <= 65535:
        sys.exit("--port must be between 1 and 65535")

    env = os.environ.copy()
    for name in ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DBUS_SESSION_BUS_ADDRESS", "SESSION_MANAGER"):
        env.pop(name, None)
    env["XDG_SESSION_TYPE"] = "x11"

    port_args = ["-rfbport", str(port)] if port else ["-autoport", "5902"]
    with ExitStack() as stack:
        work = stack.enter_context(tempfile.TemporaryDirectory(prefix="vnc-"))
        env["XDG_RUNTIME_DIR"] = work
        x = stack.enter_context(virtual_display(size, env))
        # -localhost also filters client addresses, including forwarded WireGuard peers.
        vnc = [
            "x11vnc", "-norc", "-q", "-display", env["DISPLAY"],
            "-auth", env["XAUTHORITY"], "-desktop", title or os.path.basename(command[0]),
            "-listen", "127.0.0.1", "-nolookup", "-no6", "-noipv6",
            "-rfbportv6", "0", *port_args, "-nopw", "-forever", "-safer", "-nocmds",
            "-nosel", "-noxdamage",
        ]
        log = stack.enter_context(tempfile.TemporaryFile(mode="w+"))
        server = stack.enter_context(launch(vnc, env=env, stdout=subprocess.PIPE, stderr=log, text=True))
        line = server.stdout.readline()
        if not line.startswith("PORT="):
            log.seek(0)
            sys.exit(log.read().strip() or "x11vnc could not start.")
        port = int(line[5:])
        app = stack.enter_context(launch(command, env=env))
        print(
            f"VNC 127.0.0.1:{port}  X11 {x.get_display_name()}  "
            "No password",
            flush=True,
        )
        while app.poll() is None:
            if server.poll() is not None:
                log.seek(0)
                sys.exit(log.read().strip() or "x11vnc exited unexpectedly.")
            fit_windows(x)
            select.select([x], [], [], 0.5)
        return app.returncode


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples
  run_script r/linux/run_in_vnc.py xclock
  run_script r/linux/run_in_vnc.py --size 1024x768 -- xterm -fa Monospace

Requires xvfb-run, Xvfb, xauth, x11vnc and python-xlib. No window manager is needed.
VNC has no password and listens on loopback only.
Use an existing SSH tunnel or WireGuard forwarding. Close the app or press Ctrl+C to stop.""",
    )
    parser.add_argument("--port", type=int, help="VNC port (default: first free from 5902)")
    parser.add_argument("--size", default="1024x768", help="WIDTHxHEIGHT (default: 1024x768)")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="app and its arguments")
    args = parser.parse_args()
    if args.command[:1] == ["--"]:
        args.command.pop(0)
    if not args.command:
        parser.error("provide a foreground command, e.g. xclock")
    return run_in_vnc(**vars(args))


if __name__ == "__main__":
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, lambda *_: sys.exit(0))
    try:
        sys.exit(main())
    except OSError as exc:
        sys.exit(str(exc))
