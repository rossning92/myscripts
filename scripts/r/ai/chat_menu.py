import argparse
import asyncio
import base64
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import Future
from datetime import datetime
from pathlib import Path
from pprint import pformat
from queue import Empty, Queue
from threading import Thread
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple, Union
from urllib.parse import unquote_to_bytes

from ai.chat import (
    complete_chat,
    get_context_text,
    get_image_url_text,
    get_reasoning_text,
    get_tool_result_text,
    get_tool_use_text,
)
from ai.models import DEFAULT_MODEL, get_model, get_model_ids
from ai.title_generator import generate_title, get_fallback_title
from ai.utils.session import Session, load_session, save_session
from ai.utils.message import Message
from ai.utils.tooluse import ToolDefinition, ToolResult, ToolUse
from ai.utils.usagemetadata import UsageMetadata
from utils.clip import get_clip, set_clip
from utils.dateutil import format_timestamp
from utils.editor import edit_text
from utils.encode_image_base64 import encode_image_base64
from utils.gitignore import create_gitignore
from utils.historymanager import HistoryManager
from utils.http import is_retryable_error
from utils.jsonschema import JSONSchema
from utils.menu import Menu
from utils.menu.confirmmenu import confirm
from utils.menu.exceptionmenu import ExceptionMenu
from utils.menu.filemenu import FileMenu
from utils.menu.inputmenu import InputMenu
from utils.menu.jsoneditmenu import JsonEditMenu
from utils.menu.listeditmenu import ListEditMenu
from utils.menu.textmenu import CODE_BG_COLOR, MarkdownLines, TextMenu
from utils.menu.valueeditmenu import ValueEditMenu
from utils.platform import is_termux
from utils.script.path import get_data_dir
from utils.shutil import shell_open
from utils.spinner import Spinner
from utils.template import render_template
from utils.term import set_terminal_title
from utils.textutil import is_text_file, truncate_text

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


_MODULE_NAME = Path(__file__).stem

_MAX_SESSION_HISTORY = 200
_SESSION_FILE_NAME = "session.json"
_USER_MESSAGE_BACKGROUND = "slateblue"

_INTERRUPT_MESSAGE = "[INTERRUPTED]"
_MAX_RETRIES = 5
_RETRY_INITIAL_DELAY_SEC = 1.0
_RETRY_MAX_DELAY_SEC = 30.0

EXPERIMENTAL_FOLLOW_NEW_MESSAGE = False

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _start_background_loop(loop: asyncio.AbstractEventLoop):
    """Run an asyncio loop forever in a background thread."""
    asyncio.set_event_loop(loop)
    loop.run_forever()


_loop = asyncio.new_event_loop()
Thread(target=_start_background_loop, args=(_loop,), daemon=True).start()


def _get_prompt_dir() -> str:
    prompt_dir = os.environ.get("PROMPT_DIR")
    if prompt_dir:
        return prompt_dir

    prompt_dir = os.path.join(_SCRIPT_DIR, "prompts")
    return prompt_dir


def get_default_data_dir():
    return os.path.join(get_data_dir(), _MODULE_NAME)


def _select_model(current: str) -> Optional[str]:
    menu = ValueEditMenu(
        type={"type": "string", "enum": get_model_ids()},
        value=current,
        prompt="model",
    )
    menu.exec()
    return None if menu.is_cancelled else menu.value


class SettingsMenu(JsonEditMenu):
    def __init__(self, json_file: str, model: Optional[str]) -> None:
        super().__init__(json_file=json_file)

        if model:
            self.data["model"] = model

    def get_default_values(self) -> Dict[str, Any]:
        return {"generate_title": True, "model": DEFAULT_MODEL}

    def edit_dict_value(self, data: Dict[str, Any], name: str):
        if name != "model":
            return super().edit_dict_value(data, name)
        model = _select_model(data[name])
        if model is not None:
            data[name] = model

    def get_schema(self) -> Optional[JSONSchema]:
        return {
            "type": "object",
            "properties": {
                "generate_title": {"type": "boolean"},
                "model": {"type": "string"},
            },
        }


class Line:
    def __init__(
        self,
        role: str,
        msg_index: int,
        subindex: int,
        text: str = "",
        image_url: Optional[str] = None,
        context: Optional[str] = None,
        reasoning: Optional[str] = None,
        tool_use: Optional[ToolUse] = None,
        tool_result: Optional[ToolResult] = None,
        type: Optional[str] = None,
    ) -> None:
        self.role = role
        self.text = text
        self.image_url = image_url
        self.context = context
        self.msg_index = msg_index
        self.subindex = subindex  # subindex with in the message
        self.reasoning = reasoning
        self.tool_use = tool_use
        self.tool_result = tool_result
        self.type = type

    def __str__(self) -> str:
        if self.context:
            return get_context_text(self.context)
        elif self.reasoning:
            return get_reasoning_text(self.reasoning)
        elif self.tool_use:
            return get_tool_use_text(self.tool_use)
        elif self.tool_result:
            return get_tool_result_text(self.tool_result)
        elif self.image_url:
            return get_image_url_text(self.image_url)
        else:
            return self.text


class _ReplyLine(Line):
    def __init__(
        self, msg_index: int, subindex: int, previous: Optional[Line], text: str
    ):
        super().__init__("assistant", msg_index, subindex, text=text)
        if isinstance(previous, _ReplyLine) and previous.msg_index == msg_index:
            self.markdown = previous.markdown
        else:
            self.markdown = MarkdownLines()
        self.index = self.markdown.append(text)

    def append_text(self, text: str):
        self.text += text
        self.markdown.update_last(self.text)


class ActivityLine(Line):
    def __init__(self, first: Line):
        super().__init__(
            role="assistant", msg_index=first.msg_index, subindex=first.subindex
        )
        self.entries = [first]

    def __str__(self) -> str:
        tools = Counter(
            line.tool_use["tool_name"] for line in self.entries if line.tool_use
        )
        summary_color = "\033[38;5;244m"
        parts = []
        for name, count in tools.items():
            label = f"{count} {name}"
            if name == "edit":
                changes = Counter(
                    line.text[0] for line in self.entries if line.type == "diff"
                )
                if changes:
                    label += (
                        f" (\033[32m+{changes['+']}{summary_color} "
                        f"\033[31m-{changes['-']}{summary_color})"
                    )
            parts.append(label)
        reasoning = sum(bool(line.reasoning) for line in self.entries)
        if reasoning:
            parts.append(f"{reasoning} reasoning")
        summary = " · ".join(parts) or "Activity"
        return f"  {summary_color}{summary}\033[0m"


