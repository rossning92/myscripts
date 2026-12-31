import asyncio
import base64
import difflib
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime
from pathlib import Path
from pprint import pformat
from queue import Empty, Queue
from threading import Thread
from typing import Any, Literal
from urllib.parse import unquote_to_bytes
from uuid import NAMESPACE_URL, uuid4, uuid5

from ai.chat import (
    complete_chat,
    get_context_text,
    get_image_url_text,
    get_reasoning_text,
    get_tool_result_text,
    get_tool_use_text,
)
from ai.models import get_model
from ai.title_generator import generate_title, get_fallback_title
from ai.utils.checkpoint import Checkpoint
from ai.utils.coder.settingsmenu import Mode, SettingsMenu, select_model
from ai.utils.coder.toolrunner import MCP, Subagent, ToolRunner, skipped_results
from ai.utils.env import get_env_info
from ai.utils.filecontextmenu import FileContextMenu
from ai.utils.message import Message
from ai.utils.rules import get_project_rule_file, get_rules_prompt
from ai.utils.session import RequestUsage, Session, cache_totals, load_session, save_session
from ai.utils.tools.view_image import is_image_file
from ai.utils.tooluse import ToolDefinition, ToolResult, ToolUse
from ai.utils.tokenusage import TokenUsage, format_tokens
from utils.clip import get_clip, set_clip
from utils.dateutil import format_timestamp
from utils.editor import edit_text, edit_text_file
from utils.encode_image_base64 import encode_image_base64
from utils.gitignore import create_gitignore
from utils.historymanager import HistoryManager
from utils.http import is_retryable_error
from utils.menu import Menu
from utils.menu.confirmmenu import confirm
from utils.menu.exceptionmenu import ExceptionMenu
from utils.menu.filemenu import FileMenu
from utils.menu.inputmenu import InputMenu
from utils.menu.listeditmenu import ListEditMenu
from utils.menu.menu import PROCESS_EVENT_INTERVAL_SEC
from utils.menu.textmenu import CODE_BG_COLOR, MarkdownLines, TextMenu
from utils.notify import send_notify
from utils.platform import is_termux
from utils.script.path import get_data_dir
from utils.shutil import shell_open
from utils.spinner import Spinner
from utils.template import render_template
from utils.term import set_terminal_title
from utils.textutil import is_text_file, truncate_text

_AI_DIR = Path(__file__).resolve().parents[2]

_MAX_SESSION_HISTORY = 200
_SESSION_FILE_NAME = "session.json"
_USER_MESSAGE_BACKGROUND = "slateblue"

_INTERRUPT_MESSAGE = "[INTERRUPTED]"
_MAX_RETRIES = 5
_RETRY_INITIAL_DELAY_SEC = 1.0
_RETRY_MAX_DELAY_SEC = 30.0

EXPERIMENTAL_FOLLOW_NEW_MESSAGE = False


def _start_background_loop(loop: asyncio.AbstractEventLoop):
    """Run an asyncio loop forever in a background thread."""
    asyncio.set_event_loop(loop)
    loop.run_forever()


_loop = asyncio.new_event_loop()
Thread(target=_start_background_loop, args=(_loop,), daemon=True).start()


def _default_data_dir(mode: Mode) -> str:
    if mode == "chat":
        return os.path.join(get_data_dir(), "chat_menu")
    return os.path.join(".config", "agent_menu" if mode == "agent" else "coder")


