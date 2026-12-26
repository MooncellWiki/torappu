import base64
import json
import tempfile
import unittest
from pathlib import Path

import anyio
import httpx2

from torappu.channel import mirror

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
    def test_snapshot(self):
        async def check(root: Path):
            seen = []

            def respond(req):
                seen.append(str(req.url))
                return httpx2.Response(200, content=PNG)

            url = "https://web.hycdn.cn/post-image/v1/test.png"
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
                with self.assertRaises(ValueError):
                    await mirror(
                        sample("https://web.hycdn.cn.evil.org/x.png"), output, client, 2
                    )
                self.assertEqual(index.read_text(), saved)
                self.assertEqual(seen, [url])

        with tempfile.TemporaryDirectory() as tmp:
            anyio.run(check, Path(tmp))
