import json
from collections.abc import Mapping
from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Annotated,
    Literal,
    NotRequired,
    Protocol,
    TypedDict,
    cast,
)

import UnityPy
from PIL import Image
from UnityPy.classes import (
    MonoBehaviour,
    PPtr,
    Sprite,
    TextAsset,
    Texture2D,
)
from UnityPy.files.ObjectReader import ObjectReader

from torappu.core.client import Client
from torappu.core.di import Depends
from torappu.core.tasks.utils import (
    get_source,
    m_script_to_bytes,
    merge_alpha,
    read_obj,
    sprite_image,
)
from torappu.core.utils.fs import replace_file

from .avg_effects import avg_effects, read_effect_index
from .base import TaskContext, UpstreamFailed, task
from .params import OutputDir, changed_bundles

CHAR_CONTAINER_PREFIX = "dyn/avg/characters/"
BG_CONTAINER_PREFIX = "dyn/avg/backgrounds/"
IMAGE_CONTAINER_PREFIX = "dyn/avg/images/"
ITEM_CONTAINER_PREFIX = "dyn/avg/items/"
# interlude type=1 cutin images: atlas-packed sprites shipped outside the
# `avg/*` bundle family (mostly under `spritepack/cutin_char_*.ab`).
CUTIN_CONTAINER_PREFIX = "dyn/cutin/characters/"
STORY_VARIABLES_ASSET = "gamedata/story/story_variables"

if TYPE_CHECKING:
    from UnityPy.files.SerializedFile import SerializedFile


class Vector2Json(TypedDict):
    x: float
    y: float


class FaceRectJson(TypedDict):
    x: int
    y: int
    w: int
    h: int


class CharacterGroupJson(TypedDict):
    mode: Literal["face_overlay"]
    base: str
    faceRect: FaceRectJson


class CharacterArrayFaceJson(TypedDict):
    name: str
    alias: str
    group: int
    face: str
    body: int
    index: int


class CharacterArraySingleJson(TypedDict):
    name: str
    alias: str
    group: Literal[-1]
    image: str
    body: int
    index: int


CharacterArrayJson = CharacterArrayFaceJson | CharacterArraySingleJson


class CharacterDataJson(TypedDict):
    pos: Vector2Json
    size: Vector2Json
    array: list[CharacterArrayJson]
    groups: list[CharacterGroupJson]
    bodies: NotRequired[list[int]]


class NamedGameObject(Protocol):
    m_Name: str
    m_Components: list[PPtr[object]]


def _vector_component(source: object, key: str) -> float:
    if isinstance(source, dict):
        return float(source.get(key, 0.0))
    if key == "x":
        return float(source.x)  # type: ignore[attr-defined]
    if key == "y":
        return float(source.y)  # type: ignore[attr-defined]
    raise ValueError(f"Unexpected vector component `{key}`")


def _build_pptr(raw: object, assets_file: "SerializedFile") -> PPtr[object]:
    if isinstance(raw, PPtr):
        return raw
    if not isinstance(raw, dict):
        raise ValueError(f"Invalid PPtr source `{type(raw)!r}`")
    return PPtr(
        m_FileID=int(raw.get("m_FileID", 0)),
        m_PathID=int(raw.get("m_PathID", 0)),
        assetsfile=assets_file,
    )


@dataclass(slots=True)
class FloatVector2:
    x: float
    y: float

    @classmethod
    def from_source(cls, data: object) -> "FloatVector2 | None":
        if data is None:
            return None
        return cls(
            x=_vector_component(data, "x"),
            y=_vector_component(data, "y"),
        )

    def to_json(self) -> Vector2Json:
        return {"x": self.x, "y": self.y}


@dataclass(slots=True)
class FaceRect:
    x: int
    y: int
    w: int
    h: int

    def to_json(self) -> FaceRectJson:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass(slots=True)
