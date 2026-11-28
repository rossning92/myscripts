import curses
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Optional, Set

from _pkgmanager import require_package
from utils.markdown import strip_markdown
from utils.menu import Menu
from utils.notify import get_notifications
from utils.term import hide_terminal_from_taskbar, set_terminal_title
from utils.termux import is_in_termux
from utils.tmux import is_in_tmux
from utils.window import (
    WindowItem,
    WindowStatus,
    activate_window,
    close_window,
    get_windows,
)

_WINDOW_CLOSE_WAIT_SECONDS = 1.0
_AUTO_REFRESH_INTERVAL_SECONDS = 2.0
_ACTIVATE_PROMPT = "activate"
_MAX_TITLE_CHARS = 40
_COLUMN_SEPARATOR = "  "
# Caps option columns that have another column to their right.
_OPTION_WIDTH = 24

_STATUS_TITLE_SGR: Dict[WindowStatus, str] = {
    "success": "32",
    "error": "31",
    "running": "33",
}


class WinSwitcherMenu(Menu[WindowItem]):
    def __init__(self):
        super().__init__(
            prompt=_ACTIVATE_PROMPT,
            items=[],
            line_number=False,
            quick_select=True,
            search_mode=False,
            timeout_sec=_AUTO_REFRESH_INTERVAL_SECONDS,
        )
        self.__auto_refresh_enabled = True
        self.script_status: Dict[str, str] = {}
        self.__visited_success: Set[str] = set()
        self.__pinned: Set[str] = set()
        self.__title_chars = 0
        self.__option_widths: Dict[str, int] = {}
        self.add_command(self.__refresh_windows, hotkey="ctrl+r")
        self.add_command(self.__close_windows, hotkey="delete")
        self.add_command(
            self.__close_windows,
            hotkey="ctrl+x",
            name="close",
            show_in_hotkey_bar=True,
        )
        self.add_command(self.__toggle_pin, hotkey="ctrl+t", name="pin/unpin")

    def on_created(self):
        self.on_focus_gained()

    def __toggle_pin(self):
        titles = {item.title for item in self.get_selected_items()}
        if not titles:
            return
        if titles <= self.__pinned:
            self.__pinned -= titles
            self.set_message("unpinned")
        else:
            self.__pinned |= titles
            self.set_message("pinned")
        self.set_multi_select(False)
        self.__refresh_windows()

    def __get_sort_key(self, w: WindowItem) -> int:
        if w.title in self.__pinned:
            return 2
        status = w.get_status(self.script_status)
        if status in ("waiting", "success"):
            return 0
        if status == "running":
            return 3
        return 4

    def __refresh_windows(
        self, message: Optional[str] = None, *, select_id: Optional[str] = None
    ):
        begin, end = self.get_selected_row_range()
        selected = self.get_selected_item() if begin == end else None

        notifications = get_notifications()
        self.script_status = {
            n["app"]: n.get("hint")
            for n in (notifications or [])
            if isinstance(n, dict) and isinstance(n.get("app"), str)
        }
        self.items = get_windows(script_status=self.script_status)
        for window in self.items:
            activity = window.options.get("@activity")
            if activity:
                window.options["@activity"] = next(
                    iter(strip_markdown(activity).splitlines()), ""
                )
        self.items.sort(key=self.__get_sort_key)
        names = sorted({name for w in self.items for name in w.options})
        self.__option_widths = {
            name: max(len(w.options.get(name, "")) for w in self.items)
            for name in names
        }
        for name in names[:-1]:
            self.__option_widths[name] = min(self.__option_widths[name], _OPTION_WIDTH)

        current_success_titles = {
            w.title
            for w in self.items
            if w.get_status(self.script_status) == "success"
        }
        self.__visited_success &= current_success_titles

        if message:
            self.set_message(message)
        self.refresh()

        rows = {self.items[i].id: row for row, i in enumerate(self.get_item_indices())}
        if select_id in rows:
            self.set_multi_select(False)
            self.set_selected_row(rows[select_id])
        elif selected and selected.id in rows:
            self.set_selected_row(rows[selected.id])

    def __activate_window(self, win_id):
        error = activate_window(win_id)
        if error:
            self.set_message(error)

    def __close_window_by_id(self, win_id) -> Optional[str]:
        return close_window(win_id)

    def __close_windows(self):
        selected_items = list(self.get_selected_items())
        if not selected_items:
            return

        first_row, _ = self.get_selected_row_range()

        error = None
        win_ids_to_wait = []
        for selected in reversed(selected_items):
            err = self.__close_window_by_id(selected.id)
            if err:
                error = err
            else:
                win_ids_to_wait.append(selected.id)

        # Wait briefly for the windows to close
        if win_ids_to_wait:
            timeout = time.time() + _WINDOW_CLOSE_WAIT_SECONDS
            while time.time() < timeout:
                current_ids = {w.id for w in get_windows()}
                win_ids_to_wait = [wid for wid in win_ids_to_wait if wid in current_ids]
                if not win_ids_to_wait:
                    break
                time.sleep(0.1)

        self.set_multi_select(False)
        self.set_selected_row(first_row)
        self.__refresh_windows(message=error)

    def _select_by_shortcut_index(self, index: int) -> bool:
        if self.get_input():
            return False
        return super()._select_by_shortcut_index(index)

    def __send_message(self, window_id: str, message: str):
        if not window_id.startswith("tmux:"):
            self.set_message("Sending requires a tmux window")
            return

        # tmux parses a trailing semicolon as a command separator.
        if message.endswith(";"):
            message = message[:-1] + "\\;"

        target = window_id.removeprefix("tmux:")
        result = subprocess.run(
            [
                "tmux",
                "send-keys", "-t", target, "-l", "--", message,
                ";",
                # Give the terminal app time to finish processing the paste.
                "run-shell", "-d", "0.2",
                ";",
                "send-keys", "-t", target, "Enter",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode:
            self.set_message(result.stderr.strip() or "Could not send message")
            return

        self.clear_input()
        self.set_message("sent")

    def on_enter_pressed(self):
        selected = self.get_selected_item()
        if selected is None:
            return
        if message := self.get_input():
            self.__send_message(selected.id, message)
            return

        self.__activate_window(selected.id)
        if selected.get_status(self.script_status) == "success":
            self.__visited_success.add(selected.title)

    def on_focus_gained(self):
        previous_id = None
        if is_in_tmux() and (pane := os.environ.get("TMUX_PANE")):
            result = subprocess.run(
                [
                    "tmux",
                    "list-windows",
                    "-t",
                    pane,
                    "-f",
                    "#{window_last_flag}",
                    "-F",
                    "#{window_id}",
                ],
                capture_output=True,
                text=True,
            )
            if result.returncode == 0 and (window_id := result.stdout.strip()):
                previous_id = f"tmux:{window_id}"
        self.__refresh_windows(select_id=previous_id)
        self.__auto_refresh_enabled = True

    def on_focus_lost(self):
        self.__auto_refresh_enabled = False

    def on_timeout(self):
        if self.__auto_refresh_enabled:
            self.__refresh_windows()

    def on_escape_pressed(self):
        self.clear_input()

    def on_input_changed(self, text: str) -> None:
        prompt = "send" if text else _ACTIVATE_PROMPT
        if prompt != self.get_prompt():
            self.set_prompt(prompt)

    def _update_screen(self):
        longest_title = max(
            (len(self.items[i].title) for i in self.get_item_indices()), default=0
        )
        self.__title_chars = min(longest_title, _MAX_TITLE_CHARS)
        super()._update_screen()

    def get_item_text(self, item: WindowItem) -> str:
        title = item.title[:_MAX_TITLE_CHARS]
        padding = " " * (self.__title_chars - len(title))
        status = item.get_status(self.script_status)
        if item.title in self.__pinned:
            color = "36"
        elif status == "waiting":
            color = "38;5;208" if getattr(curses, "COLORS", 0) >= 256 else "33"
        else:
            color = _STATUS_TITLE_SGR.get(status)
        if status == "success" and item.title not in self.__visited_success:
            title = f"\x1b[1m{title}\x1b[22m"
        if color:
            title = f"\x1b[{color}m{title}\x1b[39m"
        columns = [
            item.options.get(name, "")[:width].ljust(width)
            for name, width in self.__option_widths.items()
        ]
        while columns and not columns[-1].strip():
            columns.pop()
        options = _COLUMN_SEPARATOR.join(columns).rstrip()
        if options:
            return f"{title}{padding}{_COLUMN_SEPARATOR}{options}"
        return title


if __name__ == "__main__":
    if sys.platform == "linux" and not (is_in_termux() or is_in_tmux()):
        require_package("wmctrl")

    set_terminal_title(Path(__file__).stem)
    hide_terminal_from_taskbar()
    WinSwitcherMenu().exec()
