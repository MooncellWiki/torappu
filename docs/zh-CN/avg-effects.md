# 剧情特效归档

[English](../en/avg-effects.md) | 简体中文 · [命令行与任务](usage.md)

```bash
# 全量生成特效包
torappu run <CLIENT_VERSION> <RES_VERSION> -i AvgEffects

# 按两个资源版本的 AssetBundle 差异增量更新
torappu run <CLIENT_VERSION> <RES_VERSION> -i AvgEffects \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# 同时刷新剧情图片和 avg/metadata.json
torappu run <CLIENT_VERSION> <RES_VERSION> -i AvgEffects,Avg
```

`AvgEffects` 按资源清单定位预制体。即便多个预制体来自同一个 AssetBundle，或使用相同贴图，每个特效也各有一份完整的未压缩 USTAR。传输压缩可交给 HTTP 服务协商。

## 查找特效包

1. 用脚本中的原始拼写在 `avg/metadata.json` 的 `storyVariables` 中展开变量，将资源名转为小写。
2. 依次按 `Effect`、`BgEffect`、`ImgEffect` 对应的 `battle/`、`background/`、`image/` 前缀拼出键。例如 `battle/avg_daoguang_spark_01_mid`。
3. 按 `avg/effects/<类别>/<特效名>.avgfx.tar` 拼出相对 `asset/raw/` 的路径，例如 `avg/effects/battle/avg_daoguang_spark_01_mid.avgfx.tar`。`AvgEffects` 和生成 `avg/metadata.json` 的 `Avg` 可独立运行。

`ImgEffect` 运行时指定的 CG 仍从原有图片资源读取。独立的 `CameraEffect` 滤镜不属于上述预制体。

## 归档格式 v1

`manifest.json` 为 UTF-8 JSON。`schemaVersion` 是格式版本，`key` 是特效键，`root` 是根 GameObject 在 `objects` 数组中的下标。数组元素含 `type` 和 `data`。字段沿用 Unity 命名，空指针变为 `null`，其他指针变为 `{"$ref": n}`，指向同一数组的第 n 项。引用可能成环。

- 保留节点、变换、组件、脚本类型、材质、动画控制器和曲线。省略禁用的粒子模块。非有限浮点数以字符串 `"Infinity"`、`"-Infinity"`、`"NaN"` 表示。`m_StreamedClip.frames` 中每帧包含 `time` 和 `keys`，每个键为曲线索引和四个多项式系数。
- `Texture2D.file` 指向包内 RGBA PNG。同包相同 PNG 只存一份，各纹理保留自己的采样参数和色彩空间。
- `Mesh.attributes` 按属性给出 `file` 和每个顶点的分量数 `size`，数据为小端 float32。每个 `subMeshes` 条目指向小端 uint32 三角形索引，已加上基准顶点偏移。保留 Unity 坐标和 UV。
- `Shader` 提供名称、属性默认值和指向原始 Unity 着色器数据的 `file`。Web 播放器需自行实现对应着色器。

`assets/avg/unity default resources` 来自 Android 客户端的 Unity 2021.3.38f1 内置资源，仅保留 Cube、Sphere、Plane、Quad 四个 Mesh（PathID 10202、10207、10209、10210）。定制 `ASSETS_DIR` 时一并复制此文件。

## 增量与发布

增量运行使用热更新清单的差异。源 AssetBundle 或任一递归依赖发生变化时，重新打包受影响的特效。对于只有短签名的 `anon/*` 共享包，按包名、短签名和解包大小判断变化。缺少归档时只补建缺失的文件。

以最近一次成功导出的版本为增量基准。修改内置网格或导出格式后，省略 `-c` 和 `-r` 执行全量导出。格式变更时还应更新 `SCHEMA_VERSION`。

本批特效全部打包成功后，任务逐个原子替换内容有变化的归档。发布时请刷新相应 URL 的缓存或启用缓存再验证。
