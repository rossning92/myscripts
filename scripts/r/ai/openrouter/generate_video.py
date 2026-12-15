#!/usr/bin/env python3
"""Generate a video from a text prompt and optional images with OpenRouter.

Each completed download saves a matching JSON file (clip.mp4 and clip.json)
with generation settings, source image paths, job ID and usage.
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import requests
from utils.getch import getch
from utils.shutil import shell_open


_BASE_URL = "https://openrouter.ai/api/v1/"
_DEFAULT_MODEL = "grok-imagine-video-1.5"
_MODELS = {
    model_id.split("/", 1)[1]: model_id
    for model_id in (
        "x-ai/grok-imagine-video-1.5",
        "x-ai/grok-imagine-video-1.5-lite",
        "bytedance/seedance-2.5",
        "bytedance/seedance-2.0-mini",
        "alibaba/happywan",
    )
}
_POLL_INTERVAL = 5.0
_END_STATUSES = {"completed", "failed", "cancelled", "expired"}


def _image_file(value: str | None) -> Path | None:
    if not value:
        return None

    path = Path(value).expanduser()
    if not path.is_file():
        raise ValueError(f"File not found: {path}")
    mime_type, _ = mimetypes.guess_type(path.name)
    if not mime_type or not mime_type.startswith("image/"):
        raise ValueError(f"Unknown image type: {path}")
    return path


def _image_data_url(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(path.name)
    if not mime_type or not mime_type.startswith("image/"):
        raise ValueError(f"Could not determine the image MIME type: {path}")
    try:
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    except OSError as exc:
        raise ValueError(f"Could not read image file {path}: {exc}") from exc
    return f"data:{mime_type};base64,{encoded}"


def _model_capabilities(
    session: requests.Session, api_root: str, model: str
) -> dict[str, Any]:
    response = _request_json(session, "GET", urljoin(api_root, "videos/models"))
    for candidate in response.get("data", []):
        if candidate.get("id") == model or candidate.get("canonical_slug") == model:
            return candidate
    raise ValueError(f"OpenRouter's video models endpoint does not list {model}")


def _request_json(
    session: requests.Session, method: str, url: str, **kwargs: Any
) -> dict[str, Any]:
    try:
        response = session.request(method, url, timeout=60, **kwargs)
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        detail = getattr(exc.response, "text", "")
        message = f"OpenRouter request failed: {exc}\n{detail}".rstrip()
        raise RuntimeError(message) from exc
    except requests.JSONDecodeError as exc:
        raise RuntimeError("OpenRouter returned an invalid JSON response") from exc


def _download_video(
    session: requests.Session, url: str, output: Path, api_root: str
) -> None:
    download_url = (
        url if url.startswith(("https://", "http://")) else urljoin(api_root, url)
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with session.get(download_url, stream=True, timeout=300) as response:
            response.raise_for_status()
            with output.open("wb") as file:
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        file.write(chunk)
    except requests.RequestException as exc:
        raise RuntimeError(f"Video download failed: {exc}") from exc


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        epilog="""Set OPENROUTER_API_KEY in the environment for paid runs.

Example
  run_script r/ai/openrouter/generate_video.py --prompt "Clouds roll over hills"
