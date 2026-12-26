"""Archive the images and music of the Rhodes Island communication channel posts.

The files are public, but only the post list names them and that needs a logged-in
game account, so Weedy exports the list as ``communication_channel.json``. Set
``COMMUNICATION_CHANNEL_SNAPSHOT`` to read a local file instead. An unpublished
Weedy snapshot (HTTP 404) skips the task and keeps the previous archive.

The channel is a web page that updates independently of the game, so the task does
not depend on bundle changes. To refresh only the channel, omit the previous version::

    uv run torappu run <CLIENT_VERSION> <RES_VERSION> -i CommunicationChannel

Every image and song the list links to is downloaded once per URL. The CDN does not
scale on request: each upload comes with a fixed set of pre-rendered files named
``<upload>-<size>``. The sizes in use are archived (covers w800, post images h1440,
avatars w96, emoji w128) together with the original upload. Originals of most post
images are not public (HTTP 403), for those h1440 is the largest file there is.
Music is checked against the SHA-256 in its file name.

``index.json`` is replaced atomically after everything succeeded. Its links point to
the size in use, and ``media`` maps each official URL to all of its archived files.

What disappears from the official feed moves to ``history``, which has its own
``posts``, ``categories`` and ``emojis``. The widget only shows the current ones.
Posts carry no date, so ``after`` names the post that preceded a removed one. Edited
posts are overwritten.

The official CDN rejects pages of other sites, so the PRTS widget has to read this
archive (``source=torappu``): serve the output directory at
``/assets/communication_channel/``. The UI assets and background music of the channel
page live in the prts-widgets repository.
"""

import hashlib
import io
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import anyio
import httpx2
from PIL import Image

from torappu.config import Config
from torappu.core.client import Client
from torappu.core.tasks.base import SkipTask, task
from torappu.core.tasks.params import OutputDir
from torappu.core.utils.concurrency import amap
from torappu.core.utils.fs import replace_file
from torappu.log import logger

_UPLOAD = re.compile(
    r"/(post-image|text-cover|images|text-covers|avatars|character-avatar|"
    r"emojis|emoji)/v1/[^/]+(?<!-[wh]\d{2})(?<!-[wh]\d{3})(?<!-[wh]\d{4})"
    r"\.(png|jpe?g|webp|gif)$",
    re.I,
)


def _renditions(url: str, *, cover: bool = False) -> dict[str, str]:
    """Map each size to archive to its URL, the one in use first."""
    parsed = httpx2.URL(url)
    match = _UPLOAD.search(parsed.path)
    if parsed.host != "web.hycdn.cn" or parsed.query or parsed.fragment or not match:
        return {"original": url}
    kind = match[1].lower()
    if "avatar" in kind:
        sizes = ["w96"]
    elif "emoji" in kind:
        sizes = ["w128"]
    else:
        sizes = ["w800", "h1440"] if cover else ["h1440"]
    stem = url.rsplit(".", 1)[0]
    suffix = "jpg" if match[2].lower() in ("jpg", "jpeg") else "png"
    return {size: f"{stem}-{size}.{suffix}" for size in sizes} | {"original": url}


_SUFFIXES = {".webp", ".png", ".jpg", ".jpeg", ".gif", ".mp3"}


def _links(node: Any) -> Iterator[tuple[Any, Any, str]]:
    """Yield ``(container, key, url)`` for every media link anywhere below ``node``."""
    for key, value in list(node.items() if isinstance(node, dict) else enumerate(node)):
        if isinstance(value, dict | list):
            yield from _links(value)
        elif isinstance(value, str) and re.fullmatch(r"https://\S+", value):
            if Path(httpx2.URL(value).path).suffix.lower() in _SUFFIXES:
                yield node, key, value
            elif "hycdn.cn/" in value:
                logger.warning(f"Channel link not archived ({key}): {value}")


_DIGEST = re.compile(r"[a-f0-9]{64}")


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _destination(url: str) -> str:
    parsed = httpx2.URL(url)
    if not parsed.host.endswith((".hycdn.cn", ".hg-cdn.com", ".hypergryph.com")):
        raise ValueError(f"Unexpected channel media host: {parsed.host}")
    path = Path(parsed.path)
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        # Uploads are named after their own SHA-256, which _verify checks.
        name = path.stem if _DIGEST.fullmatch(path.stem) else _sha256(url.encode())
        return f"audio/{name}.mp3"
    return f"images/{_sha256(url.encode())}{suffix}"


