"""Pieces shared by the producer and consumer agents: Agent Card, A2A server, task helpers."""

import logging
import os

import uvicorn
from a2a.helpers import new_data_part, new_text_part
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from starlette.applications import Starlette
from svitlyna_ai import Limits, Policy, ToolRunner

PUBLIC_URL = os.environ.get("A2A_PUBLIC_URL", "http://localhost:9101")
PORT = int(os.environ.get("A2A_PORT", "9101"))
LIMITS = Limits()


def setup_logging(name: str) -> logging.Logger:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpx2", "a2a.client.card_resolver"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(name)


def agent_card(name: str, description: str, skills: list[AgentSkill]) -> AgentCard:
    return AgentCard(
        name=name,
        description=description,
        version="0.1.0",
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain", "application/json"],
        capabilities=AgentCapabilities(streaming=True),
        supported_interfaces=[AgentInterface(protocol_binding="JSONRPC", url=PUBLIC_URL,
                                             protocol_version="1.0")],
        skills=skills,
    )


def skill(id: str, name: str, description: str, examples: list[str]) -> AgentSkill:
    return AgentSkill(id=id, name=name, description=description, examples=examples,
                      tags=["svitlyna", "images"], input_modes=["text/plain"],
                      output_modes=["text/plain", "application/json"])


def task_runner(tools: dict, component: str) -> ToolRunner:
    # one runner per A2A task, so its journal is the trace of that task
    return ToolRunner(tools, LIMITS, Policy(protect=True), component)


async def progress(updater: TaskUpdater, text: str) -> None:
    await updater.start_work(updater.new_agent_message(parts=[new_text_part(text)]))


async def finish(updater: TaskUpdater, state: str, text: str, data: dict) -> None:
    """Result artifact (text and JSON) and the final state of the task."""
    await updater.add_artifact(parts=[new_text_part(text), new_data_part(data)], name="result")
    final = {"completed": updater.complete, "failed": updater.failed, "rejected": updater.reject}[state]
    await final(updater.new_agent_message(parts=[new_text_part(text)]))


def serve(card: AgentCard, executor: AgentExecutor, lifespan=None) -> None:
    handler = DefaultRequestHandler(agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=card)
    routes = create_agent_card_routes(card) + create_jsonrpc_routes(handler, "/")
    app = Starlette(routes=routes, lifespan=lifespan)
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="warning")
