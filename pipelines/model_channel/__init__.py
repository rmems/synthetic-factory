"""Local, OpenRouter-distillable, and Hyperagent model-channel generators.

Each reviewed identity is a distinct provider/channel pair and generation
surface. Local output is never conflated with hosted, OpenRouter, Hyperagent
MCP-thread, or Hyperagent website-artifact output from the same vendor.
"""

from ._contract import bind_import_twin

bind_import_twin(__name__)
