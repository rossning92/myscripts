import os
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple


Provider = Literal[
    "anthropic",
    "chatgpt",
    "deepseek",
    "gemini",
    "llama_cpp",
    "openai",
    "openrouter",
    "sglang",
    "strata",
]
ReasoningEffort = Literal["low", "medium", "high"]
ImageResolution = Literal["1K", "2K", "4K"]
ImageQuality = Literal["auto", "low", "medium", "high"]
ApiType = Literal[
    "anthropic_messages",
    "gemini_generate_content",
    "openai_chat_completions",
    "openai_images",
    "openai_responses",
]


@dataclass(frozen=True)
class Model:
    """Everything needed to route a model selection to its provider."""

    provider: Provider
    model: str
    api_type: ApiType = "openai_responses"
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    reasoning_effort: Optional[ReasoningEffort] = None
    image_resolution: Optional[ImageResolution] = None
    image_quality: Optional[ImageQuality] = None
    supports_image_input: bool = True
    image_aspect_ratio: Optional[str] = None
    image_reference_aspect_ratios: Tuple[str, ...] = ()
    infer_image_aspect_ratio_from_prompt: bool = False
    output_modalities: Tuple[str, ...] = ()

    @property
    def id(self) -> str:
        model_id = f"{self.provider}:{self.model}"
        if self.reasoning_effort:
            model_id += f"-{self.reasoning_effort}"
        if self.image_resolution:
            model_id += f"-{self.image_resolution.lower()}"
        if self.image_quality:
            model_id += f"-{self.image_quality}"
        return model_id


OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL")
CHATGPT_PROXY = "http://127.0.0.1:38093/chatgpt/v1"


def _openrouter_chat(model: str) -> Model:
    if OPENAI_BASE_URL:
        return Model("openrouter", model)
    return Model(
        "openrouter",
        model,
        api_type="openai_chat_completions",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    )


# Ranking: https://deepswe.datacurve.ai/
MODELS: List[Model] = [
    Model(
        "anthropic",
        "claude-sonnet-4-5",
        api_type="anthropic_messages",
    ),
    Model("openai", "gpt-6.2-sol", reasoning_effort="medium"),
    Model(
        "gemini",
        "gemini-4-neon",
        api_type="gemini_generate_content",
    ),
    Model(
        "gemini",
        "gemini-3.8-flash",
        api_type="gemini_generate_content",
    ),
    Model(
        "gemini",
        "gemini-3-pro-image",
        api_type="gemini_generate_content",
    ),
    Model(
        "gemini",
        "gemini-3.1-flash-image",
        api_type="gemini_generate_content",
    ),
    Model("openai", "gpt-image-2.6-flare", api_type="openai_images"),
    Model("openai", "gpt-image-2.6-sunburst", api_type="openai_images"),
    _openrouter_chat("openrouter/free"),
    Model(
        "openrouter",
        "google/gemini-3.1-flash-lite-image",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "google/gemini-3.1-flash-image",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "google/gemini-nano-banana-3",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "google/gemini-nano-banana-3",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
        image_resolution="4K",
    ),
    Model(
        "sglang",
        "qwen3.8-27b",
        api_type="openai_chat_completions",
        base_url=os.environ.get(
            "SGLANG_ENDPOINT", "http://127.0.0.1:30000/v1"
        ),
        api_key=os.environ.get("SGLANG_API_KEY", "no-key"),
    ),
    Model(
        "strata",
        "qwen3.8-flash-next-unsloth-ud-q4_k_xl",
        api_type="openai_chat_completions",
        base_url=os.environ.get("STRATA_ENDPOINT", "http://127.0.0.1:8081/v1"),
        api_key=os.environ.get("STRATA_API_KEY", "no-key"),
        supports_image_input=False,
    ),
    Model(
        "llama_cpp",
        "qwen4-35b-a3b",
        api_type="openai_chat_completions",
        base_url=os.environ.get("LLAMA_CPP_ENDPOINT", "http://127.0.0.1:8080/v1"),
        api_key=os.environ.get("LLAMA_CPP_API_KEY", "no-key"),
        supports_image_input=False,
    ),
    _openrouter_chat("x-ai/grok-4.5"),
    Model(
        "openrouter",
        "x-ai/grok-imagine-image-2.0",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "x-ai/grok-imagine-image-2.0",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
        image_resolution="2K",
        image_quality="medium",
    ),
    Model(
        "openrouter",
        "x-ai/grok-imagine-image-2.0",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
        image_quality="medium",
    ),
    Model(
        "openrouter",
        "openai/gpt-image-2.6-flare",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "openai/gpt-image-2.6-sunburst",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "bytedance-seed/seedream-5-5",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
        infer_image_aspect_ratio_from_prompt=True,
        image_reference_aspect_ratios=(
            "1:1",
            "1:2",
            "2:1",
            "2:3",
            "3:2",
            "3:4",
            "4:3",
            "4:5",
            "5:4",
            "9:16",
            "16:9",
            "9:19.5",
            "19.5:9",
            "9:20",
            "20:9",
            "9:21",
            "21:9",
        ),
    ),
    Model(
        "openrouter",
        "meta/muse-image",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "openrouter",
        "tencent/hy-image-v3.5-preview",
        api_type="openai_images",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
    Model(
        "deepseek",
        "deepseek-v4-flash",
        api_type="openai_chat_completions",
        base_url="https://api.deepseek.com",
        api_key=os.environ.get("DEEPSEEK_API_KEY"),
    ),
    Model(
        "deepseek",
        "deepseek/deepseek-v4-flash-0731",
        api_type="openai_chat_completions",
        base_url="https://api.deepseek.com",
        api_key=os.environ.get("DEEPSEEK_API_KEY"),
    ),
    Model(
        "deepseek",
        "deepseek-v4-pro",
        api_type="openai_chat_completions",
        base_url="https://api.deepseek.com",
        api_key=os.environ.get("DEEPSEEK_API_KEY"),
    ),
]

MODELS_BY_ID: Dict[str, Model] = {model.id: model for model in MODELS}
DEFAULT_MODEL = "openai:gpt-6.2-sol-medium"


def get_model_ids() -> List[str]:
    """Include current proxy models only when opening the model picker."""
    import requests

    ids = list(MODELS_BY_ID)
    with requests.Session() as session:
        session.trust_env = False  # Keep loopback requests off external proxies.
        try:
            response = session.get(
                f"{CHATGPT_PROXY}/models", timeout=1, allow_redirects=False
            )
            response.raise_for_status()
            models = response.json()
        except (requests.RequestException, ValueError):
            return ids
    if isinstance(models, list):
        ids.extend(m for m in models if isinstance(m, str) and m.startswith("chatgpt:"))
    return ids


def get_model(model_id: Optional[str]) -> Model:
    """Resolve a model id, including legacy bare model/provider selectors."""

    model_id = model_id or DEFAULT_MODEL
    if model_id.startswith("chatgpt:"):
        return Model(
            "chatgpt", model_id.removeprefix("chatgpt:"), base_url=CHATGPT_PROXY
        )
    if model_id == "sglang":
        model_id = "sglang:qwen3.8-27b"
    model = MODELS_BY_ID.get(model_id)
    if model:
        return model

    legacy_matches = [
        model
        for model in MODELS
        if model.model == model_id or model.provider == model_id
    ]
    if len(legacy_matches) == 1:
        return legacy_matches[0]

    if OPENAI_BASE_URL:
        if model_id.startswith("openrouter:"):
            return Model("openrouter", model_id.removeprefix("openrouter:"))
        return Model("openai", model_id.removeprefix("openai:"))
    return Model("openai", model_id)
