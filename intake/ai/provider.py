"""Select the AI provider from environment variables.

LLM_PROVIDER=stub (default) is deterministic and needs no key.
LLM_PROVIDER=openai calls an OpenAI-compatible chat completions API.
"""

from __future__ import annotations

import os

from intake.ai.openai_provider import OpenAIProvider
from intake.ai.stub import StubProvider


def get_provider():
    if os.getenv("INTAKE_DISABLE_NETWORK") == "1":
        return StubProvider()

    choice = os.getenv("LLM_PROVIDER", "stub").strip().lower()
    if choice in ("", "stub", "fixture"):
        return StubProvider()

    if choice in ("openai", "openai-compatible", "openai_compatible"):
        key = os.getenv("LLM_API_KEY", "").strip()
        model = os.getenv("LLM_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
        base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip()
        if not key:
            return StubProvider(
                fallback_reason="LLM_API_KEY is not set; using the deterministic fixture"
            )
        return OpenAIProvider(api_key=key, model=model, base_url=base_url or "https://api.openai.com/v1")

    return StubProvider(
        fallback_reason=f"Unknown LLM_PROVIDER '{choice}'; using the deterministic fixture"
    )
