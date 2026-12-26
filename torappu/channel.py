"""Mirror a WeedySecret channel snapshot independently of game resource versions."""

import hashlib
import io
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

import anyio
import click
import httpx2
from PIL import Image

from torappu import get_config
from torappu.core.utils.concurrency import amap


def _image_fields(data: dict[str, Any]):
    for code in data["emojis"]:
        yield data["emojis"], code
    for post in data["posts"]:
        yield post, "coverUrl"
        yield post.get("coverParams", {}), "backgroundUrl"
        for author in [post["author"], *post["likedBy"]]:
            yield author, "avatar"
        for asset in post["assets"]:
            if asset["type"] == "image":
                yield asset, "url"
            elif asset["type"] == "music":
                yield asset, "coverUrl"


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


def _write(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as tmp:
        tmp.write(content)
        tmp.close()
        Path(tmp.name).chmod(0o644)
        Path(tmp.name).replace(path)


async def mirror(
    data: dict[str, Any],
    output: Path,
    client: httpx2.AsyncClient,
    concurrency: int,
    audio_dir: Path | None = None,
) -> int:
    if data.get("version") != 1 or not isinstance(data.get("categories"), list):
        raise ValueError("Expected a WeedySecret communication_channel.json v1")
    fields = [(obj, key) for obj, key in _image_fields(data) if obj.get(key)]
    targets = {obj[key]: _destination(obj[key]) for obj, key in fields}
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
        _write(path, bytes(content))

    await amap(fetch, targets)
    for obj, key in fields:
        obj[key] = targets[obj[key]]

    # Only import audio supplied by the operator. No soundtrack downloads.
    for post in data["posts"]:
        for asset in post["assets"]:
            if asset["type"] != "music":
                continue
            asset.pop("url", None)
            if audio_dir and re.fullmatch(r"[A-Za-z0-9_-]+", post["id"]):
                track = audio_dir / f"{post['id']}.mp3"
                if track.is_file():
                    content = track.read_bytes()
                    name = f"audio/{hashlib.sha256(content).hexdigest()}.mp3"
                    (output / "audio").mkdir(exist_ok=True)
                    if not (output / name).exists():
                        _write(output / name, content)
                    asset["url"] = name

    _write(output / "index.json", json.dumps(data, ensure_ascii=False).encode())
    return len(targets)


@click.command("channel-assets")
@click.argument(
    "snapshot", type=click.Path(exists=True, dir_okay=False, path_type=Path)
)
@click.option(
    "--audio-dir", type=click.Path(exists=True, file_okay=False, path_type=Path)
)
def channel_assets(snapshot: Path, audio_dir: Path | None) -> None:
    """Mirror a WeedySecret SNAPSHOT and optional local post-id.mp3 files."""
    config = get_config()
    output = config.raw_dir / "communication_channel"
    data = json.loads(snapshot.read_text(encoding="utf-8"))

    async def run() -> int:
        async with httpx2.AsyncClient(timeout=config.timeout) as client:
            return await mirror(
                data, output, client, config.max_concurrent_downloads, audio_dir
            )

    count = anyio.run(run)
    click.echo(f"Published {len(data['posts'])} posts, {count} images to {output}")
