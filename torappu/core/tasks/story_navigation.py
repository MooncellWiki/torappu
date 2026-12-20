"""Build the PRTS story index without querying MediaWiki during extraction.

Adapted from MooncellWiki/Ptilopsis_Bot (33e1677), _story_catalog.py and
story_rules.json. Copyright (c) 2020 Mooncell Wiki, MIT (see LICENSE).
"""

import json
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, Field

from torappu.core.client import Client
from torappu.core.utils.fs import exclusive_lock, replace_file, sync_directory
from torappu.core.utils.path import RES_VERSION_PATTERN, resource_timestamp
from torappu.core.utils.thread import run_sync
from torappu.log import logger

from .base import task
from .params import OutputDir, gamedata

type Table = dict[str, Any]
Category = Literal[
    "main", "sidestory", "vignette", "roguelike", "sandbox", "april", "special"
]
CATEGORIES: dict[str, Category] = {
    "MAIN_STORY": "main",
    "ACTIVITY_STORY": "sidestory",
    "MINI_STORY": "vignette",
}
SUBPAGES = {"幕间": "NBT", "行动前": "BEG", "行动后": "END", "序曲": "ENTRY"}
RULES = Path(__file__).with_suffix(".json")


def _page_key(page: str) -> str:
    return " ".join(page.replace("_", " ").split())


class Part(BaseModel):
    label: str = "剧情"
    page: str = Field(min_length=1)
    path: str = Field(min_length=1)


class Item(BaseModel):
    code: str
    name: str = Field(min_length=1)
    parts: list[Part] = Field(default_factory=list)


class Chapter(BaseModel):
    id: str
    category: Category
    name: str
    code: str
    items: list[Item] = Field(default_factory=list)

    def add(
        self, *, name: str, page: str, path: str, code: str = "", label: str = "剧情"
    ) -> None:
        path = path.strip().lower().removesuffix(".txt")
        if not re.fullmatch(r"[\w\[\].-]+(?:/[\w\[\].-]+)+", path) or {
            ".",
            "..",
        }.intersection(path.split("/")):
            raise ValueError(f"{self.id}: invalid story path {path!r}")
        # DV-5 and DV-7 have a side node between their two halves. Keep the
        # position of the first half, and don't merge unrelated standalone AVGs.
        item = next(
            (i for i in self.items if code and i.code == code and i.name == name), None
        )
        if item is None:
            item = Item(code=code, name=name)
            self.items.append(item)
        item.parts.append(Part(label=label, page=page, path=path))


class Navigation(BaseModel):
    version: Literal[1] = 1
    resVersion: str = Field(pattern=RES_VERSION_PATTERN)
    chapters: list[Chapter]

    def pages(self) -> set[str]:
        return {
            _page_key(p.page) for c in self.chapters for i in c.items for p in i.parts
        }


def _review_entries(group: Table, rules: Table) -> list[Table]:
    group_id = group["id"]
    overrides = rules["override"].get(group_id, {})
    entries = [
        entry | overrides.get(entry["storyId"], {})
        for entry in group["infoUnlockDatas"]
    ]
    # Respect review list order (storySort isn't monotonic in several chapters).
    for extra in rules["append"]:
        if extra["storyGroup"] != group_id or any(
            e["storyId"] == extra["storyId"] for e in entries
        ):
            continue
        index = next(
            (i for i, e in enumerate(entries) if e["storySort"] >= extra["storySort"]),
            len(entries),
        )
        entries.insert(index, extra)
    return [e for e in entries if e.get("storyCanShow") != -1]


def _review_chapters(review: Table, stages: Table, rules: Table) -> Iterator[Chapter]:
    # Vignettes have no storyCode. Their PRTS titles use the stage prefix.
    prefixes: dict[str, set[str]] = defaultdict(set)
    for stage_id, stage in stages["stages"].items():
        group_id = stage_id.partition("_")[0]
        prefix, sep, _ = (stage["code"] or "").partition("-")
        if prefix and sep:
            prefixes[group_id].add(prefix)

    def sort_key(group: Table) -> int:
        if group["actType"] == "MAIN_STORY":
            return int(group["id"].removeprefix("main_"))
        return group["startTime"]

    for group in sorted(review.values(), key=sort_key):
        category = CATEGORIES.get(group["actType"])
        if not category:
            continue
        group_id = group["id"]
        entries = _review_entries(group, rules)
        if not entries:
            continue
        if category == "main":
            prefix = f"EP{int(group_id.removeprefix('main_')):02}"
        elif category == "vignette":
            if len(prefixes[group_id]) != 1:
                raise ValueError(f"{group_id}: expected a unique stage prefix")
            (prefix,) = prefixes[group_id]
        else:
            prefix = next(
                (
                    e["storyCode"].split("-")[0]
                    for e in entries
                    if "-" in (e["storyCode"] or "")
                ),
                "",
            )
        chapter = Chapter(
            id=group_id, category=category, name=group["name"], code=prefix
        )
        for entry in entries:
            name = entry["storyName"].strip()
            code = (entry["storyCode"] or "").strip()
            tag = entry["avgTag"]
            suffix = SUBPAGES.get(tag, tag)
            label = "剧情"
            if category == "vignette":
                page = f"{prefix}-ST{entry['storySort']:g} {name}/NBT"
                code = ""
            elif entry.get("storyReviewType") == "SP":
                page = f"{code}/{suffix}"
                code = ""
            else:
                if not code or not suffix:
                    raise ValueError(f"Cannot derive page for {entry['storyId']}")
                page = f"{code} {name}/{suffix}"
                if tag in ("行动前", "行动后"):
                    label = tag
            chapter.add(
                code=code, name=name, label=label, page=page, path=entry["storyTxt"]
            )
        yield chapter


