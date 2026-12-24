"""Model files shared by Dictate and the local transcription server."""

import logging
import os
import shutil
import sys
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

logger = logging.getLogger(__name__)

MODELS = {
    "parakeet": (
        "parakeet-unified-en-0.6b-Q8_0.gguf",
        (
            "https://huggingface.co/handy-computer/"
            "parakeet-unified-en-0.6b-gguf/resolve/main/"
            "parakeet-unified-en-0.6b-Q8_0.gguf"
        ),
        "731 MB",
    ),
    "qwen": (
        "Qwen3-ASR-0.6B-Q8_0.gguf",
        (
            "https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf/"
            "resolve/main/Qwen3-ASR-0.6B-Q8_0.gguf"
        ),
        "850 MB",
    ),
}


def cache_dir() -> Path:
    if sys.platform == "win32":
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Caches"
    else:
        root = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return root / "dictate"


def get_model(key: str) -> Path:
    try:
        filename, url, size = MODELS[key]
    except KeyError as exc:
        choices = ", ".join(MODELS)
        raise ValueError(
            f"Unknown DICTATE_MODEL={key!r}; choose one of: {choices}"
        ) from exc
    path = cache_dir() / filename
    if path.is_file():
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Downloading %s (about %s)...", filename, size)
    request = urllib.request.Request(url, headers={"User-Agent": "dictate/0.1"})
    with TemporaryDirectory(dir=path.parent) as temp_dir:
        partial = Path(temp_dir) / filename
        with urllib.request.urlopen(request) as response, partial.open("wb") as output:
            shutil.copyfileobj(response, output)
        partial.replace(path)
    return path
