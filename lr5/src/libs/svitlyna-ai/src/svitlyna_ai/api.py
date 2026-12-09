"""Async REST client of the Svitlyna API behind the gateway (the same API the web page uses).

`auth` adds the bearer token, e.g. svitlyna_common.ClientCredentials of a service client.
"""

import asyncio
import mimetypes
import os
import pathlib
import time

import httpx

DEFAULT_URL = os.environ.get("SVITLYNA_API_URL", "http://localhost:8080")
FINAL_STATUSES = ("READY", "REJECTED")


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


class GalleryApi:
    def __init__(self, auth: httpx.Auth | None = None, base_url: str = DEFAULT_URL, timeout: float = 15.0):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout, auth=auth)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kwargs) -> dict | list | None:
        r = await self._http.request(method, path, **kwargs)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiError(r.status_code, str(detail)[:300])
        return r.json() if r.content else None

    # --- albums ---------------------------------------------------------------

    async def list_albums(self) -> list[dict]:
        return await self._call("GET", "/api/gallery/albums")

    async def create_album(self, title: str) -> dict:
        return await self._call("POST", "/api/gallery/albums", json={"title": title})

    async def list_images(self, album_id: str) -> list[dict]:
        return await self._call("GET", f"/api/gallery/albums/{album_id}/images")

    # --- images ---------------------------------------------------------------

    async def get_image(self, image_id: str) -> dict:
        return await self._call("GET", f"/api/gallery/images/{image_id}")

    async def get_saga(self, image_id: str) -> dict:
        return await self._call("GET", f"/api/gallery/images/{image_id}/saga")

    async def set_rotation(self, image_id: str, rotation: int) -> dict:
        return await self._call("PATCH", f"/api/gallery/images/{image_id}", json={"rotation": rotation})

    async def rename(self, image_id: str, file_name: str) -> dict:
        return await self._call("PATCH", f"/api/gallery/images/{image_id}", json={"file_name": file_name})

    async def reprocess(self, image_id: str) -> dict:
        return await self._call("POST", f"/api/gallery/images/{image_id}/reprocess")

    async def delete_image(self, image_id: str) -> None:
        await self._call("DELETE", f"/api/gallery/images/{image_id}")

    async def upload(self, album_id: str, path: pathlib.Path) -> dict:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        files = {"file": (path.name, path.read_bytes(), content_type)}
        return await self._call("POST", f"/api/gallery/albums/{album_id}/images", files=files)

    async def wait_final(self, image_id: str, timeout: float = 20.0) -> dict:
        """Polls the image until READY or REJECTED (or the timeout, then the last state)."""
        deadline = time.monotonic() + timeout
        while True:
            image = await self.get_image(image_id)
            if image["status"] in FINAL_STATUSES or time.monotonic() > deadline:
                return image
            await asyncio.sleep(0.5)

    async def quota(self) -> dict:
        return await self._call("GET", "/api/gallery/quota")

    # --- sharing --------------------------------------------------------------

    async def create_link(self, image_id: str, ttl_hours: int) -> dict:
        return await self._call("POST", "/api/sharing/links",
                                json={"image_id": image_id, "ttl_hours": ttl_hours})

    async def list_links(self, image_id: str) -> list[dict]:
        return await self._call("GET", "/api/sharing/links", params={"image_id": image_id})