def _roguelike_chapters(
    rogue: Table, stories: Table, rules: Table
) -> Iterator[Chapter]:
    intros = {
        s["trigger"]["key"]: path
        for path, s in stories.items()
        if s["trigger"]["type"] == "CUSTOM_OPERATION"
    }
    for topic in sorted(rogue["topics"].values(), key=lambda t: t["sort"]):
        topic_id = topic["id"]
        number = topic_id.removeprefix("rogue_")
        code = f"RO{number}"
        chapter = Chapter(
            id=topic_id, category="roguelike", name=topic["name"], code=code
        )
        chapter.add(
            name="序章", page=f"{code}-BEG/NBT", path=intros[f"{topic_id}_ro_entry"]
        )
        # Crimson Solitaire's archive does not carry the ending scripts.
        if topic_id == "rogue_1":
            for entry in rules["rogue1Endings"]:
                chapter.add(**entry)
        else:
            book = rogue["details"][topic_id]["archiveComp"]["endbook"]["endbook"]
            for ending in book.values():
                match = re.fullmatch(
                    rf"ro{number}_ending_([1-9][0-9]*)", ending["endingId"]
                )
                if not match or not ending["hasAvg"]:
                    continue
                path = ending["avgId"].lower().removesuffix(".txt")
                if path not in rules["hidden"]:
                    chapter.add(
                        name=ending["title"],
                        page=f"{code}-END-{match[1]}/NBT",
                        path=path,
                    )
        yield chapter


def _sandbox_chapters(sandbox: Table, rules: Table) -> Iterator[Chapter]:
    for topic in sorted(sandbox["basicInfo"].values(), key=lambda t: t["sortId"]):
        topic_id = topic["topicId"]
        code = "RA" + topic_id.removeprefix("sandbox_")
        chapter = Chapter(
            id=topic_id, category="sandbox", name=topic["topicName"], code=code
        )
        detail = sandbox["detail"][topic["topicTemplate"]][topic_id]
        for quest in detail["archiveQuestData"].values():
            for avg in quest["avgDataList"] or ():
                path = avg["avgId"].lower().removesuffix(".txt")
                stem = path.rsplit("/", 1)[-1]
                if stem == f"{topic_id}_entry":
                    page = f"{code}/ENTRY"
                elif m := re.fullmatch(rf"{topic_id}_ending_(\d+)", stem):
                    page = f"{code}-END-{m[1]}/NBT"
                elif m := re.fullmatch(rf"{topic_id}_(\d+)", stem):
                    page = f"{code}-ST{m[1]}/NBT"
                elif special := rules["sandboxSpecial"].get(stem):
                    page = f"{code}-{special}/NBT"
                else:
                    raise ValueError(f"Missing PRTS page rule for {path}")
                chapter.add(name=avg["avgName"], page=page, path=path)
        yield chapter


def build_navigation(
    version: str,
    review: Table,
    stages: Table,
    rogue: Table,
    sandbox: Table,
    stories: Table,
) -> Navigation:
    rules = json.loads(RULES.read_bytes())
    chapters = list(_review_chapters(review, stages, rules))
    for raw in rules["chapters"]:
        chapter = Chapter.model_validate(raw)
        for entry in raw["entries"]:
            chapter.add(**entry)
        chapters.append(chapter)
    chapters.extend(_roguelike_chapters(rogue, stories, rules))
    chapters.extend(_sandbox_chapters(sandbox, rules))
    order = get_args(Category)
    chapters.sort(key=lambda c: order.index(c.category))
    if missing := set(order) - {c.category for c in chapters}:
        raise ValueError(f"Missing story categories: {missing}")
    seen: set[str] = set()
    pages: set[str] = set()
    for chapter in chapters:
        if not chapter.items or chapter.id in seen:
            raise ValueError(f"Empty or duplicate chapter {chapter.id}")
        seen.add(chapter.id)
        for item in chapter.items:
            for part in item.parts:
                key = _page_key(part.page)
                if key in pages:
                    raise ValueError(f"Duplicate story page {part.page!r}")
                pages.add(key)
    return Navigation(resVersion=version, chapters=chapters)


def _publish(dest: Path, index: Navigation) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(dest.with_name(".publish.lock")):
        _write_index(dest, index)


def _write_index(dest: Path, index: Navigation) -> None:
    if dest.is_file():
        previous = Navigation.model_validate_json(dest.read_bytes())
        if resource_timestamp(previous.resVersion) > resource_timestamp(
            index.resVersion
        ):
            logger.info(f"Keeping newer story index from {previous.resVersion}")
            return
        if missing := previous.pages() - index.pages():
            raise ValueError(
                f"Refusing to remove {len(missing)} stories: {sorted(missing)[:5]}"
            )
    replace_file(dest, index.model_dump_json().encode() + b"\n")
    sync_directory(dest.parent)


@task("StoryNavigation", priority=1, raw_subdir="story_navigation")
async def story_navigation(
    client: Client,
    output_dir: OutputDir,
    review: Annotated[Table, gamedata("excel/story_review_table.json")],
    stages: Annotated[Table, gamedata("excel/stage_table.json")],
    rogue: Annotated[Table, gamedata("excel/roguelike_topic_table.json")],
    sandbox: Annotated[Table, gamedata("excel/sandbox_perm_table.json")],
    stories: Annotated[Table, gamedata("excel/story_table.json")],
) -> None:
    index = await run_sync(build_navigation)(
        client.res_version, review, stages, rogue, sandbox, stories
    )
    await run_sync(_publish)(output_dir / "index.json", index)
