import argparse
import os
import re
import sys
from contextlib import nullcontext
from datetime import datetime
from typing import Any, Dict, List, Literal, NotRequired, Optional, TypedDict

from _filelock import FileLock

from utils.dateutil import format_timestamp, parse_datetime
from utils.editor import edit_text
from utils.menu.dicteditmenu import DictEditMenu
from utils.menu.inputdatemenu import input_date
from utils.menu.inputmenu import InputMenu
from utils.menu.listeditmenu import ListEditMenu
from utils.textutil import truncate_text


class TodoItem(TypedDict):
    id: int
    description: str
    tags: NotRequired[List[str]]  # Lowercase kebab-case, e.g. ["car", "errand"].
    status: Literal["none", "closed", "in_progress", "blocked"]
    due_ts: NotRequired[float]
    session: NotRequired[str]  # ID of the agent session working on this item.
    progress: NotRequired[str]  # Current status summary, written by that session.


_STATUS_SYMBOLS = {"closed": "[✓]", "in_progress": "[…]", "blocked": "[!]", "none": "[ ]"}
_COL_WIDTH = 60
_TAGS_WIDTH = 16
_TAG_RE = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_STATUS_PRIORITY = {"in_progress": 0, "blocked": 1, "none": 2, "closed": 3}


def get_relative_time_str(ts: float) -> str:
    date = datetime.fromtimestamp(ts)
    now = datetime.now(date.tzinfo)
    diff = (date.date() - now.date()).days

    if diff == 0:
        return "today"
    else:
        sign = "+" if diff > 0 else "-"
        days = abs(diff)
        if days > 365:
            years, remainder = divmod(days, 365)
            months = remainder // 30
            return f"{sign}{years}y{f'{months}M' if months else ''}"
        elif days > 30:
            months, days = divmod(days, 30)
            return f"{sign}{months}M{f'{days}d' if days else ''}"
        else:
            return f"{sign}{days}d"


def get_pretty_ts(ts):
    date_str = format_timestamp(ts, show_hhmm=False)
    time_diff_str = get_relative_time_str(ts)
    return f"{time_diff_str:>7} {date_str}"


def _format_tags(tags: List[str]) -> str:
    return ", ".join(sorted(tags))


def _parse_tags(text: str) -> List[str]:
    tags = [tag.strip() for tag in text.split(",") if tag.strip()]
    bad = [tag for tag in tags if not _TAG_RE.fullmatch(tag)]
    if bad:
        raise argparse.ArgumentTypeError(f"Tags must be lowercase kebab-case (e.g. car, errand): {_format_tags(bad)}")
    return tags


class _EditTodoItemMenu(DictEditMenu):
    def edit_dict_value(self, data: Dict[str, Any], name: str):
        if name in ("due_ts",):
            ts = input_date(
                prompt=name,
                default_ts=data[name],
            )
            if ts:
                data[name] = ts
        elif name == "tags":
            text = InputMenu(prompt=name, text=_format_tags(data[name])).request_input()
            if text is not None:
                try:
                    data[name] = _parse_tags(text)
                except argparse.ArgumentTypeError as e:
                    self.set_message(str(e))
        else:
            return super().edit_dict_value(data, name)

    def get_value_str(self, name: str, val: Any) -> str:
        if name in ("due_ts",):
            return format_timestamp(val)
        elif name == "tags":
            return _format_tags(val)
        else:
            return super().get_value_str(name, val)


