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

## 内置任务列表

搭配 `-i` / `-e` 使用时请填写以下精确名称（区分大小写）：

| 优先级 | 任务名 |
| --- | --- |
| `0` | `GameData` |
| `1` | `BuildSkill`, `BuildingBuffIcon`, `FurnitureIcon`, `FurniturePreview`, `FurnitureTheme`, `ItemDemand`, `LevelArchive`, `Skill`, `StoryArchive`, `StoryNavigation`, `TileInfo` |
| `2` | `CharSpine`, `EnemyIcon`, `EnemyPrefabData`, `EnemySpine`, `ItemIcon`, `RoguelikeTopicItempic`, `TrapInfo` |
| `3` | `Audio`, `CampLogo`, `CharArts`, `CharAvatar`, `CharIllustLayout`, `CharPortrait`, `EliteIcon`, `MixStory`, `PlayerAvatar`, `PotentialIcon`, `ProfessionIcon`, `ProfessionLargeIcon`, `RarityIcon`, `SkinKV`, `SpecializedIcon`, `SubProfessionIcon`, `UniEquipDirection`, `UniEquipExtraType`, `UniEquipImage`, `UniEquipImageSmall`, `UniEquipType` |
| `4` | `Avg`, `MapPreview`, `MedalIcon` |
| `5` | `MedalDIY`, `Video` |

## PRTS 剧情导航

`GameData` 完成后，`StoryNavigation` 生成一份静态索引，访问路径为
`/assets/story_navigation/index.json`。已有解包数据时，可单独执行
`torappu run <CLIENT_VERSION> <RES_VERSION> -i StoryNavigation` 重新生成。

顶层包含格式版本 `version`（当前为 1）、资源版本 `resVersion` 和有序的 `chapters`。
每章含 `id`、`category`、`name`、`code`、`items`。每个条目对应一关或一段独立剧情。
以 TW-1 为例，同一关的行动前后合并在一行。

```json
{
  "code": "TW-1",
  "name": "缄默不言",
  "parts": [
    {"label": "行动前", "page": "TW-1 缄默不言/BEG", "path": "activities/act11d0/level_act11d0_01_beg"},
    {"label": "行动后", "page": "TW-1 缄默不言/END", "path": "activities/act11d0/level_act11d0_01_end"}
  ]
}
```

分类依次为主线 `main`、支线 `sidestory`、故事集 `vignette`、集成战略 `roguelike`、
生息演算 `sandbox`、四月辑录 `april` 和特殊剧情 `special`。主线按章节号、支线和故事集按首次开放时间排序。
章内按回顾或玩法档案中的首次出现顺序排列。
`page` 是 PRTS 页面标题，`path` 是相对 `story/` 的小写剧本路径，省略 `.txt`。历史剧本可能已从当期资源中移除。

任务沿用 [Ptilopsis_Bot](https://github.com/MooncellWiki/Ptilopsis_Bot/tree/33e16775b1a0dfb6c00fdbeb942f9eecbae3c424/ptilopsis/jobs)
的命名规则，离线推导页名。在 [`story_navigation.json`](../../torappu/core/tasks/story_navigation.json)
中维护页名修正、隐藏条目、四月辑录和历史章节等特例。旧版本不会覆盖新索引。
如果已有页面从新索引中消失，任务报错并保留原文件，此时需检查是否有遗漏或改名。
