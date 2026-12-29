import logging
import os
import platform
import re
import shutil
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import List, Optional, TypedDict

from _filelock import FileLock
from _shutil import convert_to_unix_path, is_in_wsl

from utils.jsonutil import load_json, save_json


SCRIPT_DIR_CONFIG_FILE = ".scriptdirconfig.json"


class ScriptDirectoryConfig(TypedDict):
    prefix: str
    recursive: bool
    includeExts: str


@lru_cache(maxsize=None)
def get_script_directory_config(
    path: str, *, default_prefix: str, default_recursive: bool
) -> ScriptDirectoryConfig:
    config: ScriptDirectoryConfig = {
        "prefix": default_prefix,
        "recursive": default_recursive,
        "includeExts": "",
    }
    config.update(load_json(os.path.join(path, SCRIPT_DIR_CONFIG_FILE), default={}))
    assert isinstance(config["prefix"], str)
    assert isinstance(config["recursive"], bool)
    assert isinstance(config["includeExts"], str)
    return config


@dataclass
class ScriptDirectory:
    name: str
    path: str  # absolute path of script directory
    glob: Optional[str] = None  # glob pattern to match files in this directory
    recursive: bool = True


@lru_cache(maxsize=None)
def get_script_dirs_config_file():
    config_json_file = os.path.join(get_data_dir(), "script_directories.json")
    return config_json_file


@lru_cache(maxsize=None)
def get_script_directories() -> List[ScriptDirectory]:
    directories: List[ScriptDirectory] = []

    # Scripts root dir
    directories.append(
        ScriptDirectory(
            name="",
            path=os.path.join(get_my_script_root(), "scripts"),
        )
    )

    # Settings dir
    directories.append(
        ScriptDirectory(
            name="settings",
            path=os.path.join(get_my_script_root(), "settings"),
            glob="*",
        )
    )

    # libs dir
    directories.append(
        ScriptDirectory(
            name="libs",
            path=os.path.join(get_my_script_root(), "libs"),
        )
    )

    # Expose each repository under its directory name (for example,
    # repos/<name>/foo.py becomes <name>/foo.py in the script UI).
    repos_dir = os.path.join(get_my_script_root(), "repos")
    if os.path.isdir(repos_dir):
        for name in sorted(os.listdir(repos_dir), key=str.casefold):
            path = os.path.join(repos_dir, name)
            if os.path.isdir(path):
                config = get_script_directory_config(
                    path,
                    default_prefix=name,
                    default_recursive=False,
                )
                directories.append(
                    ScriptDirectory(
                        name=config["prefix"],
                        path=path,
                        recursive=config["recursive"],
                    )
                )

    config_file = get_script_dirs_config_file()
    data = load_json(config_file, default=[])

    for item in data:
        name = item["name"]

        directory = item["directory"]
        if is_in_wsl():
            directory = convert_to_unix_path(directory, wsl=True)

        if not os.path.isabs(directory):  # is relative path
            directory = os.path.abspath(
                os.path.join(
                    # Relative to "script_directories.json" config file
                    os.path.dirname(config_file),
                    directory,
                )
            )

        if not os.path.isdir(directory):
            logging.warning(f"Script directory does not exist, skipping: {directory}")
            continue

        config = get_script_directory_config(
            directory, default_prefix=name, default_recursive=True
        )
        directories.append(
            ScriptDirectory(
                name=config["prefix"],
                path=directory,
                recursive=config["recursive"],
            )
        )

    return directories


@lru_cache(maxsize=None)
def get_script_root() -> str:
    # Reversely enumerate the script directories in case the user overrides the
    # default script directory root.
    for d in reversed(get_script_directories()):
        if d.name == "":
            logging.debug(f"Script root: {d.path}")
            return d.path

    raise Exception("Failed to find script root directory.")


def invalidate_script_directories_cache() -> None:
    """Reload script directory configuration on the next lookup."""
    get_script_directory_config.cache_clear()
    get_script_directories.cache_clear()
    get_script_root.cache_clear()


