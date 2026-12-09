"""Smoke test of the AI integration with as few LLM requests as possible.

1) function calling: one chain task (find album -> list images -> rotate -> link);
2) MCP server over Streamable HTTP through the client, without an LLM;
3) A2A: client -> consumer agent -> producer agent -> gallery/outbox -> RabbitMQ ->
   processing -> the consumer's own queue -> completed task.

    uv run --project assistant python scripts/ai_smoke.py
"""

import asyncio
import json
import sys
import time

from a2a_demo import REQUESTS, send
from mcp import Client
from svitlyna_ai import GalleryApi
from svitlyna_assistant.cli import SAMPLES, make_session, service_auth

sys.stdout.reconfigure(encoding="utf-8")
checks: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, ok, detail))
    print(f"[{'OK' if ok else 'FAIL'}] {name}{': ' + detail if detail else ''}")


async def function_calling() -> None:
    api = GalleryApi(auth=service_auth())
    album = await api.create_album(f"AI smoke {int(time.time())}")
    image = await api.wait_final((await api.upload(album["id"], SAMPLES / "sunset.jpg"))["id"])
    session = make_session(component="ai-smoke")
    answer = await session.agent.ask(
        f"Поверни на 90° зображення sunset.jpg в альбомі “{album['title']}” і дай на нього "
        f"публічне посилання на 24 години; якщо такого альбому немає, створи його.")
    print(answer.text)
    tools = [r.tool for r in session.runner.records if r.outcome == "ok"]
    after = await api.get_image(image["id"])
    check("chain of tool calls", {"rotate_image", "create_share_link"} <= set(tools), " -> ".join(tools))
    check("image rotated by 90", after["rotation"] == 90 and after["status"] == "READY",
          f"rotation {after['rotation']}, {after['status']}")
    check("token guardrail accounting", 0 < answer.tokens_used <= session.agent.budget.limit,
          f"{len(answer.steps)} steps, {answer.tokens_used} tokens of {session.agent.budget.limit}")
    await session.close()
    await api.aclose()


async def mcp_server() -> None:
    async with Client("http://localhost:8765/mcp") as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        check("MCP tools", len(tools) == 13 and tools["delete_image"].annotations.destructive_hint,
              f"{len(tools)} tools, protocol {client.protocol_version}")
        quota = json.loads((await client.read_resource("svitlyna://quota")).contents[0].text)
        check("MCP resource svitlyna://quota", quota["trust"] == "untrusted" and "used_bytes" in quota["data"])
        prompts = [p.name for p in (await client.list_prompts()).prompts]
        check("MCP prompts", len(prompts) == 3, ", ".join(prompts))
        bad = await client.call_tool("rotate_image", {"image_id": "not-a-uuid", "degrees": "45"})
        check("MCP argument validation", bad.is_error)
        blocked = await client.call_tool("delete_image", {"image_id": "00000000-0000-0000-0000-000000000000",
                                                          "confirm": True})
        check("MCP destructive tool disabled", blocked.is_error and "disabled" in blocked.content[0].text)


async def a2a() -> None:
    result = await send(REQUESTS["upload"])
    data = result.get("data", {})
    outcome = (data.get("result") or {}).get("outcome")
    check("A2A task completed", result.get("state") == "TASK_STATE_COMPLETED" and outcome == "processed",
          f"{result.get('state')}, outcome {outcome}, processed by {(data.get('result') or {}).get('processed_by')}")
    check("A2A producer skill", (data.get("producer") or {}).get("skill") == "publish_image_uploaded")


async def main() -> int:
    started = time.monotonic()
    print("=== 1. function calling")
    await function_calling()
    print("\n=== 2. MCP server")
    await mcp_server()
    print("\n=== 3. A2A")
    await a2a()
    failed = [c for c in checks if not c[1]]
    print(f"\nAI SMOKE {'OK' if not failed else 'FAILED'}: {len(checks) - len(failed)}/{len(checks)} checks "
          f"in {time.monotonic() - started:.1f}s")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
