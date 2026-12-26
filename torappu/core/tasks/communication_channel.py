"""Archive the images and music of the Rhodes Island communication channel posts.

The files are public, but only the post list names them and that needs a logged-in
game account, so Weedy exports the list as ``communication_channel.json``. Set
``COMMUNICATION_CHANNEL_SNAPSHOT`` to read a local file instead. An unpublished
Weedy snapshot (HTTP 404) skips the task and keeps the previous archive.

The channel is a web page that updates independently of the game, so the task does
not depend on bundle changes. To refresh only the channel, omit the previous version::

    uv run torappu run <CLIENT_VERSION> <RES_VERSION> -i CommunicationChannel

Every image and song the list links to is downloaded once per URL, in the sizes the
page itself uses: covers w800, post images h1440, avatars w96, emoji w128. Music is
checked against the SHA-256 in its file name. ``index.json`` is replaced atomically
after everything succeeded, with the links rewritten to ``images/`` and ``audio/``.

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


def _variant(url: str, size: str) -> str:
    """Use WebView's published image sizes, not the restricted import originals."""
    parsed = httpx2.URL(url)
    if parsed.host != "web.hycdn.cn" or parsed.query or parsed.fragment:
        return url
    match = re.search(
        r"/(post-image|text-cover|images|text-covers|avatars|character-avatar|"
        r"emojis|emoji)/v1/([^/]+)\.(png|jpe?g|webp|gif)$",
        parsed.path,
        re.I,
    )
    if not match or re.search(r"-[wh]\d+$", match[2]):
        return url
    suffix = "jpg" if match[3].lower() in ("jpg", "jpeg") else "png"
    return f"{url.rsplit('.', 1)[0]}-{size}.{suffix}"


_SIZES = {"avatar": "w96", "coverUrl": "w800", "backgroundUrl": "w800"}
_IMAGES = {".webp", ".png", ".jpg", ".jpeg", ".gif"}


def _media(node: Any, size: str | None = None) -> Iterator[tuple[Any, Any, str]]:
    """Yield ``(container, key, url)`` for every media link anywhere below ``node``."""
    for key, value in list(node.items() if isinstance(node, dict) else enumerate(node)):
        if isinstance(value, dict | list):
            yield from _media(value, size)
        elif isinstance(value, str) and re.fullmatch(r"https://\S+", value):
            if Path(httpx2.URL(value).path).suffix.lower() in {*_IMAGES, ".mp3"}:
                yield node, key, _variant(value, size or _SIZES.get(key, "h1440"))
            elif "hycdn.cn/" in value:
                logger.warning(f"Channel link not archived ({key}): {value}")


_DIGEST = re.compile(r"[a-f0-9]{64}")


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _destination(url: str) -> str:
    parsed = httpx2.URL(url)
    if (
        parsed.scheme != "https"
        or parsed.userinfo
        or parsed.port
        or not parsed.host.endswith((".hycdn.cn", ".hg-cdn.com", ".hypergryph.com"))
    ):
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
        with Image.open(
            io.BytesIO(content), formats=["PNG", "JPEG", "WEBP", "GIF"]
        ) as im:
            im.verify()
    elif not content.startswith((b"ID3", b"\xff")):
        raise ValueError(f"Not an MP3 file: {path.name}")
    elif _DIGEST.fullmatch(path.stem) and _sha256(content) != path.stem:
        raise ValueError(f"Channel audio digest mismatch: {path.name}")


async def _download(client: httpx2.AsyncClient, url: str) -> bytes:
    async with client.stream("GET", url, follow_redirects=False) as res:
        res.raise_for_status()
        content = bytearray()
        async for chunk in res.aiter_bytes():
            content.extend(chunk)
            if len(content) > 32 * 1024 * 1024:
                raise ValueError(f"Channel file too large: {url}")
    return bytes(content)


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
    fields = [*_media(data["emojis"], "w128"), *_media(data["posts"])]
    targets = {url: _destination(url) for _, _, url in fields}
    for directory in ("images", "audio"):
        (output / directory).mkdir(parents=True, exist_ok=True)
    limit = anyio.Semaphore(concurrency)

    async def fetch(url: str) -> None:
        path = output / targets[url]
        if path.is_file():
            return
        async with limit:
            content = await _download(client, url)
        _verify(url, content)
        replace_file(path, content)

    await amap(fetch, targets)
    for obj, key, url in fields:
        obj[key] = targets[url]
    replace_file(output / "index.json", json.dumps(data, ensure_ascii=False).encode())
    return len(targets)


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
    count = await mirror(data, output_dir, http, config.max_concurrent_downloads)
    logger.info(f"CommunicationChannel: {len(data['posts'])} posts, {count} files")
