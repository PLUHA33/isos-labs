"""A2A consumer agent: the consuming side of the system as an AI agent.

It has its own RabbitMQ queue with processing results (image.processed and dead
letters of processing.image-events) and finds the producer agent by its Agent
Card. Gemini decides whether to delegate to the producer, wait for a result or
just read the image state.
"""

import asyncio
import json
import os
import pathlib
import time
from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager
from typing import Annotated

import aio_pika
import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_data_parts, get_message_text, get_text_parts, new_task_from_user_message, new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import Role, SendMessageRequest, TaskState
from pydantic import Field
from svitlyna_ai import GalleryApi, GeminiAgent, QuotaExhausted, build_tools
from svitlyna_common import ClientCredentials
from svitlyna_ai.tools import ImageId, make_tool

from .common import LIMITS, agent_card, finish, progress, serve, setup_logging, skill, task_runner

log = setup_logging("a2a-consumer")
PRODUCER_URL = os.environ.get("PRODUCER_URL", "http://a2a-producer:9101")
QUEUE = "a2a-consumer.results"
api = GalleryApi(auth=ClientCredentials.from_env())  # svc-agents: gallery:read gallery:write

Instruction = Annotated[str, Field(min_length=3, max_length=300,
                                   description="What the producer should do, with file, album or image id")]
Timeout = Annotated[int, Field(ge=5, le=90, description="Seconds to wait, 5-90")]

SYSTEM_PROMPT = """You are the consumer agent of the Svitlyna photo gallery. You learn how image
processing ended from your own queue of processing results.
- To upload a sample or to re-process an image, call delegate_to_producer with a short, precise
  instruction (file name and album title, or the image id). Then call
  wait_for_processing_result with the image_id from the producer's result.
- To answer a question about an existing image, use get_image.
- If the request is about something else, call no tool and say what you can do.
Final answer in the request's language, one short paragraph: outcome, image id, size,
the processing instance or the reject reason."""


