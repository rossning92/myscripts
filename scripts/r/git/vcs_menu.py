import os
import subprocess
import threading
import time
from typing import List, Optional, Tuple

from _script import start_script
from utils.clip import set_clip
from utils.fileutils import get_display_path
from utils.menu.confirmmenu import confirm
from utils.menu.diffmenu import DiffMenu
from utils.menu.menu import Menu
from utils.menu.shellcmdmenu import ShellCmdMenu
from utils.spinner import Spinner

from git.vcs import (
    get_sync_cmds,
    prepend_recent_commits,
    prompt_commit_message,
)


def _run_shell_cmds(cmds: List[List[str]]) -> None:
    shell_cmd = " && ".join(subprocess.list2cmdline(cmd) for cmd in cmds)
    ShellCmdMenu(shell_cmd).exec()


def _cancel_if_cwd_deleted(menu: Menu) -> bool:
    # "." still exists after deletion, but getcwd() fails.
    try:
        os.getcwd()
    except FileNotFoundError:
        menu.cancel()
        return True
    return False


class VcsDiffView(DiffMenu):
    """Only working copies offer commit and amend actions."""

    def __init__(self, owner: "VcsDiffMenu", filename: Optional[str], **kwargs):
        super().__init__(
            prompt_prefix=owner.get_prompt(), timeout_sec=owner.timeout_sec, **kwargs
        )
        self.__owner = owner
        if owner._is_readonly():
            return
        self.__filenames = (
            [filename]
            if filename is not None
            else [owner._get_filename(item) for item in owner._status_items]
        )
        self.add_command(
            self.__commit, hotkey="alt+c", name="commit", show_in_hotkey_bar=True
        )
        self.add_command(
            self.__amend, hotkey="alt+a", name="amend", show_in_hotkey_bar=True
        )
        self.add_command(self.__amend_and_push, hotkey="alt+a", name="amend+push")

    def on_main_loop(self) -> None:
        if not _cancel_if_cwd_deleted(self):
            super().on_main_loop()

    def _refresh(self) -> None:
        super()._refresh()
        if self.__owner._is_readonly() or _cancel_if_cwd_deleted(self):
            return
        _, is_clean = self.__owner._get_status_items()
        prompt = self.__owner._get_status_prompt(is_clean)
        self.set_prompt(f"{self.__owner._format_prompt(prompt)} › diff")

    def __commit(self) -> None:
        message = prompt_commit_message(f"Commit {len(self.__filenames)} file(s)")
        if message is None:
            return
        _run_shell_cmds(self.__owner._get_commit_cmds(self.__filenames, message, stage=True))
        self._refresh()

    def __amend(self, push: bool = False) -> None:
        if push and self.__owner._vcs == "hg":
            self.set_message("amend+push is not supported for hg")
            return
        _run_shell_cmds(self.__owner._get_amend_cmds(self.__filenames, stage=True, push=push))
        self._refresh()

    def __amend_and_push(self) -> None:
        self.__amend(push=True)


