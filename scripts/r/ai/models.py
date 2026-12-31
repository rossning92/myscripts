import os
from dataclasses import dataclass, replace
from typing import Dict, List, Literal, Optional, Tuple


Provider = Literal[
    "anthropic",
    "deepseek",
    "gemini",
    "llama_cpp",
    "llm_proxy",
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
    """Provider and request settings. Both the model and session must enable tools."""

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
    use_system_prompt: bool = True
    enable_tools: bool = True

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


OPENAI_BASE_URL = (
    os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
).rstrip("/")
LLM_PROXY_URL = os.environ.get("LLM_PROXY_URL", "").rstrip("/")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"


def _openrouter_chat(model: str) -> Model:
    return Model(
        "openrouter",
        model,
        api_type="openai_chat_completions",
        base_url=OPENROUTER_BASE_URL,
        api_key=os.environ.get("OPENROUTER_API_KEY"),
    )


def _image_model(
    provider: Literal["openai", "openrouter"], model: str, **options
) -> Model:
    return Model(
        provider,
        model,
        api_type="openai_images",
        use_system_prompt=False,
        enable_tools=False,
        base_url=OPENAI_BASE_URL if provider == "openai" else OPENROUTER_BASE_URL,
        api_key=os.environ.get(f"{provider.upper()}_API_KEY"),
        **options,
    )


DEFAULT_OPENAI_MODEL = Model("openai", "gpt-6.3-astra", reasoning_effort="medium")
CHATGPT_MODELS = (
    DEFAULT_OPENAI_MODEL,
    Model("openai", "gpt-6.2-sol", reasoning_effort="medium"),
    Model("openai", "gpt-6-luna", reasoning_effort="low"),
)

# Ranking: https://deepswe.datacurve.ai/
MODELS: List[Model] = [
    Model(
        "anthropic",
        "claude-sonnet-4-5",
        api_type="anthropic_messages",
    ),
    *CHATGPT_MODELS,
    Model(
        "gemini",
        "gemini-4-neon",
        api_type="gemini_generate_content",
    ),
    Model(
        "gemini",
        "gemini-3-pro-image",
        api_type="gemini_generate_content",
        use_system_prompt=False,
        enable_tools=False,
    ),
    Model(
        "gemini",
        "gemini-3.1-flash-image",
        api_type="gemini_generate_content",
        use_system_prompt=False,
        enable_tools=False,
    ),
    _image_model("openai", "gpt-image-2.6-flare"),
    _image_model("openai", "gpt-image-2.6-sunburst"),
    _openrouter_chat("openrouter/free"),
    _image_model("openrouter", "google/gemini-3.1-flash-lite-image"),
    _image_model("openrouter", "google/gemini-3.1-flash-image"),
    _image_model("openrouter", "google/gemini-nano-banana-3"),
    _image_model(
        "openrouter",
        "google/gemini-nano-banana-3",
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
    _image_model("openrouter", "x-ai/grok-imagine-image-2.0"),
    _image_model(
        "openrouter",
        "x-ai/grok-imagine-image-2.0",
        image_resolution="2K",
        image_quality="medium",
    ),
    _image_model(
        "openrouter",
        "x-ai/grok-imagine-image-2.0",
        image_quality="medium",
    ),
    _image_model("openrouter", "openai/gpt-image-2.6-flare"),
    _image_model("openrouter", "openai/gpt-image-2.6-sunburst"),
    _image_model(
        "openrouter",
        "bytedance-seed/seedream-5-5",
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
    _image_model("openrouter", "meta/muse-image"),
    _image_model("openrouter", "tencent/hy-image-v3.5-preview"),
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


def _proxy_model(model: Model, route: Optional[str] = None) -> Model:
    if not LLM_PROXY_URL:
        raise ValueError("Set LLM_PROXY_URL to use llm_proxy models")
    return replace(
        model,
        provider="llm_proxy",
        model=f"{route or model.provider}/{model.model}",
        api_type=(
            "openai_images" if model.api_type == "openai_images" else "openai_responses"
        ),
        base_url=LLM_PROXY_URL,
        api_key=None,
    )


MODELS_BY_ID: Dict[str, Model] = {model.id: model for model in MODELS}
if LLM_PROXY_URL:
    for model in MODELS:
        if model.provider in ("openai", "openrouter"):
            proxy = _proxy_model(model)
            MODELS_BY_ID[proxy.id] = proxy
    for model in CHATGPT_MODELS:
        subscription = _proxy_model(model, "chatgpt")
        MODELS_BY_ID[subscription.id] = subscription


DEFAULT_MODEL = (
    _proxy_model(DEFAULT_OPENAI_MODEL) if LLM_PROXY_URL else DEFAULT_OPENAI_MODEL
).id


def get_model_ids() -> List[str]:
    return sorted(MODELS_BY_ID)


def get_model(model_id: Optional[str]) -> Model:
    """Resolve a model id, including legacy bare model/provider selectors."""

    model_id = model_id or DEFAULT_MODEL
    if model_id.startswith("chatgpt:"):
        model_id = "llm_proxy:chatgpt/" + model_id.removeprefix("chatgpt:")
    if model_id == "sglang":
        model_id = "sglang:qwen3.8-27b"
    model = MODELS_BY_ID.get(model_id)
    if model:
        return model

    if model_id.startswith("llm_proxy:"):
        route, _, slug = model_id.removeprefix("llm_proxy:").partition("/")
        if route not in ("openai", "chatgpt", "openrouter") or not slug:
            raise ValueError(f"Invalid proxy model: {model_id}")
        provider = "openrouter" if route == "openrouter" else "openai"
        source = get_model(f"{provider}:{slug}")
        return _proxy_model(source, route)

    if model_id.startswith("openrouter:"):
        return _openrouter_chat(model_id.removeprefix("openrouter:"))
    if model_id.startswith("openai:"):
        slug = model_id.removeprefix("openai:")
        for model in MODELS:
            if model.provider == "openai" and model.model == slug:
                return model
        return Model("openai", slug)

    legacy_matches = [
        model
        for model in MODELS
        if model.model == model_id or model.provider == model_id
    ]
    model = legacy_matches[0] if len(legacy_matches) == 1 else Model("openai", model_id)
    if LLM_PROXY_URL and model.provider in ("openai", "openrouter"):
        return _proxy_model(model)
    return model
