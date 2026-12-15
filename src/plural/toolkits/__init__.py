"""Tool kits a built-in Harness can carry with ``toolkits: [...]``.

A tool kit is a set of Harness tools Plural ships: the native loop offers them
beside its own and reports each call to the App host; Claude Code and Codex
get them over MCP.
"""

from __future__ import annotations

import importlib
import sys
from typing import Any, Literal, get_args

from plural.common import HarnessTool

ToolkitName = Literal["pdf_viewer"]
TOOLKITS: tuple[str, ...] = get_args(ToolkitName)


def toolkit_declarations(name: str) -> tuple[dict[str, Any], ...]:
    """A kit's tools: each one's name, description and parameters.

    The kit's module is imported only here, so ``python -m plural.toolkits.NAME``
    runs it fresh.

    Returns:
        The declarations.
    """
    return tuple(importlib.import_module(f"plural.toolkits.{name}").TOOLS)


def toolkit_command(name: str, python: str | None = None) -> list[str]:
    """The command that runs a tool kit.

    Returns:
        ``python -m plural.toolkits.NAME``; add ``call TOOL`` or ``mcp``.
    """
    return [python or sys.executable, "-m", f"plural.toolkits.{name}"]


def tool_name(toolkit: str, tool: str) -> str:
    """A tool kit's tool as the native loop names it, such as ``pdf_viewer_zoom``.

    Returns:
        The name.
    """
    return f"{toolkit}_{tool}"


def toolkit_tools(names: tuple[str, ...] | list[str]) -> tuple[HarnessTool, ...]:
    """Every tool the named kits bring, as Harness tools.

    Returns:
        The tools, named as the native loop offers them.
    """
    return tuple(
        HarnessTool(name=tool_name(name, item["name"]), description=item["description"])
        for name in names
        for item in toolkit_declarations(name)
    )


def toolkit_payload(names: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    """The kits as the native loop is told them: each tool's name, schema and command.

    A tool that declares ``cost_usd`` charges that much per call to the
    Agent's budget; a call may report its own ``cost_usd`` instead.

    Returns:
        One entry per tool.
    """
    return [
        {
            "name": tool_name(name, item["name"]),
            "toolkit": name,
            "tool": item["name"],
            "description": item["description"],
            "parameters": item["parameters"],
            "command": [*toolkit_command(name, "python"), "call", item["name"]],
            **({"cost_usd": item["cost_usd"]} if item.get("cost_usd") is not None else {}),
        }
        for name in names
        for item in toolkit_declarations(name)
    ]


__all__ = [
    "TOOLKITS",
    "ToolkitName",
    "tool_name",
    "toolkit_command",
    "toolkit_declarations",
    "toolkit_payload",
    "toolkit_tools",
]
