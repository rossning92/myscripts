"""Write terminal titles."""

import ctypes
import sys


def clean_title(title):
    printable = "".join(char if char.isprintable() else " " for char in title)
    return " ".join(printable.split())[:160]


def set_terminal_title(title):
    title = clean_title(title)
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetConsoleTitleW(title)
    else:
        sys.stdout.write(f"\033]0;{title}\007")
        sys.stdout.flush()
