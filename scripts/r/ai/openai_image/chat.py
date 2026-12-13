import base64
import logging
import os
import re
from io import BytesIO
from math import log
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Tuple

import aiohttp
from ai.utils.message import Message
from ai.utils.usagemetadata import UsageMetadata
from utils.http import check_for_status
from utils.imagedataurl import parse_image_data_url

logger = logging.getLogger(__name__)

_PROMPT_RATIO = re.compile(
    r"(?<![\w.:])([0-9]+(?:\.[0-9]+)?)[ \t]*:[ \t]*"
    r"([0-9]+(?:\.[0-9]+)?)(?![\w:]|\.[0-9])"
)


def _match_prompt_aspect_ratio(prompt: str, ratios: Tuple[str, ...]) -> Optional[str]:
    for match in _PROMPT_RATIO.finditer(prompt):
        ratio = ":".join(match.groups())
        if ratio in ratios:
            return ratio
    return None


def _match_reference_aspect_ratio(
    messages: List[Message], ratios: Tuple[str, ...]
) -> Optional[str]:
    for message in reversed(messages):
        if message["role"] != "user":
            continue
        for url in message.get("image_urls", []):
            if not url.startswith("data:"):
                continue

            from PIL import Image

            try:
                data = base64.b64decode(parse_image_data_url(url).data)
                with Image.open(BytesIO(data)) as image:
                    width, height = image.size
                    if image.getexif().get(274) in (5, 6, 7, 8):
                        width, height = height, width
            except (OSError, ValueError, Image.DecompressionBombError):
                continue

            input_ratio = log(width / height)

            def distance(ratio: str) -> float:
                w, h = map(float, ratio.split(":"))
                return abs(input_ratio - log(w / h))

            return min(ratios, key=distance)
    return None


async def complete_chat(
    messages: List[Message],
    out_message: Message,
    model: str,
    on_image: Optional[Callable[[str], None]] = None,
    usage: Optional[UsageMetadata] = None,
    endpoint_url: str = "https://api.openai.com/v1/images/generations",
    api_key: Optional[str] = None,
    aspect_ratio: Optional[str] = None,
    reference_aspect_ratios: Tuple[str, ...] = (),
    infer_aspect_ratio_from_prompt: bool = False,
    resolution: Optional[str] = None,
    quality: Optional[str] = None,
) -> AsyncIterator[str]:
    api_key = api_key or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise Exception("OPENAI_API_KEY must be provided.")

    prompt = ""
    for message in reversed(messages):
        if message["role"] == "user" and message["text"]:
            prompt = message["text"]
            break

    if not prompt:
        raise Exception("No user message found for image generation.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    payload: Dict[str, Any] = {
        "model": model,
        "prompt": prompt,
    }
    if endpoint_url.endswith("/images/generations"):
        payload.update(n=1, size="1024x1024", quality="auto", output_format="png")
    else:
        if resolution:
            payload["resolution"] = resolution
        if quality:
            payload["quality"] = quality
        if aspect_ratio is None and infer_aspect_ratio_from_prompt:
            aspect_ratio = _match_prompt_aspect_ratio(prompt, reference_aspect_ratios)
        if aspect_ratio is None and reference_aspect_ratios:
            aspect_ratio = _match_reference_aspect_ratio(messages, reference_aspect_ratios)
        if aspect_ratio:
            payload["aspect_ratio"] = aspect_ratio
        references = [
            {"type": "image_url", "image_url": {"url": url}}
            for message in messages
            for url in message.get("image_urls", [])
        ]
        if references:
            payload["input_references"] = references

    logger.debug(f"payload: {payload}")

    async with aiohttp.ClientSession() as session:
        async with session.post(endpoint_url, headers=headers, json=payload) as response:
            await check_for_status(response)

            body = await response.json()
            logger.debug(f"response: {body}")

            if usage:
                u = body.get("usage")
                if u:
                    usage.total_tokens = u.get("total_tokens", 0)
                    usage.input_tokens = u.get("input_tokens", 0)
                    usage.output_tokens = u.get("output_tokens", 0)

            output_format = body.get("output_format", "png")
            mime_type = {
                "png": "image/png",
                "jpeg": "image/jpeg",
                "webp": "image/webp",
            }.get(output_format, "image/png")

            for item in body.get("data", []):
                b64 = item.get("b64_json")
                if b64:
                    image_url = f"data:{item.get('media_type', mime_type)};base64,{b64}"
                    out_message.setdefault("image_urls", []).append(image_url)
                    if on_image:
                        on_image(image_url)

            yield ""
