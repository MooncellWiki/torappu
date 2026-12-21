"""Encode the Unity object graph reachable from a single AVG effect prefab."""

import json
import math
import struct
import tarfile
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING, Any

import numpy as np
from UnityPy.classes import PPtr
from UnityPy.helpers.MeshHelper import MeshHandler

if TYPE_CHECKING:
    from UnityPy.classes import Texture2D
    from UnityPy.classes.generated import Mesh
    from UnityPy.files.ObjectReader import ObjectReader
    from UnityPy.files.SerializedFile import SerializedFile

SCHEMA_VERSION = 1


def _texture(texture: "Texture2D", files: dict[str, bytes]) -> dict[str, Any]:
    image = BytesIO()
    texture.image.convert("RGBA").save(image, format="PNG", compress_level=4)
    png = image.getvalue()
    # Two Unity textures can have identical pixels but different samplers.
    path = f"textures/{sha256(png).hexdigest()}.png"
    files[path] = png
    sampler = texture.m_TextureSettings
    return {
        "m_Name": texture.m_Name,
        "m_Width": texture.m_Width,
        "m_Height": texture.m_Height,
        "file": path,
        "m_ColorSpace": texture.m_ColorSpace,
        "m_MipCount": texture.m_MipCount,
        "m_TextureSettings": {
            "m_FilterMode": sampler.m_FilterMode,
            "m_Aniso": sampler.m_Aniso,
            "m_MipBias": sampler.m_MipBias,
            "m_WrapU": sampler.m_WrapU,
            "m_WrapV": sampler.m_WrapV,
            "m_WrapW": sampler.m_WrapW,
            "m_WrapMode": sampler.m_WrapMode,
        },
    }


def _mesh(mesh: "Mesh", index: int, files: dict[str, bytes]) -> dict[str, Any]:
    # MeshHandler also reads external .resS vertex buffers and compressed meshes.
    geometry = MeshHandler(mesh)
    geometry.process()
    prefix = f"meshes/{index}"
    attributes = {}
    for name in (
        "Vertices",
        "Normals",
        "Tangents",
        "Colors",
        *(f"UV{i}" for i in range(8)),
    ):
        values = getattr(geometry, f"m_{name}")
        if not values:
            continue
        path = f"{prefix}/{name}.f32"
        files[path] = np.asarray(values, dtype="<f4").tobytes()
        attributes[name] = {"file": path, "size": len(values[0])}

    submeshes = []
    for i, (sub, triangles) in enumerate(
        zip(mesh.m_SubMeshes, geometry.get_triangles(), strict=True)
    ):
        indices = np.asarray(triangles, dtype=np.int64) + (sub.baseVertex or 0)
        if indices.size and (
            indices.min() < 0 or indices.max() >= geometry.m_VertexCount
        ):
            raise ValueError(f"Invalid triangle index in mesh {mesh.m_Name!r}")
        path = f"{prefix}/{i}.u32"
        files[path] = indices.astype("<u4").tobytes()
        submeshes.append(path)
    return {
        "m_Name": mesh.m_Name,
        "vertexCount": geometry.m_VertexCount,
        "attributes": attributes,
        "subMeshes": submeshes,
    }


def _animation_frames(words: list[int]) -> list[dict[str, Any]]:
    """Expand Unity StreamedClip's packed time/count and per-curve polynomials."""
    data = memoryview(np.asarray(words, dtype="<u4")).cast("B")
    frames = []
    offset = 0
    while offset < len(data):
        time, count = struct.unpack_from("<fi", data, offset)
        offset += 8
        end = offset + count * 20
        if count < 0 or end > len(data):
            raise ValueError(f"Invalid StreamedClip key count {count} at {offset - 8}")
        keys = list(struct.iter_unpack("<i4f", data[offset:end]))
        frames.append({"time": time, "keys": keys})
        offset = end
    return frames


def _object_data(
    obj: "ObjectReader", index: int, files: dict[str, bytes]
) -> dict[str, Any]:
    match obj.type.name:
        case "Texture2D":
            return _texture(obj.parse_as_object(), files)
        case "Mesh":
            return _mesh(obj.parse_as_object(), index, files)
        case "Shader":
            # Keep the compiled shader as well as the information needed to
            # select a web shader and supply its material property defaults.
            path = f"shaders/{index}.bin"
            files[path] = obj.get_raw_data()
            shader = obj.parse_as_dict()
            parsed = shader["m_ParsedForm"]
            return {
                "m_Name": parsed["m_Name"],
                "m_PropInfo": parsed["m_PropInfo"],
                "m_Dependencies": shader["m_Dependencies"],
                "m_NonModifiableTextures": shader["m_NonModifiableTextures"],
                "file": path,
            }
        case "ParticleSystem":
            return {
                name: value
                for name, value in obj.parse_as_dict().items()
                if not name.endswith("Module") or value["enabled"]
            }
        case "AnimationClip":
            clip = obj.parse_as_dict()
            if "m_MuscleClip" in clip:
                stream = clip["m_MuscleClip"]["m_Clip"]["data"]["m_StreamedClip"]
                stream["frames"] = _animation_frames(stream.pop("data"))
            return clip
        case _:
            return obj.parse_as_dict()


def _tar(manifest: dict[str, Any], files: dict[str, bytes]) -> bytes:
    files["manifest.json"] = json.dumps(
        manifest, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, BytesIO(data))
    return buffer.getvalue()


def pack_effect(key: str, root: "ObjectReader") -> bytes:
    """Build one self-contained tar. References use archive-local object indices."""
    if root.type.name != "GameObject":
        raise TypeError(f"Expected a GameObject for {key!r}, got {root.type.name}")

    files: dict[str, bytes] = {}
    objects = []
    # Unity path IDs are file-local 64-bit integers, unsafe as JS numbers.
    # Assign the index before following children to handle back-references.
    pending = [root]
    indices = {(root.assets_file.name, root.path_id): 0}

    def encode(value: Any, source: "SerializedFile") -> Any:
        if isinstance(value, dict):
            if "m_PathID" in value and "m_FileID" in value:
                if not value["m_PathID"]:
                    return None
                target = PPtr(
                    assetsfile=source,
                    m_FileID=value["m_FileID"],
                    m_PathID=value["m_PathID"],
                ).deref()
                identity = (target.assets_file.name, target.path_id)
                if identity not in indices:
                    indices[identity] = len(pending)
                    pending.append(target)
                return {"$ref": indices[identity]}
            return {k: encode(v, source) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [encode(v, source) for v in value]
        # Stepped curves use infinite slopes. Emit strict JSON for JSON.parse.
        if isinstance(value, float) and not math.isfinite(value):
            if math.isnan(value):
                return "NaN"
            return "Infinity" if value > 0 else "-Infinity"
        return value

    for index, obj in enumerate(pending):
        try:
            data = _object_data(obj, index, files)
            objects.append(
                {"type": obj.type.name, "data": encode(data, obj.assets_file)}
            )
        except Exception as exc:
            raise ValueError(
                f"Cannot pack {key!r}: {obj.type.name} "
                f"{obj.assets_file.name}/{obj.path_id}: {exc}"
            ) from exc

    return _tar(
        {"schemaVersion": SCHEMA_VERSION, "key": key, "root": 0, "objects": objects},
        files,
    )
