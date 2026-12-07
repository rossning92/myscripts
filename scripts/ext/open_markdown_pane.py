import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

def main():
    parser = argparse.ArgumentParser(description="Open Markdown in a right-hand pane.")
    parser.add_argument("path", type=Path, nargs="?", help="Markdown file. Reads stdin if omitted.")
    args = parser.parse_args()
    if args.path is None and sys.stdin.isatty():
        parser.error("Pass a Markdown file or pipe Markdown to stdin")

    launcher = str(Path(__file__).resolve().parents[2] / "bin" / "run_script")
    try:
        if args.path is None:
            with tempfile.NamedTemporaryFile(prefix="show-markdown-", suffix=".md", delete=False) as file:
                shutil.copyfileobj(sys.stdin.buffer, file)
                path = Path(file.name)
        else:
            path = args.path.expanduser().absolute()
            if path.suffix.lower() not in {".md", ".markdown"} or not path.is_file():
                parser.error("Expected an existing Markdown file")
        command = [launcher, "ext/open_side_pane.py"]
        if args.path is None:
            command.extend(["--replace-tag", "markdown-stdin"])
        command.extend(["--", launcher, "ext/view_markdown.py", str(path)])
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        if args.path is None:
            print("Opened Markdown pane. Any earlier one was closed automatically.")
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Could not open Markdown pane: {error}\n")


if __name__ == "__main__":
    main()