@lru_cache(maxsize=None)
def get_my_script_root():
    return os.path.abspath(os.path.dirname(os.path.abspath(__file__)) + "/../../../")


def _migrate_data_dir(legacy: Path, data_dir: Path):
    migrated = data_dir / ".data-migrated"
    if migrated.exists() or not legacy.is_dir():
        return
    with FileLock("myscripts_data_migration"):
        if migrated.exists():
            return
        conflicts = None
        for entry in legacy.iterdir():
            target = data_dir / entry.name
            if target.exists() or target.is_symlink():
                if conflicts is None:
                    conflicts = Path(tempfile.mkdtemp(prefix="legacy-", dir=data_dir))
                target = conflicts / entry.name
            entry.rename(target)
        legacy.rmdir()
        migrated.touch()


@lru_cache(maxsize=None)
def get_data_dir() -> str:
    root = Path(get_my_script_root())
    data_dir = root / ".config"
    data_dir.mkdir(exist_ok=True)
    legacy = root / "tmp" / "data" / platform.node()
    _migrate_data_dir(legacy, data_dir)
    return str(data_dir)


def get_script_history_file():
    return os.path.join(os.path.join(get_data_dir(), "last_script.json"))


def get_bin_dir():
    return os.path.join(get_my_script_root(), "bin")


@lru_cache(maxsize=None)
def get_variable_edit_history_file():
    return os.path.join(get_data_dir(), "variable_edit_history.json")


@lru_cache(maxsize=None)
def get_variable_file() -> str:
    variable_file_v2 = os.path.join(get_data_dir(), "variables_v2.json")

    # TODO: migrate to new variable file
    if True:
        if not os.path.exists(variable_file_v2):
            variable_file_v1 = os.path.join(get_data_dir(), "variables.json")
            if os.path.exists(variable_file_v1):
                shutil.copy(variable_file_v1, get_variable_edit_history_file())

                variables = load_json(variable_file_v1)
                variables_v2 = {k: v[0] for k, v in variables.items()}
                save_json(variable_file_v2, variables_v2)

    return variable_file_v2


def get_script_config_file_path(script_path: str) -> str:
    return os.path.splitext(script_path)[0] + ".config.json"


def get_default_script_config_path(script_path: str) -> str:
    return os.path.join(os.path.dirname(script_path), ".default.config.json")


def get_script_config_file(script_path: str) -> Optional[str]:
    f = get_script_config_file_path(script_path)
    if os.path.exists(f):
        return f

    return None


@lru_cache(maxsize=None)
def get_temp_dir() -> str:
    temp_dir = os.path.join(tempfile.gettempdir(), "myscripts")
    os.makedirs(temp_dir, exist_ok=True)
    return temp_dir


def get_relative_script_path(path: str) -> str:
    path = path.replace("\\", "/")
    for d in get_script_directories():
        prefix = d.path.replace("\\", "/") + "/"
        if path.startswith(prefix):
            path = (d.name + "/" if d.name else "") + path[len(prefix) :]
            break
    return path


def get_absolute_script_path(path: str):
    # If already absolute path
    if os.path.isabs(path):
        return path

    script_dirs = get_script_directories()
    path_arr = path.split("/")
    if path_arr:
        if path_arr[0] == "r" or path_arr[0] == "ext":
            path_arr.insert(0, os.path.join(get_my_script_root(), "scripts"))
        else:
            matched_script_dir = next(
                filter(lambda d: d.name == path_arr[0], script_dirs), None
            )
            if matched_script_dir:
                path_arr[0] = matched_script_dir.path
            else:
                path_arr.insert(0, get_script_root())
    return os.path.join(*path_arr)


def get_script_alias(name_without_ext: str) -> str:
    basename = os.path.basename(name_without_ext)
    if basename:
        words = re.split("[^a-zA-Z0-9]+", basename)
        if 1 <= len(words) <= 4:
            alias = "".join((w[0].lower() if w else "" for w in words))
            # Digits are allowed in aliases, but an alias must start with a letter.
            return alias if alias and not alias[0].isdigit() else ""
        else:
            return ""
    else:
        return ""
