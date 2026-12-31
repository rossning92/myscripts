import shlex
import sys
import threading
from collections.abc import Callable
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from typing import Any, TypedDict

from ai.models import get_model
from ai.utils.checkpoint import Checkpoint
from ai.utils.mcp import MCPClient
from ai.utils.memory import get_memory_prompt
from ai.utils.skill import get_skill_prompt, get_skills
from ai.utils.tools.bash import _run_bash, bash
from ai.utils.tools.edit import edit
from ai.utils.tools.powershell import powershell
from ai.utils.tools.read import read
from ai.utils.tools.view_image import view_image
from ai.utils.tools.web_fetch import web_fetch
from ai.utils.tools.web_search import web_search
from ai.utils.tooluse import (
    ToolDefinition,
    ToolParam,
    ToolResult,
    ToolUse,
    function_to_tool_definition,
)
from utils.agent_cli import sandbox_instructions
from utils.host_command_broker import SOCKET_PATH
from utils.jsonutil import load_json
from utils.textutil import truncate_output

TOOL_OUTPUT_MAX_BYTES = 50 * 1024


class MCP(TypedDict):
    command: str


class Subagent(TypedDict):
    name: str
    description: str
    system_prompt: str


def load_subagents() -> list[Subagent]:
    subagents = []
    for path in (Path(__file__).resolve().parents[2] / "subagents").glob("*.json"):
        subagent: Subagent = load_json(str(path))
        subagent["name"] = path.stem
        subagents.append(subagent)
    return subagents


def skipped_results(tool_uses: list[ToolUse], reason: str) -> list[ToolResult]:
    return [
        ToolResult(tool_use_id=use["tool_use_id"], content=reason) for use in tool_uses
    ]


class ToolRunner:
    def __init__(
        self,
        settings: dict[str, Any],
        *,
        process_events: Callable[[], bool],
        run_subagent: Callable[[Subagent, str], str],
        mcp: list[MCP] | None = None,
        subagents: list[Subagent] | None = None,
        tools_callable: list[Callable] | None = None,
    ):
        self._settings = settings
        self._process_events = process_events
        self._run_subagent = run_subagent
        self._subagents = load_subagents() if subagents is None else subagents
        if tools_callable is None:
            tools_callable = [
                read,
                view_image,
                edit,
                powershell if sys.platform == "win32" else bash,
                web_fetch,
                web_search,
            ]
        self._tools = tools_callable
        self._mcp = mcp
        self._skill_servers: list[str] = []
        self._clients: dict[str, MCPClient] = {}
        self.bash_running = False

    def close(self):
        for client in self._clients.values():
            client.close()
        self._clients.clear()

    def _mcp_clients(self):
        config = self._settings["mcp"] if self._mcp is None else self._mcp
        commands = [item["command"] for item in config if item.get("command")]
        if self._settings["skill"]:
            commands.extend(self._skill_servers)
        for command in self._clients.keys() - set(commands):
            self._clients.pop(command).close()
        for command in dict.fromkeys(commands):
            if command not in self._clients:
                self._clients[command] = MCPClient(command=shlex.split(command))
            yield self._clients[command]

    def get_system_prompt(self) -> str:
        parts = []
        if Path(SOCKET_PATH).is_socket():
            parts.append(sandbox_instructions())
        if self._settings.get("memory"):
            parts.append(get_memory_prompt() or "")
        if self._settings["skill"] and self._tools_enabled():
            parts.append(get_skill_prompt() or "")
        return "\n\n".join(part.strip() for part in parts if part.strip())

    def get_tools_callable(self) -> list[Callable]:
        supports_images = get_model(self._settings["model_id"]).supports_image_input
        return [
            tool
            for tool in self._tools
            if tool.__name__ != "view_image" or supports_images
        ]

    def _tools_enabled(self) -> bool:
        model = get_model(self._settings["model_id"])
        return self._settings["enable_tools"] and model.enable_tools

    def get_tools(self) -> list[ToolDefinition]:
        if not self._tools_enabled():
            return []

        tools = [function_to_tool_definition(t) for t in self.get_tools_callable()]
        if self._settings.get("subagent"):
            for subagent in self._subagents:
                tools.append(
                    ToolDefinition(
                        name=subagent["name"],
                        description=subagent["description"],
                        parameters=[
                            ToolParam(
                                name="prompt",
                                type={"type": "string"},
                                description="The task for the agent to perform",
                            )
                        ],
                        required=["prompt"],
                    )
                )
        for client in self._mcp_clients():
            tools.extend(client.list_tools())
        return tools

    def _run_blocking(self, func: Callable[[], Any]) -> Any:
        future: Future[Any] = Future()

        def worker():
            try:
                future.set_result(func())
            except BaseException as ex:  # noqa: BLE001 - Propagate worker interrupts.
                future.set_exception(ex)

        threading.Thread(target=worker, daemon=True).start()
        while not future.done():
            if self._process_events():
                break
        return future.result()

    def _read(self, file: str, **kwargs) -> str:
        if self._settings["skill"]:
            for skill in get_skills():
                if skill.file_path == file:
                    for command in skill.metadata.get("mcp_servers") or []:
                        if command not in self._skill_servers:
                            self._skill_servers.append(command)
                    return skill.content
        return read(file=file, **kwargs)

    def _execute(self, tool_use: ToolUse, checkpoint: Checkpoint, message_index: int):
        name = tool_use["tool_name"]
        args = tool_use["args"]
        for tool in self.get_tools_callable():
            if tool.__name__ != name:
                continue
            if name == "edit":
                checkpoint.save(message_index, args["file"])
            if tool is bash:
                self.bash_running = True
                try:
                    return _run_bash(
                        args["command"], process_events=self._process_events
                    )
                finally:
                    self.bash_running = False
            func = self._read if tool is read else tool
            return self._run_blocking(partial(func, **args))

        for client in self._mcp_clients():
            if any(t.name == name for t in self._run_blocking(client.list_tools)):
                return self._run_blocking(partial(client.call_tool, tool_use))

        if self._settings.get("subagent"):
            for subagent in self._subagents:
                if subagent["name"] == name:
                    return self._run_subagent(subagent, args["prompt"])
        return f"ERROR: Tool is not available: {name}"

    def run(
        self, tool_uses: list[ToolUse], checkpoint: Checkpoint, message_index: int
    ) -> tuple[list[ToolResult], bool]:
        results = []
        for index, tool_use in enumerate(tool_uses):
            if not self._tools_enabled():
                results.extend(skipped_results(tool_uses[index:], "Tools disabled"))
                return results, True
            tool_id = tool_use["tool_use_id"]
            try:
                value = self._execute(tool_use, checkpoint, message_index)
                content = str(value) if value else "Tool completed"
                if content.startswith("data:image/"):
                    results.append(
                        ToolResult(
                            tool_use_id=tool_id,
                            content="Image content returned.",
                            image_urls=[content],
                        )
                    )
                    continue
            except Exception as ex:  # noqa: BLE001 - Return tool failures to the model.
                content = str(ex)
            except KeyboardInterrupt:
                results.append(
                    ToolResult(
                        tool_use_id=tool_id, content="Tool was interrupted by user"
                    )
                )
                results.extend(skipped_results(tool_uses[index + 1 :], "Tool skipped"))
                return results, True
            results.append(
                ToolResult(
                    tool_use_id=tool_id,
                    content=truncate_output(content, max_bytes=TOOL_OUTPUT_MAX_BYTES),
                )
            )
        return results, False
