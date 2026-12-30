"""Queue messages for registered Codex threads."""

from pathlib import Path
import subprocess
import tempfile
from uuid import UUID
from xml.sax.saxutils import escape, quoteattr

from ai.skills.terminal.scripts import terminal

LABELS = Path(tempfile.gettempdir()) / "agent-windows"


def register_codex(session_id):
    thread = LABELS / f"{terminal.current_id()}.thread"
    if thread.exists():
        return
    LABELS.mkdir(exist_ok=True)
    # Publish the complete ID once so switching chats cannot redirect messages.
    with tempfile.NamedTemporaryFile("w", dir=LABELS) as registration:
        registration.write(str(UUID(session_id)))
        registration.flush()
        try:
            thread.hardlink_to(registration.name)
        except FileExistsError:
            pass


def send(target, message):
    try:
        session_id = str(UUID((LABELS / f"{target}.thread").read_text()))
    except FileNotFoundError:
        raise ValueError(f"No registered Codex thread for {target}") from None
    except ValueError:
        raise ValueError(f"Invalid Codex thread ID for {target}") from None

    # Codex queues user input. Keep peer text quoted and label its source.
    sender = quoteattr(terminal.current_id())
    message = f"<peer from={sender}>{escape(message)}</peer>"
    try:
        subprocess.run(
            ["codex", "queue", "--thread", session_id, "--message", message],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=4,
        )
    except subprocess.CalledProcessError as error:
        # The exception's command line contains the full message.
        raise OSError(f"codex queue failed for {target} (exit {error.returncode})") from None
    except subprocess.TimeoutExpired:
        raise OSError(f"codex queue timed out for {target}") from None
    except OSError as error:
        raise OSError(f"codex queue failed for {target}: {error}") from None
