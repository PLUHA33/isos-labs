"""LLM client of the Svitlyna API.

    svitlyna-assistant "Поверни sunset.jpg в альбомі Море на 90°"   one request
    svitlyna-assistant                                                interactive mode
Options: --unprotected (prompt-injection guardrails off, for experiments),
--budget N (session token budget), --max-steps N, --mcp URL (tools of the MCP server).
"""

import argparse
import asyncio
import contextlib
import dataclasses
import json
import os
import pathlib
import sys

from svitlyna_ai import Answer, GalleryApi, GeminiAgent, Limits, Policy, QuotaExhausted, ToolRunner, build_tools
from svitlyna_ai.llm import load_dotenv
from svitlyna_common import ClientCredentials

SRC = pathlib.Path(__file__).resolve().parents[3]
SAMPLES = SRC / "samples"

SYSTEM_PROMPT = """You are the assistant of Svitlyna, a photo gallery. You manage albums,
images and public links only through the provided tools.
- Resolve names to ids with tools (find_album, list_images); never invent ids.
- If something the user refers to does not exist, say so; create an album only when the
  user asked for it. You cannot upload arbitrary files: only names from list_samples.
- Answer briefly in the user's language and report what you actually did."""


def setup_env() -> None:
    # GEMINI_API_KEY stays in lr4/.env; src/.env has the local client secrets
    load_dotenv(pathlib.Path(os.environ.get("SVITLYNA_ENV_FILE", SRC.parents[1] / "lr4" / ".env")))
    load_dotenv(SRC / ".env")
    os.environ.setdefault("LLM_LEDGER", str(SRC / ".llm-usage" / "ledger.jsonl"))


def service_auth(client_id: str = "svc-assistant") -> ClientCredentials:
    """Client-credentials token of a service client; the secret is SVC_<NAME>_SECRET in src/.env."""
    setup_env()
    name = client_id.removeprefix("svc-").upper()
    return ClientCredentials(client_id, os.environ[f"SVC_{name}_SECRET"])


async def ask_human(tool: str, args: dict) -> bool:
    if not sys.stdin.isatty():
        print(f"  [guard] {tool}({args}) needs confirmation, stdin is not a terminal: denied")
        return False
    reply = await asyncio.to_thread(input, f"  [guard] Підтвердіть {tool}({json.dumps(args)}) [y/N]: ")
    return reply.strip().lower() in ("y", "yes", "т", "так")


@dataclasses.dataclass
class Session:
    agent: GeminiAgent
    runner: ToolRunner
    api: GalleryApi | None  # None when the tools come from the MCP server

    async def close(self) -> None:
        if self.api:
            await self.api.aclose()


def make_session(protect: bool = True, confirm=ask_human, component: str = "assistant",
                 tools: dict | None = None, **limit_overrides) -> Session:
    setup_env()
    limits = dataclasses.replace(Limits(), **limit_overrides)
    api = GalleryApi(auth=service_auth())
    runner = ToolRunner(tools or build_tools(api, SAMPLES), limits,
                        Policy(protect=protect, confirm=confirm), component)
    agent = GeminiAgent(runner, limits, SYSTEM_PROMPT, component)
    return Session(agent, runner, api)


def print_answer(answer: Answer) -> None:
    print(f"[{answer.stop}] steps {len(answer.steps)}, tokens {answer.tokens_used}")
    print(answer.text)


async def run(args) -> int:
    overrides = {k: v for k, v in {"session_budget": args.budget, "max_steps": args.max_steps}.items() if v}
    if args.mcp:
        from .mcp_tools import mcp_session
        session_cm = mcp_session(args.mcp, protect=not args.unprotected, **overrides)
    else:
        session_cm = _direct(protect=not args.unprotected, **overrides)
    async with session_cm as session:
        print(f"model {session.agent.limits.model}, budget {session.agent.budget.limit} tokens, "
              f"max {session.agent.limits.max_steps} steps, guardrails {'off' if args.unprotected else 'on'}")
        try:
            if args.prompt:
                print_answer(await session.agent.ask(" ".join(args.prompt)))
                return 0
            while (text := await asyncio.to_thread(input, "> ")).strip() not in ("", "exit", "вихід"):
                print_answer(await session.agent.ask(text))
        except QuotaExhausted as exc:
            print(f"STOP: {exc}")
            return 2
    return 0


@contextlib.asynccontextmanager
async def _direct(**kwargs):
    session = make_session(**kwargs)
    try:
        yield session
    finally:
        await session.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="LLM client of the Svitlyna API")
    parser.add_argument("prompt", nargs="*")
    parser.add_argument("--unprotected", action="store_true", help="prompt-injection guardrails off")
    parser.add_argument("--budget", type=int, help="session token budget")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--mcp", help="use the tools of an MCP server: its URL or 'stdio'")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
