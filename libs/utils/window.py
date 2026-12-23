import ctypes
import ctypes.util
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple, cast

from .spinner import SPINNER_CHARS
from .tmux import DESKTOP_TMUX_TARGET, is_in_tmux

TITLE_MATCH_MODE_EXACT = 0
TITLE_MATCH_MODE_PARTIAL = 1
TITLE_MATCH_MODE_START_WITH = 2
TITLE_MATCH_MODE_REGEX = 3
TITLE_MATCH_MODE_START_OR_END_WITH = 4
TITLE_MATCH_MODE_END_WITH = 5
TITLE_MATCH_MODE_DEFAULT = TITLE_MATCH_MODE_START_OR_END_WITH

TITLE_DIVIDER = " - "

WindowStatus = Literal["normal", "success", "waiting", "error", "running"]

_WINDOW_STATUS_PRIORITY: Dict[WindowStatus, int] = {
    "waiting": 0,
    "success": 1,
    "error": 2,
    "running": 3,
    "normal": 4,
}

_WINDOW_STATUS_SYMBOLS: Dict[WindowStatus, str] = {
    "success": "✓✳",
    "waiting": "‽",
    "running": "⧗⠂⠐",
}

class WindowItem:
    def __init__(
        self,
        id,
        title,
        options: Optional[Dict[str, str]] = None,
        created: Optional[int] = None,
        bell: bool = False,
    ):
        self.id = id
        self.title = title
        self.options = options or {}
        self.created = created
        self.bell = bell

    def get_status(self, script_status: Dict[str, str]) -> WindowStatus:
        if self.bell:
            return "waiting"

        if any(character in self.title for character in SPINNER_CHARS):
            return "running"

        for status, symbols in _WINDOW_STATUS_SYMBOLS.items():
            if any(s in self.title for s in symbols):
                return status

        title = self.title.split(TITLE_DIVIDER)[0]
        val = script_status.get(title, "normal")
        if val in _WINDOW_STATUS_PRIORITY:
            return cast(WindowStatus, val)
        return "normal"

    def __str__(self):
        return self.title


def _get_windows_linux(*, include_switcher: bool = False) -> List[WindowItem]:
    bad_window_error = "BadWindow (invalid Window parameter)"
    max_attempts = 3
    retry_delay_seconds = 0.05

    try:
        for attempt in range(1, max_attempts + 1):
            proc = subprocess.run(
                ["wmctrl", "-l"],
                text=True,
                capture_output=True,
            )

            if proc.returncode == 0:
                break

            is_transient_bad_window = bad_window_error in proc.stderr
            if is_transient_bad_window and attempt < max_attempts:
                time.sleep(retry_delay_seconds)
                continue

            logging.warning(
                "wmctrl -l failed after %d attempt(s): returncode=%d "
                "stdout=%r stderr=%r",
                attempt,
                proc.returncode,
                proc.stdout,
                proc.stderr,
            )
            return []

        output = proc.stdout
        windows = []
        for line in output.strip().splitlines():
            # Format: 0x03400003  0 ross-pc title
            parts = line.split(None, 3)
            if len(parts) >= 3:
                window_id = parts[0]
                title = parts[3] if len(parts) == 4 else ""
                if not include_switcher and title.startswith("win_switcher"):
                    continue
                windows.append(WindowItem(id=window_id, title=title))
        return windows
    except Exception:
        logging.exception("wmctrl -l raised an exception")
        return []


