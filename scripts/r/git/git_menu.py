import os
import subprocess
from collections import Counter
from dataclasses import dataclass
from typing import List, Optional

from git.vcs import get_git_recent_commits, run_vcs
from git.vcs_menu import VcsDiffMenu


def _git_output(*args, **kwargs):
    """Run Git without escaping non-ASCII characters in pathnames."""
    # This runs while the menu owns the terminal.  stdout is captured by
    # check_output; capture stderr as well so warnings/errors cannot corrupt
    # the active TUI.
    kwargs.setdefault("stderr", subprocess.PIPE)
    return subprocess.check_output(
        ["git", "-c", "core.quotePath=false", *args], **kwargs
    )


@dataclass(frozen=True)
class GitStatusItem:
    status: str
    path: str
    old_path: Optional[str] = None

    def __str__(self):
        name = f"{self.old_path} -> {self.path}" if self.old_path else self.path
        return f"{self.status:<2} {name}"


@dataclass
class GitFolder:
    path: str
    files: List[GitStatusItem]


def _parents(path):
    parent = ""
    for name in path.rstrip("/").split("/")[:-1]:
        parent += name + "/"
        yield parent


def _tree_folders(files):
    folders = {}
    subfolders = Counter()
    file_parents = set()
    for item in files:
        parent = ""
        for path in _parents(item.path):
            if path not in folders:
                folders[path] = GitFolder(path, [])
                subfolders[parent] += 1
            folders[path].files.append(item)
            parent = path
        file_parents.add(parent)
    # A folder with just one subfolder shares its row with that child.
    return {
        path: folder
        for path, folder in folders.items()
        if path in file_parents or subfolders[path] > 1
    }


def _parse_porcelain_status(output: str) -> List[GitStatusItem]:
    """Parse `git status --porcelain=v1 -z` without reparsing display text."""
    records = output.split("\0")
    items = []
    index = 0
    while index < len(records) and records[index]:
        record = records[index]
        status, path = record[:2], record[3:]
        old_path = None
        if "R" in status or "C" in status:
            index += 1
            old_path = records[index]
        items.append(GitStatusItem(status=status, path=path, old_path=old_path))
        index += 1
    return items


def _parse_name_status(output: str) -> List[GitStatusItem]:
    """Parse `git show --name-status -z`, including scored renames/copies."""
    records = output.split("\0")
    items = []
    index = 0
    while index < len(records) and records[index]:
        raw_status = records[index]
        index += 1
        old_path = None
        if raw_status[:1] in ("R", "C"):
            old_path = records[index]
            index += 1
        path = records[index]
        index += 1
        items.append(
            GitStatusItem(status=raw_status[:1], path=path, old_path=old_path)
        )
    return items


