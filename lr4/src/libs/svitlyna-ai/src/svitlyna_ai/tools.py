"""Tools over the REST client. One definition serves Gemini function calling,
the MCP server and the A2A producer: the signature gives the JSON schema and the
pydantic validation, the docstring is the description for the model."""

import inspect
import os
import pathlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, create_model

from .api import GalleryApi

UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
PUBLIC_URL = os.environ.get("SVITLYNA_PUBLIC_URL", "http://localhost:8080")

AlbumId = Annotated[str, Field(pattern=UUID_PATTERN, description="Album UUID from list_albums or find_album")]
ImageId = Annotated[str, Field(pattern=UUID_PATTERN, description="Image UUID from list_images or get_image")]
AlbumTitle = Annotated[str, Field(min_length=1, max_length=100, description="Album title, 1-100 characters")]
SampleName = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,40}\.(jpg|jpeg|png|webp)$",
                                  description="File name from list_samples, e.g. sunset.jpg")]
Degrees = Annotated[Literal["90", "180", "270"],
                    Field(description="Clockwise rotation added to the current one: 90, 180 or 270")]
TtlHours = Annotated[int, Field(ge=1, le=168, description="Link lifetime in hours, 1-168")]


@dataclass
class Tool:
    fn: Callable[..., Awaitable[Any]]
    read_only: bool
    destructive: bool
    model: type[BaseModel]

    @property
    def name(self) -> str:
        return self.fn.__name__

    @property
    def description(self) -> str:
        return inspect.cleandoc(self.fn.__doc__ or "")

    def schema(self) -> dict:
        schema = self.model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        return schema

    def validate(self, args: dict) -> dict:
        return self.model.model_validate(args).model_dump()


def make_tool(fn, read_only: bool = False, destructive: bool = False) -> Tool:
    fields = {
        name: (p.annotation, ... if p.default is inspect.Parameter.empty else p.default)
        for name, p in inspect.signature(fn).parameters.items()
    }
    model = create_model(f"{fn.__name__}_args", __config__=ConfigDict(extra="forbid"), **fields)
    return Tool(fn, read_only, destructive, model)


def album_out(a: dict) -> dict:
    return {"id": a["id"], "title": a["title"]}


def image_out(i: dict) -> dict:
    keys = ["id", "file_name", "status", "rotation", "width", "height"]
    out = {k: i[k] for k in keys}
    if i.get("reject_reason"):
        out["reject_reason"] = i["reject_reason"]
    return out


def build_tools(api: GalleryApi, samples: pathlib.Path, wait_for_processing: bool = True) -> dict[str, Tool]:
    """All tools; callers pick the subset they expose."""

    async def list_albums() -> list[dict]:
        """List all albums (id and title). Use it to find an album when its title is not exact."""
        return [album_out(a) for a in await api.list_albums()]

    async def find_album(title: AlbumTitle) -> dict:
        """Find albums whose title equals `title` (case-insensitive). Returns {"matches": [...]};
        an empty list means there is no such album."""
        wanted = title.strip().casefold()
        return {"matches": [album_out(a) for a in await api.list_albums()
                            if a["title"].strip().casefold() == wanted]}

    async def create_album(title: AlbumTitle) -> dict:
        """Create a new empty album and return its id. Call find_album first to avoid duplicates."""
        return album_out(await api.create_album(title))

    async def list_images(album_id: AlbumId) -> list[dict]:
        """List images of an album: id, file name, status (PENDING, READY, REJECTED), rotation, size."""
        return [image_out(i) for i in await api.list_images(album_id)]

    async def get_image(image_id: ImageId) -> dict:
        """Current state of one image, including the reason if it was REJECTED."""
        return image_out(await api.get_image(image_id))

    async def get_upload_saga(image_id: ImageId) -> dict:
        """State of the upload saga of an image (STARTED, COMPLETED, COMPENSATED...) and its steps."""
        saga = await api.get_saga(image_id)
        return {"state": saga["state"], "reason": saga["reason"],
                "steps": [f"{s['at'][11:19]} {s['state']}: {s['detail']}" for s in saga["log"]]}

    async def get_quota() -> dict:
        """Storage quota of the user: limit and used bytes."""
        q = await api.quota()
        return {"limit_bytes": q["limit_bytes"], "used_bytes": q["used_bytes"]}

    async def rotate_image(image_id: ImageId, degrees: Degrees) -> dict:
        """Rotate an image clockwise by 90, 180 or 270 degrees relative to its current rotation.
        The thumbnail is rebuilt; the call waits until the image is READY again and returns it."""
        image = await api.get_image(image_id)
        await api.set_rotation(image_id, (image["rotation"] + int(degrees)) % 360)
        return image_out(await api.wait_final(image_id))

    async def create_share_link(image_id: ImageId, ttl_hours: TtlHours = 24) -> dict:
        """Create a public link to a READY image, valid for ttl_hours. Returns the full URL."""
        link = await api.create_link(image_id, ttl_hours)
        return {"url": PUBLIC_URL + link["url"], "expires_at": link["expires_at"]}

    async def list_samples() -> list[str]:
        """File names in the allowed directory of sample images that upload_sample can upload."""
        return sorted(p.name for p in samples.iterdir() if p.is_file())

    async def upload_sample(album_id: AlbumId, file_name: SampleName) -> dict:
        """Upload a file from the allowed directory of sample images into an album
        (event image.uploaded). Only names returned by list_samples are accepted."""
        path = samples / file_name
        if not path.is_file():
            return {"error": f"no sample {file_name!r}; available: {await list_samples()}"}
        image = await api.upload(album_id, path)
        if wait_for_processing:
            image = await api.wait_final(image["id"])
        return image_out(image)

    async def reprocess_image(image_id: ImageId) -> dict:
        """Ask processing to rebuild the thumbnail of a READY image (event image.updated)."""
        return image_out(await api.reprocess(image_id))

    async def delete_image(image_id: ImageId) -> dict:
        """Delete an image, its files and public links. Irreversible."""
        image = image_out(await api.get_image(image_id))
        await api.delete_image(image_id)
        return {"deleted": image}

    read_only = [list_albums, find_album, list_images, get_image, get_upload_saga, get_quota, list_samples]
    changing = [create_album, rotate_image, create_share_link, upload_sample, reprocess_image]
    tools = [make_tool(f, read_only=True) for f in read_only]
    tools += [make_tool(f) for f in changing]
    tools.append(make_tool(delete_image, destructive=True))
    return {t.name: t for t in tools}
