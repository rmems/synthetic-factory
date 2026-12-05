"""Local, OpenRouter-distillable, and Hyperagent model-channel generators.

Each reviewed identity is a distinct provider/channel pair. Local output is
never conflated with hosted, OpenRouter, or Hyperagent output from the same vendor.
"""

__all__ = [
    "_contract",
    "accounting",
    "candidate",
    "cli",
    "generate",
    "hyperagent",
    "ollama",
    "openai_client",
    "openrouter",
    "source_policy",
    "vllm",
]

from ._contract import bind_import_twin

bind_import_twin(__name__)