""",
    )
    parser.add_argument(
        "--prompt", help="Video description"
    )
    parser.add_argument(
        "--image", "--first-frame",
        metavar="FILE", help="First frame",
    )
    parser.add_argument(
        "--last-frame",
        metavar="FILE", help="Last frame, requires --image",
    )
    parser.add_argument(
        "--reference",
        metavar="FILE", help="Reference image",
    )
    parser.add_argument(
        "--model", choices=_MODELS, default=_DEFAULT_MODEL,
        help=f"Model without the provider prefix (default {_DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--list-models", action="store_true",
        help="List model names and OpenRouter IDs offline. Use --json for a JSON map.",
    )
    parser.add_argument(
        "--duration", type=int, default=5,
        help="Length in seconds (default 5)",
    )
    parser.add_argument(
        "--resolution",
        help="Video resolution, e.g. 720p. Omit this option to let the provider choose.",
    )
    parser.add_argument(
        "--audio", action=argparse.BooleanOptionalAction, default=True,
        help="Generate audio (enabled by default)",
    )
    parser.add_argument(
        "--seed", type=int,
        help="Random seed",
    )
    parser.add_argument(
        "--output",
        help="Prefer a filename like clouds.mp4 to save in tmp/videos beside the script. "
        "Use a path like ./clouds.mp4 to save elsewhere. "
        "Defaults to YYYYMMDD_HHMMSS.mp4.",
    )
    parser.add_argument(
        "--dry-run", action=argparse.BooleanOptionalAction, default=False,
        help="Check model and print the request without submitting",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Skip keyboard input and print the saved metadata. Dry runs preview the request without image bytes.",
    )
    args = parser.parse_args()
    if args.list_models:
        if args.json:
            print(json.dumps(_MODELS))
        else:
            for name, model_id in _MODELS.items():
                print(f"{name:28} {model_id}")
        parser.exit()

    if not args.prompt:
        parser.error("--prompt is required")
    args.image = _image_file(args.image)
    args.last_frame = _image_file(args.last_frame)
    args.reference = _image_file(args.reference)
    if args.last_frame and not args.image:
        parser.error("--last-frame requires --image")
    if args.duration <= 0:
        parser.error("--duration must be greater than zero")
    return args


def _main() -> int:
    args = _parse_args()
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    filename = args.output or f"{datetime.now():%Y%m%d_%H%M%S}.mp4"
    output = Path(filename).expanduser()
    if filename == output.name:
        output = Path(__file__).resolve().parent / "tmp" / "videos" / output
    metadata_path = output.with_suffix(".json")
    if output.suffix.lower() == ".json":
        raise ValueError("--output must be a video path. The .json file stores metadata.")
    api_root = _BASE_URL
    model = _MODELS[args.model]

    session = requests.Session()
    if api_key:
        session.headers.update({"Authorization": f"Bearer {api_key}"})
    session.headers.update({"Content-Type": "application/json"})
    capabilities = _model_capabilities(session, api_root, model)
    if args.reference and args.model == "grok-imagine-video-1.5-lite":
        raise ValueError(
            f"{model} supports a first frame only. Use --image instead of --reference."
        )

    payload: dict[str, Any] = {
        "model": model,
        "prompt": args.prompt,
        "duration": args.duration,
        "generate_audio": args.audio,
    }
    if args.seed is not None:
        payload["seed"] = args.seed
    resolution = args.resolution
    if resolution:
        supported_resolutions = capabilities.get("supported_resolutions") or []
        if supported_resolutions and resolution not in supported_resolutions:
            raise ValueError(
                f"{model} does not support --resolution {resolution}. "
                "supported resolutions: " + ", ".join(supported_resolutions)
            )
        payload["resolution"] = resolution

    # Keep local image paths in the metadata instead of base64 data.
    settings = payload.copy()
    for role, path in (
        ("first_frame", args.image),
        ("last_frame", args.last_frame),
        ("reference", args.reference),
    ):
        if path is not None:
            settings[role] = str(path.resolve())

    frames = [
        {
            "type": "image_url",
            "image_url": {"url": _image_data_url(path)},
            "frame_type": frame_type,
        }
        for path, frame_type in (
            (args.image, "first_frame"),
            (args.last_frame, "last_frame"),
        )
        if path is not None
    ]
    if frames:
        payload["frame_images"] = frames
    if args.reference is not None:
        payload["input_references"] = [
            {
                "type": "image_url",
                "image_url": {"url": _image_data_url(args.reference)},
            }
        ]
    if not (frames or args.reference) and "image" in (
        capabilities.get("required_input_modalities") or []
    ):
        raise ValueError(
            f"{model} requires an image. Use --image or, for models "
            "that support references, --reference"
        )

    if args.dry_run:
        if args.json:
            for item in frames + payload.get("input_references", []):
                item["image_url"]["url"] = "<omitted>"
            preview = {
                "dry_run": True,
                "output": str(output.resolve()),
                "metadata": str(metadata_path.resolve()),
                "request": payload,
            }
            print(json.dumps(preview))
        else:
            print(json.dumps(payload, indent=2))
        return 0

    if not api_key:
        raise ValueError("OPENROUTER_API_KEY is required unless --dry-run is set")

    job = _request_json(session, "POST", urljoin(api_root, "videos"), json=payload)
    job_id = job.get("id")
    if not job_id:
        raise RuntimeError(f"Submission response has no job ID: {job}")
    polling_url = job.get("polling_url") or urljoin(api_root, f"videos/{job_id}")
    print(f"Submitted job {job_id}", file=sys.stderr, flush=True)

    last_status: str | None = None
    while True:
        job = _request_json(session, "GET", polling_url)
        status = str(job.get("status", "unknown"))
        if status != last_status:
            print(f"Status: {status}", file=sys.stderr, flush=True)
            last_status = status
        if status in _END_STATUSES:
            break
        time.sleep(_POLL_INTERVAL)

    if status != "completed":
        error = job.get("error", "no error details")
        raise RuntimeError(f"Generation {status}: {error}")

    urls = job.get("unsigned_urls") or []
    content_url = urls[0] if urls else urljoin(
        api_root, f"videos/{job_id}/content?index=0"
    )
    _download_video(session, content_url, output, api_root)
    metadata = {
        **settings,
        "job_id": job_id,
        "status": status,
        "output": str(output.resolve()),
        "metadata": str(metadata_path.resolve()),
        "usage": job.get("usage"),
        "saved_at": datetime.now().astimezone().isoformat(),
    }
    metadata_json = json.dumps(metadata, ensure_ascii=False, indent=2)
    metadata_path.write_text(metadata_json + "\n", encoding="utf-8")
    if args.json:
        print(metadata_json)
        return 0

    print(f"Saved video to {output.resolve()}")
    print(f"Saved metadata to {metadata_path.resolve()}")
    if job.get("usage"):
        print("Usage: " + json.dumps(job["usage"]))

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return 0

    print("\033[2mo open  q quit\033[0m", end="", flush=True)
    while True:
        key = (getch() or "").lower()
        if key in {"o", "q", ""}:
            break
    print()
    if key == "o":
        shell_open(str(output.resolve()))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(_main())
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