def _get_windows_win() -> List[WindowItem]:
    """
    Get all top-level windows.
    """
    assert sys.platform == "win32"

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    GW_OWNER = 4
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    DWMWA_CLOAKED = 14

    windows = []
    hwnd = user32.GetTopWindow(None)
    while hwnd:
        is_visible = user32.IsWindowVisible(hwnd)
        title_length = user32.GetWindowTextLengthW(hwnd)
        owner = user32.GetWindow(hwnd, GW_OWNER)
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)

        # Hidden by the system (like background Settings or Input Experience).
        cloaked = ctypes.c_int(0)
        dwmapi.DwmGetWindowAttribute(
            hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )

        if (
            is_visible
            and title_length > 0
            and owner == 0
            and not (ex_style & WS_EX_TOOLWINDOW)
            and cloaked.value == 0
        ):
            buff = ctypes.create_unicode_buffer(title_length + 1)
            user32.GetWindowTextW(hwnd, buff, title_length + 1)
            title = buff.value
            if not title.startswith("win_switcher"):
                windows.append(WindowItem(id=hwnd, title=title))

        hwnd = user32.GetWindow(hwnd, 2)

    return windows


def _tmux_pane_user_options(pane_ids: List[str]) -> Dict[str, Dict[str, str]]:
    """Every user option (@name) set on each pane, in one tmux call."""
    args = ["tmux"]
    for pane_id in pane_ids:
        args += ["display", "-p", "-t", pane_id, "#{pane_id}", ";"]
        args += ["show", "-p", "-t", pane_id, ";"]
    output = subprocess.check_output(args[:-1], text=True, stderr=subprocess.DEVNULL)
    options: Dict[str, Dict[str, str]] = {}
    pane_options: Dict[str, str] = {}
    for line in output.splitlines():
        if line.startswith("%"):
            pane_options = options.setdefault(line, {})
        elif line.startswith("@"):
            name_value = shlex.split(line)
            if len(name_value) == 2 and name_value[1]:
                pane_options[name_value[0]] = name_value[1]
    return options


