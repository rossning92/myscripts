import os
from dataclasses import dataclass
from typing import Dict, List, Literal, Optional, Tuple


Provider = Literal[
    "anthropic",
    "cliproxy",
    "deepseek",
    "gemini",
    "llama_cpp",
    "openai",
    "openrouter",
    "sglang",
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


# Ranking: https://deepswe.datacurve.ai/
MODELS: List[Model] = [
    Model(
        "anthropic",
        "claude-sonnet-4-5",
        api_type="anthropic_messages",
    ),
    Model("openai", "gpt-6.2-sol", reasoning_effort="medium"),
    Model(
        "cliproxy",
        "gpt-6.2-sol",
        base_url=os.environ.get("CLIPROXY_BASE_URL", "http://127.0.0.1:8317/v1"),
        api_key=os.environ.get("CLIPROXY_API_KEY", "myscripts-local-key"),
    ),
    Model(
        "cliproxy",
        "gpt-6.2-sol",
        base_url=os.environ.get("CLIPROXY_BASE_URL", "http://127.0.0.1:8317/v1"),
        api_key=os.environ.get("CLIPROXY_API_KEY", "myscripts-local-key"),
        reasoning_effort="low",
    ),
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
    Model(
        "openrouter",
        "openrouter/free",
        api_type="openai_chat_completions",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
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
        "sglang",
        "qwen4-35b-a3b",
        api_type="openai_chat_completions",
        base_url=os.environ.get(
            "SGLANG_ENDPOINT", "http://127.0.0.1:30000/v1"
        ),
        api_key=os.environ.get("SGLANG_API_KEY", "no-key"),
    ),
    Model(
        "llama_cpp",
        "qwen3.6-35b-a3b",
        api_type="openai_chat_completions",
        base_url=os.environ.get(
            "LLAMA_CPP_ENDPOINT", "http://127.0.0.1:8080/v1"
        ),
        api_key=os.environ.get("LLAMA_CPP_API_KEY", "no-key"),
        supports_image_input=False,
    ),
    Model(
        "llama_cpp",
        "qwen3.5-0.8b",
        api_type="openai_chat_completions",
        base_url=os.environ.get(
            "LLAMA_CPP_ENDPOINT", "http://127.0.0.1:8080/v1"
        ),
        api_key=os.environ.get("LLAMA_CPP_API_KEY", "no-key"),
        supports_image_input=False,
    ),
    Model(
        "openrouter",
        "x-ai/grok-4.5",
        api_type="openai_chat_completions",
        base_url="https://openrouter.ai/api/v1",
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    ),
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
MODEL_IDS = list(MODELS_BY_ID)
DEFAULT_MODEL = "openai:gpt-6.2-sol-medium"


def get_model(model_id: Optional[str]) -> Model:
    """Resolve a model id, including legacy bare model/provider selectors."""

    model_id = model_id or DEFAULT_MODEL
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

    return Model("openai", model_id)