class Line:
    def __init__(
        self,
        role: str,
        msg_index: int,
        subindex: int,
        text: str = "",
        image_url: str | None = None,
        context: str | None = None,
        reasoning: str | None = None,
        tool_use: ToolUse | None = None,
        tool_result: ToolResult | None = None,
        type: str | None = None,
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
    def __init__(self, msg_index: int, subindex: int, previous: Line | None, text: str):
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


def _usage_summary(requests: list[RequestUsage]) -> str:
    inputs = sum(r["input_tokens"] for r in requests)
    outputs = sum(r["output_tokens"] for r in requests)
    total = sum(r["total_tokens"] for r in requests)
    tokens = f"{inputs:,} input  {outputs:,} output  {total:,} total"
    cached, reported = cache_totals(requests)
    if not reported:
        return f"{tokens}\nCache data unavailable"
    rate = f"{cached / reported:.1%} cached ({cached:,} of {reported:,} input tokens)"
    if reported < inputs:
        rate += f"\n{inputs - reported:,} input tokens without cache data"
    return f"{tokens}\n{rate}"


class _SessionItem:
    def __init__(
        self,
        path: str,
    ) -> None:
        self.path = path
        session = load_session(path)
        messages = session["messages"]

        self.text = session.get("title") or (messages[0]["text"] if messages else "")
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
        items: list[_Attachment],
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
            for f in sorted(session_files, key=os.path.getmtime, reverse=True)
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
    image_dir = os.path.join(_default_data_dir("chat"), "exported_images")
    os.makedirs(image_dir, exist_ok=True)
    hash_name = hashlib.md5(data).hexdigest()[:8]
    image_file = os.path.join(image_dir, f"{hash_name}.{extension}")
    if not os.path.exists(image_file):
        with open(image_file, "wb") as f:
            f.write(data)

    return image_file


class CoderMenu(Menu[Line]):
    def __init__(
        self,
        files: list[str] | None = None,
        voice_input: bool = False,
        *,
        mode: Mode = "coder",
        copy: bool = False,
        data_dir: str | None = None,
        message: str | None = None,
        model: str | None = None,
        context: str | None = None,
        image_urls: list[str] | None = None,
        prompt: str = "›",
        prompt_file: str | None = None,
        extra_system_prompt: str | None = None,
        enable_tools: bool | None = None,
        mcp: list[MCP] | None = None,
        subagents: list[Subagent] | None = None,
        tools_callable: list[Callable] | None = None,
        settings_file: str = "settings.json",
        cancellable: bool = False,
        headless: bool = False,
        title: str = "coder",
        **kwargs,
    ) -> None:
        self.__title = title
        self.__copy = copy
        self.__headless = headless
        self.__first_message = message
        self.__attachments: list[_Attachment] = []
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
                _Attachment(name=f"image {index}", kind="image", content=image_url)
            )
        self.__is_running = False
        self.__spinner = Spinner()
        self.__last_spinner_update = 0.0
        self.__last_copied_line: Line | None = None
        self.__streaming_reasoning_line: Line | None = None
        self.__activity: ActivityLine | None = None
        self._pending_tools: dict[str, Line] = {}
        self.__lines: list[Line] = []
        self.__prompt = prompt
        self.__prompt_file = prompt_file
        self.__system_prompt = extra_system_prompt
        self.__voice_input_enabled = voice_input
        self.__file_context = FileContextMenu(files=files) if mode == "coder" else None
        self.__copy_mode = 0
        self.__chat_task: Future[None] | None = None
        self.__title_task: Future[str] | None = None
        self.__session_title: str | None = None
        self.__terminal_title_state: Literal["idle", "generating", "done"] = "idle"
        self.__stream_usage: tuple[str, TokenUsage] | None = None
        self.__message_queue = deque[Message]()
        self.__title_events: Queue[Callable[[], None]] = Queue()
        self.__native_file_picker_state: (
            Literal["waiting_for_blur", "waiting_for_focus", "cancelled"] | None
        ) = None

        self._out_message: Message | None = None

        self.__data_dir = data_dir or _default_data_dir(mode)
        os.makedirs(self.__data_dir, exist_ok=True)
        create_gitignore(self.__data_dir)

        self.__data_dir_menu = FileMenu(
            prompt="data dir", goto=self.__data_dir, sort_by="mtime", esc_to_close=True
        )
        self.__add_file_menu = FileMenu(
            prompt="add file", goto=self.__data_dir, sort_by="mtime"
        )

        self.__settings_menu = SettingsMenu(
            mode=mode,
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
        if self.__file_context is not None:
            self.add_command(self.__insert_file_path, hotkey="alt+a")
            self.add_command(self.__edit_project_rule)

        self.__runner = None
        if mode != "chat":
            if enable_tools is not None:
                self.get_settings()["enable_tools"] = enable_tools
            self.__runner = ToolRunner(
                self.get_settings(),
                process_events=self.__process_tool_events,
                run_subagent=self.__run_subagent,
                mcp=mcp,
                subagents=subagents,
                tools_callable=tools_callable,
            )
            self.add_command(self.__toggle_tools, hotkey="ctrl+t")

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
        self.add_command(self.__status)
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

    def __run_headless(self):
        if self.__first_message is None:
            raise ValueError("headless mode requires a prompt")
        try:
            self.send_message(self.__first_message)
        finally:
            self.on_close()

    def exec(self) -> int:
        if not self.__headless:
            return super().exec()
        self.__run_headless()
        if self.__messages and self.__messages[-1]["role"] == "assistant":
            response = self.__messages[-1]
            images = response.get("image_urls", [])
            if images and not self.__copy:
                for image_url in images:
                    print(_export_image(image_url))
            else:
                print(response["text"])
        return -1

    def on_close(self):
        if self.__runner:
            self.__runner.close()
        super().on_close()

    def __edit_project_rule(self):
        file = get_project_rule_file(self.get_data_dir(), "AGENTS.md")
        self.run_raw(lambda: edit_text_file(str(file)))

    def __insert_file_path(self):
        file = FileMenu().select_file()
        if file:
            path = Path(file)
            if path.is_relative_to(Path.cwd()):
                path = path.relative_to(Path.cwd())
            self.insert_text(f"`{path}` ")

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
        image_mime_type: str | None = None,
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
            elif is_image_file(file):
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
        text: list[str] = []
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
            goto=os.environ.get("PROMPT_DIR") or str(_AI_DIR / "prompts"),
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
        new_context = self.run_raw(lambda: edit_text(old_context, tmp_file_ext=".md"))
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
        model = select_model(self.get_settings()["model_id"])
        if model is not None:
            self.set_setting("model_id", model)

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

    def __load_prompt(self, prompt_file: str | None = None):
        if not prompt_file:
            menu = self.__create_prompt_file_menu(prompt="load prompt")
            prompt_file = menu.select_file()

        if not prompt_file:
            return

        with open(prompt_file, "r", encoding="utf-8") as f:
            message = f.read()

        # Collect context values for template variables
        context: dict[str, str] = {}
        while True:
            undefined_names: list[str] = []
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
        except (OSError, subprocess.CalledProcessError) as e:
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

    def revert_messages(self, from_msg_index: int) -> list[Message]:
        if self.__is_running:
            return []

        removed_messages: list[Message] = []
        messages = self.get_messages()

        if 0 <= from_msg_index < len(messages):
            removed_messages = messages[from_msg_index:]

        if not removed_messages:
            return []

        if self.__runner:
            self.__checkpoint().restore(from_msg_index)
        del messages[from_msg_index:]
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
        model = get_model(settings["model_id"])
        # Keep proxied prompts out of separate paid title requests.
        return settings["generate_title"] and model.provider != "llm_proxy"

    def __start_title_summary(self, prompt: str):
        if (
            self.__headless
            or not self.__title_generation_enabled()
            or not prompt.strip()
        ):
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

    def __apply_title_summary(self, title_task: Future[str], prompt: str, title: str):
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

    def __status(self):
        requests = self.__session.get("usage", [])
        model = self.get_settings()["model_id"]
        lines = [f"Model  {model}", f"Session  {self.get_session_id()}"]
        if requests:
            latest = "Latest request"
            if requests[-1]["model"] != model:
                latest += f" ({requests[-1]['model']})"
            lines.extend(["", latest, _usage_summary(requests[-1:])])
            lines.extend(["", "Session total", _usage_summary(requests)])
        else:
            lines.extend(["", "No usage recorded."])
        TextMenu(text="\n".join(lines), prompt="status").exec()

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
        session_dir = f"{self.__history_manager.get_new_file()}-{uuid4().hex[:8]}"
        return os.path.join(session_dir, _SESSION_FILE_NAME)

    def get_session_id(self) -> str:
        assert self.__session_file is not None
        session_file = Path(self.__session_file)
        if session_file.name == _SESSION_FILE_NAME:
            return session_file.parent.name
        return session_file.stem

    def __checkpoint(self) -> Checkpoint:
        root = Path(self.__session_dir) / self.get_session_id() / "checkpoints"
        return Checkpoint(root, Path.cwd())

    def get_message_index_and_subindex(self):
        num_messages = len(self.get_messages())
        msg_index = num_messages if self._out_message else num_messages - 1
        if len(self.items) > 0 and self.items[-1].msg_index == msg_index:
            subindex = self.items[-1].subindex + 1
        else:
            subindex = 0
        return msg_index, subindex

    def __adjacent_msg_index(self, index: int, step: Literal[-1, 1]) -> int | None:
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

    def get_item_color(self, item: Line) -> str | tuple[str, str | int]:
        if self.item_fill_background(item):
            return ("white", CODE_BG_COLOR)
        if item.role == "user":
            return ("brightwhite", _USER_MESSAGE_BACKGROUND)
        return "white"

    def item_wrap(self, item: Line) -> bool:
        return super().item_wrap(item) if item.text else False

    def get_messages(self, expand_context=False) -> list[Message]:
        if not expand_context:
            return self.__messages
        return [
            {**message, "text": f"{message['text']}\n---\n{message['context']}"}
            if "context" in message
            else message
            for message in self.__messages
        ]

    def get_settings(self) -> dict[str, Any]:
        return self.__settings_menu.data

    def set_setting(self, name: str, value: Any) -> None:
        self.__settings_menu.set_dict_value(name, value)
        self.update_screen()

    def on_created(self):
        if self.__first_message:
            self.send_message(self.__first_message)
        elif self.__prompt_file:
            self.__load_prompt(self.__prompt_file)
        if self.__voice_input_enabled:
            self.voice_input()

    def send_message(self, text: str, *, resume_tools: bool = False) -> None:
        if self.__is_running:
            return
        self.__is_running = True
        try:
            if text:
                self.__queue_message(text)

            while True:
                if resume_tools:
                    assert self.__runner is not None
                    results, interrupted = self.__runner.run(
                        self.__messages[-1]["tool_use"],
                        self.__checkpoint(),
                        len(self.__messages) - 1,
                    )
                    self.__append_tool_results(results)
                    if interrupted and not self.__message_queue:
                        break

                while self.__message_queue:
                    self.__append_user_message(self.__message_queue.popleft())
                if not resume_tools and self.__lines:
                    last = len(self.__lines) - 1
                    self.set_selection(last, last)
                self.__update_prompt()
                response = self.__complete_chat()
                resume_tools = response is not None and self.__has_pending_tools()
                if not resume_tools and not self.__message_queue:
                    if response is not None:
                        self.__finish_response(response["text"])
                    break
        finally:
            self.__is_running = False
            self.__update_terminal_title(state="done")
            self.update_screen()

    def __has_pending_tools(self) -> bool:
        return bool(
            self.__runner
            and self.__messages
            and self.__messages[-1]["role"] == "assistant"
            and self.__messages[-1].get("tool_use")
        )

    def __finish_response(self, text: str):
        if self.__copy:
            if self.__headless:
                set_clip(text)
            elif self.copy_to_clipboard(text):
                self.close()
        if not self.__headless:
            sys.stdout.write("\a")
            sys.stdout.flush()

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

    def __queue_message(self, text: str):
        message = Message(role="user", text=text, timestamp=datetime.now().timestamp())
        context = "\n\n".join(
            f"## Attachment: {file.name}\n\n{file.content}"
            for file in self.__attachments
            if file.kind == "text"
        )
        if context:
            message["context"] = context
        images = [file.content for file in self.__attachments if file.kind == "image"]
        if images:
            message["image_urls"] = images
        self.__attachments.clear()
        self.__message_queue.append(message)

    def __append_tool_results(self, results: list[ToolResult]):
        self.__append_user_message(
            Message(
                role="user",
                text="",
                timestamp=datetime.now().timestamp(),
                tool_result=results,
            )
        )

    def __append_user_message(self, message: Message):
        msg_index = len(self.__messages)
        self.__messages.append(message)
        self.__append_message_lines(msg_index, message)
        self.save_session()
        if msg_index == 0:
            self.__start_title_summary(message["text"])
        self.update_screen()

    def __process_tool_events(self) -> bool:
        assert self.__runner is not None
        return self.process_events(
            timeout_sec=PROCESS_EVENT_INTERVAL_SEC,
            raise_keyboard_interrupt=self.__runner.bash_running,
        )

    def __run_subagent(self, subagent: Subagent, prompt: str) -> str:
        assert self.__runner is not None
        menu = CoderMenu(
            mode="agent",
            extra_system_prompt=subagent["system_prompt"],
            prompt=f"subagent={subagent['name']}",
            message=prompt,
            headless=self.__headless,
            subagents=[],
            tools_callable=self.__runner.get_tools_callable(),
            cancellable=True,
        )
        if self.__headless:
            menu.__run_headless()
        else:
            menu.exec()
        return menu.get_messages()[-1]["text"]

    def __toggle_tools(self):
        model = self.__settings_menu.selected_model
        if model is None or not model.enable_tools:
            self.set_message("Tools are disabled for this model")
            return
        enabled = not self.get_settings()["enable_tools"]
        self.set_setting("enable_tools", enabled)
        self.set_message(f"Tools {'on' if enabled else 'off'}")

    def get_tools(self) -> list[ToolDefinition]:
        return self.__runner.get_tools() if self.__runner else []

    def _get_tool_use_lines(
        self, tool_use: ToolUse, msg_index: int, subindex: int
    ) -> list[Line]:
        lines = [
            Line(
                role="assistant",
                msg_index=msg_index,
                subindex=subindex,
                tool_use=tool_use,
            )
        ]

        if tool_use["tool_name"] == "edit":
            args = tool_use["args"]
            diff = difflib.unified_diff(
                args.get("old_string", "").splitlines(),
                args.get("new_string", "").splitlines(),
                n=0,
                lineterm="",
            )
            for i, text in enumerate(diff):
                if i < 2 or text.startswith("@@"):
                    continue
                lines.append(
                    Line(
                        role="assistant",
                        text=text,
                        msg_index=msg_index,
                        subindex=subindex + len(lines),
                        type="diff",
                    )
                )
        return lines

    def _append_activity(self, line: Line):
        if self.__activity is None:
            self.__activity = ActivityLine(line)
            self.append_item(self.__activity)
            return
        self.__activity.entries.append(line)
        self.update_screen()

    def on_tool_use_start(self, tool_use: ToolUse):
        msg_index, subindex = self.get_message_index_and_subindex()
        line = Line(
            role="assistant",
            msg_index=msg_index,
            subindex=subindex,
            tool_use=tool_use,
        )
        self._pending_tools[tool_use["tool_use_id"]] = line
        self._append_activity(line)
        self.process_events()

    def on_tool_use(self, tool_use: ToolUse):
        msg_index, subindex = self.get_message_index_and_subindex()
        lines = self._get_tool_use_lines(tool_use, msg_index, subindex)
        pending = self._pending_tools.pop(tool_use["tool_use_id"], None)
        if pending:
            pending.tool_use = tool_use
            lines.pop(0)
            self.update_screen()
        for line in lines:
            line.subindex = subindex
            self._append_activity(line)
            subindex += 1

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

    def __stream_response(self, retry_delay_sec: float) -> Future[None]:
        self.__streaming_reasoning_line = None
        self._pending_tools.clear()
        self.update_screen()
        if self.__file_context is not None:
            send_notify(app="coder", hint="running")
        self.__update_terminal_title(state="generating")

        self._out_message = out_message = Message(
            role="assistant",
            text="",
            timestamp=datetime.now().timestamp(),
        )
        messages = self.get_messages(expand_context=True)
        model = self.get_settings()["model_id"]
        usage = TokenUsage()
        self.__stream_usage = (model, usage)
        events: Queue[Callable[[], None]] = Queue()

        async def chat_task():
            if retry_delay_sec > 0:
                await asyncio.sleep(retry_delay_sec)
            chunk_index = 0
            async for chunk in await complete_chat(
                messages=messages,
                model=model,
                session_id=str(uuid5(NAMESPACE_URL, f"coder:{self.get_session_id()}")),
                system_prompt=self.get_system_prompt(),
                tools=self.get_tools(),
                on_image=lambda image_url: events.put(lambda: self.on_image(image_url)),
                on_tool_use_start=lambda tool_use: events.put(
                    lambda: self.on_tool_use_start(tool_use)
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
                    lambda chunk_index=chunk_index, chunk=chunk: self.__on_chat_chunk(
                        chunk_index, chunk
                    )
                )
                chunk_index += 1

        task = asyncio.run_coroutine_threadsafe(chat_task(), _loop)
        self.__chat_task = task
        try:
            while not task.done() or not events.empty():
                try:
                    event = events.get_nowait()
                except Empty:
                    self.process_events(timeout_sec=PROCESS_EVENT_INTERVAL_SEC)
                else:
                    event()
        finally:
            if not task.done():
                task.cancel()
            self.__chat_task = None
            if usage.total:
                self.__session.setdefault("usage", []).append(
                    {
                        "model": model,
                        "input_tokens": usage.input_tokens,
                        "cached_input_tokens": usage.cache_read_input_tokens,
                        "output_tokens": usage.output_tokens,
                        "total_tokens": usage.total,
                    }
                )
            self.__stream_usage = None
        return task

    def __complete_chat(self) -> Message | None:
        delay = 0.0
        for attempt in range(_MAX_RETRIES + 1):
            task = self.__stream_response(delay)
            error = None if task.cancelled() else task.exception()
            if error is None:
                break
            self._out_message = None
            self.__refresh_lines()
            if attempt == _MAX_RETRIES or not is_retryable_error(error):
                if self.__headless or not isinstance(error, Exception):
                    raise error
                ExceptionMenu(exception=error).exec()
                return None
            delay = min(_RETRY_INITIAL_DELAY_SEC * 2**attempt, _RETRY_MAX_DELAY_SEC)
            self.set_message(
                f"retry {attempt + 1}/{_MAX_RETRIES} in {delay:g}s: {truncate_text(str(error))}"
            )

        assert self._out_message is not None
        if task.cancelled():
            self._out_message["text"] += f"\n{_INTERRUPT_MESSAGE}"
            msg_index, subindex = self.get_message_index_and_subindex()
            self.append_item(
                Line(
                    role="assistant",
                    text=_INTERRUPT_MESSAGE,
                    msg_index=msg_index,
                    subindex=subindex,
                )
            )

        response = self._out_message
        self._out_message = None
        self.__messages.append(response)
        if response.get("tool_use") and (task.cancelled() or not self.__runner):
            reason = "Response cancelled" if task.cancelled() else "Tools disabled"
            results = skipped_results(response["tool_use"], reason)
            self.__append_tool_results(results)
        else:
            self.save_session()
        return None if task.cancelled() else response

    def __on_chat_chunk(self, chunk_index: int, chunk: str):
        self.__streaming_reasoning_line = None
        for i, a in enumerate(chunk.split("\n")):
            previous = self.items[-1] if self.items else None
            if i > 0 or chunk_index == 0 or not isinstance(previous, _ReplyLine):
                msg_index, subindex = self.get_message_index_and_subindex()
                line = _ReplyLine(msg_index, subindex, previous, a)
                self.append_item(line)
                if EXPERIMENTAL_FOLLOW_NEW_MESSAGE and subindex == 0:
                    self.goto_line(len(self.items) - 1)
            else:
                previous.append_text(a)

        self.update_screen()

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
            self.__append_message_lines(msg_index, message)
        self.update_screen()

    def __append_message_lines(self, msg_index: int, message: Message):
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

    def load_session(self, file: str):
        if self.__is_running:
            return

        if not os.path.exists(file):
            self.set_message(f"session file does not exist: {file}")
            return

        self.__session_file = file
        self.__session = load_session(self.__session_file)
        self.__messages = self.__session["messages"]
        self.__refresh_lines()
        self.__refresh_session_title()
        self.__update_terminal_title()

    def clear_messages(self):
        self.__cancel_title_summary()
        self.__session_title = None
        self.__session.pop("title", None)
        self.__session.pop("usage", None)
        self.__clear_lines()
        self.get_messages().clear()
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

    def on_enter_pressed(self):
        text = self.get_input()
        if not text:
            if (
                not self.__is_running
                and not isinstance(self.get_selected_item(), ActivityLine)
                and self.__has_pending_tools()
            ):
                self.send_message("", resume_tools=True)
            else:
                self.__open_selected_item()
            return

        if self.__is_running:
            self.__queue_message(text)
            self.clear_input()
            self.__update_prompt()
            return

        if self.clear_input():
            self.send_message(text)

    def on_item_selection_changed(self, item: Line | None, i: int):
        self.__copy_mode = 0
        return super().on_item_selection_changed(item, i)

    def get_status_text(self) -> str:
        parts = []
        model = self.get_settings().get("model_id", "")
        if model:
            parts.append(str(model))
        stream = self.__stream_usage
        requests = self.__session.get("usage", [])
        if stream and stream[0] == model and stream[1].total:
            parts.append(format_tokens(stream[1].total))
        elif requests and requests[-1]["model"] == model:
            parts.append(format_tokens(requests[-1]["total_tokens"]))
        if self.__runner:
            parts.append(os.getcwd())
        status = " · ".join(parts)
        if self.__is_running:
            status = " ".join(part for part in (self.__spinner.frame, status) if part)
        if self.__file_context is not None:
            files = self.__file_context.get_status_text()
            if files:
                status = files + "\n" + status
        return status + "\n" + super().get_status_text()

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
        model = self.__settings_menu.selected_model
        if model is None or not model.use_system_prompt:
            return ""
        parts = []
        if self.__file_context is not None:
            parts.append(get_rules_prompt(self.__data_dir))
            prompt = _AI_DIR / "coder.system.md"
            parts.append(prompt.read_text(encoding="utf-8"))
        if self.__runner:
            parts.append(self.__runner.get_system_prompt())
        if self.__system_prompt:
            parts.append(self.__system_prompt)
        if self.__file_context is not None:
            parts.append(self.__file_context.get_prompt())
            parts.append(get_env_info())
        return "\n\n".join(part.strip() for part in parts if part.strip())

    def on_escape_pressed(self):
        if self.__runner and self.__runner.bash_running:
            raise KeyboardInterrupt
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
            if is_image_file(path) and os.path.isfile(path):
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


def _detect_image_mime_type(path: str) -> str | None:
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