class CharacterSpriteEntry:
    sprite: PPtr[Sprite]
    alpha_tex: PPtr[Texture2D] | None
    alias: str
    is_whole_body: bool

    @classmethod
    def from_group_data(
        cls, data: object, assets_file: "SerializedFile"
    ) -> "CharacterSpriteEntry | None":
        if not isinstance(data, dict):
            return None

        sprite = data.get("sprite")
        if not isinstance(sprite, dict):
            return None

        alpha_tex = data.get("alphaTex")
        alpha_pptr = None
        if alpha_tex is not None:
            if not isinstance(alpha_tex, dict):
                raise ValueError("Invalid alphaTex in character sprite entry")
            if int(alpha_tex.get("m_PathID", 0)) != 0:
                alpha_pptr = cast(
                    "PPtr[Texture2D]", _build_pptr(alpha_tex, assets_file)
                )

        return cls(
            sprite=cast("PPtr[Sprite]", _build_pptr(sprite, assets_file)),
            alpha_tex=alpha_pptr,
            alias=str(data.get("alias", "")),
            is_whole_body=int(data.get("isWholeBody", 0)) == 1,
        )

    @classmethod
    def from_legacy_object(cls, data: object) -> "CharacterSpriteEntry | None":
        sprite = getattr(data, "sprite", None)
        if not isinstance(sprite, PPtr):
            return None

        alpha_tex = getattr(data, "alphaTex", None)
        alpha_pptr = alpha_tex if alpha_tex and isinstance(alpha_tex, PPtr) else None

        return cls(
            sprite=cast("PPtr[Sprite]", sprite),
            alpha_tex=cast("PPtr[Texture2D] | None", alpha_pptr),
            alias=str(getattr(data, "alias", "")),
            is_whole_body=int(getattr(data, "isWholeBody", 0)) == 1,
        )


@dataclass(slots=True)
class CharacterSpriteGroup:
    sprites: list[CharacterSpriteEntry]
    face_pos: FloatVector2 | None
    face_size: FloatVector2 | None

    @classmethod
    def from_group_data(
        cls, data: object, assets_file: "SerializedFile"
    ) -> "CharacterSpriteGroup | None":
        if not isinstance(data, dict):
            return None

        sprites = data.get("sprites")
        if not isinstance(sprites, list):
            return None

        normalized_sprites: list[CharacterSpriteEntry] = []
        for sprite in sprites:
            normalized_sprite = CharacterSpriteEntry.from_group_data(
                sprite, assets_file
            )
            if normalized_sprite is None:
                raise ValueError("Invalid sprite item in character sprite group")
            normalized_sprites.append(normalized_sprite)

        return cls(
            sprites=normalized_sprites,
            face_pos=FloatVector2.from_source(data.get("facePos")),
            face_size=FloatVector2.from_source(data.get("faceSize")),
        )

    @classmethod
    def from_legacy_object(cls, data: MonoBehaviour) -> "CharacterSpriteGroup | None":
        sprites = getattr(data, "sprites", None)
        if not isinstance(sprites, list):
            return None

        normalized_sprites: list[CharacterSpriteEntry] = []
        for sprite in sprites:
            normalized_sprite = CharacterSpriteEntry.from_legacy_object(sprite)
            if normalized_sprite is None:
                raise ValueError("Invalid legacy sprite item in character sprite group")
            normalized_sprites.append(normalized_sprite)

        return cls(
            sprites=normalized_sprites,
            face_pos=FloatVector2.from_source(getattr(data, "FacePos", None)),
            face_size=FloatVector2.from_source(getattr(data, "FaceSize", None)),
        )


@dataclass(slots=True)
class CharacterRenderSingle:
    base: str


@dataclass(slots=True)
class CharacterRenderFaceOverlay:
    base: str
    face: str
    face_rect: FaceRect


CharacterRender = CharacterRenderSingle | CharacterRenderFaceOverlay


@dataclass(slots=True)
class CharacterLinkItem:
    name: str
    alias: str
    render: CharacterRender
    # 剧情里 `$N#M` 选的是 spriteGroups[N-1].sprites[M-1]：body 是组号，index 是
    # 组内下标，都按 prefab 原样计数（跳过的底图和占位行也占位置）
    body: int
    index: int


@dataclass(slots=True)
class CharacterLinkData:
    pos: FloatVector2
    size: FloatVector2
    array: list[CharacterLinkItem]
    # 每个 body 的 sprites 数（spriteGroups[body].sprites.Length），只有
    # `AVGCharacterSpriteHubGroup` 才有。它的 `SetImage` 越界检查差一：
    # body > spriteGroups.Length、index > sprites.Length 才退回 0，恰好等于
    # 长度时抛 IndexOutOfRangeException，剧情协程就此中止。array 不列底图和
    # 占位行，下游从条目里看不出长度，所以单独导出。旧版扁平
    # `AVGCharacterSpriteHub` 的检查没有差一，为 None
    bodies: list[int] | None


def _container_filename(container_path: str) -> str:
    return Path(container_path).stem