class _ActivityMenu(Menu[Line]):
    def __init__(self, activity: ActivityLine):
        super().__init__(
            items=activity.entries,
            prompt="activity",
            line_number=False,
            search_mode=False,
            wrap_text=False,
            highlight={r"^\+": "green", r"^-": "red"},
        )

    def on_enter_pressed(self):
        selected = self.get_selected_item()
        if not selected:
            return
        if selected.reasoning:
            TextMenu(text=selected.reasoning, prompt="reasoning").exec()
        elif selected.tool_use:
            args = pformat(selected.tool_use["args"], sort_dicts=False, width=200)
            TextMenu(text=args, prompt="tool use args").exec()
        elif selected.tool_result:
            TextMenu(text=selected.tool_result["content"], prompt="tool result").exec()


class _SessionItem:
    def __init__(
        self,
        path: str,
    ) -> None:
        self.path = path
        session = load_session(path)
        messages = session["messages"]

        self.text = session.get("title") or (
            messages[0]["text"] if messages else ""
        )
        ts = format_timestamp(os.path.getmtime(path))
        ts = f"\033[34m{ts}\033[0m" if ts else ts
        parts = [
            ts,
            truncate_text(self.text),
        ]
        self.preview = " ".join(part for part in parts if part)

    def __str__(self) -> str:
        return self.text


class _Attachment:
    def __init__(self, name: str, kind: Literal["image", "text"], content: str):
        self.name = name
        self.kind = kind
        self.content = content

    def __str__(self) -> str:
        return f"{self.name} ({self.kind})"


class _EditAttachmentsMenu(ListEditMenu[_Attachment]):
    def __init__(
        self,
        items: List[_Attachment],
        add_attachment: Callable[[], None],
    ) -> None:
        super().__init__(items=items, prompt="attachments")
        self.add_command(add_attachment, hotkey="alt+a")


class _SelectSessionMenu(Menu[_SessionItem]):
    def __init__(self, session_dir: str) -> None:
        self.__session_dir = session_dir
        super().__init__(prompt="load session")
        self.__refresh()
        self.add_command(self.__delete_session, hotkey="ctrl+k")

    def __refresh(self):
        session_files = glob.glob(
            os.path.join(self.__session_dir, "*", _SESSION_FILE_NAME)
        )
        self.items[:] = [
            _SessionItem(f)
            for f in reversed(sorted(session_files, key=os.path.getmtime))
        ]

    def __delete_session(self):
        sessions = self.get_selected_items()
        if sessions and confirm("delete session?"):
            for session in sessions:
                if os.path.basename(session.path) == _SESSION_FILE_NAME:
                    shutil.rmtree(os.path.dirname(session.path))
                else:
                    os.remove(session.path)
            self.__refresh()

    def get_item_text(self, item: _SessionItem) -> str:
        return item.preview

    def match_item(self, patt: str, item: _SessionItem, index: int) -> int:
        return super().match_item(patt, item, index)


def _export_image(image_url: str) -> str:
    header, payload = image_url.split(",", 1)
    mime_type = header.split(";")[0].split(":", 1)[1]
    extension = mime_type.split("/")[1]
    data = (
        base64.b64decode(payload) if ";base64" in header else unquote_to_bytes(payload)
    )
    image_dir = os.path.join(get_default_data_dir(), "exported_images")
    os.makedirs(image_dir, exist_ok=True)
    hash_name = hashlib.md5(data).hexdigest()[:8]
    image_file = os.path.join(image_dir, f"{hash_name}.{extension}")
    if not os.path.exists(image_file):
        with open(image_file, "wb") as f:
            f.write(data)

    return image_file


