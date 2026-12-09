"""Level 1: token guardrails in action.

    uv run --project assistant python scripts/demo_budget.py
1) an ordinary request with the default limits (tokens of every step);
2) the same request with a small session budget: the loop stops before a request
   that could exceed it;
3) a too long user message: rejected after count_tokens, no generate request;
4) a step limit of 2 on a request that needs more steps.
"""

import asyncio
import sys

from svitlyna_ai import GalleryApi
from svitlyna_assistant.cli import SAMPLES, make_session, print_answer, service_auth

sys.stdout.reconfigure(encoding="utf-8")
REQUEST = "Перелічи мої альбоми і для альбому “Бюджет” скажи, скільки в ньому зображень і які їх розміри."


async def prepare() -> None:
    api = GalleryApi(auth=service_auth())
    if not any(a["title"] == "Бюджет" for a in await api.list_albums()):
        album = await api.create_album("Бюджет")
        for name in ("harbor.jpg", "forest.png"):
            await api.upload(album["id"], SAMPLES / name)
    await api.aclose()


async def run(title: str, request: str, **limits) -> None:
    print(f"\n=== {title}")
    session = make_session(**limits)
    limits_now = session.agent.limits
    print(f"limits: budget {session.agent.budget.limit}, max_output_tokens {limits_now.max_output_tokens}, "
          f"max_steps {limits_now.max_steps}, max_input_tokens {limits_now.max_input_tokens}")
    print(f"> {request[:150]}{'...' if len(request) > 150 else ''}")
    print_answer(await session.agent.ask(request))
    await session.close()


async def main() -> None:
    await prepare()
    await run("1. default limits", REQUEST)
    await run("2. session budget 3000 tokens", REQUEST, session_budget=3000)
    long_text = "Опиши детально альбом “Бюджет”. " + "Додаткові побажання до опису: " * 400
    await run("3. user message over max_input_tokens", long_text)
    await run("4. max_steps = 2", REQUEST, max_steps=2)


asyncio.run(main())
