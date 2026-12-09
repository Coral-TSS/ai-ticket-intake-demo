"""AI provider interface. Tests use the stub provider and never call a network."""

from intake.ai.provider import get_provider

__all__ = ["get_provider"]