class TodoMenu(ListEditMenu[TodoItem]):
    def __init__(
        self,
        data_file: str,
    ):
        if not data_file:
            raise ValueError("TODO_DATA_FILE is unset and --data-file was not given")
        data_dir = os.path.dirname(os.path.abspath(data_file))
        if not os.path.isdir(data_dir):
            raise ValueError(f"Directory of the todo data file does not exist: {data_dir}")

        super().__init__(
            prompt="todo",
            json_file=data_file,
            backup_json=True,
            line_number=False,
            timeout_sec=1.0,
        )

        self.__sort_tasks()
        self.set_selected_row(0)

        self.add_command(self.__duplicate_task, hotkey="ctrl+d")
        self.add_command(self.__edit_description, hotkey="ctrl+e", override=True)
        self.add_command(self.__edit_due, hotkey="alt+d")
        self.add_command(self.__new_task, hotkey="ctrl+n", override=True)
        self.add_command(self.__reload_and_sort, hotkey="ctrl+r")
        self.add_command(self.__set_status_none, hotkey="alt+n")
        self.add_command(self.__set_status_wip, hotkey="alt+w")
        self.add_command(self.__set_status_closed, hotkey="alt+x")
        self.add_command(self.__set_status_blocked, hotkey="alt+b")

    def __new_task(self):
        self.__add_task_interactive(
            {
                "id": self.get_next_id(),
                "status": "none",
                "description": "",
                "due_ts": parse_datetime("today").timestamp(),
            }
        )

    def __duplicate_task(self):
        selected = self.get_selected_item()
        if selected:
            item = selected.copy()
            item["status"] = "none"
            item["due_ts"] = parse_datetime("today").timestamp()
            self.__add_task_interactive(item)

    def __add_task_interactive(self, item: TodoItem):
        self.__edit_item_description(item)
        if not item["description"]:
            return
        self.__add_item(item)

    def __set_status(self, status: str):
        items = list(self.get_selected_items())
        if items:
            for item in items:
                item["status"] = status  # type: ignore
            self.save_json()
            self.update_screen()

    def get_item_text(self, item: TodoItem) -> str:
        # Date
        ts = item.get("due_ts")
        if ts:
            date_str = f"{get_pretty_ts(ts):<13}"
            if (
                item.get("status") not in ("closed", "in_progress", "blocked")
                and datetime.fromtimestamp(ts) < datetime.now()
            ):
                date_str = f"\x1b[31m{date_str}\x1b[0m"
        else:
            date_str = " " * 13

        tags = truncate_text(_format_tags(item.get("tags", [])), max_chars=_TAGS_WIDTH, max_lines=1, include_line_count=False)

        # Description
        desc = truncate_text(item["description"], max_chars=_COL_WIDTH, max_lines=1, include_line_count=False)
        if item.get("session") or item.get("progress"):
            progress = truncate_text(item.get("progress", ""), max_chars=_COL_WIDTH, max_lines=1, include_line_count=False)
            # Robot marks a linked agent session. Two spaces keep the column aligned (emoji is 2 cells wide).
            marker = "🤖" if item.get("session") else "  "
            desc = f"{desc:<{_COL_WIDTH + 2}}  {marker} {progress}"

        # Tags pad one past its width to fit the truncation ellipsis.
        return f"{_STATUS_SYMBOLS[item['status']]} {date_str}  {tags:<{_TAGS_WIDTH + 1}} {desc}"

    def get_item_metadata(self, item: TodoItem) -> str:
        return _get_todo_str(item)

    def get_item_color(self, item: TodoItem) -> str:
        status = item["status"]
        if status == "in_progress":
            return "green"
        if status == "closed":
            return "blue"
        if status == "blocked":
            return "magenta"

        return "white"

    def on_enter_pressed(self):
        selected = self.get_selected_item()
        if selected:
            self.__edit_todo_item(selected)

    def on_timeout(self):
        self.__reload()

    def __reload_and_sort(self):
        self.__reload(force_sort=True)

    def on_escape_pressed(self):
        if not self.clear_input():
            self.set_selected_row(0)

    def get_json_items(self) -> List[TodoItem]:
        return sorted(self.items, key=lambda item: item["id"])

    def save_json(self):
        try:
            super().save_json()
        except Exception as e:
            self.set_message(f"Error on saving: {e}")

    def load_json(self) -> bool:
        try:
            if super().load_json():
                self.refresh()  # Drop matches that index into the old items.
                self.__ensure_ids()
                return True
            return False
        except Exception as e:
            self.set_message(f"Error on loading: {e}")
            return False

    def __ensure_ids(self):
        for item in self.items:
            if "id" not in item:
                item["id"] = self.get_next_id()

    def get_next_id(self) -> int:
        return max((item.get("id", 0) for item in self.items), default=0) + 1

    def __add_item(self, item: TodoItem):
        self.items.append(item)
        self.__sort_tasks()
        self.save_json()
        self.set_selected_item(item)

    def open_ai_agent(self, extra_args: Optional[List[str]] = None):
        prompt_file = os.path.join(os.path.dirname(__file__), "skills/todo-list/SKILL.md")
        args = [
            "--system-prompt",
            prompt_file,
        ]
        if extra_args:
            args += extra_args
        super().open_ai_agent(extra_args=args)

    def __edit_timestamp_field(self, items: List[TodoItem]):
        prompt = "date" if len(items) == 1 else "date for %d items" % len(items)
        default_ts = items[0].get("due_ts") if len(items) == 1 else None
        ts = input_date(prompt=prompt, default_ts=default_ts)
        if ts is None:
            return

        for item in items:
            if ts <= 0.0:
                item.pop("due_ts", None)
            else:
                item["due_ts"] = ts
        self.save_json()
        self.update_screen()

    def __edit_due(self):
        items = list(self.get_selected_items())
        if items:
            self.__edit_timestamp_field(items)

    def __edit_description(self):
        selected = self.get_selected_item()
        if selected:
            self.__edit_item_description(selected)

    def __edit_item_description(self, item: TodoItem):
        new_text = self.run_raw(
            lambda: edit_text(item["description"], tmp_file_ext=".md")
        )
        if new_text != item["description"]:
            item["description"] = new_text
            self.save_json()
            self.update_screen()

    def __edit_todo_item(self, item: TodoItem):
        item.setdefault("tags", [])  # List the field even when unset.
        _EditTodoItemMenu(
            item,
            on_dict_update=lambda _: self.save_json(),
        ).exec()

    def __reload(self, force_sort=False):
        # Keep selection by id. Reloaded items are new objects in file order.
        selected = self.get_selected_item()
        selected_id = selected["id"] if selected else None
        if self.load_json():
            mtime_str = datetime.fromtimestamp(self.last_mtime).strftime("%H:%M:%S")
            self.set_message(f"reloaded ({mtime_str})")
            force_sort = True

        if force_sort:
            self.__sort_tasks()
            for item in self.items:
                if item["id"] == selected_id:
                    self.set_selected_item(item)
                    break

    def __sort_tasks(self):
        self.items.sort(
            key=lambda item: (
                _STATUS_PRIORITY.get(item.get("status", "none"), 1),
                (
                    -item.get("due_ts", 0.0)
                    if item.get("status", "none") == "closed"
                    else item.get("due_ts", sys.float_info.max)
                ),
                item.get("description"),
            ),
        )
        self.refresh()

    def __set_status_none(self):
        self.__set_status("none")

    def __set_status_wip(self):
        self.__set_status("in_progress")

    def __set_status_closed(self):
        self.__set_status("closed")

    def __set_status_blocked(self):
        self.__set_status("blocked")


