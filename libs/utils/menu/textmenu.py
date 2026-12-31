import os
import re
import shutil
import time
import unicodedata
from functools import lru_cache
from itertools import zip_longest
from typing import Optional, Tuple, Union

from utils.strutil import strip_ansi

from .menu import GUTTER_SIZE, Menu

CODE_BG_COLOR = 236
_CODE_BG = f"\x1b[48;5;{CODE_BG_COLOR}m"
# File starts bold yellow so files stand out. "---"/"+++" repeat the path, so dim.
# Hunk headers cyan, so they don't read as added/removed lines.
_DIFF_COLORS = [
    ("diff ", "\x1b[1;38;5;220m"),
    (("+++ ", "--- "), "\x1b[2m"),
    ("@@", "\x1b[36m"),
    ("+", "\x1b[32m"),
    ("-", "\x1b[31m"),
]


def _format_heading(match: re.Match) -> str:
    # Keep the depth readable even without color.
    marks, title = match.groups()
    color = {1: 220, 2: 81, 3: 150}.get(len(marks), 252)
    return f"\x1b[38;5;245m{marks} \x1b[1;38;5;{color}m{title}\x1b[22;39m"


# Skip the "[" in existing ANSI codes.
_LINK = re.compile(r"(?<!\x1b)\[([^\]]+)\]\(([^)]+)\)|<((?:https?|mailto):[^>]*)>")

_MARKDOWN = [
    (re.compile(r"^([ \t]*)[-*+](?=[ \t])"), r"\1•"),
    (re.compile(r"(\*\*|__)(.+?)\1"), "\x1b[1m\\2\x1b[22m"),
    (re.compile(r"`([^`]+)`"), f"\x1b[33m{_CODE_BG}\\1\x1b[39;49m"),
    (re.compile(r"^(#{1,6}) (.*)"), _format_heading),
    (re.compile(r"^>.*"), "\x1b[38;5;244m\\g<0>\x1b[39m"),
]

# Backslash escapes (e.g. "\_", "\[") are handled before the rules above, so an
# escaped character cannot start emphasis or a link. Code spans keep their
# backslashes. Escaped punctuation, and all punctuation inside code spans (so
# "`__init__`" is not read as bold), becomes a private-use placeholder until the end.
_PUNCT = r"[!-/:-@\[-`{-~]"
_ESCAPE = re.compile(rf"(`[^`]+`)|\\({_PUNCT})")
_PLACEHOLDER_BASE = 0xE000
_PLACEHOLDER = re.compile(r"[\ue021-\ue07e]")


class _CodeLine(str):
    pass


class _DiffLine(_CodeLine):
    pass


class _TableLine(str):
    rendered: str

    def __new__(cls, source: str, rendered: str):
        line = super().__new__(cls, source)
        line.rendered = rendered
        return line


class _TableExtraLine(_TableLine):
    pass


def _hide(m: re.Match, group=0) -> str:
    return chr(_PLACEHOLDER_BASE + ord(m.group(group)))


def _format_markdown(text: str) -> str:
    if isinstance(text, _TableLine):
        return text.rendered
    if isinstance(text, _DiffLine):
        color = next(c for p, c in _DIFF_COLORS if text.startswith(p))
        return f"{color}{text}\x1b[22;39m"
    if isinstance(text, _CodeLine):
        return text
    return _render_inline(text)[0]


@lru_cache(maxsize=256)
def _render_inline(text: str) -> tuple[str, str]:
    """Share one rendering pass between the body and the status bar."""
    links = []

    def link(match: re.Match) -> str:
        label, target, autolink = match.groups()
        links.append(target or autolink)
        return f"\x1b[38;5;39m{label or '<link>'}\x1b[39m"

    text = _ESCAPE.sub(
        lambda m: "`" + re.sub(_PUNCT, _hide, m.group(1)[1:-1]) + "`" if m.group(1) else _hide(m, 2),
        text,
    )
    text = _LINK.sub(link, text)
    for patt, repl in _MARKDOWN:
        text = patt.sub(repl, text)

    def unmask(value: str) -> str:
        return _PLACEHOLDER.sub(lambda m: chr(ord(m.group()) - _PLACEHOLDER_BASE), value)

    return unmask(text), unmask("\n".join(links))


