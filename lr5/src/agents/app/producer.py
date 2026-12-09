"""A2A producer agent: the message-producing side of gallery-service as an AI agent.

Gemini reads the request and picks a skill by function calling; the event itself
is produced by gallery-service through its transactional outbox, as in the
normal upload path.
"""

import os
import pathlib

from a2a.helpers import get_message_text, new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.tasks import TaskUpdater
from svitlyna_ai import GalleryApi, GeminiAgent, QuotaExhausted, build_tools
from svitlyna_common import ClientCredentials
from svitlyna_ai.tools import AlbumTitle, ImageId, SampleName, make_tool

from .common import LIMITS, agent_card, finish, progress, serve, setup_logging, skill, task_runner

log = setup_logging("a2a-producer")
SAMPLES = pathlib.Path(os.environ.get("SAMPLES_DIR", "/samples"))
api = GalleryApi(auth=ClientCredentials.from_env())  # svc-agents: gallery:read gallery:write

SYSTEM_PROMPT = """You are the producer agent of the Svitlyna photo gallery. You produce domain
events by calling exactly one skill tool:
- publish_image_uploaded: upload a sample file into an album (event image.uploaded);
- publish_image_updated: ask to rebuild the thumbnail of an existing image (event image.updated).
Use list_samples if the file name is unclear. If the request matches no skill, call no tool
and explain briefly what you can do. Reply in one or two sentences in the request's language."""


async def publish_image_uploaded(file_name: SampleName, album_title: AlbumTitle) -> dict:
    """Skill "image.uploaded": upload a sample file into the album with this title (created if
    missing). The gallery stores the image and publishes image.uploaded through its outbox."""
    path = SAMPLES / file_name
    if not path.is_file():
        return {"error": f"no sample {file_name!r}", "available": sorted(p.name for p in SAMPLES.iterdir())}
    wanted = album_title.strip().casefold()
    album = next((a for a in await api.list_albums() if a["title"].strip().casefold() == wanted), None)
    album = album or await api.create_album(album_title)
    image = await api.upload(album["id"], path)
    return {"event": "image.uploaded", "image_id": image["id"], "album_id": album["id"],
            "file_name": image["file_name"], "status": image["status"]}


async def publish_image_updated(image_id: ImageId) -> dict:
    """Skill "image.updated": request a new thumbnail for a READY image; the gallery publishes
    image.updated (changed: reprocess) through its outbox."""
    image = await api.reprocess(image_id)
    return {"event": "image.updated", "image_id": image["id"], "file_name": image["file_name"],
            "status": image["status"]}


SKILL_TOOLS = {t.name: t for t in [make_tool(publish_image_uploaded), make_tool(publish_image_updated),
                                   build_tools(api, SAMPLES)["list_samples"]]}

CARD = agent_card(
    "Svitlyna producer",
    "Produces image events of the Svitlyna gallery (image.uploaded, image.updated) through "
    "gallery-service and its transactional outbox. Accepts free-text requests.",
    [
        skill("publish_image_uploaded", "Publish image.uploaded",
              "Uploads a file from the allowed sample directory into an album; the gallery emits "
              "image.uploaded. Returns image_id.",
              ["Завантаж зразок sunset.jpg в альбом Море", "Upload harbor.jpg to album Port"]),
        skill("publish_image_updated", "Publish image.updated",
              "Requests re-processing (a new thumbnail) of an existing READY image; the gallery "
              "emits image.updated. Returns image_id.",
              ["Перероби мініатюру зображення 6f1c...", "Reprocess image <uuid>"]),
    ],
)


class ProducerExecutor(AgentExecutor):
    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        text = get_message_text(context.message)
        log.info("task %s received: %r", task.id, text)
        await progress(updater, "producer: choosing a skill")

        runner = task_runner(SKILL_TOOLS, "a2a-producer")
        agent = GeminiAgent(runner, LIMITS, SYSTEM_PROMPT, "a2a-producer", echo=log.info)
        try:
            answer = await agent.ask(text)
        except QuotaExhausted as exc:
            await finish(updater, "failed", f"LLM quota: {exc}", {"error": "llm-quota"})
            return

        calls = [r for r in runner.records if r.tool.startswith("publish_")]
        done = [r for r in calls if r.outcome == "ok" and "error" not in r.result.get("data", {"error": 1})]
        stats = {"llm_steps": len(answer.steps), "llm_tokens": answer.tokens_used}
        if done:
            state, data = "completed", {"skill": done[-1].tool, **done[-1].result["data"]}
        elif calls:
            state, data = "failed", {"skill": calls[-1].tool, "error": calls[-1].result}
        else:
            state, data = "rejected", {"skill": None, "reason": "the request matches no skill"}
        log.info("task %s %s: %s", task.id, state, data)
        await finish(updater, state, answer.text, data | stats)

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported")


if __name__ == "__main__":
    serve(CARD, ProducerExecutor())