def _verify(url: str, content: bytes) -> None:
    path = Path(httpx2.URL(url).path)
    if path.suffix.lower() != ".mp3":
        with Image.open(io.BytesIO(content)) as im:
            im.verify()
    elif _DIGEST.fullmatch(path.stem) and _sha256(content) != path.stem:
        raise ValueError(f"Channel audio digest mismatch: {path.name}")


def _history(previous: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Collect what earlier runs archived but the feed no longer has."""
    old = previous.get("history", {"posts": [], "categories": [], "emojis": {}})
    before = [None, *(post["id"] for post in previous["posts"])]
    removed = [
        post | {"after": after}
        for post, after in zip(previous["posts"], before, strict=False)
    ]
    posts = {post["id"] for post in data["posts"]}
    categories = {category["id"] for category in data["categories"]}
    gone = {
        category["id"]: category
        for category in [*old["categories"], *previous["categories"]]
        if category["id"] not in categories
    }
    return {
        "posts": [p for p in [*removed, *old["posts"]] if p["id"] not in posts],
        "categories": list(gone.values()),
        "emojis": {
            code: path
            for code, path in {**old["emojis"], **previous["emojis"]}.items()
            if code not in data["emojis"]
        },
    }


async def mirror(
    data: dict[str, Any],
    output: Path,
    client: httpx2.AsyncClient,
    concurrency: int,
) -> int:
    """Download the media of every post, then publish the feed as index.json."""
    if (
        data.get("version") != 1
        or not isinstance(data.get("categories"), list)
        or not isinstance(data.get("emojis"), dict)
        or not isinstance(data.get("posts"), list)
    ):
        raise ValueError("Expected a WeedySecret communication_channel.json v1")
    if not data["posts"]:
        raise ValueError("The channel feed is empty, keeping the previous archive")
    links = [
        (node, key, url, _renditions(url, cover=key in ("coverUrl", "backgroundUrl")))
        for node, key, url in [*_links(data["emojis"]), *_links(data["posts"])]
    ]
    files = {url: _destination(url) for *_, sizes in links for url in sizes.values()}
    # Some originals are not public. Anything else that is missing is an error.
    optional = {sizes["original"] for *_, sizes in links if len(sizes) > 1}
    for directory in ("images", "audio"):
        (output / directory).mkdir(parents=True, exist_ok=True)
    limit = anyio.Semaphore(concurrency)

    async def fetch(url: str) -> None:
        path = output / files[url]
        if path.is_file():
            return
        try:
            async with limit:
                response = await client.get(url, follow_redirects=False)
            response.raise_for_status()
        except httpx2.HTTPStatusError as error:
            if url in optional and error.response.status_code == 403:
                return
            raise
        _verify(url, response.content)
        replace_file(path, response.content)

    await amap(fetch, files)
    saved = {url: path for url, path in files.items() if (output / path).is_file()}
    media: dict[str, dict[str, str]] = {}
    for node, key, url, sizes in links:
        node[key] = saved[next(iter(sizes.values()))]
        media.setdefault(url, {}).update(
            {size: saved[file] for size, file in sizes.items() if file in saved}
        )
    index = output / "index.json"
    if index.is_file():
        previous = json.loads(index.read_bytes())
        data["history"] = _history(previous, data)
        media = previous.get("media", {}) | media
    data["media"] = media
    replace_file(index, json.dumps(data, ensure_ascii=False).encode())
    logger.info(
        f"CommunicationChannel: {len(data['posts'])} posts, {len(saved)} files, "
        f"{len(files) - len(saved)} originals not public"
    )
    return len(saved)


_FEED = "https://weedy.prts.wiki/communication_channel.json"


@task("CommunicationChannel", priority=3, raw_subdir="communication_channel")
async def communication_channel(
    client: Client, config: Config, output_dir: OutputDir
) -> None:
    # WebView releases are independent of the Unity bundle diff.
    http = client.http_client
    if config.communication_channel_snapshot is not None:
        snapshot = config.communication_channel_snapshot.expanduser()
        data = json.loads(snapshot.read_bytes())
    else:
        response = await http.get(_FEED, follow_redirects=False)
        if response.status_code == 404:
            raise SkipTask("Weedy snapshot not published, keeping previous feed")
        response.raise_for_status()
        data = response.json()
    await mirror(data, output_dir, http, config.max_concurrent_downloads)