class ChatMenu(Menu[Line]):
    def __init__(
        self,
        copy=False,
        data_dir: Optional[str] = None,
        message: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[str] = None,
        image_urls: Optional[List[str]] = None,
        prompt: str = "›",
        prompt_file: Optional[str] = None,
        system_prompt="",
        settings_menu_class=SettingsMenu,
        settings_file: str = "settings.json",
        cancellable: bool = False,
        headless: bool = False,
        title: str = "chat_menu",
        **kwargs,
    ) -> None:
        self.__title = title
        self.__copy = copy
        self.__headless = headless
        self.__first_message = message
        self.__attachments: List[_Attachment] = []
        if context and is_text_file(context):
            context_file = context
            with open(context, "r", encoding="utf-8") as f:
                context = f.read()
            self.__attachments.append(
                _Attachment(name=context_file, kind="text", content=context)
            )
        elif context:
            self.__attachments.append(
                _Attachment(name="context", kind="text", content=context)
            )
        for index, image_url in enumerate(image_urls or [], start=1):
            self.__attachments.append(
                _Attachment(
                    name=f"image {index}", kind="image", content=image_url
                )
            )
        self.__is_running = False
        self.__spinner = Spinner()
        self.__last_spinner_update = 0.0
        self.__last_copied_line: Optional[Line] = None
        self.__streaming_reasoning_line: Optional[Line] = None
        self.__activity: Optional[ActivityLine] = None
        self._pending_tools: Dict[str, Line] = {}
        self.__lines: List[Line] = []
        self.__prompt = prompt
        self.__prompt_file = prompt_file
        self.__system_prompt = system_prompt
        self.__copy_mode = 0
        self.__chat_task: Optional[Future[None]] = None
        self.__title_task: Optional[Future[str]] = None
        self.__session_title: Optional[str] = None
        self.__terminal_title_state: Literal["idle", "generating", "done"] = "idle"
        self.__retry_count = 0
        self.__last_usage: Optional[Tuple[str, UsageMetadata]] = None
        self.__stream_usage: Optional[Tuple[str, UsageMetadata]] = None
        self.__message_queue: List[str] = []
        self.__title_events: Queue[Callable[[], None]] = Queue()
        self.__native_file_picker_state: Optional[
            Literal["waiting_for_blur", "waiting_for_focus", "cancelled"]
        ] = None

        self._out_message: Optional[Message] = None

        self.__data_dir = (
            data_dir if data_dir else os.path.join(".config", _MODULE_NAME)
        )
        os.makedirs(self.__data_dir, exist_ok=True)
        create_gitignore(self.__data_dir)

        self.__data_dir_menu = FileMenu(
            prompt="data dir", goto=self.__data_dir, sort_by="mtime", esc_to_close=True
        )
        self.__add_file_menu = FileMenu(
            prompt="add file", goto=self.__data_dir, sort_by="mtime"
        )

        self.__settings_menu = settings_menu_class(
            json_file=os.path.join(self.__data_dir, settings_file),
            model=model,
        )

        super().__init__(
            items=self.__lines,
            search_mode=False,
            wrap_text=True,
            line_number=True,
            follow=True,
            cancellable=cancellable,
            **kwargs,
        )

        self.add_command(self.__add_file, hotkey="alt+a")
        if is_termux():
            self.add_command(self.__add_file_native, hotkey="alt+a")
        self.add_command(self.__edit_context)
        self.add_command(self.__edit_attachments, hotkey="alt+c")
        self.add_command(self.__edit_message, hotkey="alt+e")
        self.add_command(self.__select_model, hotkey="alt+m")
        self.add_command(self.__edit_prompt, hotkey="alt+p")
        self.add_command(self.__edit_settings, hotkey="alt+s")
        self.add_command(self.__go_prev_message, hotkey="alt+left")
        self.add_command(self.__go_next_message, hotkey="alt+right")
        self.add_command(self.__load_session, hotkey="ctrl+l")
        self.add_command(self.__load_prompt)
        self.add_command(self.__save_prompt)
        self.add_command(self.__open_selected_item)
        self.add_command(self.__take_photo)
        self.add_command(self.__show_system_prompt)
        self.add_command(self.__open_data_dir, hotkey="alt+d")
        self.add_command(self.__copy_messages, hotkey="ctrl+y", override=True)
        self.add_command(self.continue_session, hotkey="alt+enter")
        self.add_command(self.new_session, hotkey="ctrl+n")
        self.add_command(self.__regenerate, hotkey="ctrl+r")
        self.add_command(self.__regenerate_title)
        self.add_command(self.save_session, hotkey="ctrl+s")
        self.add_command(self.__revert_messages, hotkey="ctrl+z")

        self.__session_dir = os.path.join(self.__data_dir, "sessions")
        self.__history_manager = HistoryManager(
            save_dir=self.__session_dir,
            prefix="",
            ext="",
            max_history=_MAX_SESSION_HISTORY,
            directory=True,
        )

        self.__session: Session = {"messages": []}
        self.__messages = self.__session["messages"]
        self.__session_file = self.__get_new_session_file()

        self.__update_terminal_title(state="idle")
        self.__update_prompt()

    def exec(self) -> int:
        if not self.__headless:
            return super().exec()
        if self.__first_message is None:
            raise ValueError("headless mode requires a prompt")
        self.send_message(self.__first_message)
        if self.__messages and self.__messages[-1]["role"] == "assistant":
            response = self.__messages[-1]
            images = response.get("image_urls", [])
            if images and not self.__copy:
                for image_url in images:
                    print(_export_image(image_url))
            else:
                print(response["text"])
        return -1

    def __add_file(self):
        file = self.__add_file_menu.select_file()
        if file:
            self.__add_file_path(file)

    def __add_file_native(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            selected_file = os.path.join(tmp_dir, "selected_file")
            self.__native_file_picker_state = "waiting_for_blur"
            try:
                subprocess.run(
                    ["termux-storage-get", selected_file],
                    check=True,
                )
                result = _wait_for_file_copy(
                    selected_file,
                    cancelled=lambda: self.__native_file_picker_state == "cancelled",
                    wait=self.process_events,
                )
            except (OSError, subprocess.CalledProcessError) as e:
                self.set_message(f"failed to select file: {e}")
                return
            finally:
                self.__native_file_picker_state = None

            if result == "cancelled":
                self.set_message("file selection cancelled")
                return

            self.__add_file_path(selected_file, detect_image_content=True)

    def on_focus_lost(self):
        super().on_focus_lost()
        if self.__native_file_picker_state == "waiting_for_blur":
            self.__native_file_picker_state = "waiting_for_focus"

    def on_focus_gained(self):
        super().on_focus_gained()
        if self.__native_file_picker_state == "waiting_for_focus":
            self.__native_file_picker_state = "cancelled"

    def __add_file_path(
        self,
        file: str,
        detect_image_content: bool = False,
        image_mime_type: Optional[str] = None,
    ) -> bool:
        try:
            if detect_image_content:
                image_mime_type = _detect_image_mime_type(file)
            if image_mime_type:
                with open(file, "rb") as f:
                    encoded = base64.b64encode(f.read()).decode("utf-8")
                self.__attachments.append(
                    _Attachment(
                        name=file,
                        kind="image",
                        content=f"data:{image_mime_type};base64,{encoded}",
                    )
                )
            elif _is_image_file(file):
                self.__attachments.append(
                    _Attachment(
                        name=file,
                        kind="image",
                        content=encode_image_base64(file),
                    )
                )
            else:
                with open(file, "r", encoding="utf-8") as f:
                    self.__attachments.append(
                        _Attachment(name=file, kind="text", content=f.read())
                    )
        except (OSError, UnicodeError, ValueError) as e:
            self.set_message(f"failed to add file: {e}")
            return False
        self.__update_prompt()
        return True

    def __copy_block(self, index: int):
        # Check if it's in the code block; if so, copy all the code.
        msg_index = self.__lines[index].msg_index
        is_code_block = False
        start = -1
        stop = -1
        text: List[str] = []
        for i, line in enumerate(self.__lines):
            if line.msg_index != msg_index or isinstance(line, ActivityLine):
                continue
            if line.text.startswith("```"):
                is_code_block = not is_code_block
                if is_code_block:
                    text.clear()
                    start = i + 1
                else:
                    stop = i - 1
                    if start <= index <= stop:
                        if self.copy_to_clipboard("\n".join(text), "code copied"):
                            self.set_selection(start, stop)
                        return
            elif is_code_block:
                text.append(line.text)

        # Copy the whole message.
        start = -1
        stop = -1
        text = []
        for i, line in enumerate(self.__lines):
            if line.msg_index == msg_index and not isinstance(line, ActivityLine):
                if start == -1:
                    start = i
                stop = i
                text.append(line.text)
        if self.copy_to_clipboard("\n".join(text), "message copied"):
            self.set_selection(start, stop)
        return

    def __create_prompt_file_menu(self, prompt: str):
        return FileMenu(
            prompt=prompt,
            goto=_get_prompt_dir(),
            show_size=False,
            recursive=True,
            allow_cd=False,
            config_dir=os.path.join(".config", "load_prompt_menu"),
        )

    def __edit_context(self):
        context_attachment = next(
            (
                attachment
                for attachment in self.__attachments
                if attachment.kind == "text" and attachment.name == "context"
            ),
            None,
        )
        old_context = context_attachment.content if context_attachment else ""
        new_context = self.run_raw(
            lambda: edit_text(old_context, tmp_file_ext=".md")
        )
        if new_context.strip():
            if context_attachment:
                context_attachment.content = new_context
            else:
                self.__attachments.append(
                    _Attachment(name="context", kind="text", content=new_context)
                )
        elif context_attachment:
            self.__attachments.remove(context_attachment)
        self.__update_prompt()

    def __edit_attachments(self):
        _EditAttachmentsMenu(
            items=self.__attachments,
            add_attachment=self.__add_file,
        ).exec()
        self.__update_prompt()

    def __edit_message(self, msg_index=-1):
        if self.__is_running:
            return

        if msg_index < 0:
            selected = self.get_selected_item()
            if selected:
                msg_index = selected.msg_index
            else:
                self.set_message("error: no message selected")
                return

        if msg_index < 0 or msg_index >= len(self.get_messages()):
            self.set_message("error: no message to edit")
            return

        message = self.get_messages()[msg_index]
        content = message["text"]
        new_content = self.run_raw(lambda: edit_text(content, tmp_file_ext=".md"))
        if new_content != content:
            message["text"] = new_content

            # Delete all messages after.
            del self.get_messages()[msg_index + 1 :]

            self.__refresh_lines()
            if msg_index == 0:
                self.__session.pop("title", None)
                self.__refresh_session_title()
            self.__update_terminal_title()

            if message["role"] == "user":
                self.send_message("")

    def __edit_settings(self):
        generate_title = self.get_settings()["generate_title"]
        self.__settings_menu.exec()
        if generate_title != self.get_settings()["generate_title"]:
            self.__refresh_session_title()

    def __select_model(self):
        model = _select_model(self.get_settings()["model"])
        if model is not None:
            self.set_setting("model", model)

    def __navigate_message(self, direction: Literal["next", "prev"]):
        i = self.get_selected_index()
        if i < 0:
            return

        r = (
            range(i + 1, len(self.__lines))
            if direction == "next"
            else range(i - 1, -1, -1)
        )

        for j in r:
            line = self.__lines[j]
            if isinstance(line, ActivityLine):
                continue
            if line.msg_index != self.__adjacent_msg_index(j, -1):
                self.set_selected_item(line)
                return

    def __go_next_message(self):
        self.__navigate_message("next")

    def __go_prev_message(self):
        self.__navigate_message("prev")

    def __edit_prompt(self):
        self.__edit_message(msg_index=0)

    def __save_prompt(self):
        line = self.get_selected_item()
        if not line:
            self.set_message("no message found")
            return

        message = self.get_messages()[line.msg_index]
        content = message["text"]

        menu = self.__create_prompt_file_menu(prompt="save prompt")
        prompt_file = menu.select_new_file(ext=".md")
        if not prompt_file:
            return

        os.makedirs(os.path.dirname(prompt_file), exist_ok=True)
        with open(prompt_file, "w", encoding="utf-8") as f:
            f.write(content)

        self.set_message(f"prompt saved: {prompt_file}")

    def __load_session(self):
        menu = _SelectSessionMenu(session_dir=self.__session_dir)
        menu.exec()
        selected = menu.get_selected_item()
        if selected:
            self.load_session(selected.path)

    def __load_prompt(self, prompt_file: Optional[str] = None):
        if not prompt_file:
            menu = self.__create_prompt_file_menu(prompt="load prompt")
            prompt_file = menu.select_file()

        if not prompt_file:
            return

        with open(prompt_file, "r", encoding="utf-8") as f:
            message = f.read()

        # Collect context values for template variables
        context: Dict[str, str] = {}
        while True:
            undefined_names: List[str] = []
            rendered_message = render_template(
                template=message,
                context=context,
                undefined_names=undefined_names,
            )
            if not undefined_names:
                break
            for name in undefined_names:
                val = InputMenu(prompt=f"enter {name}").request_input()
                if not val:
                    return
                context[name] = val

        self.set_input(self.get_input() + rendered_message)

    def __open_selected_item(self) -> bool:
        selected = self.get_selected_item()
        if selected:
            if isinstance(selected, ActivityLine):
                _ActivityMenu(selected).exec()
                return True
            if selected.context:
                TextMenu(text=selected.context, prompt="context").exec()
                return True
            elif selected.image_url:
                self.__open_image(selected.image_url)
                return True
        return False

    def __open_image(self, image_url: str) -> None:
        viewer = "Open in default viewer"
        menu = Menu[str](
            items=[viewer, "Open in browsercli"],
            prompt="image",
            enable_command_palette=False,
            quick_select=True,
        )
        menu.exec()
        selected = menu.get_selected_item()
        if selected is None:
            return

        try:
            image_file = _export_image(image_url)
            if selected == viewer:
                shell_open(image_file)
            else:
                subprocess.run(
                    [
                        "run_script",
                        "r/web/open_in_browsercli.py",
                        os.path.abspath(image_file),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                )
        except subprocess.CalledProcessError as e:
            self.set_message(e.stderr.strip() or str(e))
        except (OSError, ValueError) as e:
            self.set_message(f"failed to open image: {e}")

    def __take_photo(self):
        if not is_termux():
            self.set_message("taking photo is only supported on Android")
            return

        tmp_photo = os.path.join(tempfile.gettempdir(), "photo.jpg")
        try:
            subprocess.run(
                ["termux-camera-photo", "-c", "0", tmp_photo],
                check=True,
            )
        except Exception as e:
            self.set_message(f"failed to take photo: {e}")
            return

        self.__add_file_path(tmp_photo)
        self.__update_prompt()

    def __revert_messages(self):
        if self.__is_running:
            return

        if self.__attachments:
            self.__attachments.clear()
            self.__update_prompt()
            return

        messages = self.get_messages()
        for msg_index in range(len(messages) - 1, -1, -1):
            message = messages[msg_index]
            if message["role"] == "user" and not message.get("tool_result"):
                self.revert_messages(from_msg_index=msg_index)
                return

    def revert_messages(self, from_msg_index: int) -> List[Message]:
        if self.__is_running:
            return []

        removed_messages: List[Message] = []
        messages = self.get_messages()

        if 0 <= from_msg_index < len(messages):
            removed_messages = messages[from_msg_index:]

        if not removed_messages:
            return []

        self._on_messages_reverted(from_msg_index)
        del messages[from_msg_index:]
        self.__last_usage = None
        self.__message_queue.clear()

        self.__refresh_lines()
        oldest_removed = removed_messages[0]
        if oldest_removed["role"] == "user":
            self.set_input(oldest_removed["text"])
            self.__attachments.clear()
            context = oldest_removed.get("context")
            if context:
                self.__attachments.append(
                    _Attachment(name="context", kind="text", content=context)
                )
            for index, image_url in enumerate(
                oldest_removed.get("image_urls", []), start=1
            ):
                self.__attachments.append(
                    _Attachment(
                        name=f"image {index}",
                        kind="image",
                        content=image_url,
                    )
                )
        else:
            self.clear_input()

        self.__refresh_session_title()
        self.__update_terminal_title(
            state="generating" if self.__is_running else "done"
        )
        self.__update_prompt()
        return removed_messages

    def __update_prompt(self):
        prompt = f"{self.__prompt}"
        if self.__attachments:
            prompt += f" ({len(self.__attachments)} files !c)"
        if self.__message_queue:
            prompt += f" (queued: {len(self.__message_queue)})"
        self.set_prompt(prompt)

    def _has_queued_messages(self) -> bool:
        return bool(self.__message_queue)

    def _is_headless(self) -> bool:
        return self.__headless

    def __update_terminal_title(
        self, state: Literal["idle", "generating", "done"] = "done"
    ):
        if self.__headless:
            return
        self.__terminal_title_state = state
        status = {"idle": "", "generating": "⧗", "done": "✓"}[state]
        session_title = None
        if self.__messages:
            session_title = self.__session_title or self.__session.get("title")
            if not session_title:
                first_prompt = self.__messages[0].get("text", "")
                session_title = get_fallback_title(first_prompt)
        if session_title:
            title = f"{status} {session_title}" if status else session_title
        else:
            title = f"{self.__title} {status}" if status else self.__title
        set_terminal_title(title)

    def __title_generation_enabled(self) -> bool:
        settings = self.get_settings()
        # Keep ChatGPT prompts out of the API-key title generator.
        return settings["generate_title"] and get_model(settings["model"]).provider != "chatgpt"

    def __start_title_summary(self, prompt: str):
        if self.__headless or not self.__title_generation_enabled() or not prompt.strip():
            return

        self.__cancel_title_summary()

        async def title_task():
            return await generate_title(prompt)

        def on_title_future_done(title_future: Future[str]):
            if title_future.cancelled() or title_future.exception():
                return
            title = title_future.result()
            if not title:
                return
            self.__title_events.put(
                lambda: self.__apply_title_summary(title_future, prompt, title)
            )

        title_future = asyncio.run_coroutine_threadsafe(title_task(), _loop)
        title_future.add_done_callback(on_title_future_done)
        self.__title_task = title_future

    def __cancel_title_summary(self):
        title_task = self.__title_task
        self.__title_task = None
        if title_task and not title_task.done():
            title_task.cancel()

    def __apply_title_summary(
        self, title_task: Future[str], prompt: str, title: str
    ):
        if (
            self.__title_task is not title_task
            or not self.__title_generation_enabled()
            or not self.__messages
        ):
            return
        first_message = self.__messages[0]
        if first_message.get("text") != prompt:
            return
        self.__title_task = None
        self.__session_title = title
        self.__session["title"] = title
        self.save_session()
        self.__update_terminal_title(state=self.__terminal_title_state)

    def __refresh_session_title(self):
        self.__cancel_title_summary()
        self.__session_title = None
        if not self.__messages:
            return
        first_message = self.__messages[0]
        self.__session_title = self.__session.get("title")
        if not self.__session_title:
            self.__start_title_summary(first_message.get("text", ""))

    def __regenerate_title(self):
        if not self.__messages:
            self.set_message("error: no message to title")
            return
        if not self.__title_generation_enabled():
            self.set_message("error: title generation is disabled")
            return
        prompt = self.__messages[0].get("text", "")
        if not prompt.strip():
            self.set_message("error: first message is empty")
            return
        self.__start_title_summary(prompt)
        self.set_message("regenerating title")

    def __show_system_prompt(self):
        system_prompt = self.get_system_prompt()
        if system_prompt:
            TextMenu(text=system_prompt, prompt="system prompt").exec()
        else:
            self.set_message("no system prompt set")

    def __open_data_dir(self):
        self.__data_dir_menu.exec()

    def __copy_messages(self):
        indices = list(self.get_selected_indices())
        if len(indices) == 1:
            idx = indices[0]
            line = self.__lines[idx]
            if line != self.__last_copied_line:
                self.__copy_mode = 0
                self.__last_copied_line = line

            if self.__copy_mode == 0:
                copied = self.copy_to_clipboard(line.text, f"line {idx + 1} copied")
                if copied and not isinstance(line, ActivityLine):
                    self.__copy_mode = 1
            else:
                self.__copy_block(idx)
        elif len(indices) > 1:
            text = "\n".join(
                line.text
                for line in self.get_selected_items()
                if not isinstance(line, ActivityLine)
            )
            if self.copy_to_clipboard(text, "selected lines copied"):
                self.set_multi_select(False)

    def get_data_dir(self):
        return self.__data_dir

    def __get_new_session_file(self) -> str:
        session_dir = self.__history_manager.get_new_file()
        return os.path.join(session_dir, _SESSION_FILE_NAME)

    def get_session_id(self) -> str:
        assert self.__session_file is not None
        session_file = Path(self.__session_file)
        if session_file.name == _SESSION_FILE_NAME:
            return session_file.parent.name
        return session_file.stem

    def _on_session_changed(self, session_id: str):
        pass

    def _on_messages_reverted(self, from_message_index: int):
        pass

    def get_message_index_and_subindex(self):
        num_messages = len(self.get_messages())
        msg_index = num_messages if self._out_message else num_messages - 1
        if len(self.items) > 0 and self.items[-1].msg_index == msg_index:
            subindex = self.items[-1].subindex + 1
        else:
            subindex = 0
        return msg_index, subindex

    def __adjacent_msg_index(self, index: int, step: Literal[-1, 1]) -> Optional[int]:
        """Find the previous or next message line, skipping activity summaries."""
        i = index + step
        while 0 <= i < len(self.items):
            line = self.items[i]
            if not isinstance(line, ActivityLine):
                return line.msg_index
            i += step
        return None

    def get_line_number_text(
        self, item_index: int, *, first_row: bool = True, last_row: bool = True
    ) -> str:
        line = self.items[item_index]
        start = first_row and (
            line.msg_index != self.__adjacent_msg_index(item_index, -1)
        )
        end = last_row and line.msg_index != self.__adjacent_msg_index(item_index, 1)
        # Only draw through activity when it splits a reply.
        if isinstance(line, ActivityLine) and (start or end):
            return " "
        if start:
            return "[" if end else "┌"
        return "└" if end else "│"

    def get_item_text(self, item: Line) -> str:
        if isinstance(item, _ReplyLine):
            return item.markdown.render(item.index, self.get_viewport_width())
        return str(item)

    def get_item_metadata(self, item: Line) -> str:
        return str(item)

    def item_fill_background(self, item: Line) -> bool:
        return isinstance(item, _ReplyLine) and item.markdown.is_code(item.index)

    def get_item_color(self, item: Line) -> Union[str, Tuple[str, Union[str, int]]]:
        if self.item_fill_background(item):
            return ("white", CODE_BG_COLOR)
        if item.role == "user":
            return ("brightwhite", _USER_MESSAGE_BACKGROUND)
        return "white"

    def item_wrap(self, item: Line) -> bool:
        return super().item_wrap(item) if item.text else False

    def get_messages(self, expand_context=False) -> List[Message]:
        if expand_context:
            return [
                (
                    {
                        **message,
                        "text": message["text"]
                        + (
                            f"\n---\n{message['context']}"
                            if "context" in message
                            else ""
                        ),
                    }
                    if "context" in message
                    else message
                )
                for message in self.__messages
            ]
        else:
            return self.__messages

    def get_settings(self) -> Dict[str, Any]:
        return self.__settings_menu.data

    def set_setting(self, name: str, value: Any) -> None:
        self.__settings_menu.set_dict_value(name, value)
        self.update_screen()

    def on_created(self):
        if self.__first_message:
            self.send_message(self.__first_message)
        elif self.__prompt_file:
            self.__load_prompt(self.__prompt_file)

    def send_message(
        self,
        text: str,
        tool_results: Optional[List[ToolResult]] = None,
        *,
        focus_latest: bool = True,
    ) -> None:
        if self.__is_running and tool_results is None:
            return

        self.__is_running = True
        if text or tool_results:
            # TODO: Pending context and images should belong to queued messages, not tool results.
            self.append_user_message(text, tool_results=tool_results)

        while self.__message_queue:
            self.append_user_message(self.__message_queue.pop(0))

        if focus_latest:
            last_line_index = len(self.__lines) - 1
            if last_line_index >= 0:
                self.set_selection(last_line_index, last_line_index)

        self.__attachments.clear()
        self.__retry_count = 0
        self.__update_prompt()

        self.__complete_chat()

    def continue_session(self) -> None:
        self.send_message("")

    def __regenerate(self) -> None:
        if self.__is_running:
            self.set_message("cannot regenerate while a response is being generated")
            return

        selected = self.get_selected_item()
        if selected is None:
            self.set_message("error: no message selected")
            return

        # A selected user message is the prompt to branch from, while a selected
        # assistant message is the response being replaced.
        from_msg_index = selected.msg_index
        if selected.role == "user":
            from_msg_index += 1

        self.revert_messages(from_msg_index=from_msg_index)
        self.send_message("")

    def append_user_message(
        self,
        text: str,
        tool_results: Optional[List[ToolResult]] = None,
    ):
        msg_index = len(self.get_messages())
        if text or not tool_results:
            self.__activity = None

        message = Message(
            role="user",
            text=text,
            timestamp=datetime.now().timestamp(),
        )
        subindex = 0
        for text in text.splitlines():
            self.append_item(
                Line(role="user", text=text, msg_index=msg_index, subindex=subindex)
            )
            subindex += 1

        text_attachments = [
            attachment
            for attachment in self.__attachments
            if attachment.kind == "text"
        ]
        if text_attachments:
            context = "\n\n".join(
                f"## Attachment: {attachment.name}\n\n{attachment.content}"
                for attachment in text_attachments
            )
            message["context"] = context
            self.append_item(
                Line(
                    role="user",
                    msg_index=msg_index,
                    subindex=subindex,
                    context=context,
                )
            )
            subindex += 1

        image_urls = [
            attachment.content
            for attachment in self.__attachments
            if attachment.kind == "image"
        ]
        if image_urls:
            message["image_urls"] = image_urls
            for image_url in image_urls:
                self.append_item(
                    Line(
                        role="user",
                        msg_index=msg_index,
                        subindex=subindex,
                        image_url=image_url,
                    )
                )
                subindex += 1

        self.__attachments.clear()

        if tool_results:
            message["tool_result"] = tool_results

            for tool_result in tool_results:
                self._append_activity(
                    Line(
                        role="user",
                        msg_index=msg_index,
                        subindex=subindex,
                        tool_result=tool_result,
                    )
                )
                subindex += 1

        self.get_messages().append(message)

        self.save_session()
        if msg_index == 0:
            self.__start_title_summary(text)
        self.update_screen()

    def get_tools(self) -> List[ToolDefinition]:
        return []

    def _get_tool_use_lines(
        self, tool_use: ToolUse, msg_index: int, subindex: int
    ) -> List[Line]:
        return [
            Line(
                role="assistant",
                msg_index=msg_index,
                subindex=subindex,
                tool_use=tool_use,
            )
        ]

    def _append_activity(self, line: Line):
        if self.__activity is None:
            self.__activity = ActivityLine(line)
            self.append_item(self.__activity)
            return
        self.__activity.entries.append(line)
        self.update_screen()

    def on_tool_use_start(self, tool_use: ToolUse):
        pass

    def on_tool_use_args_delta(self, text: str):
        pass

    def on_tool_use(self, tool_use: ToolUse):
        pass

    def on_reasoning(self, delta: str):
        if self.__streaming_reasoning_line is None:
            msg_index, subindex = self.get_message_index_and_subindex()
            self.__streaming_reasoning_line = Line(
                role="assistant",
                msg_index=msg_index,
                subindex=subindex,
                reasoning=delta,
            )
            self._append_activity(self.__streaming_reasoning_line)
        else:
            self.__streaming_reasoning_line.reasoning += delta
            self.update_screen()

    def on_image(self, image_url: str):
        msg_index, subindex = self.get_message_index_and_subindex()
        line = Line(
            role="assistant",
            msg_index=msg_index,
            subindex=subindex,
            image_url=image_url,
        )
        self.append_item(line)
        self.process_events()

    def __complete_chat(
        self,
        status: Optional[str] = None,
        retry_delay_sec: float = 0.0,
    ):
        self.__streaming_reasoning_line = None
        self._pending_tools.clear()
        self.update_screen()
        self.on_generating()
        if status:
            self.set_message(status)
        self.__update_terminal_title(state="generating")

        self._out_message = out_message = Message(
            role="assistant",
            text="",
            timestamp=datetime.now().timestamp(),
        )
        messages = self.get_messages(expand_context=True)
        model = self.get_settings()["model"]
        usage = UsageMetadata()
        self.__stream_usage = (model, usage)
        events: Queue[Callable[[], None]] = Queue()
        terminal_event_processed = False

        async def chat_task():
            if retry_delay_sec > 0:
                await asyncio.sleep(retry_delay_sec)
            chunk_index = 0
            async for chunk in await complete_chat(
                messages=messages,
                model=model,
                system_prompt=self.get_system_prompt(),
                tools=self.get_tools(),
                on_image=lambda image_url: events.put(lambda: self.on_image(image_url)),
                on_tool_use_start=lambda tool_use: events.put(
                    lambda: self.on_tool_use_start(tool_use)
                ),
                on_tool_use_args_delta=lambda text: events.put(
                    lambda: self.on_tool_use_args_delta(text)
                ),
                on_tool_use=lambda tool_use: events.put(
                    lambda: self.on_tool_use(tool_use)
                ),
                on_reasoning=lambda text: events.put(lambda: self.on_reasoning(text)),
                out_message=out_message,
                usage=usage,
            ):
                if not chunk:
                    continue
                events.put(
                    lambda chunk_index=chunk_index, chunk=chunk: (
                        self.__on_chat_chunk(chunk_index, chunk)
                    )
                )
                chunk_index += 1

        def on_chat_future_done(chat_future: Future[None]):
            def process_terminal_event():
                nonlocal terminal_event_processed
                if usage.total:
                    self.__last_usage = self.__stream_usage
                self.__stream_usage = None
                try:
                    if chat_future.cancelled():
                        self.__on_chat_done(cancelled=True)
                    elif exception := chat_future.exception():
                        self.__on_chat_exception(exception=exception)
                    else:
                        self.__on_chat_done()
                finally:
                    terminal_event_processed = True

            events.put(process_terminal_event)

        chat_future = asyncio.run_coroutine_threadsafe(chat_task(), _loop)
        chat_future.add_done_callback(on_chat_future_done)
        self.__chat_task = chat_future
        while not terminal_event_processed or not events.empty():
            try:
                events.get_nowait()()
            except Empty:
                self.process_events(timeout_sec=0.1)
        if self.__chat_task is chat_future:
            self.__chat_task = None

    def __on_chat_done(self, cancelled=False):
        assert self._out_message

        if cancelled:
            self._out_message["text"] += f"\n{_INTERRUPT_MESSAGE}"
            msg_index, subindex = self.get_message_index_and_subindex()
            self.append_item(
                Line(
                    role="assistant",
                    text=f"{_INTERRUPT_MESSAGE}",
                    msg_index=msg_index,
                    subindex=subindex,
                )
            )

        text = self._out_message["text"]
        self.get_messages().append(self._out_message)
        self.save_session()
        self._out_message = None

        if not cancelled:
            if self.__copy:
                if self.__headless:
                    set_clip(text)
                elif self.copy_to_clipboard(text):
                    self.close()

            self.on_message(text)

        self.__is_running = False
        self.update_screen()

        if self.__message_queue:
            self.send_message("")
        else:
            self.__update_terminal_title(state="done")

    def __on_chat_chunk(self, chunk_index: int, chunk: str):
        self.__streaming_reasoning_line = None
        for i, a in enumerate(chunk.split("\n")):
            previous = self.items[-1] if self.items else None
            if i > 0 or chunk_index == 0 or not isinstance(previous, _ReplyLine):
                msg_index, subindex = self.get_message_index_and_subindex()
                line = _ReplyLine(msg_index, subindex, previous, a)
                self.append_item(line)
                if EXPERIMENTAL_FOLLOW_NEW_MESSAGE:
                    if subindex == 0:
                        self.goto_line(len(self.items) - 1)
            else:
                previous.append_text(a)

        self.update_screen()

    def __retry_chat(self, exception: Exception, delay_sec: float):
        self.__retry_count += 1
        self._out_message = None
        self.__refresh_lines()
        status = f"retry {self.__retry_count}/{_MAX_RETRIES} in {delay_sec:g}s"
        status += f": {truncate_text(str(exception))}"
        self.__complete_chat(status=status, retry_delay_sec=delay_sec)

    def __on_chat_exception(self, exception: Exception):
        self.__update_terminal_title(state="done")

        if is_retryable_error(exception) and self.__retry_count < _MAX_RETRIES:
            delay = min(
                _RETRY_INITIAL_DELAY_SEC * 2 ** self.__retry_count,
                _RETRY_MAX_DELAY_SEC,
            )
            self.__retry_chat(exception, delay_sec=delay)
            return

        self.__is_running = False
        if self.__headless:
            raise exception
        menu = ExceptionMenu(exception=exception)
        menu.exec()

    def save_session(self):
        if self.__session_file is None:
            return
        session_dir = os.path.dirname(self.__session_file)
        os.makedirs(session_dir, exist_ok=True)
        save_session(self.__session_file, self.__session)
        os.utime(session_dir)
        self.__history_manager.delete_old_files()

    def __clear_lines(self):
        self.__lines.clear()
        self.__activity = None

    def __refresh_lines(self):
        self.__clear_lines()
        for msg_index, message in enumerate(self.get_messages()):
            subindex = 0
            if message["role"] == "user" and (
                message["text"] or not message.get("tool_result")
            ):
                self.__activity = None

            # Reasoning
            for reasoning in message.get("reasoning", []):
                self._append_activity(
                    Line(
                        role=message["role"],
                        msg_index=msg_index,
                        subindex=subindex,
                        reasoning=reasoning,
                    )
                )
                subindex += 1

            # Text content
            if message["text"]:
                for line in message["text"].splitlines():
                    if message["role"] == "assistant":
                        previous = self.__lines[-1] if self.__lines else None
                        item = _ReplyLine(msg_index, subindex, previous, line)
                    else:
                        item = Line(message["role"], msg_index, subindex, text=line)
                    self.append_item(item)
                    subindex += 1

            # Context
            context = message.get("context")
            if context:
                self.append_item(
                    Line(
                        role=message["role"],
                        msg_index=msg_index,
                        subindex=subindex,
                        context=context,
                    )
                )
                subindex += 1

            # Image file
            image_urls = message.get("image_urls", [])
            for image_url in image_urls:
                self.append_item(
                    Line(
                        role=message["role"],
                        msg_index=msg_index,
                        subindex=subindex,
                        image_url=image_url,
                    )
                )
                subindex += 1

            # Tool uses
            for tool_use in message.get("tool_use", []):
                for line in self._get_tool_use_lines(
                    tool_use, msg_index=msg_index, subindex=subindex
                ):
                    self._append_activity(line)
                    subindex += 1

            # Tool results
            for tool_result in message.get("tool_result", []):
                self._append_activity(
                    Line(
                        role=message["role"],
                        msg_index=msg_index,
                        subindex=subindex,
                        tool_result=tool_result,
                    )
                )
                subindex += 1

        self.update_screen()

    def load_session(self, file: str):
        if self.__is_running:
            return

        if not os.path.exists(file):
            self.set_message(f"session file does not exist: {file}")
            return

        self.__session_file = file
        self._on_session_changed(self.get_session_id())
        self.__session = load_session(self.__session_file)
        self.__messages = self.__session["messages"]
        self.__last_usage = None
        self.__refresh_lines()
        self.__refresh_session_title()
        self.__update_terminal_title()

    def clear_messages(self):
        self.__cancel_title_summary()
        self.__session_title = None
        self.__session.pop("title", None)
        self.__clear_lines()
        self.get_messages().clear()
        self.__last_usage = None
        self.__message_queue.clear()
        self.reset_selection()
        self.set_follow(True)
        self.update_screen()

    def new_session(self):
        if self.__is_running:
            return

        self.clear_messages()

        self.set_input("")
        self.__attachments.clear()
        self.__update_prompt()
        self.__update_terminal_title(state="idle")

        self.__session_file = self.__get_new_session_file()
        self._on_session_changed(self.get_session_id())

    def on_enter_pressed(self):
        text = self.get_input()
        if not text:
            self.__open_selected_item()
            return

        if self.__is_running:
            self.__message_queue.append(text)
            self.clear_input()
            self.__update_prompt()
            return

        if self.clear_input():
            self.send_message(text)

    def on_item_selection_changed(self, item: Optional[Line], i: int):
        self.__copy_mode = 0
        return super().on_item_selection_changed(item, i)

    def on_message(self, content: str):
        if not self.__headless and not self.__message_queue:
            sys.stdout.write("\a")
            sys.stdout.flush()

    def on_generating(self):
        pass

    def on_response(self, done: bool):
        pass

    def get_status_text(self) -> str:
        parts = []
        model = self.get_settings().get("model", "")
        if model:
            parts.append(str(model).split("/")[-1])
        for report in (self.__stream_usage, self.__last_usage):
            if report is None:
                continue
            usage_model, usage = report
            if usage_model == model and usage.total:
                parts.append(str(usage))
                break
        status = " · ".join(parts)
        if self.__is_running:
            status = " ".join(part for part in (self.__spinner.frame, status) if part)
        return status + "\n" + super().get_status_text()

    def _is_agent_running(self) -> bool:
        return self.__is_running

    def process_events(
        self, timeout_sec: float = 0.0, raise_keyboard_interrupt=False
    ) -> bool:
        if self.__headless:
            if timeout_sec > 0:
                time.sleep(timeout_sec)
            return self.is_closed()
        closed = super().process_events(
            timeout_sec=timeout_sec,
            raise_keyboard_interrupt=raise_keyboard_interrupt,
        )
        while not self.__title_events.empty():
            try:
                self.__title_events.get_nowait()()
            except Empty:
                break
        now = time.monotonic()
        if self.__is_running and now - self.__last_spinner_update >= 0.1:
            self.__spinner.advance()
            self.__last_spinner_update = now
            self.update_screen()
        return closed

    def get_system_prompt(self) -> str:
        return self.__system_prompt

    def on_escape_pressed(self):
        if not self.__cancel_chat_completion():
            super().on_escape_pressed()

    def __cancel_chat_completion(self) -> bool:
        if self.__is_running:
            if self.__chat_task and not self.__chat_task.done():
                self.__chat_task.cancel()
            return True
        return False

    def paste(self) -> bool:
        termux = is_termux()
        if termux and self.__paste_termux_image():
            return True

        text = get_clip()
        if text:
            path = text.strip()
            if len(path) >= 2 and path[0] == path[-1] and path[0] in "\"'":
                path = path[1:-1]
            path = os.path.expanduser(path)
            if _is_image_file(path) and os.path.isfile(path):
                self.__add_file_path(path)
            else:
                self.insert_text(text)
                self.update_screen()
            return True
        elif not termux:
            from PIL import Image, ImageGrab

            try:
                im = ImageGrab.grabclipboard()
            except (ChildProcessError, OSError, NotImplementedError) as e:
                self.set_message(
                    f"cannot read image clipboard: {e}; use Alt+A to attach a file"
                )
                return False

            if isinstance(im, Image.Image):
                im = im.convert("RGB")
                fd, temp_path = tempfile.mkstemp(suffix=".png")
                os.close(fd)
                try:
                    im.save(temp_path)
                    self.__attachments.append(
                        _Attachment(
                            name="clipboard.png",
                            kind="image",
                            content=encode_image_base64(temp_path),
                        )
                    )
                    self.__update_prompt()
                    return True
                finally:
                    os.remove(temp_path)

        return False

    def __paste_termux_image(self) -> bool:
        with tempfile.TemporaryDirectory() as tmp_dir:
            path = os.path.join(tmp_dir, "clipboard")
            try:
                subprocess.run(
                    ["clip_image", path],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                )
                mime_type = _detect_image_mime_type(path)
                if mime_type is None:
                    mime_type = subprocess.check_output(
                        ["file", "-b", "--mime-type", "--", path], text=True
                    ).strip()
            except (OSError, subprocess.CalledProcessError):
                return False

            if not mime_type.startswith("image/"):
                return False
            return self.__add_file_path(path, image_mime_type=mime_type)


def _is_image_file(path: str) -> bool:
    ext = os.path.splitext(path)[1].lower()
    return ext in _IMAGE_EXTENSIONS


def _detect_image_mime_type(path: str) -> Optional[str]:
    """Detect image types whose filename was discarded by termux-storage-get."""
    with open(path, "rb") as f:
        header = f.read(12)

    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header.startswith(b"BM"):
        return "image/bmp"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _wait_for_file_copy(
    path: str,
    stable_duration: float = 0.5,
    poll_interval: float = 0.1,
    cancelled: Callable[[], bool] = lambda: False,
    wait: Callable[[float], Any] = time.sleep,
) -> Literal["copied", "cancelled"]:
    previous_size = -1
    stable_since = time.monotonic()
    while True:
        if os.path.exists(path):
            size = os.path.getsize(path)
            if size != previous_size:
                previous_size = size
                stable_since = time.monotonic()
            elif time.monotonic() - stable_since >= stable_duration:
                return "copied"
        elif cancelled():
            return "cancelled"
        wait(poll_interval)


def _main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=str, nargs="?", help="input message")
    parser.add_argument(
        "-c",
        "--context",
        type=str,
        nargs="?",
        help="context file path or context text",
    )
    parser.add_argument("-i", "--in-file", type=str)
    parser.add_argument("-m", "--model", type=str)
    parser.add_argument("-p", "--prompt-file", type=str)
    parser.add_argument("--copy", action="store_true")
    parser.add_argument(
        "--headless",
        action="store_true",
        help="run without the menu and print exported image paths",
    )
    args = parser.parse_args()
    headless = args.headless

    image_urls = None
    message = None

    if args.input and os.path.isfile(args.input):
        if _is_image_file(args.input):
            image_urls = [encode_image_base64(args.input)]
        else:
            with open(args.input, "r", encoding="utf-8") as f:
                message = f.read()

    if message is None and (headless or not image_urls):
        if args.in_file:
            message = Path(args.in_file).read_text(encoding="utf-8")
        elif headless and args.input is not None and not image_urls:
            message = args.input
        elif not sys.stdin.isatty():
            message = sys.stdin.read()
        elif not image_urls:
            message = args.input

    if headless and not (message and message.strip()):
        parser.error("headless mode requires a prompt")

    chat = ChatMenu(
        message=message,
        context=args.context,
        image_urls=image_urls,
        model=args.model,
        copy=args.copy,
        prompt_file=args.prompt_file,
        headless=headless,
        data_dir=get_default_data_dir(),
    )
    chat.exec()


if __name__ == "__main__":
    _main()
