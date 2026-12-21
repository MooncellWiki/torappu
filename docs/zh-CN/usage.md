# 命令行、输出目录与内置任务

[English](../en/usage.md) | 简体中文 · [返回 README](../../README.zh-CN.md)

## 运行解包流水线（`torappu run`）

```bash
# 全量解包指定版本
torappu run <CLIENT_VERSION> <RES_VERSION>

# 对比上一版本做增量解包（-c 和 -r 需同时传入）
torappu run <CLIENT_VERSION> <RES_VERSION> \
  -c <PREV_CLIENT_VERSION> -r <PREV_RES_VERSION>

# 只运行指定任务，或排除部分任务（逗号分隔，严格区分大小写）
torappu run <CLIENT_VERSION> <RES_VERSION> -i GameData,CharArts,MapPreview
torappu run <CLIENT_VERSION> <RES_VERSION> -e Audio,Video
```

- 任务按优先级从小到大执行，同一优先级的任务并发运行。
- 单个任务报错不会中断其他无关任务；依赖它的下游任务会自动跳过并输出告警，最终进程以退出码 `1` 结束。

## 资源反查与结构导出（`torappu lookup`）

用于查询某个资源属于哪个 AssetBundle、复用本地缓存下载，或导出 Unity Prefab 的 typetree 结构（方便逆向分析）：

```bash
# 按子串搜索资源名（最多显示 50 条，输出 asset<TAB>bundle）
torappu lookup --search turdus

# 仅查看映射关系与包体信息，不下载
torappu lookup --resolve-only charpack/char_4224_turdus.ab

# 下载对应包并导出所有 GameObject / MonoBehaviour 的 typetree
torappu lookup --dump /tmp/dump "battle/prefabs/[uc]projectiles/projectile_chr_turdus"

# 指定资源版本快照（默认使用本地最新快照）
torappu lookup --res 26-08-07-14-53-29_30b8f0 --dump /tmp/dump <ASSET_OR_BUNDLE>
```

| 选项 | 说明 |
| --- | --- |
| `--res <RES_VERSION>` | 指定目标资源版本（本地未同步过的版本也能直接查询） |
| `--resolve-only` | 仅打印归属关系，不下载（不能与 `--dump` 同时使用） |
| `--search` | 将参数视为不区分大小写的子串进行搜索 |
| `--dump <DIR>` | 将 `index.json` 及各 MonoBehaviour 的 JSON 导出到 `<DIR>/<包名>/` |
| `--verbose` | 保留配置的日志级别（默认仅输出 `WARNING` 及以上） |

## 输出目录结构

默认输出在 `storage/` 下（可通过 `STORAGE_DIR` 修改）：

```text
storage/
├── assetbundle/                # 下载缓存的 AssetBundle
├── hot_update_list/            # 各版本热更清单缓存
└── asset/
    ├── gamedata/
    │   ├── <res_version>/      # 解码后的配置表、关卡、Lua、剧本等
    │   ├── latest -> <res>     # 指向最新解码版本的软链接（非 Windows）
    │   ├── all/levels/         # 跨版本累积保留的最新关卡数据
    │   └── all/story/          # 跨版本累积保留的最新剧本正文
    └── raw/
        ├── story_navigation/index.json  # PRTS 剧情导航
        ├── itemDemand.json     # ItemDemand 输出
        └── <subdir>/           # 各类图片、音频、视频、Spine 等解包产物
```

[剧情特效归档与索引格式](avg-effects.md)

## 内置任务列表

搭配 `-i` / `-e` 使用时请填写以下精确名称（区分大小写）：

| 优先级 | 任务名 |
| --- | --- |
| `0` | `GameData` |
| `1` | `BuildSkill`, `BuildingBuffIcon`, `FurnitureIcon`, `FurniturePreview`, `FurnitureTheme`, `ItemDemand`, `LevelArchive`, `Skill`, `StoryArchive`, `StoryNavigation`, `TileInfo` |
| `2` | `CharSpine`, `EnemyIcon`, `EnemyPrefabData`, `EnemySpine`, `ItemIcon`, `RoguelikeTopicItempic`, `TrapInfo` |
| `3` | `Audio`, `AvgEffects`, `CampLogo`, `CharArts`, `CharAvatar`, `CharIllustLayout`, `CharPortrait`, `EliteIcon`, `MixStory`, `PlayerAvatar`, `PotentialIcon`, `ProfessionIcon`, `ProfessionLargeIcon`, `RarityIcon`, `SkinKV`, `SpecializedIcon`, `SubProfessionIcon`, `UniEquipDirection`, `UniEquipExtraType`, `UniEquipImage`, `UniEquipImageSmall`, `UniEquipType` |
| `4` | `Avg`, `MapPreview`, `MedalIcon` |
| `5` | `MedalDIY`, `Video` |
