"""The same LLM client with the tools of the MCP server instead of direct functions.

Validation, rate limit, size limits and untrusted-data marking happen in the server;
the client keeps the system rules, the user-input check and the token guardrails.
"""

import contextlib
import dataclasses
import json
import pathlib

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from svitlyna_ai import GeminiAgent, Limits, Policy, ToolRunner

from .cli import SRC, SYSTEM_PROMPT, Session, setup_env


@dataclasses.dataclass
class McpTool:
    name: str
    description: str
    input_schema: dict
    read_only: bool
    destructive: bool
    client: Client

    def schema(self) -> dict:
        schema = {k: v for k, v in self.input_schema.items() if k != "title"}
        schema["properties"] = {k: {a: b for a, b in v.items() if a != "title"}
                                for k, v in schema.get("properties", {}).items()}
        return schema

    def validate(self, args: dict) -> dict:
        return args  # the server validates against the same schema

    async def fn(self, **args) -> dict:
        result = await self.client.call_tool(self.name, args)
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        return {"error": text} if result.is_error else json.loads(text)


@contextlib.asynccontextmanager
async def mcp_session(target: str, protect: bool = True, **limit_overrides):
    setup_env()
    server = (StdioServerParameters(command="uv", args=["run", "--quiet", "python", "-m", "app.server"],
                                    cwd=pathlib.Path(SRC) / "mcp-server")
              if target == "stdio" else target)
    async with Client(server) as client:
        tools = {}
        for t in (await client.list_tools()).tools:
            a = t.annotations
            tools[t.name] = McpTool(t.name, t.description or "", t.input_schema,
                                    bool(a and a.read_only_hint), bool(a and a.destructive_hint), client)
        limits = dataclasses.replace(Limits(), **limit_overrides)
        runner = ToolRunner(tools, limits, Policy(protect=False), "assistant-mcp")
        agent = GeminiAgent(runner, limits, SYSTEM_PROMPT, "assistant-mcp", protect=protect)
        print(f"MCP server {client.server_info.name} ({target}), protocol {client.protocol_version}, "
              f"{len(tools)} tools")
        yield Session(agent, runner, api=None)