def _process_start_times(pids: List[str]) -> Dict[str, int]:
    proc = subprocess.run(
        ["ps", "-o", "pid=,lstart=", "-p", ",".join(pids)],
        capture_output=True,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    start_times = {}
    for line in proc.stdout.splitlines():
        pid, lstart = line.split(None, 1)
        start_times[pid] = int(
            time.mktime(time.strptime(lstart.strip(), "%a %b %d %H:%M:%S %Y"))
        )
    return start_times


def _get_windows_tmux() -> List[WindowItem]:
    try:
        output = subprocess.check_output(
            [
                "tmux",
                "list-windows",
                "-a",
                "-F",
                "#{window_id}\t#{pane_id}\t#{P:#{pane_pid} }\t#{window_bell_flag}\t#{window_name}",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return []

    rows = {}
    bell_windows = set()
    for line in output.split("\n"):
        fields = line.split("\t", 4)
        if len(fields) == 5:
            window_id, pane_id, pane_pids, bell, name = fields
            if name != "win_switcher":
                rows[window_id] = (pane_id, pane_pids.split(), name)
                if bell == "1":
                    bell_windows.add(window_id)
    if not rows:
        return []

    try:
        options = _tmux_pane_user_options([pane_id for pane_id, _, _ in rows.values()])
    except (subprocess.CalledProcessError, ValueError):
        options = {}
    try:
        start_times = _process_start_times(
            [pid for _, pids, _ in rows.values() for pid in pids]
        )
    except (OSError, ValueError):
        start_times = {}
    return [
        WindowItem(
            id=f"tmux:{window_id}",
            title=name,
            options=options.get(pane_id),
            bell=window_id in bell_windows,
            # tmux has no window creation time. The oldest pane shell start stands in.
            created=min(
                (start_times[pid] for pid in pids if pid in start_times),
                default=None,
            ),
        )
        for window_id, (pane_id, pids, name) in rows.items()
    ]


def _tmux_client_x11_ids(target: Optional[str] = None) -> List[int]:
    args = ["tmux", "list-clients", "-F", "#{client_pid}"]
    if target:
        args.extend(["-t", target])
    client_pids = subprocess.check_output(args, stderr=subprocess.PIPE, text=True).split()
    display = os.fsencode(f"DISPLAY={os.environ['DISPLAY']}")
    window_ids = []
    for pid in client_pids:
        # X11 terminals such as Alacritty export their window ID to tmux.
        try:
            env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if display not in env:
            continue
        value = next(
            (entry.partition(b"=")[2] for entry in env if entry.startswith(b"WINDOWID=")),
            b"",
        )
        if value:
            try:
                window_ids.append(int(value, 0))
            except ValueError:
                continue
    return window_ids


def show_desktop_tmux_session(target: str = DESKTOP_TMUX_TARGET) -> None:
    client_windows = _tmux_client_x11_ids(target)
    if client_windows:
        windows = {
            int(window.id, 16): window.id
            for window in _get_windows_linux(include_switcher=True)
        }
        for client_window in client_windows:
            if (window := windows.get(client_window)) and activate_window(window) is None:
                return
    subprocess.Popen(
        ["alacritty", "-e", "tmux", "attach-session", "-t", target],
        start_new_session=True,
    )


class _DarwinWindowAPI:
    _instance = None

    def __init__(self):
        self._cf = ctypes.cdll.LoadLibrary(ctypes.util.find_library("CoreFoundation"))
        self._ax = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework"
            "/ApplicationServices"
        )
        _objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))

        _objc.objc_getClass.restype = ctypes.c_void_p
        _objc.objc_getClass.argtypes = [ctypes.c_char_p]
        _objc.sel_registerName.restype = ctypes.c_void_p
        _objc.sel_registerName.argtypes = [ctypes.c_char_p]

        self._msg = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(
            ("objc_msgSend", _objc)
        )
        self._msg_ulong = ctypes.CFUNCTYPE(
            ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", _objc))
        self._msg_int = ctypes.CFUNCTYPE(
            ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", _objc))
        self._msg_long = ctypes.CFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", _objc))
        self._msg_idx = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        )(("objc_msgSend", _objc))

        self._cf.CFStringGetCStringPtr.restype = ctypes.c_char_p
        self._cf.CFStringGetCStringPtr.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        self._cf.CFStringGetLength.restype = ctypes.c_long
        self._cf.CFStringGetLength.argtypes = [ctypes.c_void_p]
        self._cf.CFStringGetCString.restype = ctypes.c_bool
        self._cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        self._cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        self._cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        self._cf.CFArrayGetCount.restype = ctypes.c_long
        self._cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        self._cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
        self._cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        self._cf.CFRelease.argtypes = [ctypes.c_void_p]

        self._ax.AXUIElementCreateApplication.restype = ctypes.c_void_p
        self._ax.AXUIElementCreateApplication.argtypes = [ctypes.c_int32]
        self._ax.AXUIElementCopyAttributeValue.restype = ctypes.c_int32
        self._ax.AXUIElementCopyAttributeValue.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        self._ax.AXUIElementPerformAction.restype = ctypes.c_int32
        self._ax.AXUIElementPerformAction.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]

        self._msg_bool_ulong = ctypes.CFUNCTYPE(
            ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong
        )(("objc_msgSend", _objc))
        self._msg_ptr = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        )(("objc_msgSend", _objc))
        self._msg_ptr_int = ctypes.CFUNCTYPE(
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int32
        )(("objc_msgSend", _objc))

        self._sel = lambda s: _objc.sel_registerName(s.encode())
        self._cls = lambda s: _objc.objc_getClass(s.encode())
        self._kAXWindows = self._cfstr("AXWindows")
        self._kAXTitle = self._cfstr("AXTitle")
        self._kAXRaise = self._cfstr("AXRaise")
        self._kAXClose = self._cfstr("AXPress")
        self._kAXCloseButton = self._cfstr("AXCloseButton")

        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        self._msg(self._cls("NSApplication"), self._sel("sharedApplication"))

    @classmethod
    def get(cls) -> "_DarwinWindowAPI":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _cfstr(self, s):
        return self._cf.CFStringCreateWithCString(None, s.encode(), 0x08000100)

    def _pystr(self, ref):
        if not ref:
            return ""
        p = self._cf.CFStringGetCStringPtr(ref, 0x08000100)
        if p:
            return p.decode("utf-8")
        length = self._cf.CFStringGetLength(ref)
        buf = ctypes.create_string_buffer(length * 4 + 1)
        if self._cf.CFStringGetCString(ref, buf, length * 4 + 1, 0x08000100):
            return buf.value.decode("utf-8")
        return ""

    def _run_loop_tick(self):
        run_loop = self._msg(self._cls("NSRunLoop"), self._sel("currentRunLoop"))
        date = self._msg(self._cls("NSDate"), self._sel("date"))
        self._msg_ptr(run_loop, self._sel("runUntilDate:"), date)

    def _iter_windows(self):
        # Without this, runningApplications returns a stale cache missing newly launched apps.
        self._run_loop_tick()
        workspace = self._msg(self._cls("NSWorkspace"), self._sel("sharedWorkspace"))
        apps = self._msg(workspace, self._sel("runningApplications"))
        app_count = self._msg_ulong(apps, self._sel("count"))

        for i in range(app_count):
            app = self._msg_idx(apps, self._sel("objectAtIndex:"), i)
            if self._msg_long(app, self._sel("activationPolicy")) != 0:
                continue
            pid = self._msg_int(app, self._sel("processIdentifier"))

            app_name = self._pystr(self._msg(app, self._sel("localizedName")))

            ax_app = self._ax.AXUIElementCreateApplication(pid)
            if not ax_app:
                continue

            wins_ref = ctypes.c_void_p()
            err = self._ax.AXUIElementCopyAttributeValue(
                ax_app, self._kAXWindows, ctypes.byref(wins_ref)
            )
            if err != 0 or not wins_ref.value:
                self._cf.CFRelease(ax_app)
                continue

            try:
                win_count = self._cf.CFArrayGetCount(wins_ref)
                for j in range(win_count):
                    win = self._cf.CFArrayGetValueAtIndex(wins_ref, j)
                    title = ""
                    title_ref = ctypes.c_void_p()
                    err = self._ax.AXUIElementCopyAttributeValue(
                        win, self._kAXTitle, ctypes.byref(title_ref)
                    )
                    if err == 0 and title_ref.value:
                        title = self._pystr(title_ref.value).strip()
                        self._cf.CFRelease(title_ref)
                    # Fall back to the app name when the window has no title.
                    if not title:
                        title = app_name
                    if title:
                        yield app, ax_app, wins_ref, win, title, pid, j + 1
            finally:
                self._cf.CFRelease(wins_ref)
                self._cf.CFRelease(ax_app)

    def get_windows(self) -> List[WindowItem]:
        windows: List[WindowItem] = []
        for _, _, _, _, title, pid, win_index in self._iter_windows():
            if not title.startswith("win_switcher"):
                windows.append(WindowItem(id=f"darwin:{pid}:{win_index}", title=title))
        return windows

    def _activate_ax_window(self, app, win):
        self._ax.AXUIElementPerformAction(win, self._kAXRaise)
        self._msg_bool_ulong(app, self._sel("activateWithOptions:"), 1 << 1)

    def activate_window(self, pid: int, win_index: int) -> Optional[str]:
        for app, _, _, win, _, w_pid, w_idx in self._iter_windows():
            if w_pid == pid and w_idx == win_index:
                self._activate_ax_window(app, win)
                return None
        return f"Window not found: {pid}:{win_index}"

    def activate_window_by_title(self, match_fn) -> bool:
        for app, _, _, win, title, _, _ in self._iter_windows():
            if match_fn(title):
                self._activate_ax_window(app, win)
                return True
        return False

    def close_window(self, pid: int, win_index: int) -> Optional[str]:
        for _, _, _, win, _, w_pid, w_idx in self._iter_windows():
            if w_pid == pid and w_idx == win_index:
                close_btn_ref = ctypes.c_void_p()
                err = self._ax.AXUIElementCopyAttributeValue(
                    win, self._kAXCloseButton, ctypes.byref(close_btn_ref)
                )
                if err == 0 and close_btn_ref.value:
                    self._ax.AXUIElementPerformAction(close_btn_ref, self._kAXClose)
                    self._cf.CFRelease(close_btn_ref)
                    return None
                return f"No close button for: {pid}:{win_index}"
        return f"Window not found: {pid}:{win_index}"