class VcsDiffMenu(Menu):
    _vcs: str = ""
    _rev: str = ""

    def __init__(self, prompt_prefix: str = ""):
        super().__init__(close_on_selection=False, quick_select=True, timeout_sec=1.0)
        self.__prompt_prefix = prompt_prefix
        self.__last_refresh_time = 0.0
        self.__browsing_files = False
        self.__refresh_thread: Optional[threading.Thread] = None
        self.__spinner = Spinner()
        self.__base_prompt = os.path.basename(os.getcwd())
        self.__recent_commits: List[str] = []
        self._is_clean: bool = False
        self._status_items = []
        self.add_command(
            self.show_diff, hotkey="alt+d", name="diff all", show_in_hotkey_bar=True
        )
        self.add_command(
            self.__edit_file,
            hotkey="ctrl+e",
            name="edit",
            show_in_hotkey_bar=True,
            override=True,
        )
        self.add_command(
            self.__open_in_file_manager,
            hotkey="ctrl+o",
            name="open in file manager",
            show_in_hotkey_bar=True,
        )
        self.add_command(self.__copy_paths, hotkey="alt+y", name="copy paths")
        self._init_extra_commands()
        self.add_command(
            lambda: self._move_commit(1),
            hotkey="alt+p", name="prev commit", show_in_hotkey_bar=True,
        )
        self.add_command(
            lambda: self._move_commit(-1),
            hotkey="alt+n", name="next commit", show_in_hotkey_bar=True,
        )
        self.add_command(self.__discard, hotkey="ctrl+d", name="discard", show_in_hotkey_bar=True)
        self.add_command(self.__commit, hotkey="alt+c", name="commit", show_in_hotkey_bar=True)
        self.add_command(
            self.__commit_and_sync, hotkey="alt+c", name="commit+sync"
        )
        self.add_command(self.__amend, hotkey="alt+a", name="amend", show_in_hotkey_bar=True)
        self.add_command(self.__amend_and_push, hotkey="alt+a", name="amend+push")
        self.add_command(self._refresh, hotkey="ctrl+r", name="refresh", show_in_hotkey_bar=True)
        self.set_prompt(self.__base_prompt)

    def on_created(self) -> None:
        self.__browsing_files = True
        self._refresh()

    def on_close(self) -> None:
        self.__browsing_files = False

    def _init_extra_commands(self) -> None:
        pass

    def _is_readonly(self) -> bool:
        # True when the listed files are not the ones a mutating command would touch.
        return False

    def _reject_if_readonly(self) -> bool:
        if self._is_readonly():
            self.set_message("read-only while viewing a past commit")
            return True
        return False

    def _get_status_items(self) -> Tuple[List[str], bool]:
        raise NotImplementedError

    def _set_status_items(self, items):
        self._status_items = items
        self.items[:] = items

    def _repo_display_name(self) -> str:
        return get_display_path(os.getcwd())

    def _get_vcs_prompt(self, is_clean: bool) -> str:
        raise NotImplementedError

    def _get_status_prompt(self, is_clean: bool) -> str:
        prompt = self._get_vcs_prompt(is_clean)
        return prompt if is_clean else f"\x1b[33m{prompt}\x1b[0m"

    def _commit_choices(self) -> List[Tuple[str, str]]:
        return []

    def _get_recent_commits(self) -> List[str]:
        return [
            f"{'* ' if rev == self._rev else '  '}{label}"
            for rev, label in self._commit_choices()
        ]

    def _move_commit(self, step: int) -> None:
        choices = self._commit_choices()
        if not choices:
            return
        index = next(
            (i for i, (rev, _) in enumerate(choices) if rev == self._rev), 0
        )
        index = max(0, min(index + step, len(choices) - 1))
        rev = choices[index][0]
        if rev == self._rev:
            return
        self._rev = rev
        self.set_selected_row(0)
        self.set_multi_select(False)
        self._refresh()

    def _get_filename(self, item: str) -> str:
        raise NotImplementedError

    def _discard_file(self, item: str, filename: str) -> None:
        raise NotImplementedError

    def _get_commit_cmds(
        self,
        filenames: List[str],
        message: str,
        *,
        stage: bool,
    ) -> List[List[str]]:
        raise NotImplementedError

    def _get_amend_cmds(
        self,
        filenames: List[str],
        *,
        stage: bool,
        push: bool,
    ) -> List[List[str]]:
        cmds = [[self._vcs, "add", "--"] + filenames] if stage else []
        if self._vcs == "git":
            # The pathspec leaves other staged files out of the commit.
            cmds += [["git", "commit", "--amend", "--no-edit", "--"] + filenames]
            if push:
                cmds += [["git", "push", "--force-with-lease"]]
        elif self._vcs == "hg":
            cmds += [["hg", "amend", "--"] + filenames]
        return cmds

    def _commit_files(
        self,
        filenames: List[str],
        message: str,
        *,
        stage: bool,
        sync: bool,
    ) -> None:
        cmds = self._get_commit_cmds(filenames, message, stage=stage)
        if sync:
            cmds += get_sync_cmds(self._vcs)
        _run_shell_cmds(cmds)

    def _resolve_commit_files(
        self, selected_filenames: List[str]
    ) -> Tuple[List[str], str, bool]:
        # Subclasses can override to substitute the files actually being
        # committed (e.g. already-staged files). Returns
        # (filenames, label, needs_staging).
        return selected_filenames, "selected", True

    def show_diff(self) -> None:
        if not self.__browsing_files:
            items, self._is_clean = self._get_status_items()
            self._set_status_items(items)
            self.set_prompt(self._get_status_prompt(self._is_clean))
        self._diff_all()

    def _diff_all(self) -> None:
        raise NotImplementedError

    def _open_diff(self, filename: Optional[str] = None, **kwargs) -> None:
        VcsDiffView(self, filename, **kwargs).exec()
        if self.__browsing_files:
            self._refresh()

    def _format_prompt(self, prompt: str) -> str:
        if self.__prompt_prefix:
            return f"{self.__prompt_prefix} › {prompt}"
        return prompt

    def set_prompt(self, prompt: str) -> None:
        super().set_prompt(self._format_prompt(prompt))

    def _refresh(self, *, force: bool = True) -> None:
        if self.__refresh_thread is not None or _cancel_if_cwd_deleted(self):
            return
        now = time.monotonic()
        if not force and now - self.__last_refresh_time < 10:
            return
        self.__last_refresh_time = now
        result: Optional[Tuple[List[str], bool, str, List[str]]] = None
        error: Optional[str] = None

        def worker():
            nonlocal result, error
            try:
                items, is_clean = self._get_status_items()
                prompt = self._get_status_prompt(is_clean)
                result = (items, is_clean, prompt, self._get_recent_commits())
            except FileNotFoundError as exc:
                error = str(exc)
            except subprocess.CalledProcessError as exc:
                error = (exc.stderr or "").strip() or str(exc)

        self.__refresh_thread = threading.Thread(target=worker, daemon=True)
        self.__refresh_thread.start()
        while self.__refresh_thread.is_alive():
            self.set_prompt(f"{self.__base_prompt} {self.__spinner.frame}")
            self.__spinner.advance()
            if self.process_events(timeout_sec=0.1):
                break

        self.__refresh_thread.join()
        self.__refresh_thread = None
        if _cancel_if_cwd_deleted(self):
            return
        if error is not None:
            self.set_message(error)
        elif result is not None:
            items, self._is_clean, self.__base_prompt, self.__recent_commits = result
            self._set_status_items(items)
        self.set_prompt(self.__base_prompt)

    def get_status_text(self) -> str:
        return prepend_recent_commits(super().get_status_text(), self.__recent_commits)

    def on_main_loop(self) -> None:
        self._refresh(force=False)

    def _after_action(self) -> None:
        # Collapse to the first row of the selection instead of the last so the
        # cursor lands where the selection started, which is more intuitive.
        begin, _ = self.get_selected_row_range()
        self.set_selected_row(begin)
        self.set_multi_select(False)
        self._refresh()

    def __edit_file(self) -> None:
        item = self.get_selected_item()
        if item is None:
            return
        filename = os.path.abspath(self._get_filename(item))
        self.run_raw(
            lambda: start_script("ext/nvim.py", args=[filename])
        )

    def __open_in_file_manager(self) -> None:
        item = self.get_selected_item()
        if item is None:
            return
        filename = os.path.abspath(self._get_filename(item))
        start_script("ext/filemgr.py", args=[filename])

    def __copy_paths(self) -> None:
        paths = [os.path.abspath(self._get_filename(item)) for item in self.get_selected_items()]
        if not paths:
            return
        set_clip("\n".join(paths))
        self.set_message(f"Copied {len(paths)} path(s)")

    def __commit(self, sync: bool = False) -> None:
        if self._reject_if_readonly():
            return
        items = list(self.get_selected_items())
        if not items:
            return
        selected = [self._get_filename(item) for item in items]
        filenames, source, stage = self._resolve_commit_files(selected)
        if not filenames:
            return
        message = prompt_commit_message(f"Commit {len(filenames)} {source} file(s)")
        if message is None:
            return
        self._commit_files(filenames, message, stage=stage, sync=sync)
        self._after_action()

    def __commit_and_sync(self) -> None:
        self.__commit(sync=True)

    def __amend(self, push: bool = False) -> None:
        if self._reject_if_readonly():
            return
        if push and self._vcs == "hg":
            self.set_message("amend+push is not supported for hg")
            return
        items = list(self.get_selected_items())
        if not items:
            return
        selected = [self._get_filename(item) for item in items]
        filenames, _, stage = self._resolve_commit_files(selected)
        if not filenames:
            return
        cmds = self._get_amend_cmds(filenames, stage=stage, push=push)
        if not cmds:
            return
        _run_shell_cmds(cmds)
        self._after_action()

    def __amend_and_push(self) -> None:
        self.__amend(push=True)

    def __discard(self) -> None:
        if self._reject_if_readonly():
            return
        items = list(self.get_selected_items())
        if not items:
            return
        names = [self._get_filename(item) for item in items]
        if not confirm(f"Discard changes to {len(names)} file(s)?", prompt_color="red"):
            return
        for item, filename in zip(items, names):
            self._discard_file(item, filename)
        self._after_action()
