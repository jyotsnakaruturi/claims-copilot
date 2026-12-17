"""
ONE MCP server with five tool groups (document, policy, claims, fraud, payment). MCP Python SDK 2.x.

- The LangGraph workflow talks to it with an in-process MCP client (ToolClient below):
  real MCP calls, but no extra process or port (the VM has only 8 GB).
- The same server is mounted on the API at /mcp (Streamable HTTP), so any MCP client
  (for example the MCP Inspector) can list and call the tools with a valid login token.
"""

from __future__ import annotations

import functools
import json

from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as McpToolError

from . import payments
from .agents.fraud_agent import FraudUnavailable
from .auth import AuthError
from .tools import ALL_TOOLS, TOOL_GROUPS

# Errors a tool raises on purpose (bad input, no permission, service switched off): the caller
# gets the message. Anything else is a crash: the caller only sees "Error executing tool".
EXPECTED_ERRORS = (ValueError, PermissionError, LookupError, AuthError, FraudUnavailable, payments.PaymentError)


def _expected_errors_as_tool_errors(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except EXPECTED_ERRORS as e:
            raise McpToolError(str(e)) from e
    return wrapper


mcp = MCPServer(
    "claims-copilot",
    instructions="Motor claims tools. Every tool needs `token`, a login token (JWT) from /api/auth/login. "
                 "Groups: " + ", ".join(TOOL_GROUPS),
)
for _name, _fn in ALL_TOOLS.items():
    mcp.add_tool(_expected_errors_as_tool_errors(_fn), name=_name, description=(_fn.__doc__ or _name).strip())


class ToolError(RuntimeError):
    pass


def _result_data(result):
    content = getattr(result, "content", None) or []
    text = "".join(getattr(c, "text", "") or "" for c in content)
    is_error = getattr(result, "is_error", None)
    if is_error is None:
        is_error = getattr(result, "isError", False)
    if is_error:
        raise ToolError(text or "Tool failed")
    data = getattr(result, "structured_content", None)
    if data is None:
        data = getattr(result, "structuredContent", None)
    if data is None:
        data = json.loads(text) if text else None
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    return data


class ToolClient:
    """Use: `async with ToolClient(token) as tools: await tools.call("claims_get", claim_id=1)`."""

    def __init__(self, token: str):
        self.token = token
        self.client = Client(mcp)

    async def __aenter__(self) -> "ToolClient":
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self.client.__aexit__(*exc)

    async def list_tools(self) -> list[str]:
        return [t.name for t in (await self.client.list_tools()).tools]

    async def call(self, name: str, **arguments):
        result = await self.client.call_tool(name, {"token": self.token, **arguments})
        try:
            return _result_data(result)
        except ToolError as e:
            raise ToolError(f"{name}: {e}") from None