class Results:
    """Own queue bound to image.processed and to the dead letters of the processing queue."""

    def __init__(self, url: str):
        self.url = url
        self.seen: OrderedDict[str, None] = OrderedDict()  # event ids already handled
        self.by_image: dict[str, list[tuple[float, dict]]] = defaultdict(list)
        self.changed = asyncio.Condition()
        self.connection = None

    async def start(self) -> None:
        for _ in range(30):
            try:
                self.connection = await aio_pika.connect_robust(self.url)
                break
            except (ConnectionError, aio_pika.exceptions.AMQPConnectionError):
                await asyncio.sleep(2)
        else:
            raise RuntimeError("could not connect to RabbitMQ")
        channel = await self.connection.channel()
        await channel.set_qos(prefetch_count=10)
        events = await channel.declare_exchange("svitlyna.events", aio_pika.ExchangeType.TOPIC, durable=True)
        dlx = await channel.declare_exchange("svitlyna.dlx", aio_pika.ExchangeType.DIRECT, durable=True)
        queue = await channel.declare_queue(QUEUE, durable=True, arguments={"x-message-ttl": 600_000})
        await queue.bind(events, routing_key="image.processed")
        await queue.bind(dlx, routing_key="processing.image-events")
        await queue.consume(self.on_message)
        log.info("consuming %s (image.processed, dead letters of processing.image-events)", QUEUE)

    async def on_message(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        async with message.process():
            envelope = json.loads(message.body)
            headers = dict(message.headers or {})
            dead = "x-first-death-reason" in headers
            key = ("dead:" if dead else "") + envelope["event_id"]
            if key in self.seen:
                log.info("duplicate %s skipped", key)
                return
            self.seen[key] = None
            while len(self.seen) > 5000:
                self.seen.popitem(last=False)
            data = envelope["data"]
            record = {"outcome": "dead-lettered" if dead else "processed", "event_id": envelope["event_id"],
                      "event_type": envelope["type"], "image_id": data["image_id"],
                      "received_at": time.strftime("%H:%M:%S")}
            if dead:
                record["reason"] = str(headers.get("x-first-death-reason"))
            else:
                record |= {k: data[k] for k in ("width", "height", "rotation", "processed_by")}
            log.info("queue %s: %s", QUEUE, json.dumps(record))
            async with self.changed:
                self.by_image[data["image_id"]].append((time.time(), record))
                self.changed.notify_all()

    async def wait(self, image_id: str, since: float, timeout: float) -> dict | None:
        """First result for the image received after `since` (an earlier one may be already here)."""
        def first():
            return next((r for t, r in self.by_image.get(image_id, []) if t >= since), None)

        async with self.changed:
            try:
                return await asyncio.wait_for(self.changed.wait_for(first), timeout)
            except TimeoutError:
                return None

    async def stop(self) -> None:
        if self.connection:
            await self.connection.close()


results = Results(os.environ["RABBITMQ_URL"])


async def ask_producer(instruction: str) -> dict:
    """Finds the producer by its Agent Card and sends it the instruction over A2A."""
    async with httpx.AsyncClient(timeout=120) as http:
        card = await A2ACardResolver(httpx_client=http, base_url=PRODUCER_URL).get_agent_card()
        log.info("producer card: %r, skills %s, url %s", card.name, [s.id for s in card.skills],
                 card.supported_interfaces[0].url)
        client = await create_client(card, client_config=ClientConfig(streaming=False, httpx_client=http))
        request = SendMessageRequest(message=new_text_message(instruction, role=Role.ROLE_USER))
        task = None
        async for event in client.send_message(request):
            if event.HasField("task"):
                task = event.task
    parts = [p for a in task.artifacts for p in a.parts]
    data = next(iter(get_data_parts(parts)), {})
    return {"producer_task_id": task.id, "state": TaskState.Name(task.status.state),
            "reply": " ".join(get_text_parts(parts)), **data}


def task_tools(updater: TaskUpdater, state: dict) -> dict:
    async def delegate_to_producer(instruction: Instruction) -> dict:
        """Send an instruction to the producer agent over A2A (it uploads a sample or requests
        re-processing). Returns the producer's task state, the skill it used and the image_id."""
        state["since"] = time.time()
        await progress(updater, f"consumer: delegating to the producer agent: {instruction}")
        state["producer"] = await ask_producer(instruction)
        await progress(updater, f"consumer: producer task {state['producer']['state']}, "
                                f"image {state['producer'].get('image_id')}")
        return state["producer"]

    async def wait_for_processing_result(image_id: ImageId, timeout_seconds: Timeout = 60) -> dict:
        """Wait on this agent's own queue for the processing result of the image: outcome
        'processed' (size, instance) or 'dead-lettered' (processing failed), or 'timeout'."""
        await progress(updater, f"consumer: waiting for the result of {image_id} in {QUEUE}")
        record = await results.wait(image_id, state.get("since", 0.0), timeout_seconds)
        if record is None:
            record = {"outcome": "timeout", "image_id": image_id, "waited_seconds": timeout_seconds}
        elif record["outcome"] == "dead-lettered":
            image = await api.wait_final(image_id, timeout=15)  # the gallery compensates meanwhile
            record |= {"gallery_status": image["status"], "reject_reason": image["reject_reason"]}
        state["result"] = record
        return record

    tools = [make_tool(delegate_to_producer), make_tool(wait_for_processing_result, read_only=True)]
    return {t.name: t for t in tools} | {"get_image": build_tools(api, pathlib.Path("."))["get_image"]}


def final_state(state: dict, runner) -> str:
    result = state.get("result")
    if result:
        return "completed" if result["outcome"] == "processed" else "failed"
    producer = state.get("producer")
    if producer:
        return "rejected" if producer["state"] == "TASK_STATE_REJECTED" else "failed"
    if any(r.tool == "get_image" and r.outcome == "ok" for r in runner.records):
        return "completed"
    return "rejected"


CARD = agent_card(
    "Svitlyna consumer",
    "Reports how image processing ended. Delegates producing the event to the Svitlyna producer "
    "agent over A2A and waits for the result in its own RabbitMQ queue.",
    [
        skill("process_and_report", "Produce an image event and report the processing result",
              "Asks the producer agent to upload a sample or to re-process an image, then waits for "
              "image.processed or a dead letter and reports status, size and processing instance.",
              ["Завантаж зразок sunset.jpg в альбом Море і скажи, чим закінчилась обробка",
               "Зроби повторну обробку зображення <uuid>"]),
        skill("image_status", "Image status", "Reports the current state of an image by its id.",
              ["Який статус зображення <uuid>?"]),
    ],
)


class ConsumerExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        text = get_message_text(context.message)
        log.info("task %s received: %r", task.id, text)
        await progress(updater, "consumer: deciding what to do")

        state: dict = {}
        runner = task_runner(task_tools(updater, state), "a2a-consumer")
        agent = GeminiAgent(runner, LIMITS, SYSTEM_PROMPT, "a2a-consumer", echo=log.info)
        try:
            answer = await agent.ask(text)
        except QuotaExhausted as exc:
            await finish(updater, "failed", f"LLM quota: {exc}", {"error": "llm-quota"})
            return
        outcome = final_state(state, runner)
        data = {"producer": state.get("producer"), "result": state.get("result"),
                "llm_steps": len(answer.steps), "llm_tokens": answer.tokens_used}
        log.info("task %s %s: %s", task.id, outcome, json.dumps(data, ensure_ascii=False))
        await finish(updater, outcome, answer.text, data)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported")


@asynccontextmanager
async def lifespan(app):
    await results.start()
    yield
    await results.stop()


if __name__ == "__main__":
    serve(CARD, ConsumerExecutor(), lifespan)