def _get_windows_darwin() -> List[WindowItem]:
    try:
        return _DarwinWindowAPI.get().get_windows()
    except Exception:
        return []


def get_windows(
    script_status: Optional[Dict[str, str]] = None,
    *,
    include_tmux: bool = False,
) -> List[WindowItem]:
    windows: List[WindowItem] = []
    if is_in_tmux():
        windows = _get_windows_tmux()
    elif sys.platform == "linux":
        windows = _get_windows_linux()
        if include_tmux and os.environ.get("DISPLAY"):
            tmux_windows = _get_windows_tmux()
            if tmux_windows:
                try:
                    client_windows = set(_tmux_client_x11_ids())
                except (OSError, subprocess.CalledProcessError):
                    client_windows = set()
                windows = tmux_windows + [
                    window for window in windows if int(window.id, 16) not in client_windows
                ]
    elif sys.platform == "win32":
        windows = _get_windows_win()
    elif sys.platform == "darwin":
        windows = _get_windows_darwin()

    if script_status:
        windows.sort(
            key=lambda x: (_WINDOW_STATUS_PRIORITY.get(x.get_status(script_status), 4),)
        )

    return windows


def activate_window(win_id) -> Optional[str]:
    if isinstance(win_id, str) and win_id.startswith("tmux:"):
        _, window_id = win_id.split(":", 1)
        if not is_in_tmux():
            try:
                session_id = subprocess.check_output(
                    ["tmux", "display-message", "-p", "-t", window_id, "#{session_id}"],
                    stderr=subprocess.PIPE,
                    text=True,
                ).strip()
                subprocess.run(
                    ["tmux", "select-window", "-t", f"{session_id}:{window_id}"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                show_desktop_tmux_session(session_id)
            except subprocess.CalledProcessError as error:
                return error.stderr.strip() or "Could not open tmux window"
            except OSError as error:
                return str(error)
            return None
        cp = subprocess.run(
            [
                "tmux",
                "display-message",
                "-p",
                "-t",
                window_id,
                "#{session_name}:#{window_index}",
            ],
            capture_output=True,
            text=True,
        )
        if cp.returncode != 0:
            return cp.stderr.splitlines()[0] if cp.stderr else "Error"
        target = cp.stdout.strip()
        session, _, window_index = target.rpartition(":")

        if window_index != "1":
            cp = subprocess.run(
                ["tmux", "move-window", "-b", "-s", target, "-t", f"{session}:1"],
                capture_output=True,
                text=True,
            )
            if cp.returncode != 0:
                return cp.stderr.splitlines()[0] if cp.stderr else "Error"

        cp = subprocess.run(
            ["tmux", "select-window", "-t", f"{session}:1"],
            capture_output=True,
            text=True,
        )
        if cp.returncode != 0:
            return cp.stderr.splitlines()[0] if cp.stderr else "Error"
    elif sys.platform == "win32":
        user32 = ctypes.windll.user32

        hwnd = win_id
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE

        # Use the "Alt" key hack to bypass focus stealing restrictions
        # 0x12 is VK_MENU (Alt key)
        user32.keybd_event(0x12, 0, 0, 0)  # Alt Down
        user32.SetForegroundWindow(hwnd)
        user32.keybd_event(0x12, 0, 2, 0)  # Alt Up
    elif sys.platform == "linux":
        cp = subprocess.run(
            ["wmctrl", "-i", "-a", win_id], capture_output=True, text=True
        )
        if cp.returncode != 0:
            return cp.stderr.splitlines()[0] if cp.stderr else "Error"
    elif isinstance(win_id, str) and win_id.startswith("darwin:"):
        _, pid_str, win_index = win_id.split(":", 2)
        try:
            return _DarwinWindowAPI.get().activate_window(int(pid_str), int(win_index))
        except Exception as e:
            return str(e)
    return None


def close_window(win_id) -> Optional[str]:
    if isinstance(win_id, str) and win_id.startswith("tmux:"):
        target = win_id[len("tmux:") :]
        cp = subprocess.run(
            ["tmux", "kill-window", "-t", target], capture_output=True, text=True
        )
        return cp.stderr.splitlines()[0] if cp.returncode != 0 and cp.stderr else None
    elif sys.platform == "win32":
        user32 = ctypes.windll.user32
        WM_CLOSE = 0x10
        user32.PostMessageW(win_id, WM_CLOSE, 0, 0)
        return None
    elif sys.platform == "linux":
        cp = subprocess.run(
            ["wmctrl", "-i", "-c", win_id], capture_output=True, text=True
        )
        return cp.stderr.splitlines()[0] if cp.returncode != 0 and cp.stderr else None
    elif isinstance(win_id, str) and win_id.startswith("darwin:"):
        _, pid_str, win_index = win_id.split(":", 2)
        try:
            return _DarwinWindowAPI.get().close_window(int(pid_str), int(win_index))
        except Exception as e:
            return str(e)
    return None


def _activate_window_win(hwnd):
    # Define the WINDOWPLACEMENT structure
    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_uint),
            ("flags", ctypes.c_uint),
            ("showCmd", ctypes.c_uint),
            ("ptMinPosition", ctypes.c_long * 2),
            ("ptMaxPosition", ctypes.c_long * 2),
            ("rcNormalPosition", ctypes.c_long * 4),
            ("rcDevice", ctypes.c_long * 4),
        ]

    user32 = ctypes.windll.user32
    GetWindowPlacement = user32.GetWindowPlacement
    ShowWindow = user32.ShowWindow
    SetForegroundWindow = user32.SetForegroundWindow

    # Get the window placement
    place = WINDOWPLACEMENT()
    place.length = ctypes.sizeof(WINDOWPLACEMENT)
    GetWindowPlacement(hwnd, ctypes.byref(place))

    # Restore window if window is minimized
    SW_SHOWMINIMIZED = 2
    SW_RESTORE = 9
    if place.showCmd == SW_SHOWMINIMIZED:
        ShowWindow(hwnd, SW_RESTORE)

    # Set the window to the foreground
    SetForegroundWindow(hwnd)


