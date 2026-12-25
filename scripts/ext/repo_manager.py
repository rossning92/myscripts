import glob
import json
import os
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Tuple

from _script import start_script
from _shutil import remove
from utils.fileutils import get_display_path
from utils.jsonutil import load_json
from utils.menu.confirmmenu import confirm
from utils.menu.inputmenu import InputMenu
from utils.menu.menu import Menu
from utils.menu.shellcmdmenu import ShellCmdMenu
from utils.spinner import Spinner
from utils.script.path import get_my_script_root, get_script_dirs_config_file
from utils.timeutil import time_diff_str

from git.vcs import (
    discard_all_changes,
    get_amend_cmds,
    get_commit_all_cmds,
    get_hg_recent_commits,
    get_sync_cmds,
    get_vcs_output,
    prepend_recent_commits,
    prompt_commit_message,
    run_vcs,
)

_MODULE_NAME = "repos"


class Repo:
    def __init__(self, path: str):
        self.path = path
        # In a linked worktree, .git is a file pointing at the main repo's
        # gitdir; in a primary checkout it is a directory.
        self.is_git = os.path.exists(os.path.join(path, ".git"))
        self.is_hg = not self.is_git and os.path.isdir(os.path.join(path, ".hg"))
        self.branch: Optional[str] = None
        self.upstream: Optional[str] = None
        self.file_changes: Counter[str] = Counter()
        self.ahead = 0
        self.behind = 0
        self.recent_commits: List[str] = []
        self.timestamp: Optional[float] = None
        self.sort_group = 0

    @property
    def dirty(self) -> bool:
        return bool(self.file_changes)

    @property
    def vcs(self) -> Optional[str]:
        if self.is_git:
            return "git"
        if self.is_hg:
            return "hg"
        return None

    def refresh(self):
        self.timestamp = None
        if self.is_git:
            self._refresh_git()
        elif self.is_hg:
            self._refresh_hg()
        if self.timestamp is None:
            self._include_mtime(".")

    def _include_mtime(self, path: str):
        while True:
            try:
                modified = os.lstat(os.path.join(self.path, path)).st_mtime
                break
            except FileNotFoundError:
                # Estimate deletion time from the closest surviving directory.
                if not path:
                    return
                path = os.path.dirname(path)
            except OSError:
                return
        if self.timestamp is None or modified > self.timestamp:
            self.timestamp = modified

    def _refresh_git(self):
        self.branch = "?"
        self.upstream = None
        self.ahead = self.behind = 0

        log = get_vcs_output(
            "git", "log", "-5", "--format=%ct %h %as %s", cwd=self.path
        )
        self.recent_commits = []
        if log:
            lines = log.splitlines()
            self.timestamp = float(lines[0].split(" ", 1)[0])
            self.recent_commits = [line.split(" ", 1)[1] for line in lines]

        file_changes: Counter[str] = Counter()
        output = get_vcs_output(
            "git", "status", "--porcelain=v2", "--branch", "-uall", "-z", cwd=self.path
        )
        if output:
            # Fields before the path in each Git porcelain v2 record.
            path_fields = {"1": 8, "2": 9, "u": 10, "?": 1}
            records = iter(output.split("\0"))
            for line in records:
                kind = line[:1]
                if kind in path_fields:
                    self._include_mtime(line.split(" ", path_fields[kind])[-1])
                if kind == "2":
                    original = next(records)  # Renames and copies have a second path.
                    if "R" in line[2:4]:
                        self._include_mtime(original)

                if line.startswith("# branch.head "):
                    self.branch = line[len("# branch.head ") :]
                elif line.startswith("# branch.upstream "):
                    self.upstream = line[len("# branch.upstream ") :]
                elif line.startswith("# branch.ab "):
                    # Format: "# branch.ab +<ahead> -<behind>".
                    parts = line.split()
                    if len(parts) == 4:
                        self.ahead = int(parts[2].lstrip("+"))
                        self.behind = int(parts[3].lstrip("-"))
                elif line.startswith(("1 ", "2 ")):
                    xy = line[2:4]
                    # Count each path once, even when both columns have changes.
                    if "D" in xy:
                        file_changes["D"] += 1
                    elif "A" in xy:
                        file_changes["A"] += 1
                    else:
                        file_changes["M"] += 1
                elif line.startswith("u "):
                    file_changes["U"] += 1
                elif line.startswith("? "):
                    file_changes["?"] += 1
        self.file_changes = file_changes

    def _refresh_hg(self):
        info = get_vcs_output(
            "hg", "log", "-r", ".", "--template",
            "{date|hgdate}\\n{activebookmark}", cwd=self.path
        )
        self.branch = None
        if info:
            date, _, bookmark = info.partition("\n")
            self.timestamp = float(date.split()[0])
            self.branch = bookmark
        if not self.branch:
            self.branch = (
                get_vcs_output(
                    "hg", "log", "-r", ".", "--template", "{branch}", cwd=self.path
                )
                or "?"
            )

        status = get_vcs_output("hg", "status", "-0", cwd=self.path)
        kinds = {"M": "M", "A": "A", "?": "?", "R": "D", "!": "D"}
        self.file_changes = Counter()
        for entry in (status or "").split("\0"):
            if entry and entry[0] in kinds:
                self.file_changes[kinds[entry[0]]] += 1
                self._include_mtime(entry[2:])

        self.ahead = self.behind = 0

        self.recent_commits = get_hg_recent_commits(self.path)

    @property
    def display_path(self) -> str:
        repos_dir = os.path.join(get_my_script_root(), "repos")
        try:
            relative_path = os.path.relpath(self.path, repos_dir)
        except ValueError:
            relative_path = None
        if relative_path == ".":
            return "repos"
        if relative_path and relative_path != os.pardir:
            if not relative_path.startswith(os.pardir + os.sep):
                return os.path.join("repos", relative_path)
        return get_display_path(self.path)

    @property
    def vcs_info(self) -> str:
        if not self.vcs:
            return ""
        return self.branch or "?"

    @property
    def has_missing_upstream(self) -> bool:
        return (
            self.is_git
            and not self.upstream
            and self.branch not in (None, "?", "(detached)")
        )

    @property
    def status_tokens(self) -> List[Tuple[str, str]]:
        tokens = [
            (f"↑{self.ahead}" if self.ahead else "", "36"),
            (f"↓{self.behind}" if self.behind else "", "31"),
        ]
        for kind, color in (
            ("M", "33"), ("A", "32"), ("D", "31"), ("?", "90"), ("U", "33")
        ):
            count = self.file_changes[kind]
            tokens.append((f"{kind}{count}" if count else "", color))
        return tokens

    def __str__(self) -> str:
        return self.display_path