def _normalize_sprite_name(sprite_name: str) -> str:
    if sprite_name.lower().endswith(".png"):
        return sprite_name[: -len(".png")]
    return sprite_name


def _build_character_image_key(key: str, sprite_name: str) -> str:
    return f"{key}/{_normalize_sprite_name(sprite_name)}"


def _build_character_image_filename(sprite_name: str) -> str:
    normalized = _normalize_sprite_name(sprite_name)
    return f"{normalized}.png"


def _vector2(source: object) -> FloatVector2:
    vector = FloatVector2.from_source(source)
    if vector is None:
        return FloatVector2(x=0.0, y=0.0)
    return vector


def _get_face_rect(group: CharacterSpriteGroup) -> tuple[int, int, int, int]:
    if group.face_pos is None or group.face_size is None:
        return (0, 0, 0, 0)
    x = int(group.face_pos.x)
    y = int(group.face_pos.y)
    w = int(group.face_size.x)
    h = int(group.face_size.y)
    return (x, y, w, h)


def _has_face(group: CharacterSpriteGroup) -> bool:
    # `AVGCharacterSpriteHub(Group)._HasFace`：faceSize 不近似为零就算有表情，
    # 即 `!MathUtil.Similar(faceSize, Vector2.zero)`，逐分量 `|d| <= 0.01f`
    if group.face_size is None:
        return False
    return not (
        isclose(group.face_size.x, 0.0, abs_tol=1e-2)
        and isclose(group.face_size.y, 0.0, abs_tol=1e-2)
    )


def _read_texture(texture_pptr: PPtr[Texture2D] | None) -> Texture2D | None:
    if texture_pptr is None or not texture_pptr:
        return None
    return texture_pptr.deref_parse_as_object()


def _render_character_texture(
    rgb_texture: Texture2D, alpha_texture: Texture2D | None
) -> Image.Image:
    # `AlphaSplitImageHolder.SetSprite` 只在有 alphaTex 时打开 `_UseAlphaSplit`，
    # 否则直接用主纹理自带的 alpha；`AVG_Char_AlphaSplit` 是
    # `Blend SrcAlpha OneMinusSrcAlpha`，纹理本身是直 alpha，不能再预乘
    if alpha_texture is None:
        return rgb_texture.image.convert("RGBA")
    merged, _ = merge_alpha(alpha_texture, rgb_texture)
    return merged


