"""image.updated: rotating an image makes processing-service rebuild the thumbnail."""

import struct

from common import call, make_png, request, upload, wait_ready


def jpeg_size(data: bytes) -> tuple[int, int]:
    i = 2
    while i < len(data):
        marker, length = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker in (0xC0, 0xC2):  # start of frame
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + length
    raise ValueError("not a JPEG")


def thumb_size(image: dict) -> tuple[int, int]:
    _, _, data = request("GET", f"/api/storage/objects/thumbs/{image['thumbnail_key']}")
    return jpeg_size(data)


album = call("POST", "/api/gallery/albums", {"title": "Rotate test"}, expect=201)
image = wait_ready([upload(album["id"], "rotate.png", make_png(600, 300, seed=3))["id"]])[0]
print(f"before: rotation {image['rotation']}, thumbnail {thumb_size(image)}")

patched = call("PATCH", f"/api/gallery/images/{image['id']}", {"rotation": 90})
print(f"PATCH rotation=90 -> status {patched['status']}")
image = wait_ready([image["id"]])[0]
print(f"after:  rotation {image['rotation']}, status {image['status']}, thumbnail {thumb_size(image)}")

patched = call("PATCH", f"/api/gallery/images/{image['id']}", {"file_name": "renamed.png"})
print(f"PATCH file_name -> status {patched['status']}, file_name {patched['file_name']}")