def _get_myscripts_repos() -> List[str]:
    """Return every repository directory managed under myscripts/repos."""
    script_root = get_my_script_root()
    repos_dir = os.path.join(script_root, "repos")
    if not os.path.isdir(repos_dir):
        return []
    return [
        os.path.join(repos_dir, name)
        for name in sorted(os.listdir(repos_dir))
        if os.path.isdir(os.path.join(repos_dir, name))
    ]


def _get_repos() -> List[Repo]:
    script_root = get_my_script_root()
    dirs = [script_root]
    config_file = get_script_dirs_config_file()
    data = load_json(config_file, default=[])
    seen_paths = {os.path.realpath(dirs[0])}

    for path in _get_myscripts_repos():
        real = os.path.realpath(path)
        if real not in seen_paths:
            seen_paths.add(real)
            dirs.append(path)

    extra_dirs = [entry["directory"] for entry in data]
    extra = os.environ.get("REPO_PATHS", "")
    extra_dirs += [d.strip() for d in extra.split(os.pathsep)]

    for d in extra_dirs:
        if not d:
            continue
        for p in sorted(glob.glob(os.path.expanduser(d))):
            if os.path.isabs(p) and os.path.isdir(p):
                real = os.path.realpath(p)
                if real not in seen_paths:
                    seen_paths.add(real)
                    dirs.append(p)
    repos = [Repo(d) for d in dirs]
    # Keep myscripts first and parent directories in discovery order.
    groups = {}
    for repo in repos[1:]:
        parent = os.path.realpath(os.path.dirname(repo.path))
        repo.sort_group = groups.setdefault(parent, len(groups) + 1)
    return repos


def _is_linked_worktree(repo: Repo) -> bool:
    if not repo.is_hg:
        return False
    out = get_vcs_output("sl", "worktree", "list", "-Tjson", cwd=repo.path)
    entries = json.loads(out) if out else []
    return any(e["current"] and e["role"] == "linked" for e in entries)


