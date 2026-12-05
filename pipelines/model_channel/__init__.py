"""Local, OpenRouter-distillable, and Hyperagent model-channel generators.

Each reviewed identity is a distinct provider/channel pair. Local output is
never conflated with hosted, OpenRouter, or Hyperagent output from the same vendor.
"""

__all__ = [
    "_contract", "source_policy", "openai_client", "ollama", "openrouter",
    "accounting", "candidate", "hyperagent", "vllm", "generate", "cli",
]

from ._contract import bind_import_twin

bind_import_twin(__name__)