def _extract_character_sprite(
    key: str,
    sprite_pptr: PPtr[Sprite],
    alpha_pptr: PPtr[Texture2D] | None,
    output_dir: Path,
    exported_images: set[str],
) -> tuple[str, str]:
    if not sprite_pptr:
        raise ValueError(f"Sprite pointer is empty for `{key}`")
    sprite = sprite_pptr.deref_parse_as_object()

    rgb_texture = cast("PPtr[Texture2D]", sprite.m_RD.texture).read()
    alpha_texture = _read_texture(alpha_pptr)
    out_image = _render_character_texture(rgb_texture, alpha_texture)

    sprite_name = sprite.m_Name
    image_name = _build_character_image_key(key, sprite_name)
    if image_name not in exported_images:
        output_path = output_dir.joinpath(
            key, _build_character_image_filename(sprite_name)
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        out_image.save(output_path)
        exported_images.add(image_name)

    return image_name, sprite_name


def _extract_character_group(
    key: str,
    body: int,
    group: CharacterSpriteGroup,
    output_dir: Path,
    exported_images: set[str],
) -> list[CharacterLinkItem]:
    sprites = group.sprites
    if len(sprites) == 0:
        return []

    face_x, face_y, face_w, face_h = _get_face_rect(group)
    # 只有一张时底图就是它自己，游戏按单图显示
    is_face = _has_face(group) and len(sprites) > 1

    # `_PickSetImageImpl`：有表情时非 isWholeBody 的条目叠在最后一张上
    last_sprite = sprites[-1]
    base_sprite = last_sprite.sprite
    base_alpha = last_sprite.alpha_tex
    base_image_name: str | None = None
    if is_face and base_sprite:
        base_image_name, _ = _extract_character_sprite(
            key,
            base_sprite,
            base_alpha,
            output_dir,
            exported_images,
        )
    elif is_face:
        # Some entries contain placeholder rows with m_PathID=0.
        is_face = False

    output: list[CharacterLinkItem] = []
    for index, item in enumerate(sprites):
        if not item.sprite:
            continue

        # 底图不单列；但它本身是 isWholeBody 时，游戏会直接单独显示它
        if is_face and item is last_sprite and not item.is_whole_body:
            continue

        image_name, sprite_name = _extract_character_sprite(
            key,
            item.sprite,
            item.alpha_tex,
            output_dir,
            exported_images,
        )
        item_name = _normalize_sprite_name(sprite_name)

        if is_face and base_image_name is not None and not item.is_whole_body:
            render: CharacterRender = CharacterRenderFaceOverlay(
                base=base_image_name,
                face=image_name,
                face_rect=FaceRect(x=face_x, y=face_y, w=face_w, h=face_h),
            )
        else:
            render = CharacterRenderSingle(base=image_name)

        output.append(
            CharacterLinkItem(
                name=item_name,
                alias=item.alias,
                render=render,
                body=body,
                index=index,
            )
        )
    return output


def _resolve_character_groups(
    behaviour: MonoBehaviour,
    data: dict[str, object],
) -> tuple[list[CharacterSpriteGroup], bool] | None:
    """Returns the sprite groups and whether the prefab is grouped
    (`AVGCharacterSpriteHubGroup`) rather than a legacy flat hub."""
    # Newer avg prefabs store groups directly under `spriteGroups`.
    groups = data.get("spriteGroups")
    if groups is not None:
        if not isinstance(groups, list):
            return None

        normalized_groups: list[CharacterSpriteGroup] = []
        for group in groups:
            normalized = CharacterSpriteGroup.from_group_data(
                group, behaviour.assets_file
            )
            if normalized is None:
                raise ValueError("Invalid sprite group type in character prefab")
            normalized_groups.append(normalized)
        return normalized_groups, True

    # Older prefabs keep a flat `sprites` list plus top-level face metadata.
    legacy_group = CharacterSpriteGroup.from_legacy_object(behaviour)
    return ([legacy_group], False) if legacy_group is not None else None


def _resolve_character_game_object(
    behaviour: MonoBehaviour,
    container_path: str,
) -> tuple[str, object | None]:
    game_object_name = _container_filename(container_path)
    game_object: object | None = None

    if behaviour.m_GameObject:
        game_object = behaviour.m_GameObject.deref_parse_as_object()
        resolved_game_object = cast("NamedGameObject", game_object)
        if resolved_game_object.m_Name:
            game_object_name = resolved_game_object.m_Name

    return game_object_name, game_object


def _build_character_rect_link(
    key: str,
    game_object: object | None,
) -> tuple[FloatVector2, FloatVector2]:
    pos = FloatVector2(x=0.0, y=0.0)
    size = FloatVector2(x=0.0, y=0.0)
    if game_object is None:
        return pos, size

    resolved_game_object = cast("NamedGameObject", game_object)
    if len(resolved_game_object.m_Components) == 0:
        return pos, size

    rect_pptr = resolved_game_object.m_Components[0]
    if not rect_pptr:
        return pos, size

    rect_obj = rect_pptr.deref()
    if rect_obj.type.name != "RectTransform":
        return pos, size

    rect_data = rect_obj.read_typetree()
    if not isinstance(rect_data, dict):
        raise ValueError(f"Invalid RectTransform typetree for character `{key}`")

    rect_pos = _vector2(rect_data.get("m_AnchoredPosition"))
    if rect_pos.x != 0.0 or rect_pos.y != 0.0:
        pos = rect_pos

    rect_size = _vector2(rect_data.get("m_SizeDelta"))
    if rect_size.x != 0.0 or rect_size.y != 0.0:
        size = rect_size

    return pos, size


def _extract_character_mono(
    mono_obj: ObjectReader[MonoBehaviour],
    container_path: str,
    character_links: dict[str, CharacterDataJson],
    characters_dir: Path,
):
    behaviour = read_obj(MonoBehaviour, mono_obj)
    if behaviour is None:
        return
    data = mono_obj.read_typetree()
    if not isinstance(data, dict):
        return

    resolved = _resolve_character_groups(behaviour, data)
    if resolved is None:
        return
    groups, grouped = resolved

    game_object_name, game_object = _resolve_character_game_object(
        behaviour, container_path
    )
    if game_object_name in character_links:
        raise ValueError(f"Duplicate character key `{game_object_name}`")

    pos, size = _build_character_rect_link(game_object_name, game_object)
    bodies = [len(group.sprites) for group in groups] if grouped else None
    char_link = CharacterLinkData(pos=pos, size=size, array=[], bodies=bodies)

    exported_images: set[str] = set()
    for body, group in enumerate(groups):
        char_link.array.extend(
            _extract_character_group(
                game_object_name, body, group, characters_dir, exported_images
            )
        )

    character_links[game_object_name] = _compact_character_links(
        game_object_name, char_link
    )


def _sprite_filename(container_path: str) -> str:
    file_name = Path(container_path).name
    if file_name == "":
        raise ValueError("Empty container path when extracting avg sprite")
    if not file_name.lower().endswith(".png"):
        file_name = f"{file_name}.png"
    return file_name


def _extract_sprite(sprite: Sprite, subdir: str, container_path: str, output_dir: Path):
    output_path = output_dir.joinpath(subdir, _sprite_filename(container_path))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sprite_image(sprite).save(output_path)


def _collect_sprite_ppu(
    sprite: Sprite,
    container_path: str,
    ppus: dict[str, float],
) -> None:
    # The client sizes foreground and background art via `Image.SetNativeSize()`
    # as `sprite.rect / ppu * 100` (canvas referencePixelsPerUnit = 100).
    # The exported PNG already carries rect, so recording ppu alone lets
    # consumers derive the native display rect.
    ppu = float(sprite.m_PixelsToUnits)
    if not isfinite(ppu) or ppu <= 0:
        # A non-positive ppu makes SetNativeSize divide by zero, and a
        # non-finite one serializes as bare `NaN`/`Infinity`, which is not
        # valid JSON and would break the whole sidecar for consumers.
        raise ValueError(f"Invalid sprite pixelsPerUnit {ppu!r} at {container_path}")
    # Key on the exported PNG's stem rather than the container stem: the
    # consumer looks the ppu up by the name it fetched the PNG under, and
    # `_sprite_filename` is what decides that name.
    ppus[Path(_sprite_filename(container_path)).stem] = ppu


def _load_json_object(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    current = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(current, dict):
        raise ValueError(f"Unexpected json format at {path}")
    return current


def _update_json_object(path: Path, updates: Mapping[str, object]) -> None:
    """Merge ``updates`` into the JSON object at ``path`` and write it key-sorted.

    The bundles come from a set and incremental runs append to the old file,
    so without sorting the key order would depend on load order and history.
    """
    current = _load_json_object(path)
    current.update(updates)
    path.write_text(
        json.dumps(dict(sorted(current.items())), ensure_ascii=False),
        encoding="utf-8",
    )


async def _load_story_variables(client: Client) -> dict[str, object]:
    # Read the selected version's TextAsset even when only Avg was requested.
    bundle = client.asset_to_bundle.get(STORY_VARIABLES_ASSET)
    if bundle is None:
        return {}

    bundle_path = await client.fetch_asset_bundle(bundle)
    container = f"dyn/{STORY_VARIABLES_ASSET}.json"
    env = UnityPy.load(bundle_path)
    asset = env.container[container].read()
    if not isinstance(asset, TextAsset):
        raise TypeError(f"{container!r} in {bundle!r} is not a TextAsset")
    variables = json.loads(m_script_to_bytes(asset.m_Script))
    if not isinstance(variables, dict):
        raise ValueError(f"Expected a JSON object for {container!r} in {bundle!r}")
    return variables


def _update_metadata(
    output_dir: Path,
    image_ppus: Mapping[str, float],
    story_variables: dict[str, object],
    effect_map: dict[str, str],
) -> None:
    path = output_dir / "metadata.json"
    current = _load_json_object(path)
    images = current.get("imagePpuMap", {})
    if not isinstance(images, dict):
        raise ValueError(f"Expected an imagePpuMap object at {path}")

    metadata = {
        "backgroundPpuMap": _load_json_object(output_dir / "background.json"),
        "imagePpuMap": dict(sorted({**images, **image_ppus}.items())),
        "storyVariables": story_variables,
        "effectMap": effect_map,
    }
    replace_file(path, json.dumps(metadata, ensure_ascii=False).encode())


def _compact_character_links(
    key: str, character_data: CharacterLinkData
) -> CharacterDataJson:
    groups: list[CharacterGroupJson] = []
    group_index_map: dict[str, int] = {}
    compact_array: list[CharacterArrayJson] = []

    for index, item in enumerate(character_data.array):
        render = item.render

        if isinstance(render, CharacterRenderFaceOverlay):
            group_data: CharacterGroupJson = {
                "mode": "face_overlay",
                "base": render.base,
                "faceRect": render.face_rect.to_json(),
            }
            group_key = json.dumps(group_data, ensure_ascii=False, sort_keys=True)
            group_index = group_index_map.get(group_key)
            if group_index is None:
                group_index = len(groups)
                groups.append(group_data)
                group_index_map[group_key] = group_index

            compact_array.append(
                {
                    "name": item.name,
                    "alias": item.alias,
                    "group": group_index,
                    "face": render.face,
                    "body": item.body,
                    "index": item.index,
                }
            )
        elif isinstance(render, CharacterRenderSingle):
            compact_array.append(
                {
                    "name": item.name,
                    "alias": item.alias,
                    "group": -1,
                    "image": render.base,
                    "body": item.body,
                    "index": item.index,
                }
            )
        else:
            raise ValueError(
                f"Unexpected render type `{type(render)!r}` for `{key}` "
                f"at index `{index}`"
            )

    result: CharacterDataJson = {
        "pos": character_data.pos.to_json(),
        "size": character_data.size.to_json(),
        "groups": groups,
        "array": compact_array,
    }
    if character_data.bodies is not None:
        result["bodies"] = character_data.bodies
    return result


async def unpack(
    env: UnityPy.Environment, unpacking_source: list[str], output_dir: Path
) -> tuple[dict[str, CharacterDataJson], dict[str, float], dict[str, float]]:
    character_links: dict[str, CharacterDataJson] = {}
    background_ppus: dict[str, float] = {}
    image_ppus: dict[str, float] = {}
    characters_dir = output_dir.joinpath("characters")

    for obj in env.objects:
        source = get_source(obj)
        if source not in unpacking_source:
            continue

        container_path = obj.container
        if container_path is None:
            continue

        if container_path.startswith(CHAR_CONTAINER_PREFIX):
            if obj.type.name == "MonoBehaviour":
                _extract_character_mono(
                    obj, container_path, character_links, characters_dir
                )
            continue

        if container_path.startswith(BG_CONTAINER_PREFIX):
            if sprite := read_obj(Sprite, obj):
                _extract_sprite(sprite, "background", container_path, output_dir)
                _collect_sprite_ppu(sprite, container_path, background_ppus)
            continue

        if container_path.startswith((IMAGE_CONTAINER_PREFIX, ITEM_CONTAINER_PREFIX)):
            if sprite := read_obj(Sprite, obj):
                _extract_sprite(sprite, "images", container_path, output_dir)
                if container_path.startswith(IMAGE_CONTAINER_PREFIX):
                    _collect_sprite_ppu(sprite, container_path, image_ppus)
            continue

        if container_path.startswith(CUTIN_CONTAINER_PREFIX):
            if sprite := read_obj(Sprite, obj):
                _extract_sprite(sprite, "cutin", container_path, output_dir)
            continue

    return character_links, background_ppus, image_ppus


def _effect_map(context: TaskContext) -> dict[str, str]:
    if avg_effects.name in context.failed_tasks:
        raise UpstreamFailed(f"{avg_effects.name} failed, effect index unavailable")
    effects_dir = avg_effects.raw_output_dir(context.client.config)
    return {
        key: f"avg/effects/{entry['file']}"
        for key, entry in read_effect_index(effects_dir).items()
    }


@task("Avg", priority=4, raw_subdir="avg")
async def avg(
    client: Client,
    output_dir: OutputDir,
    effect_map: Annotated[dict[str, str], Depends(_effect_map)],
    bundles: Annotated[
        set[str],
        changed_bundles(
            "avg/characters/",
            "avg/backgrounds/",
            "avg/images/",
            "avg/items/",
            "cutin/characters/",
            skip_if_empty=False,
        ),
    ],
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    image_ppus: dict[str, float] = {}
    if bundles:
        paths = await client.fetch_asset_bundles(sorted(bundles))
        resolved_paths = [path[1] for path in paths]
        resolved_filenames = [Path(path).name for path in resolved_paths]
        env = UnityPy.load(*client.anon_paths, *resolved_paths)
        character_links, background_ppus, image_ppus = await unpack(
            env, resolved_filenames, output_dir
        )

        # Keep this path available to deployed players during the transition.
        if background_ppus:
            _update_json_object(output_dir / "background.json", background_ppus)
        if character_links:
            _update_json_object(output_dir / "character.json", character_links)

    _update_metadata(
        output_dir, image_ppus, await _load_story_variables(client), effect_map
    )
