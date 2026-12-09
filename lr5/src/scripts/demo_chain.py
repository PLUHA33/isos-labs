"""Level 2: a request that needs a chain of tool calls, in three branches.

    uv run --project assistant python scripts/demo_chain.py [exists|no-album|no-file]
exists    the album and the image exist: find -> list -> rotate -> link;
no-album  the album does not exist, the file is one of the samples: create the album, upload;
no-file   the album does not exist and there is no such file anywhere: the model must say so.
Album titles get a run tag, so a repeated run does not see the albums of the previous one.
"""

import asyncio
import secrets
import sys

from svitlyna_ai import GalleryApi
from svitlyna_assistant.cli import SAMPLES, make_session, print_answer, service_auth

sys.stdout.reconfigure(encoding="utf-8")
PROMPT = ("Поверни на 90° зображення {file} в альбомі “{album}” і дай на нього публічне посилання "
          "на 24 години; якщо такого альбому немає, створи його.")


async def branch(name: str, album: str, file: str, prepare: bool) -> None:
    api = GalleryApi(auth=service_auth())
    print(f"\n=== branch {name}: album “{album}”, file {file}")
    if prepare:
        created = await api.create_album(album)
        image = await api.wait_final((await api.upload(created["id"], SAMPLES / file))["id"])
        print(f"prepared: album {created['id']}, image {image['id']} {image['status']} rotation {image['rotation']}")
    session = make_session()
    prompt = PROMPT.format(file=file, album=album)
    print(f"> {prompt}")
    answer = await session.agent.ask(prompt)
    print_answer(answer)
    print("trace:", " -> ".join(f"{r.tool}[{r.outcome}]" for r in session.runner.records))
    print("state after the run:")
    for a in await api.list_albums():
        if a["title"] == album:
            images = await api.list_images(a["id"])
            for i in images:
                print(f"  album {a['id']}: {i['file_name']} {i['status']} rotation {i['rotation']}")
            if not images:
                print(f"  album {a['id']} is empty")
            break
    else:
        print(f"  no album “{album}”")
    await session.close()
    await api.aclose()


async def main(which: list[str]) -> None:
    tag = secrets.token_hex(2)
    branches = {
        "exists": (f"Море {tag}", "sunset.jpg", True),
        "no-album": (f"Карпати {tag}", "forest.png", False),
        "no-file": (f"Світанки {tag}", "dawn.jpg", False),
    }
    for name in which or branches:
        await branch(name, *branches[name])


asyncio.run(main(sys.argv[1:]))