def _activate_window_darwin(
    name: str,
    match_mode: int = TITLE_MATCH_MODE_DEFAULT,
) -> bool:
    if match_mode == TITLE_MATCH_MODE_REGEX:
        patt = re.compile(name)

    def _matches(title: str) -> bool:
        if match_mode == TITLE_MATCH_MODE_EXACT:
            return title == name
        elif match_mode == TITLE_MATCH_MODE_START_WITH:
            return title.startswith(name)
        elif match_mode == TITLE_MATCH_MODE_END_WITH:
            return title.endswith(name)
        elif match_mode == TITLE_MATCH_MODE_REGEX:
            return bool(re.search(patt, title))
        elif match_mode == TITLE_MATCH_MODE_START_OR_END_WITH:
            return title.startswith(name) or title.endswith(name)
        else:
            return name in title

    try:
        return _DarwinWindowAPI.get().activate_window_by_title(_matches)
    except Exception:
        pass
    return False


def _control_window(
    name,
    cmd: Literal["activate", "close"],
    match_mode=TITLE_MATCH_MODE_DEFAULT,
):
    if sys.platform == "win32":
        from ctypes.wintypes import BOOL, HWND, LPARAM

        user32 = ctypes.windll.user32

        if match_mode == TITLE_MATCH_MODE_REGEX:
            patt = re.compile(name)

        hwnds = []  # matched hwnds

        active_hwnd = user32.GetForegroundWindow()

        def should_search_next(hwnd) -> bool:
            if cmd == "activate" and hwnd == active_hwnd:
                # Skip the active window and continue searching for the next match
                return True
            elif cmd == "close":
                # Keep searching
                return True
            else:
                # Stop searching
                return False

        def callback(hwnd, lParam):
            length = user32.GetWindowTextLengthW(hwnd) + 1
            buffer = ctypes.create_unicode_buffer(length)
            user32.GetWindowTextW(hwnd, buffer, length)
            win_title = str(buffer.value)
            if match_mode == TITLE_MATCH_MODE_EXACT and name == win_title:
                hwnds.append(hwnd)
                return should_search_next(hwnd=hwnd)
            elif match_mode == TITLE_MATCH_MODE_PARTIAL and name in win_title:
                hwnds.append(hwnd)
                return should_search_next(hwnd=hwnd)
            elif match_mode == TITLE_MATCH_MODE_START_WITH and win_title.startswith(
                name
            ):
                hwnds.append(hwnd)
                return should_search_next(hwnd=hwnd)
            elif match_mode == TITLE_MATCH_MODE_END_WITH and win_title.endswith(name):
                hwnds.append(hwnd)
                return should_search_next(hwnd=hwnd)
            elif match_mode == TITLE_MATCH_MODE_REGEX and re.search(patt, win_title):
                hwnds.append(hwnd)
                return should_search_next(hwnd=hwnd)
            elif match_mode == TITLE_MATCH_MODE_START_OR_END_WITH and (
                win_title.startswith(name) or win_title.endswith(name)
            ):
                hwnds.append(hwnd)
                return should_search_next(hwnd=hwnd)
            else:
                return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)
        user32.EnumWindows(WNDENUMPROC(callback), 42)

        for hwnd in hwnds:
            if cmd == "activate":
                if hwnd != active_hwnd:
                    _activate_window_win(hwnd)
                    break
            elif cmd == "close":
                WM_CLOSE = 0x10
                user32.PostMessageA(hwnd, WM_CLOSE, 0, 0)
            else:
                raise Exception("Invalid cmd parameter: %s" % cmd)
        return len(hwnds) > 0  # has any matches

    elif sys.platform == "linux":
        if os.environ.get("XDG_SESSION_TYPE", None) == "wayland" and shutil.which(
            "swaymsg"
        ):
            if cmd == "activate":
                return 0 == subprocess.call(
                    [
                        "swaymsg",
                        f'[title="{name}"] focus',
                    ]
                )
            elif cmd == "close":
                return 0 == subprocess.call(
                    [
                        "swaymsg",
                        f'[title="{name}"] kill',
                    ]
                )
            else:
                raise Exception("Invalid cmd parameter: %s" % cmd)

        elif os.environ.get("DISPLAY", None) and shutil.which("wmctrl"):
            return 0 == subprocess.call(
                [
                    "bash",
                    os.path.abspath(
                        os.path.dirname(__file__)
                        + "/../../scripts/r/linux/control_window_by_title.sh"
                    ),
                    name,
                    str(match_mode),
                    cmd,
                ]
            )

        else:
            logging.warning("Cannot %s window, window manager is not supported" % cmd)
            return

    elif sys.platform == "darwin":
        if cmd == "activate":
            return _activate_window_darwin(name=name, match_mode=match_mode)
        elif cmd == "close":
            logging.warning("Cannot close window on macos")
        else:
            raise Exception("Invalid cmd parameter: %s" % cmd)

    return False


