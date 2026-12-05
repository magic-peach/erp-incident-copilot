"""A stand-in for mcp-inference-router: an MCP stdio server with a route_completion tool.

Used by the RouterProvider test so CI doesn't need the Rust binary.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

server = MCPServer("fake-inference-router")


@server.tool()
def route_completion(
    prompt: str,
    task_type: str | None = None,
    max_cost: float | None = None,
    max_latency_ms: int | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Echo a fixed reply in the router's RouteOutcome shape."""
    response = json.dumps({"echo": prompt[:20], "task_type": task_type, "max_tokens": max_tokens})
    return {
        "response": response,
        "backend": "fake-groq",
        "model": "fake-model",
        "tier": "economy",
        "cost_usd": 0.0,
        "latency_ms": 12.5,
        "input_tokens": 1,
        "output_tokens": 1,
        "cached": False,
        "downgraded": False,
        "failovers": 1,
        "attempts": [],
    }


if __name__ == "__main__":
    server.run()
