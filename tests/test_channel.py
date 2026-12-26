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
    _renditions,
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
    def test_renditions(self):
        base = "https://web.hycdn.cn/arknights/webview/communication_channel"
        for path, cover, sizes in [
            ("imports/post-image/v1/file", True, ["w800", "h1440"]),
            ("imports/post-image/v1/file", False, ["h1440"]),
            ("imports/character-avatar/v1/file", False, ["w96"]),
            ("avatars/v1/a-w-B1", False, ["w96"]),
            ("imports/emoji/v1/file", False, ["w128"]),
        ]:
            stem = f"{base}/{path}"
            self.assertEqual(
                list(_renditions(f"{stem}.jpeg", cover=cover).items()),
                [(size, f"{stem}-{size}.jpg") for size in sizes]
                + [("original", f"{stem}.jpeg")],
            )
        for url in [
            f"{base}/imports/post-image/v1/file-w800.jpg",
            f"{base}/imports/text-cover-render/file.png",
            f"{base}/imports/post-image/v1/file.jpg?x=1",
            "https://example.org/images/v1/file.jpg",
        ]:
            self.assertEqual(_renditions(url, cover=True), {"original": url})

    def test_keeps_sizes_in_use_and_public_originals(self):
        base = "https://web.hycdn.cn/feed"
        image, avatar = f"{base}/post-image/v1/a.jpg", f"{base}/avatars/v1/b.png"

        async def check(output: Path, denied: str):
            def respond(req):
                if str(req.url) == denied:
                    return httpx2.Response(403)
                return httpx2.Response(
                    200, content=MP3 if req.url.path.endswith(".mp3") else PNG
                )

            data = sample(avatar)
            data["posts"][0]["coverUrl"] = image
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as client:
                await mirror(data, output, client, 2)
            return json.loads((output / "index.json").read_text())

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            feed = anyio.run(check, output, image)
            media = feed["media"]
            self.assertEqual(list(media[image]), ["w800", "h1440"])
            self.assertEqual(list(media[avatar]), ["w96", "original"])
            self.assertEqual(list(media[SONG]), ["original"])
            post = feed["posts"][0]
            self.assertEqual(post["coverUrl"], media[image]["w800"])
            self.assertEqual(post["author"]["avatar"], media[avatar]["w96"])
            for sizes in media.values():
                for path in sizes.values():
                    self.assertTrue((output / path).is_file())
        # Only originals may be refused.
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ExceptionGroup):
                anyio.run(check, Path(tmp), f"{base}/post-image/v1/a-h1440.jpg")
            self.assertFalse((Path(tmp) / "index.json").exists())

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

    def test_removed_content_moves_to_history(self):
        base = "https://web.hycdn.cn/feed"

        def feed(*ids: str, category: int = 1, emoji: str = "hi") -> dict:
            data = sample(f"{base}/shared.png")
            template = data["posts"][0]
            data["posts"] = [
                template | {"id": key, "title": key, "coverUrl": f"{base}/{key}.png"}
                for key in ids
            ]
            data["categories"] = [{"id": category, "name": "日常", "sortOrder": 1}]
            data["emojis"] = {emoji: f"{base}/{emoji}.png"}
            return data

        async def check(output: Path):
            def respond(req):
                return httpx2.Response(
                    200, content=MP3 if req.url.path.endswith(".mp3") else PNG
                )

            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as client:

                async def run(data: dict) -> dict:
                    await mirror(data, output, client, 2)
                    return json.loads((output / "index.json").read_text())

                def order(posts: list[dict]) -> list[tuple]:
                    return [(post["id"], post["after"]) for post in posts]

                first = await run(feed("a", "b", "c"))
                self.assertNotIn("history", first)
                second = await run(feed("n", "a", "c", category=2, emoji="yo"))
                self.assertEqual([p["id"] for p in second["posts"]], ["n", "a", "c"])
                history = second["history"]
                self.assertEqual(order(history["posts"]), [("b", "a")])
                self.assertEqual([c["id"] for c in history["categories"]], [1])
                self.assertEqual(history["emojis"], first["emojis"])
                removed = history["posts"][0]
                self.assertTrue((output / removed["coverUrl"]).is_file())
                self.assertEqual(
                    second["media"][f"{base}/b.png"]["original"], removed["coverUrl"]
                )

                # Earlier history stays, and a post that comes back leaves it.
                third = await run(feed("b", "c"))
                self.assertEqual([p["id"] for p in third["posts"]], ["b", "c"])
                self.assertNotIn("after", third["posts"][0])
                self.assertEqual(
                    order(third["history"]["posts"]), [("n", None), ("a", "n")]
                )
                self.assertEqual([c["id"] for c in third["history"]["categories"]], [2])
                self.assertEqual(list(third["history"]["emojis"]), ["yo"])
                fourth = await run(feed("b"))
                self.assertEqual(
                    order(fourth["history"]["posts"]),
                    [("c", "b"), ("n", None), ("a", "n")],
                )

                # An empty feed is a failure, not a mass removal.
                with self.assertRaisesRegex(ValueError, "empty"):
                    await run(feed())
                self.assertEqual(
                    json.loads((output / "index.json").read_text()), fourth
                )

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
