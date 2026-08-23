"""Company Brain — a minimal, dependency-free knowledge layer prototype."""

from .qa import ask
from .tools import tool, list_tools, invoke_tool

__all__ = ["ask", "tool", "list_tools", "invoke_tool"]
