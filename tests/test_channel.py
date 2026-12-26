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


def sample(url: str) -> dict:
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
                    {"type": "music", "url": "https://example.org/song.mp3"},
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

    def test_snapshot(self):
        async def check(root: Path):
            seen = []

            def respond(req):
                seen.append(str(req.url))
                return httpx2.Response(200, content=PNG)

            url = "https://web.hycdn.cn/feed/test.png"
            output = root / "out"
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as client:
                await mirror(sample(url), output, client, 2)
                index = output / "index.json"
                first = index.read_text()
                self.assertNotIn("https:", first)
                self.assertIn("images/", first)
                (root / "p1.mp3").write_bytes(b"fixture")
                await mirror(sample(url), output, client, 2, root)
                self.assertEqual(seen, [url])
                saved = index.read_text()
                post = json.loads(saved)["posts"][0]
                self.assertEqual((output / post["coverUrl"]).read_bytes(), PNG)
                song = post["assets"][1]["url"]
                self.assertEqual((output / song).read_bytes(), b"fixture")
                digest = hashlib.sha256(b"local track").hexdigest()
                post_data = sample(url)
                post_data["posts"][0]["assets"][1]["url"] = (
                    f"https://web.hycdn.cn/post-music/{digest}.mp3"
                )
                (root / f"{digest}.mp3").write_bytes(b"local track")
                await mirror(post_data, output, client, 2, root)
                saved = index.read_text()
                self.assertIn(f"audio/{digest}.mp3", saved)
                self.assertEqual(
                    (output / f"audio/{digest}.mp3").read_bytes(), b"local track"
                )
                with self.assertRaises(ValueError):
                    await mirror(
                        sample("https://web.hycdn.cn.evil.org/x.png"), output, client, 2
                    )
                self.assertEqual(index.read_text(), saved)
                self.assertEqual(seen, [url])

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(check, Path(tmp))

    def test_task_runs_with_no_bundle_changes(self):
        async def check(root: Path):
            self.assertIn(communication_channel, discover_tasks()[3])
            config = Config(storage_dir=root)
            config.communication_channel_audio_dir = None
            config.communication_channel_snapshot = root / "snapshot.json"
            src = "https://web.hycdn.cn/post.png"
            config.communication_channel_snapshot.write_text(json.dumps(sample(src)))
            seen = []

            def respond(req):
                self.assertEqual(req.method, "GET")
                seen.append(str(req.url))
                if str(req.url) == src:
                    return httpx2.Response(200, content=PNG)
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
                self.assertEqual(
                    seen, [src, "https://weedy.prts.wiki/communication_channel.json"]
                )

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(check, Path(tmp))
