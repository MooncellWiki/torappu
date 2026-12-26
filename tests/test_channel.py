import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import anyio
import httpx2

from torappu import Client, Config, SkipTask, discover_tasks
from torappu.core.tasks.communication_channel import (
    _variant,
    communication_channel,
    mirror,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


MP3 = b"ID3 fixture"
SONG = (
    "https://web.hycdn.cn/arknights/webview/communication_channel/imports/post-music/"
    f"{hashlib.sha256(MP3).hexdigest()}.mp3"
)


def sample(url: str, song: str = SONG) -> dict:
    return {
        "version": 1,
        "categories": [],
        "emojis": {"hi": url},
        "posts": [
            {
                "id": "p1",
                "type": "music",
                "author": {"name": "通讯员", "avatar": url},
                "likedBy": [{"name": "值班员", "avatar": url}],
                "coverParams": {"backgroundUrl": url},
                "coverUrl": url,
                "assets": [
                    {"type": "image", "url": url},
                    {"type": "music", "url": song},
                ],
            }
        ],
    }


class ChannelTests(unittest.TestCase):
    def test_webview_renditions(self):
        base = "https://web.hycdn.cn/arknights/webview/communication_channel/imports"
        for kind, size in [
            ("post-image", "w800"),
            ("post-image", "h1440"),
            ("character-avatar", "w96"),
            ("emoji", "w128"),
        ]:
            original = f"{base}/{kind}/v1/file.jpg"
            result = f"{base}/{kind}/v1/file-{size}.jpg"
            self.assertEqual(_variant(original, size), result)
            self.assertEqual(_variant(result, size), result)
        rendered = f"{base}/text-cover-render/file.png"
        self.assertEqual(_variant(rendered, "w800"), rendered)

    def test_archives_all_media_once(self):
        async def check(root: Path):
            seen = []

            def respond(req):
                seen.append(str(req.url))
                return httpx2.Response(
                    200, content=MP3 if req.url.path.endswith(".mp3") else PNG
                )

            url = "https://web.hycdn.cn/feed/test.png"
            extra = "https://web.hycdn.cn/feed/new-field.png"
            page = "https://web.hycdn.cn/feed/article"
            output = root / "out"
            index = output / "index.json"
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as client:
                for _ in range(2):
                    data = sample(url)
                    data["posts"][0] |= {
                        "future": [{"banner": extra}],
                        "link": page,
                        "content": f"看 {url}",
                    }
                    self.assertEqual(await mirror(data, output, client, 2), 3)
                self.assertCountEqual(seen, [url, extra, SONG])
                saved = index.read_text()
                feed = json.loads(saved)
                post = feed["posts"][0]
                for path in [
                    post["coverUrl"],
                    post["coverParams"]["backgroundUrl"],
                    post["author"]["avatar"],
                    post["likedBy"][0]["avatar"],
                    post["assets"][0]["url"],
                    post["future"][0]["banner"],
                    feed["emojis"]["hi"],
                ]:
                    self.assertRegex(path, r"^images/[a-f0-9]{64}\.png$")
                    self.assertEqual((output / path).read_bytes(), PNG)
                song = post["assets"][1]["url"]
                self.assertEqual(song, f"audio/{hashlib.sha256(MP3).hexdigest()}.mp3")
                self.assertEqual((output / song).read_bytes(), MP3)
                self.assertEqual((post["link"], post["content"]), (page, f"看 {url}"))

                # Nothing is published when any file is refused.
                with self.assertRaisesRegex(ValueError, "media host"):
                    bad = sample("https://web.hycdn.cn.evil.org/x.png")
                    await mirror(bad, output, client, 2)
                with self.assertRaises(ExceptionGroup) as raised:
                    bad = f"https://web.hycdn.cn/post-music/{'0' * 64}.mp3"
                    await mirror(sample(url, bad), output, client, 2)
                self.assertRegex(str(raised.exception.exceptions[0]), "digest mismatch")
                self.assertEqual(index.read_text(), saved)

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(check, Path(tmp))

    def test_task_runs_with_no_bundle_changes(self):
        async def check(root: Path):
            self.assertIn(communication_channel, discover_tasks()[3])
            config = Config(storage_dir=root)
            config.communication_channel_snapshot = root / "snapshot.json"
            src = "https://web.hycdn.cn/post.png"
            config.communication_channel_snapshot.write_text(json.dumps(sample(src)))
            seen = []

            def respond(req):
                self.assertEqual(req.method, "GET")
                seen.append(str(req.url))
                if str(req.url) in (src, SONG):
                    return httpx2.Response(
                        200, content=MP3 if str(req.url) == SONG else PNG
                    )
                return httpx2.Response(404)

            client = Mock(spec=Client)
            client.config = config
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http:
                client.http_client = http
                await communication_channel.run(client, [])
                index = config.raw_dir / "communication_channel/index.json"
                first = index.read_bytes()
                config.communication_channel_snapshot = None
                with self.assertRaises(SkipTask):
                    await communication_channel.run(client, [])
                self.assertEqual(index.read_bytes(), first)
                self.assertCountEqual(
                    seen,
                    [src, SONG, "https://weedy.prts.wiki/communication_channel.json"],
                )

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(check, Path(tmp))