def _print_invalid_date_error(due: str):
    print("Error: Invalid date format")
    print('Examples: "today", "tmr", "fri", "next monday", "eow", "eom", "eoy", "07/11 2pm", "2026-07-11 14:00", "2pm"')


def _add_todo(data_file: str, desc: str, due: Optional[str] = None, tags: Optional[List[str]] = None):
    menu = TodoMenu(data_file=data_file)
    item: TodoItem = {
        "id": menu.get_next_id(),
        "description": desc,
        "status": "none",
        "due_ts": parse_datetime("today").timestamp(),
    }
    if tags:
        item["tags"] = tags
    if due:
        try:
            dt = parse_datetime(due)
            item["due_ts"] = dt.timestamp()
        except ValueError:
            _print_invalid_date_error(due)
            sys.exit(1)
    menu.items.append(item)
    menu.save_json()
    print("Todo item added:")
    _print_todo(item)


def _delete_todo(data_file: str, todo_id: int):
    menu = TodoMenu(data_file=data_file)
    item_to_delete = next(
        (item for item in menu.items if item.get("id") == todo_id), None
    )
    if item_to_delete:
        menu.items.remove(item_to_delete)
        menu.save_json()
        print(f"Todo item deleted (id={todo_id})")
    else:
        print(f"Todo item not found (id={todo_id})")
        sys.exit(1)


def _edit_todo(
    data_file: str,
    todo_id: int,
    desc: Optional[str] = None,
    status: Optional[str] = None,
    due: Optional[str] = None,
    session: Optional[str] = None,
    progress: Optional[str] = None,
    tags: Optional[List[str]] = None,
):
    menu = TodoMenu(data_file=data_file)
    item = next((item for item in menu.items if item.get("id") == todo_id), None)
    if not item:
        print(f"Todo item not found (id={todo_id})")
        sys.exit(1)

    if desc is not None:
        item["description"] = desc
    if tags:
        item["tags"] = tags
    elif tags is not None:
        item.pop("tags", None)
    if status is not None:
        item["status"] = status  # type: ignore
    if due is not None:
        try:
            dt = parse_datetime(due)
            item["due_ts"] = dt.timestamp()
        except ValueError:
            _print_invalid_date_error(due)
            sys.exit(1)
    if session:
        item["session"] = session
        if status is None:
            item["status"] = "in_progress"
    elif session is not None:
        item.pop("session", None)
    if progress is not None:
        item["progress"] = progress

    menu.save_json()
    print("Todo item updated:")
    _print_todo(item)


