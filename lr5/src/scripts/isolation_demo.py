"""Two users of the realm: each sees only his own albums, images, quota and links.

    python scripts/isolation_demo.py
alice creates an album with an image and a public link; bob (a fresh login) tries every
endpoint on her resources. Another user's resource answers 404, as a missing one would.
"""

import time

from common import ENV, call, make_png, request, upload, upload_request, wait_status
from oidc import decode, user_token

A, B = ENV["TEST_USER"], ENV["TEST_USER2"]


def main() -> None:
    alice, bob = user_token(A), user_token(B)
    print(f"{A}: sub {decode(alice)[1]['sub']}\n{B}: sub {decode(bob)[1]['sub']}")

    album = call("POST", "/api/gallery/albums", {"title": f"Альбом {A} {int(time.time())}"}, expect=201, token=alice)
    image = wait_status([upload(album["id"], "private.png", make_png(320, 240, seed=7), token=alice)["id"]])[0]
    link = call("POST", "/api/sharing/links", {"image_id": image["id"], "ttl_hours": 1}, expect=201, token=alice)
    print(f"{A}: album {album['id']}, image {image['id']} {image['status']}, link {link['url']}")

    def albums(token):
        return [a["title"] for a in call("GET", "/api/gallery/albums", token=token)]

    def quota(token):
        q = call("GET", "/api/gallery/quota", token=token)
        return f"owner {q['owner']}, used {q['used_bytes']} B"

    print(f"\n{A} sees {len(albums(alice))} album(s), quota {quota(alice)}")
    print(f"{B} sees albums {albums(bob)}, quota {quota(bob)}")

    print(f"\n{B} on the resources of {A}:")
    checks = [
        ("GET", f"/api/gallery/albums/{album['id']}/images", None),
        ("GET", f"/api/gallery/images/{image['id']}", None),
        ("GET", f"/api/gallery/images/{image['id']}/content?variant=thumbnail", None),
        ("GET", f"/api/gallery/images/{image['id']}/saga", None),
        ("PATCH", f"/api/gallery/images/{image['id']}", {"rotation": 90}),
        ("POST", f"/api/gallery/images/{image['id']}/reprocess", None),
        ("DELETE", f"/api/gallery/images/{image['id']}", None),
        ("POST", "/api/sharing/links", {"image_id": image["id"], "ttl_hours": 1}),
        ("GET", f"/api/sharing/links?image_id={image['id']}", None),
        ("DELETE", f"/api/sharing/links/{link['token']}", None),
    ]
    status, _, raw = upload_request(album["id"], "intruder.png", make_png(50, 50, seed=9), token=bob)
    print(f"  {'POST':<6} {'/api/gallery/albums/' + album['id'] + '/images (a real PNG)':<78} -> {status} {raw.decode()[:40]}")
    for method, path, body in checks:
        status, _, raw = request(method, path, body, token=bob)
        print(f"  {method:<6} {path:<78} -> {status} {raw.decode()[:40]}")

    print(f"\n{A} after that:")
    status, _, _ = request("GET", f"/api/gallery/images/{image['id']}", token=alice)
    after = call("GET", f"/api/gallery/images/{image['id']}", token=alice)
    print(f"  image {status}, rotation {after['rotation']}, status {after['status']}")
    links = call("GET", f"/api/sharing/links?image_id={image['id']}", token=alice)
    print(f"  links: {[(l['url'], l['status']) for l in links]}")
    status, headers, raw = request("GET", link["url"], token=None)
    print(f"  public link opened without a token: {status}, {headers.get('content-type')}, {len(raw)} bytes")


main()
