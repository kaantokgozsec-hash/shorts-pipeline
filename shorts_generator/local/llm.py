"""Local LLM backend — DeepSeek, OpenAI, or Gemini, selected by LLM_PROVIDER."""
import os
import uuid

from ..config import (
    DEEPSEEK_BASE_URL,
    DEEPSEEK_MODEL,
    GEMINI_MODEL,
    LLM_PROVIDER,
    OPENAI_MODEL,
    require_deepseek_key,
    require_gemini_key,
    require_openai_key,
)
from .. import data_manager


def call_deepseek_llm(prompt: str) -> str:
    """DeepSeek Chat Completions backend (OpenAI-compatible protocol)."""
    try:
        from openai import OpenAI
    except ImportError as e:
        raise RuntimeError(
            "openai package is required for DeepSeek calls. Install with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    settings = data_manager.load_settings()
    api_key = (settings.get("deepseek_api_key") or os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not api_key:
        api_key = require_deepseek_key()

    base_url = (settings.get("deepseek_base_url") or os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_BASE_URL) or "https://api.deepseek.com").strip().rstrip("/")
    if api_key.startswith("oc_sk_") and ("opencode" not in base_url):
        base_url = "https://opencode.ai/zen/go/v1"

    default_headers = {}
    if "opencode" in base_url:
        if "go" not in base_url:
            base_url = "https://opencode.ai/zen/go/v1"
        default_headers["x-opencode-session"] = str(uuid.uuid4())

    model = (settings.get("deepseek_model") or os.getenv("DEEPSEEK_MODEL", DEEPSEEK_MODEL) or "deepseek-v4.1-flash").strip()
    if "opencode" in base_url and model == "deepseek-4.1-flash":
        model = "deepseek-v4.1-flash"

    client = OpenAI(
        timeout=90.0,
        max_retries=2,
        api_key=api_key,
        base_url=base_url,
        default_headers=default_headers if default_headers else None,
    )
    try:
        response = client.chat.completions.create(
            model=model,
            temperature=0.3,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
        )
    except Exception:
        # Fallback without json_object response_format if provider doesn't support json_mode
        response = client.chat.completions.create(
            model=model,
            temperature=0.3,
            messages=[{"role": "user", "content": prompt}],
        )

    if isinstance(response, str):
        return response

    return response.choices[0].message.content or ""


def call_openai_llm(prompt: str) -> str:
    """OpenAI Chat Completions backend."""
    try:
        from openai import OpenAI
    except ImportError as e:
        raise RuntimeError(
            "openai is required for --mode local. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = OpenAI(api_key=require_openai_key(), timeout=90.0, max_retries=2)
    response = client.chat.completions.create(
        model=os.getenv("OPENAI_MODEL", OPENAI_MODEL),
        temperature=0.7,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.choices[0].message.content or ""


def call_gemini_llm(prompt: str) -> str:
    """Gemini backend used when LLM_PROVIDER=gemini."""
    try:
        from google import genai
    except ImportError as e:
        raise RuntimeError(
            "google-genai is required for LLM_PROVIDER=gemini. Install it with:\n"
            "    pip install -r requirements-local.txt"
        ) from e

    client = genai.Client(api_key=require_gemini_key())
    response = client.models.generate_content(
        model=os.getenv("GEMINI_MODEL", GEMINI_MODEL),
        contents=prompt,
        config={
            "temperature": 0.2,
            "response_mime_type": "application/json",
            "max_output_tokens": 8192,
        },
    )
    return response.text or ""


def call_local_llm(prompt: str) -> str:
    """Dispatch to the configured local LLM provider."""
    settings = data_manager.load_settings()
    provider = (settings.get("llm_provider") or os.getenv("LLM_PROVIDER", LLM_PROVIDER) or "deepseek").strip().lower()
    if provider == "deepseek":
        return call_deepseek_llm(prompt)
    if provider == "openai":
        return call_openai_llm(prompt)
    if provider == "gemini":
        return call_gemini_llm(prompt)
    raise RuntimeError(
        f"Unknown LLM_PROVIDER={provider!r}. Use 'deepseek', 'openai', or 'gemini'."
    )