class RepoMenu(Menu[Repo]):
    def __init__(self):
        self._start_dir = os.getcwd()
        self._status_widths: List[int] = []
        self._path_width = 0
        super().__init__(
            cancellable=False,
            close_on_selection=False,
            prompt=_MODULE_NAME,
            quick_select=True,
        )
        self._refresh_thread: Optional[threading.Thread] = None
        self._spinner = Spinner()
        self._last_refresh_time = 0.0
        self._focused = True
        self._git_identity_ready = False
        self.add_command(self._sync, hotkey="ctrl+s", show_in_hotkey_bar=True)
        self.add_command(self._amend, hotkey="alt+a", show_in_hotkey_bar=True)
        self.add_command(self._commit, hotkey="alt+c", show_in_hotkey_bar=True)
        self.add_command(self._push, hotkey="alt+p", show_in_hotkey_bar=True)
        self.add_command(
            self._merge_worktree, hotkey="alt+m", show_in_hotkey_bar=True
        )
        self.add_command(self._diff, hotkey="alt+d", show_in_hotkey_bar=True)
        self.add_command(self._discard, hotkey="ctrl+d", show_in_hotkey_bar=True)
        self.add_command(self._delete, hotkey="ctrl+k", show_in_hotkey_bar=True)
        self.add_command(self._amend_and_push, hotkey="alt+a", name="amend+push")
        self.add_command(self._commit_and_sync, hotkey="alt+c", name="commit+sync")
        self.add_command(self._refresh, hotkey="ctrl+r", show_in_hotkey_bar=True)
        self.add_command(
            self._terminal,
            hotkey="ctrl+t",
            show_in_hotkey_bar=True,
        )
        self.add_command(
            self._browse,
            hotkey="ctrl+o",
            show_in_hotkey_bar=True,
        )

    def get_item_text(self, item: Repo) -> str:
        status = " ".join(
            f"\x1b[{color}m{label:<{width}}\x1b[0m" if label else " " * width
            for (label, color), width in zip(item.status_tokens, self._status_widths)
            if width
        )
        vcs_info = item.vcs_info
        if item.is_git and item.branch == "(detached)":
            vcs_info = f"\x1b[1;35m{vcs_info}\x1b[0m"
        elif item.has_missing_upstream:
            vcs_info = f"{vcs_info:<{self._branch_width}}  \x1b[90m(no upstream)\x1b[0m"
        date = (
            time_diff_str(item.timestamp, calendar_days=True, show_today=False)
            if item.timestamp is not None
            else ""
        )
        return f"{status}  {item.display_path:<{self._path_width}}  {date:<5}  {vcs_info}".rstrip()

    def get_item_color(self, item: Repo) -> str:
        if not item.vcs:
            return "brightblack"
        return super().get_item_color(item)

    def on_item_selected(self, item: Repo):
        if not item.vcs:
            if not confirm(f'Initialize Git repository in "{item.display_path}"?'):
                return
            try:
                subprocess.run(
                    ["git", "init"],
                    cwd=item.path,
                    check=True,
                    capture_output=True,
                    text=True,
                )
            except subprocess.CalledProcessError as error:
                self.set_message(error.stderr.strip() or error.stdout.strip() or str(error))
                return
            item.is_git = True
        self._open_repo(item)

    def _diff(self):
        repo = self.get_selected_item()
        if repo is not None and repo.vcs:
            self._open_repo(repo, diff=True)

    def _open_repo(self, repo: Repo, *, diff: bool = False):
        try:
            os.chdir(repo.path)
            if repo.is_git:
                from git.git_menu import GitMenu

                menu = GitMenu(prompt_prefix=_MODULE_NAME)
            else:
                from git.hg_menu import HgMenu

                menu = HgMenu(prompt_prefix=_MODULE_NAME)
            if diff:
                menu.show_diff()
            else:
                menu.exec()
        except (FileNotFoundError, NotADirectoryError, subprocess.CalledProcessError):
            # The directory can disappear before chdir or during a menu action.
            if os.path.isdir(repo.path):
                raise
        finally:
            # The manager may have started inside the deleted repo.
            try:
                os.chdir(self._start_dir)
            except (FileNotFoundError, NotADirectoryError):
                os.chdir(get_my_script_root())
        if not os.path.isdir(repo.path):
            self.set_message(f"{repo.display_path} is no longer available")
        self._refresh()

    def _browse(self):
        repo = self.get_selected_item()
        if repo is None:
            return
        start_script("ext/filemgr.py", args=[repo.path])

    def _terminal(self):
        repo = self.get_selected_item()
        if repo is None:
            return
        subprocess.check_call(
            ["start_script", "--cd=false", "r/command_prompt.sh"],
            cwd=repo.path,
        )

    def _run_cmds(self, *commands: List[str]):
        repo = self.get_selected_item()
        if repo is None or not repo.vcs:
            return

        self._run_cmds_for_repo(repo, *commands)
        self._refresh()

    def _run_cmds_for_repo(self, repo: Repo, *commands: List[str]):
        shell_cmd = " && ".join(subprocess.list2cmdline(cmd) for cmd in commands)
        menu = ShellCmdMenu(
            shell_cmd,
            cwd=repo.path,
        )
        menu.exec()

    def _ensure_git_identity(self) -> bool:
        """Prompt for missing global Git identity before creating a commit."""
        if self._git_identity_ready:
            return True

        for key in ("user.name", "user.email"):
            current = subprocess.run(
                ["git", "config", "--global", "--get", key],
                capture_output=True,
                text=True,
                check=False,
            )
            if current.returncode not in (0, 1):
                raise subprocess.CalledProcessError(
                    current.returncode, current.args, current.stderr
                )
            if current.returncode == 0 and current.stdout.strip():
                continue
            value = InputMenu(prompt=f"Git {key}:", prompt_color="green").request_input()
            if not value or not value.strip():
                return False
            subprocess.run(
                ["git", "config", "--global", key, value.strip()], check=True
            )
        self._git_identity_ready = True
        return True

    def _sync(self):
        repos = [repo for repo in self.get_selected_items() if repo.vcs]
        if not repos:
            return
        for repo in repos:
            self._run_cmds_for_repo(repo, *get_sync_cmds(repo.vcs))
        self._refresh()

    def _amend(self, push: bool = False):
        repo = self.get_selected_item()
        if repo is None or not repo.vcs:
            return
        if push and repo.is_hg:
            self.set_message("amend+push is not supported for hg")
            return
        if repo.is_git and not self._ensure_git_identity():
            return
        self._run_cmds(*get_amend_cmds(repo.vcs, push=push))

    def _push(self):
        repo = self.get_selected_item()
        if repo is None:
            return
        if repo.is_git:
            self._run_cmds(["git", "push"])
        elif repo.is_hg:
            self._run_cmds(["hg", "push"])

    def _merge_worktree(self):
        repo = self.get_selected_item()
        if repo is None or not repo.is_git:
            self.set_message("Select a Git checkout to merge")
            return

        def git(path: str, *args: str):
            return run_vcs("git", "-C", path, *args, check=True)

        failure = "Merge stopped"
        try:
            branch = git(repo.path, "branch", "--show-current").stdout.strip()
            if not branch or branch in ("main", "master"):
                self.set_message("Select a feature branch to merge")
                return

            listing = git(repo.path, "worktree", "list", "--porcelain", "-z").stdout
            target_path = listing.split("\0", 1)[0].removeprefix("worktree ")
            if os.path.realpath(repo.path) == os.path.realpath(target_path):
                self.set_message("Select a linked feature worktree")
                return

            target = git(target_path, "branch", "--show-current").stdout.strip()
            if target not in ("main", "master"):
                self.set_message("Check out main or master in the primary checkout first")
                return

            if not confirm(
                f"Merge {branch} into {target} and remove its worktree and branch?"
            ):
                return

            for path, expected_branch in ((repo.path, branch), (target_path, target)):
                current_branch = git(path, "branch", "--show-current").stdout.strip()
                if current_branch != expected_branch:
                    self.set_message(f"Branch changed in {path}. Run merge again.")
                    return

                git_dir = git(path, "rev-parse", "--absolute-git-dir").stdout.rstrip("\n")
                dirty = git(path, "status", "--porcelain", "--untracked-files=all").stdout
                # A paused Git operation can have a clean working tree.
                operation_markers = (
                    "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge",
                    "rebase-apply", "sequencer", "BISECT_START",
                )
                if dirty or any(
                    os.path.exists(os.path.join(git_dir, marker))
                    for marker in operation_markers
                ):
                    self.set_message(f"Finish outstanding changes or operations in {path}")
                    return

            git(
                repo.path, "-c", "rebase.updateRefs=false", "rebase", "--quiet", "--no-autostash",
                f"refs/heads/{target}",
            )
            if git(target_path, "branch", "--show-current").stdout.strip() != target:
                self.set_message("The target checkout changed. Run merge again.")
                return
            git(
                target_path, "merge", "--quiet", "--ff-only", "--no-overwrite-ignore",
                "--", f"refs/heads/{branch}",
            )
            failure = "Merged, but cleanup stopped"
            if git(repo.path, "branch", "--show-current").stdout.strip() != branch:
                self.set_message("Merged, but the feature checkout changed. Cleanup stopped.")
                return
            git(target_path, "worktree", "remove", "--", repo.path)
            git(target_path, "branch", "-d", "--", branch)
        except subprocess.CalledProcessError as error:
            details = (error.stderr or error.stdout or "").strip().splitlines()
            detail = details[0] if details else f"Git exited with status {error.returncode}"
            self.set_message(f"{failure}: {detail}")
        else:
            self.set_message(f"Merged into {target}")
        finally:
            self._refresh()

    def _discard(self):
        repo = self.get_selected_item()
        if repo is None or not repo.vcs or not repo.dirty:
            return
        if not confirm(
            f'Discard all changes in "{repo.display_path}"?', prompt_color="red"
        ):
            return
        discard_all_changes(repo.path, repo.vcs)
        self._refresh()

    def _delete(self):
        repo = self.get_selected_item()
        if repo is None:
            return

        if os.path.realpath(repo.path) == os.path.realpath(get_my_script_root()):
            self.set_message("Cannot delete the myscripts repository")
            return

        if _is_linked_worktree(repo):
            if not confirm(
                f'Remove worktree "{repo.display_path}"?', prompt_color="red"
            ):
                return
            self._run_cmds(["sl", "worktree", "remove", repo.path, "-y"])
            return

        if not confirm(
            f'Permanently delete "{repo.display_path}" and all its files? '
            "This cannot be undone.",
            prompt_color="red",
        ):
            return

        try:
            remove(repo.path)
        except OSError as error:
            self.set_message(str(error))
            return

        self._refresh()

    def _amend_and_push(self):
        self._amend(push=True)

    def _commit(self, sync: bool = False):
        repo = self.get_selected_item()
        if repo is None or not repo.vcs:
            return
        message = prompt_commit_message()
        if message is None:
            return
        if repo.is_git and not self._ensure_git_identity():
            return
        cmds = get_commit_all_cmds(repo.vcs, message, cwd=repo.path)
        if sync:
            cmds += get_sync_cmds(repo.vcs)
        self._run_cmds(*cmds)

    def _commit_and_sync(self):
        self._commit(sync=True)

    def get_status_text(self) -> str:
        # Prepend recent commits of the selected repo on top of the default
        # status bar (message + position indicators).
        repo = self.get_selected_item()
        recent_commits = repo.recent_commits if repo is not None else []
        return prepend_recent_commits(super().get_status_text(), recent_commits)

    def on_created(self):
        self._refresh()

    def on_main_loop(self):
        if self._refresh_thread is not None:
            return

        # Auto-refresh every 10s, but only while the window is focused. to avoid
        # dragging system perf down when running unfocused in the background.
        if self._focused and time.monotonic() - self._last_refresh_time >= 10:
            self._refresh()

    def on_focus_gained(self):
        self._focused = True
        self._refresh()

    def on_focus_lost(self):
        self._focused = False

    def _refresh(self):
        if self._refresh_thread is not None:
            return
        self._last_refresh_time = time.monotonic()
        repos: Optional[List[Repo]] = None

        def worker():
            nonlocal repos
            repos = _get_repos()
            with ThreadPoolExecutor() as pool:
                list(pool.map(Repo.refresh, repos))
            repos.sort(key=lambda repo: (repo.sort_group, -(repo.timestamp or 0.0)))

        self._refresh_thread = threading.Thread(target=worker, daemon=True)
        self._refresh_thread.start()
        while self._refresh_thread.is_alive():
            self.set_prompt(f"{_MODULE_NAME} {self._spinner.frame}")
            self._spinner.advance()
            self.process_events(timeout_sec=0.1)

        self._refresh_thread.join()
        self._refresh_thread = None
        self.set_prompt(_MODULE_NAME)
        if repos is not None:
            selected = self.get_selected_item()
            self._status_widths = [
                max(len(label) for label, _ in column)
                for column in zip(*(repo.status_tokens for repo in repos))
            ]
            self._path_width = max((len(repo.display_path) for repo in repos), default=0)
            self._branch_width = max((len(repo.vcs_info) for repo in repos), default=0)
            self.items[:] = repos
            if selected is not None:
                for index, repo in enumerate(repos):
                    if repo.path == selected.path:
                        self.set_selected_row(index)
                        break
            self.update_screen()


if __name__ == "__main__":
    RepoMenu().exec()
