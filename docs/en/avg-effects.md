# Story effect archives

English | [简体中文](../zh-CN/avg-effects.md) · [CLI and tasks](usage.md)

```bash
# Export all effect archives
torappu run <CLIENT_VERSION> <RES_VERSION> -i AvgEffects

# Update archives using AssetBundle changes between two releases
torappu run <CLIENT_VERSION> <RES_VERSION> -i AvgEffects \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# Also refresh story images and avg/metadata.json
torappu run <CLIENT_VERSION> <RES_VERSION> -i AvgEffects,Avg
```

`AvgEffects` locates prefabs through the resource manifest. Each prefab gets one self-contained, uncompressed USTAR archive, even when prefabs share a source AssetBundle or use the same textures. The HTTP server can negotiate transfer compression.

## Lookup

1. Expand script variables using their original spelling in `storyVariables` from `avg/metadata.json`. Lowercase the resulting resource name.
2. Prefix it with `battle/` for `Effect`, `background/` for `BgEffect`, or `image/` for `ImgEffect`. An example key is `battle/avg_daoguang_spark_01_mid`.
3. Build the path relative to `asset/raw/` as `avg/effects/<category>/<name>.avgfx.tar`, for example `avg/effects/battle/avg_daoguang_spark_01_mid.avgfx.tar`. You can run `AvgEffects` independently of `Avg`, which writes `avg/metadata.json`.

The CG assigned at runtime by `ImgEffect` still comes from the existing images. Separate `CameraEffect` filters are outside these prefab families.

## Archive format v1

The UTF-8 `manifest.json` contains `schemaVersion`, the effect `key`, an `objects` array and the root GameObject index `root`. Each object has a `type` and `data`. Fields follow Unity naming. Pointers become `null` or `{"$ref": n}` referencing object number n in the same array. Cycles are possible.

- The graph retains nodes, transforms, components, script types, materials, animation controllers and curves. Disabled particle modules are omitted. Non-finite floats use the strings `"Infinity"`, `"-Infinity"` and `"NaN"`. Each entry of `m_StreamedClip.frames` holds `time` and `keys`. A key contains the curve index followed by four polynomial coefficients.
- `Texture2D.file` points to an RGBA PNG. Identical PNGs share an entry within the archive. Each texture retains its own sampler settings and color space.
- Each `Mesh.attributes` entry gives a `file` of little-endian float32 values and a component count `size` per vertex. Each `subMeshes` path holds little-endian uint32 triangle indices with the base vertex offset applied. Coordinates and UVs use Unity conventions.
- `Shader` includes the name, property defaults and a `file` containing the original Unity shader data. A web player needs its own implementation of the shader.

`assets/avg/unity default resources` contains only the Cube, Sphere, Plane and Quad meshes (PathIDs 10202, 10207, 10209 and 10210) from the Android client's Unity 2021.3.38f1 built-in resources. Include this file when using a custom `ASSETS_DIR`.

## Incremental updates

Incremental runs use the hot update list diff to rebuild effects whose source AssetBundle or transitive dependencies changed. For shared `anon/*` bundles with short signatures, the task compares the name, short signature and unpacked size. It also rebuilds individual missing archives.

Use the last successful export as the baseline. After changing the built-in meshes or the archive format, omit `-c` and `-r` for a full export. Also bump `SCHEMA_VERSION` when changing the format.

Once all selected effects have packed successfully, the task atomically replaces each archive whose content changed. Invalidate those URLs on deployment or enable cache revalidation.
