"""Start Coder with project context or use --chat for plain chat."""

import argparse
import os
import sys
from pathlib import Path

from ai.utils.coder.paths import CHAT_DIR, IMAGE_DIR
from ai.utils.tools.view_image import is_image_file
from utils.agent_cli import external_sandbox_enabled, run_cli
from utils.encode_image_base64 import encode_image_base64


def _find_git_root(path: str) -> str | None:
    current = Path(path)
    while current != current.parent:
        if (current / ".git").exists():
            return str(current)
        current = current.parent
    return None


def create_parser():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Coder runs in Bubblewrap by default. This requires Linux outside "
            "Termux proot and tmux for host approvals."
        ),
    )
    parser.add_argument(
        "--chat",
        dest="mode",
        action="store_const",
        const="chat",
        default="coder",
        help=f"chat without tools or project context, saving history in {CHAT_DIR}",
    )
    parser.add_argument("-p", "--prompt", help="initial user prompt")
    parser.add_argument("--prompt-file", help="load a prompt template in the menu")

    parser.add_argument(
        "files",
        nargs="*",
        help="project files, or one message with --chat",
    )
    parser.add_argument("-d", "--repo-path", "--dir", help="working directory")
    parser.add_argument(
        "--no-chdir", action="store_true", help="keep the current working directory"
    )
    parser.add_argument(
        "--no-sandbox",
        dest="sandbox",
        action="store_false",
        help="run directly without starting Bubblewrap",
    )
    parser.add_argument(
        "--no-tools",
        action="store_true",
        help="disable tools but keep project context",
    )
    parser.add_argument(
        "--images",
        nargs="+",
        action="extend",
        default=[],
        metavar="IMAGE",
        help="attach one or more images to the initial message",
    )
    parser.add_argument("-c", "--context", nargs="?", help="context file path or text")
    parser.add_argument("-i", "--in-file", help="read the message from a text file")
    parser.add_argument("--system-prompt", help="extra system prompt or file")
    parser.add_argument(
        "--headless",
        action="store_true",
        help=f"print the response or image paths in {IMAGE_DIR}",
    )
    parser.add_argument("--copy", action="store_true", help="copy the response")
    parser.add_argument(
        "-m", "--model", help="image generation models skip system prompts and tools"
    )
    parser.add_argument("--voice-input", action="store_true")
    return parser


def set_working_directory(args):
    if args.no_chdir:
        return

    path = args.repo_path
    if args.mode == "coder":
        if len(args.files) == 1 and os.path.isabs(args.files[0]):
            parent = os.path.dirname(args.files[0])
            path = _find_git_root(parent) or parent
        else:
            path = path or os.environ.get("REPO_PATH") or _find_git_root(os.getcwd())

    if path:
        os.makedirs(path, exist_ok=True)
        os.chdir(path)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    parser = create_parser()
    args = parser.parse_args(argv)
    if args.sandbox and not external_sandbox_enabled():
        parser.error(
            "Bubblewrap requires Linux outside Termux proot. "
            "Use --no-sandbox to run directly."
        )

    # Bubblewrap mounts the project as the working directory.
    set_working_directory(args)
    if args.sandbox:
        # The child already has its sandbox and working directory.
        return run_cli(
            [sys.executable, "-m", "ai.coder", "--no-sandbox", "--no-chdir", *argv],
            title=None if args.headless else "Coder (new)",
            agent_home=None,
            gpu_env="CODER_GPU",
            use_external_sandbox=True,
        )

    if args.mode == "chat" and args.files:
        if len(args.files) > 1 or args.prompt is not None:
            parser.error("provide a single message")
        value = args.files.pop()
        if os.path.isfile(value):
            if is_image_file(value):
                args.images.append(value)
            else:
                args.in_file = value
        else:
            args.prompt = value

    if args.prompt is not None and args.in_file:
        parser.error("choose a prompt or --in-file")
    if (
        args.mode == "chat"
        and args.prompt is None
        and not args.in_file
        and (args.headless or not args.images)
        and not sys.stdin.isatty()
    ):
        args.prompt = sys.stdin.read()
    if args.headless and not (args.in_file or (args.prompt and args.prompt.strip())):
        parser.error("headless mode requires a prompt")
    return _run(args)


def _run(args):
    from ai.utils.coder.codermenu import CoderMenu

    files = [
        os.path.relpath(file) if os.path.isabs(file) else file for file in args.files
    ]
    image_urls = []
    for image_file in args.images:
        if not os.path.isfile(image_file):
            raise SystemExit(f"image file does not exist: {image_file}")
        if not is_image_file(image_file):
            raise SystemExit(f"unsupported image file: {image_file}")
        image_urls.append(encode_image_base64(image_file))

    system_prompt = args.system_prompt
    if system_prompt and os.path.isfile(system_prompt):
        system_prompt = Path(system_prompt).read_text(encoding="utf-8")

    message = args.prompt
    if args.in_file:
        message = Path(args.in_file).read_text(encoding="utf-8")
        if args.headless and not message.strip():
            raise SystemExit("headless mode requires a prompt")

    menu = CoderMenu(
        mode=args.mode,
        model=args.model,
        files=files,
        image_urls=image_urls,
        context=args.context,
        extra_system_prompt=system_prompt,
        message=message,
        prompt_file=args.prompt_file,
        copy=args.copy,
        headless=args.headless,
        voice_input=args.voice_input,
        enable_tools=False if args.no_tools else None,
    )
    menu.exec()


if __name__ == "__main__":
    raise SystemExit(main())