class GitMenu(VcsDiffMenu):
    _vcs = "git"
    _rev = "HEAD"

    def _is_readonly(self):
        return self._rev != "HEAD"

    def _commit_choices(self):
        commits = [
            (commit.split()[0], commit) for commit in get_git_recent_commits()
        ]
        status = _git_output("status", "--porcelain=v1", "-z", "-u", text=True)
        if status:
            return [("HEAD", "(working copy)")] + commits
        if commits:
            # HEAD displays the latest commit when the working tree is clean.
            commits[0] = ("HEAD", commits[0][1])
        return commits

    def _init_extra_commands(self):
        self._folder_paths = set()
        self._folded = set()
        self._last_children = set()
        self.add_command(
            self._toggle_all, hotkey="alt+t", name="toggle all", show_in_hotkey_bar=True
        )
        self.add_command(
            lambda: self._set_expanded(False), hotkey="left", name="fold", show_in_hotkey_bar=True
        )
        self.add_command(
            lambda: self._set_expanded(True), hotkey="right", name="unfold", show_in_hotkey_bar=True
        )
        self.add_command(self.__stage, hotkey="ctrl+s", name="stage", show_in_hotkey_bar=True)
        self.add_command(self.__unstage, hotkey="alt+u", name="unstage", show_in_hotkey_bar=True)

    def _set_status_items(self, items):
        if items == self._status_items:
            return
        selected = self.get_selected_item()
        self._status_items = items
        folders = _tree_folders(items)
        self._folder_paths = set(folders)
        self.items[:] = sorted([*folders.values(), *items], key=lambda item: item.path)
        last_child = {}
        for item in self.items:
            parents = self._visible_parents(item.path)
            if parents:
                last_child[parents[-1]] = item.path
        self._last_children = set(last_child.values())
        self._folded.intersection_update(self._folder_paths)
        self._refresh_rows(selected.path if selected else None)

    def _visible_parents(self, path):
        return [parent for parent in _parents(path) if parent in self._folder_paths]

    def _refresh_rows(self, path):
        self.refresh()
        if not path:
            return
        for row, index in enumerate(self.get_item_indices()):
            current = self.items[index].path
            if current == path or (path.endswith("/") and current.startswith(path)):
                self.set_selected_row(row)
                break

    def _toggle_all(self):
        self.set_multi_select(False)
        self.clear_input()
        selected = self.get_selected_item()
        path = selected.path if selected else None
        if self._folded:
            self._folded.clear()
        else:
            self._folded = self._folder_paths.copy()
            if path:
                parents = self._visible_parents(path)
                if parents:
                    path = parents[0]
        self._refresh_rows(path)

    def _set_expanded(self, expand):
        selected = self.get_selected_item()
        if selected is None:
            return
        if self.get_input():
            self.clear_input()
        path = selected.path
        if expand:
            if not isinstance(selected, GitFolder):
                return
            self._folded.discard(path)
        else:
            if not isinstance(selected, GitFolder) or path in self._folded:
                parents = self._visible_parents(path)
                if not parents:
                    return
                path = parents[-1]
            self._folded.add(path)
        self.set_multi_select(False)
        self._refresh_rows(path)

    def clear_input(self, reset_selection=False):
        selected = self.get_selected_item()
        if self.get_input() and selected and not reset_selection:
            self._folded.difference_update(self._visible_parents(selected.path))
            self.set_input("")
            self._refresh_rows(selected.path)
            return True
        return super().clear_input(reset_selection)

    def match_item(self, patt, item, index):
        if patt:
            if isinstance(item, GitFolder):
                return 0
            return super().match_item(patt, item, index)
        return int(self._folded.isdisjoint(_parents(item.path)))

    def get_item_text(self, item):
        if self.get_input():
            return str(item)
        parents = self._visible_parents(item.path)
        indent = ""
        if parents:
            guides = "".join(
                "   " if parent in self._last_children else "│  "
                for parent in parents[1:]
            )
            branch = "└─" if item.path in self._last_children else "├─"
            indent = f"\x1b[2;37m{guides}{branch}\x1b[0m "
        name = item.path[len(parents[-1]):] if parents else item.path
        if isinstance(item, GitFolder):
            marker = "▸" if item.path in self._folded else "▾"
            return f"{indent}{marker} {name} ({len(item.files)})"
        if item.old_path:
            name = f"{item.old_path} -> {name}"
        return f"{indent}{item.status:<2} {name}"

    def get_selected_items(self):
        # A range can include a folder and some of its files.
        seen = set()
        for item in super().get_selected_items():
            files = item.files if isinstance(item, GitFolder) else [item]
            for file in files:
                if file not in seen:
                    seen.add(file)
                    yield file

    def _get_status_items(self):
        try:
            status = ""
            if not self._is_readonly():
                status = _git_output(
                    "status", "--porcelain=v1", "-z", "-u", text=True
                )
            if status:
                return _parse_porcelain_status(status), False
            else:
                show_output = _git_output(
                    "show",
                    "--name-status",
                    "-z",
                    "--format=",
                    "--diff-merges=first-parent",
                    self._rev,
                    "--",
                    text=True,
                )
                return _parse_name_status(show_output), True
        except subprocess.CalledProcessError:
            return [], False

    def _get_vcs_prompt(self, is_clean):
        repo_name = self._repo_display_name()
        try:
            branch = _git_output(
                "rev-parse",
                "--abbrev-ref",
                "HEAD",
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
        except subprocess.CalledProcessError:
            branch = "?"
        if self._is_readonly():
            return f"{repo_name} ({branch}) [{self._rev}]"
        dirty_marker = "" if is_clean else " *"
        return f"{repo_name} ({branch}{dirty_marker})"

    def get_item_color(self, item):
        if not self._is_clean and isinstance(item, GitStatusItem):
            status = item.status
            if status[1] == " ":
                return super().get_item_color(item)
            if "D" in status:
                return "red"
            if "?" in status:
                return "brightblack"
            if "A" in status:
                return "green"
            if "M" in status or "R" in status:
                return "yellow"
        return super().get_item_color(item)

    def _get_filename(self, item):
        return item.path

    def _discard_file(self, item, filename):
        status = item.status
        if "?" in status:
            path = os.path.join(os.getcwd(), filename)
            if os.path.isdir(path):
                run_vcs("git", "clean", "-fd", "--", filename)
            else:
                os.remove(path)
        else:
            run_vcs("git", "checkout", "HEAD", "--", filename)

    def __stage(self):
        if self._reject_if_readonly():
            return
        for item in self.get_selected_items():
            filename = self._get_filename(item)
            run_vcs("git", "add", "--", filename)
        self._after_action()

    def __unstage(self):
        if self._reject_if_readonly():
            return
        for item in self.get_selected_items():
            paths = [item.old_path] if item.old_path else []
            run_vcs("git", "reset", "HEAD", "--", *paths, item.path)
        self._after_action()

    def _resolve_commit_files(self, selected_filenames):
        # --no-renames lists both sides of a rename, so the commit includes the deletion.
        staged = _git_output(
            "diff", "--cached", "--name-only", "--no-renames", text=True
        ).splitlines()
        if staged:
            return staged, "staged", False
        return selected_filenames, "selected", True

    def _get_commit_cmds(self, filenames, message, *, stage):
        cmds = [["git", "add", "--"] + filenames] if stage else []
        cmds += [["git", "commit", "-m", message, "--"] + filenames]
        return cmds

    def _diff_all(self):
        if self._is_clean:
            self._open_commit_diff()
        else:
            self._open_diff(git_args=[])

    def _open_commit_diff(self, item=None):
        # show also handles the root commit, which has no parent to diff against.
        # NUL bytes delimit the message for wrapping in DiffMenu.
        commit_format = "--format=%x00%B%x00" if item is None else "--format="
        cmd = [
            "git", "-c", "core.quotePath=false", "show", commit_format,
            "--diff-merges=first-parent", "-U3", "--color", self._rev, "--",
        ]
        if item is not None:
            if item.old_path:
                cmd.append(item.old_path)
            cmd.append(item.path)
        self._open_diff(root=os.getcwd(), diff_cmd=cmd)

    def on_item_selected(self, item):
        if isinstance(item, GitFolder):
            self._set_expanded(item.path in self._folded)
            return
        filename = self._get_filename(item)
        if self._is_clean:
            self._open_commit_diff(item)
            return
        elif item.status == "??":
            self._open_diff(filename=filename, untracked_file=filename)
            return
        else:
            git_args = [filename]
        self._open_diff(filename=filename, git_args=git_args)


if __name__ == "__main__":
    repo_path = os.environ.get("GIT_REPO", "")
    if repo_path:
        os.chdir(repo_path)
    GitMenu().exec()
