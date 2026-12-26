"""Mirror post media and publish a read-only communication channel snapshot."""

import hashlib
import io
import json
import re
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


def _image_fields(data: dict[str, Any]):
    for code in data["emojis"]:
        yield data["emojis"], code, "w128"
    for post in data["posts"]:
        yield post, "coverUrl", "w800"
        yield post.get("coverParams", {}), "backgroundUrl", "w800"
        for author in [post["author"], *post["likedBy"]]:
            yield author, "avatar", "w96"
        for asset in post["assets"]:
            if asset["type"] == "image":
                yield asset, "url", "h1440"
            elif asset["type"] == "music":
                yield asset, "coverUrl", "w800"


def _destination(url: str) -> str:
    parsed = httpx2.URL(url)
    if (
        parsed.scheme != "https"
        or parsed.userinfo
        or parsed.port
        or not parsed.host.endswith((".hycdn.cn", ".hg-cdn.com", ".hypergryph.com"))
    ):
        raise ValueError(f"Unexpected channel image host: {parsed.host}")
    suffix = Path(parsed.path).suffix.lower()
    if suffix not in {".webp", ".png", ".jpg", ".jpeg", ".gif"}:
        raise ValueError(f"Unsupported channel image extension: {suffix}")
    return f"images/{hashlib.sha256(url.encode()).hexdigest()}{suffix}"


def _import_track(output: Path, track: Path, expected: str | None = None) -> str:
    content = track.read_bytes()
    if not content:
        raise ValueError(f"Empty channel audio: {track.name}")
    digest = hashlib.sha256(content).hexdigest()
    if expected and expected != digest:
        raise ValueError(f"Channel audio digest mismatch: {track.name}")
    rel = f"audio/{digest}.mp3"
    (output / "audio").mkdir(exist_ok=True)
    if not (output / rel).exists():
        replace_file(output / rel, content)
    return rel


async def mirror(
    data: dict[str, Any],
    output: Path,
    client: httpx2.AsyncClient,
    concurrency: int,
    audio_dir: Path | None = None,
) -> int:
    if (
        data.get("version") != 1
        or not isinstance(data.get("categories"), list)
        or not isinstance(data.get("emojis"), dict)
        or not isinstance(data.get("posts"), list)
    ):
        raise ValueError("Expected a WeedySecret communication_channel.json v1")
    fields = [
        (obj, key, _variant(obj[key], size))
        for obj, key, size in _image_fields(data)
        if obj.get(key)
    ]
    targets = {url: _destination(url) for _, _, url in fields}
    (output / "images").mkdir(parents=True, exist_ok=True)
    limit = anyio.Semaphore(concurrency)

    async def fetch(url: str) -> None:
        path = output / targets[url]
        if path.is_file():
            return
        async with limit, client.stream("GET", url, follow_redirects=False) as res:
            res.raise_for_status()
            content = bytearray()
            async for chunk in res.aiter_bytes():
                content.extend(chunk)
                if len(content) > 32 * 1024 * 1024:
                    raise ValueError(f"Channel image too large: {path.name}")
        with Image.open(
            io.BytesIO(content), formats=["PNG", "JPEG", "WEBP", "GIF"]
        ) as im:
            im.verify()
        replace_file(path, bytes(content))

    await amap(fetch, targets)
    for obj, key, url in fields:
        obj[key] = targets[url]

    # Only import audio supplied by the operator. No soundtrack downloads.
    for post in data["posts"]:
        for asset in post["assets"]:
            if asset["type"] != "music":
                continue
            original = asset.pop("url", None)
            if not audio_dir:
                continue
            digest = Path(httpx2.URL(original).path).stem if original else ""
            if re.fullmatch(r"[a-f0-9]{64}", digest):
                source = audio_dir / f"{digest}.mp3"
                if source.is_file():
                    asset["url"] = _import_track(output, source, digest)
                    continue
            if re.fullmatch(r"[A-Za-z0-9_-]+", post["id"]):
                track = audio_dir / f"{post['id']}.mp3"
                if track.is_file():
                    asset["url"] = _import_track(output, track)

    replace_file(output / "index.json", json.dumps(data, ensure_ascii=False).encode())
    return len(targets)


_FEED = "https://weedy.prts.wiki/communication_channel.json"


@task("CommunicationChannel", priority=3, raw_subdir="communication_channel")
async def communication_channel(
    client: Client, config: Config, output_dir: OutputDir
) -> None:
    # WebView releases are independent of the Unity bundle diff.
    http = client.http_client
    tracks = (
        config.communication_channel_audio_dir
        or config.storage_dir / "communication_channel"
    ).expanduser()
    if config.communication_channel_audio_dir and not tracks.is_dir():
        raise NotADirectoryError(tracks)
    snapshot = config.communication_channel_snapshot
    if snapshot is not None:
        data = json.loads(snapshot.expanduser().read_bytes())
    else:
        response = await http.get(_FEED, follow_redirects=False)
        if response.status_code == 404:
            raise SkipTask("Weedy snapshot not published, keeping previous feed")
        response.raise_for_status()
        data = response.json()
    count = await mirror(
        data,
        output_dir,
        http,
        config.max_concurrent_downloads,
        tracks,
    )
    logger.info(f"CommunicationChannel: {len(data['posts'])} posts, {count} images")
