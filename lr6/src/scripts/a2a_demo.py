"""A2A scenarios: a client sends text tasks to the consumer agent, which delegates to the producer.

    uv run --project assistant python scripts/a2a_demo.py cards
    uv run --project assistant python scripts/a2a_demo.py upload | reprocess <image_id> | broken | unknown
    uv run --project assistant python scripts/a2a_demo.py all
Every streamed task event is printed with the time it arrived.
"""

import asyncio
import json
import sys
from datetime import UTC, datetime

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_data_parts, get_text_parts, new_text_message
from a2a.types import Role, SendMessageRequest, TaskState
from google.protobuf.json_format import MessageToDict

sys.stdout.reconfigure(encoding="utf-8")
CONSUMER = "http://localhost:9102"
PRODUCER = "http://localhost:9101"

REQUESTS = {
    "upload": "Завантаж зразок sunset.jpg в альбом “A2A демо” і скажи, чим закінчилась обробка.",
    "reprocess": "Зроби повторну обробку зображення {image_id} і скажи, хто її виконав.",
    "broken": "Завантаж зразок broken.jpg в альбом “A2A демо” і повідом результат обробки.",
    "unknown": "Замов мені піцу з ананасами на вечір.",
}


def now() -> str:
    """UTC, the same clock as the container logs."""
    return datetime.now(UTC).strftime("%H:%M:%S.%f")[:-3]


def ints(value):
    """protobuf Struct keeps every number as a double; 1280.0 is printed as 1280."""
    if isinstance(value, dict):
        return {k: ints(v) for k, v in value.items()}
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


async def show_cards() -> None:
    async with httpx.AsyncClient() as http:
        for url in (PRODUCER, CONSUMER):
            card = await A2ACardResolver(httpx_client=http, base_url=url).get_agent_card()
            print(f"$ GET {url}/.well-known/agent-card.json")
            print(json.dumps(MessageToDict(card), ensure_ascii=False, indent=2))


async def send(text: str) -> dict:
    print(f"\n{now()} client -> consumer: {text}")
    async with httpx.AsyncClient(timeout=180) as http:
        card = await A2ACardResolver(httpx_client=http, base_url=CONSUMER).get_agent_card()
        client = await create_client(card, client_config=ClientConfig(streaming=True, httpx_client=http))
        request = SendMessageRequest(message=new_text_message(text, role=Role.ROLE_USER))
        result: dict = {}
        async for event in client.send_message(request):
            if event.HasField("task"):
                t = event.task
                print(f"{now()} task {t.id[:8]} {TaskState.Name(t.status.state)}")
            elif event.HasField("status_update"):
                s = event.status_update.status
                message = " ".join(get_text_parts(s.message.parts)) if s.HasField("message") else ""
                print(f"{now()} task {event.status_update.task_id[:8]} {TaskState.Name(s.state)}: {message}")
                result["state"] = TaskState.Name(s.state)
            elif event.HasField("artifact_update"):
                parts = event.artifact_update.artifact.parts
                result["text"] = " ".join(get_text_parts(parts))
                result["data"] = ints(next(iter(get_data_parts(parts)), {}))
                print(f"{now()} artifact '{event.artifact_update.artifact.name}':")
                print("  text:", result["text"])
                print("  data:", json.dumps(result["data"], ensure_ascii=False))
    return result


async def main(args: list[str]) -> int:
    what = args[0] if args else "all"
    if what in ("cards", "all"):
        await show_cards()
    if what == "all":
        uploaded = await send(REQUESTS["upload"])
        image_id = (uploaded.get("data", {}).get("result") or {}).get("image_id")
        if image_id:
            await send(REQUESTS["reprocess"].format(image_id=image_id))
        await send(REQUESTS["broken"])
        await send(REQUESTS["unknown"])
    elif what == "reprocess":
        await send(REQUESTS["reprocess"].format(image_id=args[1]))
    elif what in REQUESTS:
        await send(REQUESTS[what])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