def activate_window_by_name(name, match_mode=TITLE_MATCH_MODE_DEFAULT):
    return _control_window(name=name, cmd="activate", match_mode=match_mode)


def activate_window_by_class(name: str) -> bool:
    """Activate an X11 window matching a WM_CLASS component exactly."""
    if sys.platform != "linux" or not os.environ.get("DISPLAY"):
        return False
    if not shutil.which("wmctrl"):
        return False

    proc = subprocess.run(
        ["wmctrl", "-lx"],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        logging.warning("wmctrl -lx failed: %s", proc.stderr.strip())
        return False

    expected_class = name.casefold()
    for line in reversed(proc.stdout.splitlines()):
        # wmctrl -lx columns: window-id desktop instance.class host title
        parts = line.split(None, 4)
        if len(parts) < 3:
            continue
        wm_class = parts[2]
        instance_name, separator, class_name = wm_class.rpartition(".")
        candidates = {wm_class.casefold(), class_name.casefold()}
        if separator:
            candidates.add(instance_name.casefold())
        if expected_class not in candidates:
            continue
        return subprocess.call(["wmctrl", "-i", "-a", parts[0]]) == 0

    return False


def close_window_by_name(name, match_mode=TITLE_MATCH_MODE_DEFAULT):
    return _control_window(name=name, cmd="close", match_mode=match_mode)


def get_window_rect(
    window_name: Optional[str] = None,
) -> Optional[Tuple[int, int, int, int]]:
    if sys.platform == "linux":
        try:
            if window_name:
                cmd = ["xwininfo", "-name", window_name]
            else:
                window_id_proc = subprocess.run(
                    ["xdotool", "getactivewindow"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                window_id = window_id_proc.stdout.strip()
                cmd = ["xwininfo", "-id", window_id]
            proc = subprocess.run(
                cmd,
                check=True,
                capture_output=True,
                text=True,
            )
        except subprocess.CalledProcessError:
            return None
        output = proc.stdout

        x_match = re.search(r"Absolute upper-left X:\s+(-?\d+)", output)
        y_match = re.search(r"Absolute upper-left Y:\s+(-?\d+)", output)
        width_match = re.search(r"Width:\s+(\d+)", output)
        height_match = re.search(r"Height:\s+(\d+)", output)
        if not x_match or not y_match or not width_match or not height_match:
            raise Exception("Unable to parse xwininfo output")
        return (
            int(x_match.group(1)),
            int(y_match.group(1)),
            int(width_match.group(1)),
            int(height_match.group(1)),
        )
    else:
        raise NotImplementedError


def _set_window_rect_win(left: int, top: int, width: int, height: int, hwnd=None):
    if not sys.platform == "win32":
        raise Exception("The function is only supported on Windows")

    if hwnd is None:
        hwnd = ctypes.windll.user32.GetForegroundWindow()

    logging.debug("set window pos")
    ctypes.windll.user32.SetProcessDPIAware()
    ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    ctypes.windll.user32.SetForegroundWindow(hwnd)

    arect = ctypes.wintypes.RECT()
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    ret = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        ctypes.wintypes.HWND(hwnd),
        ctypes.wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
        ctypes.byref(arect),
        ctypes.sizeof(arect),
    )
    if ret != 0:
        raise Exception("DwmGetWindowAttribute failed")

    rect = ctypes.wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
    dx = rect.left - arect.left
    dy = rect.top - arect.top
    dw = rect.right - arect.right - dx
    dh = rect.bottom - arect.bottom - dy
    ctypes.windll.user32.MoveWindow(
        hwnd, left + dx, top + dy, width + dw, height + dh, True
    )

    time.sleep(0.1)


def set_window_rect(left: int, top: int, width: int, height: int, hwnd=None):
    if sys.platform == "win32":
        _set_window_rect_win(left=left, top=top, width=width, height=height, hwnd=hwnd)
    else:
        subprocess.check_call(
            [
                "awesome-client",
                (
                    f'local awful = require("awful"); '
                    f"local c = client.focus; "
                    f"if c then "
                    f"c.floating = true; "
                    f"c:geometry({{ width = {width}, height = {height} }}); "
                    f"awful.placement.centered(c, {{ honor_workarea = true }}) "
                    f"end"
                ),
            ]
        )
    time.sleep(1)