def _table_cells(line: str) -> list[str]:
    cells = re.split(r"(?<!\\)\|", line.strip())
    if not cells[0]:
        cells.pop(0)
    if cells and not cells[-1]:
        cells.pop()
    return [cell.strip().replace(r"\|", "|") for cell in cells]


def _text_width(text: str) -> int:
    return sum(
        0 if unicodedata.combining(char)
        else 2 if unicodedata.east_asian_width(char) in ("W", "F")
        else 1
        for char in strip_ansi(text)
    )


def _wrap_cell(text: str, width: int) -> list[str]:
    lines = []
    line = ""
    for word in text.split():
        if line and _text_width(line + " " + word) <= width:
            line += " " + word
            continue
        if line:
            lines.append(line)
            line = ""
        for char in word:
            if line and _text_width(line + char) > width:
                lines.append(line)
                line = ""
            line += char
    if line:
        lines.append(line)
    return lines or [""]


def _table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return (
        not isinstance(line, _CodeLine)
        and "|" in line
        and bool(cells)
        and all(re.fullmatch(r":?-+:?", cell) for cell in cells)
    )


def _fit_widths(natural: list[int], available: int) -> list[int]:
    # Narrow columns keep their natural width. Wide ones split what is left evenly.
    widths = natural[:]
    remaining = available
    cols = sorted(range(len(natural)), key=lambda col: natural[col])
    for index, col in enumerate(cols):
        widths[col] = max(1, min(natural[col], remaining // (len(cols) - index)))
        remaining -= widths[col]
    return widths


def _render_table(rows: list[list[str]], alignments: list[str], max_width: int):
    rows = [[strip_ansi(_format_markdown(cell)) for cell in row] for row in rows]
    natural = [
        max(1, max(_text_width(row[col]) for row in rows))
        for col in range(len(alignments))
    ]
    gap = "  "
    widths = _fit_widths(natural, max_width - 1 - len(gap) * (len(natural) - 1))
    divider = " " + "\u2500" * (sum(widths) + len(gap) * (len(widths) - 1))
    table_width = len(divider)
    rendered_rows = []
    for row_index, row in enumerate(rows):
        wrapped = [_wrap_cell(cell, width) for cell, width in zip(row, widths)]
        rendered_lines = []
        for line in zip_longest(*wrapped, fillvalue=""):
            padded = []
            for cell, width, alignment in zip(line, widths, alignments):
                padding = width - _text_width(cell)
                left = padding if alignment.endswith(":") else 0
                if alignment.startswith(":") and alignment.endswith(":"):
                    left = padding // 2
                padded.append(" " * left + cell + " " * (padding - left))
            line = " " + gap.join(padded)
            # Shades every other body row so a wrapped row reads as one block.
            if row_index % 2 == 0 and row_index > 0:
                line = f"\x1b[48;5;236m{line}{' ' * (table_width - _text_width(line))}\x1b[49m"
            rendered_lines.append(line.rstrip())
        rendered_rows.append(rendered_lines)
    rendered_rows[0] = [f"\x1b[36m{line}\x1b[39m" for line in rendered_rows[0]]
    return f"\x1b[36m{divider}\x1b[39m", rendered_rows


def _mark_code(line: str, language: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return the display line and the fence language for the next line."""
    if line.startswith("```"):
        return None, line[3:].strip() if language is None else None
    if language is None:
        return line, None
    if language in ("diff", "text") and line.startswith(("+", "-", "@@", "diff ")):
        return _DiffLine(line), language
    return _CodeLine(line), language


class MarkdownLines:
    """Keep one display item per source line while the last line streams in."""

    def __init__(self):
        self._lines: list[str] = []
        self._tables: list[str] = []
        self._width = 0
        self._language: Optional[str] = None
        self._next_language: Optional[str] = None

    def append(self, text: str) -> int:
        self._language = self._next_language
        self._lines.append("")
        self.update_last(text)
        return len(self._lines) - 1

    def update_last(self, text: str):
        item, self._next_language = _mark_code(text, self._language)
        # Keep fence rows selectable so a copied range includes the fences.
        if item is None:
            item = f"\x1b[2m{text[3:].strip()}\x1b[22m"
        self._lines[-1] = item
        if "|" in item:
            self._tables.clear()

    def is_code(self, index: int) -> bool:
        return isinstance(self._lines[index], _CodeLine)

    def render(self, index: int, viewport_width: int) -> str:
        item = self._lines[index]
        if "|" in item and not self.is_code(index):
            # Leave room for explicit newlines before curses wraps the row.
            width = viewport_width - 1
            if width != self._width or not self._tables:
                self._tables = TextMenu.format_tables(
                    self._lines, width, split_rows=False
                )
                self._width = width
            item = self._tables[index]
        return _format_markdown(item)

class TextMenu(Menu[str]):
    def __init__(
        self,
        text: Optional[str] = None,
        file: Optional[str] = None,
        wrap_text=True,
        markdown=False,
        **kwargs,
    ):
        if file:
            kwargs.setdefault("prompt", f"{type(self).__name__} ({os.path.basename(file)})")
        super().__init__(
            close_on_selection=False,
            cancellable=True,
            fuzzy_search=False,
            search_on_enter=True,
            wrap_text=wrap_text,
            **kwargs,
        )
        self.__keyword = ""
        self.__markdown = markdown
        self.__table_width = 0
        self.__fence_language = None
        self.__file = os.path.abspath(file) if file else None
        if self.__file and (self.timeout_sec < 0 or self.timeout_sec > 1):
            self.timeout_sec = 1.0
        self.__file_version = None
        self.__last_file_check = 0.0
        assert file or text or kwargs.get("items") is not None, "Expected file, text, or items"
        if self.__file:
            with open(self.__file, "r", encoding="utf-8") as f:
                self.__file_version = self.__version(os.fstat(f.fileno()))
                text = f.read()
        if text is not None:
            self.__load_text(text)
        if markdown:
            self.add_command(lambda: self.__jump_heading(-1), hotkey="ctrl+up", name="prev heading")
            self.add_command(lambda: self.__jump_heading(1), hotkey="ctrl+down", name="next heading")

    def get_status_text(self) -> str:
        status = super().get_status_text()
        if not self.__markdown or not status.startswith("\t"):
            return status
        row = self.get_selected_index()
        while row > 0 and isinstance(self.items[row], _TableExtraLine):
            row -= 1
        if row < 0 or isinstance(self.items[row], _CodeLine):
            return status
        _, links = _render_inline(str(self.items[row]))
        return links + status

    def __jump_heading(self, step: int):
        current = self.get_selected_index()
        rows = [
            row
            for row, i in enumerate(self.get_item_indices())
            if (i - current) * step > 0 and type(self.items[i]) is str and re.match(r"#{1,6} ", self.items[i])
        ]
        if rows:
            self.set_selected_row(rows[0] if step > 0 else rows[-1])

    @staticmethod
    def __version(stat):
        return stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino

    def __load_text(self, text: str):
        self.__fence_language = None
        self.items.clear()
        for line in text.splitlines():
            item = self.__mark_code(line)
            if item is not None:
                self.items.append(item)
        if self.__markdown:
            self.__format_tables()

    def on_main_loop(self):
        super().on_main_loop()
        if not self.__file or time.monotonic() - self.__last_file_check < 1:
            return
        self.__last_file_check = time.monotonic()
        try:
            if self.__version(os.stat(self.__file)) == self.__file_version:
                return
            with open(self.__file, "r", encoding="utf-8") as f:
                version = self.__version(os.fstat(f.fileno()))
                text = f.read()
                if self.__version(os.fstat(f.fileno())) != version:
                    return
        except (OSError, UnicodeError):
            # Keep the current view while an editor replaces or rewrites the file.
            return
        self.__file_version = version
        self.set_text(text)

    def __mark_code(self, line: str) -> Optional[str]:
        if not self.__markdown:
            return line
        item, self.__fence_language = _mark_code(line, self.__fence_language)
        return item

    def set_text(self, text: str):
        self.__load_text(text)
        self.refresh()

    def append_item(self, item: str):
        item = self.__mark_code(item)
        if item is None:
            return
        super().append_item(item)
        if self.__markdown:
            self.__format_tables()
            self.refresh()

    def clear_items(self):
        self.__fence_language = None
        super().clear_items()

    def search_by_input(self, save_search_history=True) -> bool:
        if super().search_by_input(save_search_history=save_search_history):
            self.__keyword = self.get_input()
            return True
        return False

    def __format_tables(self):
        # Rebuild from source lines so appended rows cannot duplicate decorations.
        source = [
            str(item) if isinstance(item, _TableLine) else item
            for item in self.items if not isinstance(item, _TableExtraLine)
        ]
        self.__table_width = shutil.get_terminal_size().columns
        max_width = self.__table_width - len(str(len(source))) - GUTTER_SIZE
        self.items[:] = self.format_tables(source, max_width, split_rows=True)

    @staticmethod
    def format_tables(
        source: list[str], max_width: int, *, split_rows: bool
    ) -> list[str]:
        items = []
        i = 0
        while i < len(source):
            if (
                i + 1 >= len(source)
                or isinstance(source[i], _CodeLine)
                or "|" not in source[i]
                or not _table_separator(source[i + 1])
                or len(_table_cells(source[i])) != len(_table_cells(source[i + 1]))
            ):
                items.append(source[i])
                i += 1
                continue
            alignments = _table_cells(source[i + 1])
            rows = [_table_cells(source[i])]
            end = i + 2
            while end < len(source):
                line = source[end]
                if (
                    isinstance(line, _CodeLine)
                    or "|" not in line
                    or (end + 1 < len(source) and _table_separator(source[end + 1]))
                ):
                    break
                cells = _table_cells(line)
                if len(cells) != len(alignments):
                    break
                rows.append(cells)
                end += 1
            divider, rendered_rows = _render_table(rows, alignments, max_width)
            rendered_rows.insert(1, [divider])
            for original, lines in zip(source[i:end], rendered_rows):
                if split_rows:
                    items.append(_TableLine(original, lines[0]))
                    items.extend(_TableExtraLine("", line) for line in lines[1:])
                else:
                    items.append(_TableLine(original, "\n".join(lines)))
            i = end
        return items

    def _update_screen(self):
        if self.__markdown and shutil.get_terminal_size().columns != self.__table_width:
            self.__format_tables()
            self.refresh()
        super()._update_screen()

    def get_item_color(self, item: str) -> Union[str, Tuple[str, Union[str, int]]]:
        return ("white", CODE_BG_COLOR) if isinstance(item, _CodeLine) else super().get_item_color(item)

    # Code lines fill the whole row, so the block reads as one box.
    def item_fill_background(self, item: str) -> bool:
        return isinstance(item, _CodeLine)

    def item_wrap(self, item: str) -> bool:
        return False if isinstance(item, _TableLine) else super().item_wrap(item)

    def get_item_text(self, item: str) -> str:
        if self.__markdown:
            item = _format_markdown(item)
        # Digits-only input jumps to a line number instead of filtering.
        if not self.__keyword or self.__keyword.isdigit():
            return item
        try:
            # Orange foreground + reverse renders as an orange background. 27;39 restores the item color.
            return re.sub(
                self.__keyword,
                "\x1b[38;5;208;7m\\g<0>\x1b[27;39m",
                item,
                flags=re.IGNORECASE,
            )
        except re.error:
            return item

    def get_item_metadata(self, item: str) -> str:
        return item

    def on_enter_pressed(self):
        if self.search_by_input():
            return
        if self.get_input():
            self.clear_input()
            return
        line = self.get_selected_item()
        if line:
            from .contextmenu import ContextMenu

            ContextMenu(param=line).exec()