def _get_todo_str(item: TodoItem) -> str:
    ts = item.get("due_ts")
    due_str = format_timestamp(ts, show_year=True) if ts else "None"

    desc = item.get("description", "")
    if "\n" in desc:
        desc_str = "Description: |\n" + "\n".join(
            f"  {line}" for line in desc.splitlines()
        )
    else:
        desc_str = f"Description: {desc}"

    lines = [
        f"<todo-item id=\"{item.get('id', 0)}\">",
        f"Status: {item.get('status', 'None')}",
        f"Due: {due_str}",
    ]
    if item.get("tags"):
        lines.append(f"Tags: {_format_tags(item['tags'])}")
    if item.get("session"):
        lines.append(f"Session: {item['session']}")
    if item.get("progress"):
        lines.append(f"Progress: {item['progress']}")
    return "\n".join(lines + [desc_str, "</todo-item>"])


def _print_todo(item: TodoItem):
    print(_get_todo_str(item))


def _print_todos(items: List[TodoItem]):
    for item in items:
        _print_todo(item)


def _list_todos(data_file: str, show_all: bool = False, session: Optional[str] = None):
    menu = TodoMenu(data_file=data_file)
    filtered_items = [
        item
        for item in menu.items
        if (show_all or item.get("status") != "closed")
        and (session is None or item.get("session") == session)
    ]
    _print_todos(filtered_items)


def _search_todos(data_file: str, query: str):
    menu = TodoMenu(data_file=data_file)
    query = query.lower()
    filtered_items = [
        item
        for item in menu.items
        if query in item.get("description", "").lower()
        or query in ",".join(item.get("tags", []))
    ]
    _print_todos(filtered_items)


def _main():
    parser = argparse.ArgumentParser(
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
    )
    parser.add_argument(
        "--data-file",
        type=str,
        help="Path to todo list data file",
        default=os.environ.get("TODO_DATA_FILE"),
    )

    subparsers = parser.add_subparsers(dest="command")

    add_parser = subparsers.add_parser("add", help="Add a new todo item")
    add_parser.add_argument(
        "--desc",
        required=True,
        help="Description of the todo item (multiline text is supported). Start with a verb, keep it minimal",
    )
    add_parser.add_argument("--due", help="Due date/time")
    add_parser.add_argument("--tags", type=_parse_tags, help='Comma-separated, lowercase kebab-case, e.g. "car,errand"')

    delete_parser = subparsers.add_parser("delete", help="Delete a todo item")
    delete_parser.add_argument("id", type=int, help="ID of the todo item to delete")

    edit_parser = subparsers.add_parser("edit", help="Edit an existing todo item")
    edit_parser.add_argument("id", type=int, help="ID of the todo item to edit")
    edit_parser.add_argument("--desc", help="New description for the todo item")
    edit_parser.add_argument("--due", help="New due date/time")
    edit_parser.add_argument("--tags", type=_parse_tags, help='Replace tags ("" to clear)')
    edit_parser.add_argument(
        "--session", help='Agent session ID working on it ("" to unlink)'
    )
    edit_parser.add_argument("--progress", help="Current status summary")
    edit_parser.add_argument(
        "--status", choices=["none", "closed", "in_progress", "blocked"], help="New status"
    )

    list_parser = subparsers.add_parser("list", help="List todo items")
    list_parser.add_argument(
        "--all", action="store_true", help="Show all items including closed ones"
    )
    list_parser.add_argument("--session", help="Only items linked to this session ID")

    search_parser = subparsers.add_parser("search", help="Search todo items")
    search_parser.add_argument("query", help="Search query")

    args = parser.parse_args()

    # Writes hold the lock from load to save, so concurrent calls don't drop each other's changes.
    lock = FileLock("todo_list") if args.command in ("add", "delete", "edit") else nullcontext()
    with lock:
        _run_command(args)


def _run_command(args):
    if args.command == "add":
        _add_todo(data_file=args.data_file, desc=args.desc, due=args.due, tags=args.tags)
    elif args.command == "delete":
        _delete_todo(data_file=args.data_file, todo_id=args.id)
    elif args.command == "edit":
        _edit_todo(
            data_file=args.data_file,
            todo_id=args.id,
            desc=args.desc,
            status=args.status,
            due=args.due,
            session=args.session,
            progress=args.progress,
            tags=args.tags,
        )
    elif args.command == "list":
        _list_todos(data_file=args.data_file, show_all=args.all, session=args.session)
    elif args.command == "search":
        _search_todos(data_file=args.data_file, query=args.query)
    else:
        menu = TodoMenu(data_file=args.data_file)
        menu.exec()


if __name__ == "__main__":
    _main()
