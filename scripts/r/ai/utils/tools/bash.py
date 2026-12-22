import os
import signal
import subprocess
from collections.abc import Callable
from typing import Any, Dict


def get_tool_use_preview(args: Dict[str, Any]) -> str:
    command = args.get("command")
    return command if isinstance(command, str) else str(args)


def _run_bash(
    command: str,
    *,
    process_events: Callable[[], None] | None = None,
) -> str:
    kwargs = {"start_new_session": True} if os.name != "nt" else {}
    process = subprocess.Popen(
        command,
        shell=True,
        executable="bash" if os.name != "nt" else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        **kwargs,
    )
    try:
        while True:
            try:
                output = process.communicate(timeout=0.1)[0].strip()
                break
            except subprocess.TimeoutExpired:
                if process_events:
                    process_events()
    except KeyboardInterrupt:
        if process.poll() is None:
            if os.name == "nt":
                process.terminate()
            else:
                os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise

    return output


def bash(command: str) -> str:
    """
    Execute a bash command on the system.
    - Use this when you need to perform system operations or run specific commands to accomplish any step in the user's task.
    - Ensure the command is properly formatted and does not contain any harmful instructions.
    """

    return _run_bash(command)
