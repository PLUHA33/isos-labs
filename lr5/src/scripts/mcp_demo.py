"""MCP server through the official Python client, without an LLM: capabilities and every guardrail.

    uv run --project assistant python scripts/mcp_demo.py
Part 1 talks to the container over Streamable HTTP (http://localhost:8765/mcp),
part 2 starts the server over stdio with other settings (destructive tools allowed,
rate limit 5 calls per minute). The server's call journal goes to its stderr.
"""

import asyncio
import json
import os
import pathlib
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from svitlyna_ai import GalleryApi
from svitlyna_assistant.cli import service_auth

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)  # in step with the server's stderr
SRC = pathlib.Path(__file__).resolve().parent.parent
HTTP_URL = "http://localhost:8765/mcp"


def show(result, limit: int = 600) -> None:
    text = "\n".join(getattr(c, "text", str(c)) for c in result.content)
    flag = " (isError)" if result.is_error else ""
    print(f"  ={flag} {text[:limit]}{'...' if len(text) > limit else ''}")


async def call(client: Client, name: str, **args):
    print(f"call {name}({json.dumps(args, ensure_ascii=False)})")
    result = await client.call_tool(name, args)
    show(result)
    return result


async def over_http(image_id: str, album_id: str) -> None:
    print(f"=== Streamable HTTP {HTTP_URL}")
    async with Client(HTTP_URL) as client:
        print(f"server {client.server_info.name} {client.server_info.version}, protocol {client.protocol_version}")
        tools = (await client.list_tools()).tools
        for t in tools:
            a = t.annotations
            print(f"  tool {t.name:<18} readOnly={a.read_only_hint} destructive={a.destructive_hint}")
        print("  resources:", [str(r.uri) for r in (await client.list_resources()).resources])
        print("  templates:", [t.uri_template for t in (await client.list_resource_templates()).resource_templates])
        print("  prompts:", [p.name for p in (await client.list_prompts()).prompts])

        print("\n--- resource and prompt")
        for uri in ("svitlyna://quota", f"svitlyna://albums/{album_id}/images"):
            print(f"read {uri}")
            print("  =", (await client.read_resource(uri)).contents[0].text[:500])
        prompt = await client.get_prompt("share_image", {"file_name": "sunset.jpg", "album_title": "Море"})
        print("prompt share_image =", prompt.messages[0].content.text)

        print("\n--- guardrail: argument validation")
        await call(client, "rotate_image", image_id="1; DROP TABLE images", degrees="45")
        await call(client, "create_share_link", image_id=image_id, ttl_hours=100000)
        await call(client, "upload_sample", album_id=album_id, file_name="../../../etc/passwd")
        print("\n--- guardrail: response size (list limit) and untrusted data marking")
        albums = json.loads((await call(client, "list_albums")).content[0].text)["data"]
        print(f"  {len(albums)} entries, the last one: {albums[-1]}")
        print("\n--- guardrail: destructive tool disabled on this server")
        await call(client, "delete_image", image_id=image_id, confirm=True)
        await call(client, "get_image", image_id=image_id)


async def over_stdio(image_id: str) -> None:
    print("\n=== stdio: MCP_ALLOW_DESTRUCTIVE=true, MCP_RATE_LIMIT_PER_MINUTE=5")
    params = StdioServerParameters(
        command="uv", args=["run", "--quiet", "python", "-m", "app.server"], cwd=SRC / "mcp-server",
        env={"MCP_ALLOW_DESTRUCTIVE": "true", "MCP_RATE_LIMIT_PER_MINUTE": "5", "PYTHONIOENCODING": "utf-8",
             "OIDC_CLIENT_ID": "svc-mcp", "OIDC_CLIENT_SECRET": os.environ["SVC_MCP_SECRET"]},
    )
    async with Client(params) as client:
        print(f"server {client.server_info.name}, protocol {client.protocol_version}")
        print("--- guardrail: destructive tool needs confirm=true")
        await call(client, "delete_image", image_id=image_id)
        print("--- confirmed, but the token of svc-mcp has no gallery:delete: the API refuses")
        await call(client, "delete_image", image_id=image_id, confirm=True)
        print("--- guardrail: rate limit, 5 calls per minute (2 already made)")
        for _ in range(4):
            await call(client, "get_quota")


async def main() -> None:
    api = GalleryApi(auth=service_auth("svc-mcp"))
    album = await api.create_album("MCP demo")
    image = await api.wait_final((await api.upload(album["id"], SRC / "samples" / "harbor.jpg"))["id"])
    print(f"prepared: album {album['id']}, image {image['id']} {image['status']}\n")
    await api.aclose()
    await over_http(image["id"], album["id"])
    await over_stdio(image["id"])


asyncio.run(main())
