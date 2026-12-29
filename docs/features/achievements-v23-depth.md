# 影迷成就 V2.3 · 策展质感、内容纵深与进阶里程碑

Status: Done
Last updated: 2026-12-29
Related: [V1 影迷成就](cinephile-achievements.md) · [V2 专属成就](cinephile-achievements-v2.md) · [V2.1 系列与推荐](curated-achievements-v21.md) · [API 契约](../api.md#library-achievements-v2)

## 1. 目标与范围

本次交付对应规划中的**阶段 A（质感与地基）**与**阶段 C（内容纵深）**，完全基于本地事实与观影记录运行，无需外部 AI Key 或云端服务：

1. **阶段 A · 离线策展词库、矢量印记与片库覆盖反哺**
   - 在 [badgeText.ts](../../frontend/src/components/achievements/badgeText.ts) 补齐 18 个主类型（保留 `Mystery` 原有专属文案）、11 个经典年代（1920s–2020s）与 20 个主要电影国家/地区的中英文离线策展名与称号，条件文案仍严格陈述确定性事实。
   - 强化 [LibraryPin.tsx](../../frontend/src/components/achievements/LibraryPin.tsx) 的二级工艺细节：`country`/`combo` 刻印两位 ISO 地区码、`director`/`genre`/`eras` 刻印目标档位、`series` 刻印罗马数字部数，已达成进阶的专属徽章在顶部冠位叠加阶数星标。
   - 在 `/profile/v2/achievements` 目录响应中增加匿名片库覆盖计数 `coverage`（`unmatched`、`missing_year`、`missing_country`、`missing_genre`、`unverified_directors`、`open_identity_reviews`），并在「更多专题」中给出轻量诊断提示与直达身份复核/确认导演/片单的入口。

2. **阶段 C · 核验目录数据化、经典徽章扩容（A13–A20）与自选进阶里程碑**
   - 将 [achievement_catalog.py](../../backend/app/services/achievement_catalog.py) 抽离为带 schema 校验的离线版本化目录 [achievement_catalog_v1.json](../../backend/app/services/achievement_catalog_v1.json)：保留 V2.1 既有 7 份片单不变，扩充至 **30 份经 Wikidata 实证 TMDB/IMDb ID 的核验片单**（21 份经典正传系列 + 9 份影史精选展映）与 **12 项精选组合专题**。
   - 新增 **8 枚经典光影珐琅徽章（`A13`–`A20`）**，覆盖低中门槛阶梯与 5X49 独有的日记/谱系记忆玩法，并配套 8 枚透明 RGBA WebP 素材。
   - 新增 [迁移 v18](../../backend/app/migrations/versions/v0018_achievement_milestones.py) 与 `library_achievement_milestone` 表，允许用户为已达标的专属动态专题（`director`/`country`/`genre`/`decade`/`combo`/`eras`）手动开启下一档进阶里程碑（`3→5→8→10→20→30→50` 部或 `3→5→10` 年代）。**原冻结目标、解锁状态与佩戴称号永久不受影响，且进阶不占用 6 个活跃专题槽位。**

## 2. 新增经典徽章目录（A13–A20）

| ID | 名称 | 系列 | 稀有度 | 确定性判定规则 |
| --- | --- | --- | --- | --- |
| A13 | 初入光影 / Ten Reels In | 银幕人生 | 普通 | 10 部不同有效已看电影 |
| A14 | 半百胶片 / Fifty Frames | 银幕人生 | 稀有 | 50 部不同有效已看电影 |
| A15 | 初识作者 / First Auteur | 作者电影 | 普通 | 同一位已确认导演（已验证外部 ID 或本地已确认）执导的 3 部不同电影；锁定首次达标导演 |
| A16 | 越过国界 / Five Borders | 世界电影 | 普通 | 观看范围覆盖 5 个不同国家或地区；支持地区筛选 |
| A17 | 暗房手记 / Darkroom Notes | 银幕人生 | 稀有 | 10 部不同已看电影写下非空观影短评；支持新建或编辑日记补写实时解锁与清空回退 |
| A18 | 多年以后 / Years Later | 穿越时空 | 史诗 | 同一部电影存在两条可靠日期间隔至少 365 天的确认观影记录（`year` 精度保守要求间隔 ≥ 2 年，`unknown` 不参与） |
| A19 | 光影回响 / Cinematic Echoes | 电影谱系 | 史诗 | 看过两部在电影谱系中通过事实或用户已审核关系直接相连的电影；忽略仅 AI 提议或已隐藏关系 |
| A20 | 黄金时代 / Golden Age | 穿越时空 | 稀有 | 5 部上映年份在 1870–1959 年之间的电影 |

- `A12`、`A17`、`A18` 属于重看/日记补记类徽章，不抢占首屏「今晚看什么」的新片推荐位；在对应详情页提供专属候选影片。
- 经典通知领取 `claim_classic` 同步核验触发 `Viewing` 仍有效未删除，与 V2 专属领取语义保持一致。
- [achievement_facts.py](../../backend/app/services/achievement_facts.py) 通过单条 `viewing_memory_facts` SQL 合并 A12/A15 触发片、A17 短评和 A18 跨年间隔扫描，并对单徽章读取按 `for_badge` 跳过无关辅助查询，保持原有 ≤ 11 条 SQL 预算。

## 3. 核验片单扩展（v1 目录共 30 份）

保留 V2.1 既有 7 份片单（`series/godfather`、`series/infernal`、`series/rings`、`series/future`、`series/before`、`series/colors`、`showcase/wave`），新增 23 份片单（全部 TMDB ID `P4947` 与 IMDb ID `P345` 于 2026-12-29 对照 Wikidata 实证核验，且 `source_url` 均受 `TRUSTED_SOURCE_HOSTS` 白名单约束）：

- **新增经典正传系列（15 份）**：黑暗骑士三部曲、黑客帝国三部曲（1999–2003）、镖客三部曲、复仇三部曲、血与冰淇淋三部曲、阿普三部曲、父亲三部曲、科克尔三部曲、星球大战正传三部曲、玩具总动员三部曲（1995–2010）、夺宝奇兵三部曲、谍影重重三部曲（2002–2007）、罗西里尼战争三部曲、伯格曼信仰三部曲、奥斯陆三部曲。
- **新增影史精选展映（8 份）**：意大利新现实主义 · 街头纪事、台湾新电影 · 乡愁三章、日本电影黄金年代 · 三位大师、德国表现主义 · 暗影三幕、香港电影 · 浮城三章、新好莱坞 · 七十年代三幕、捷克新浪潮 · 荒诞与诗、北欧大师 · 冬日三幕。
- **新增组合专题（6 项，共 12 项）**：台湾剧情片、英国犯罪片、日本恐怖片、美国 · 1970 年代、意大利 · 1960 年代、香港 · 1990 年代。

## 4. 进阶里程碑设计（Schema v18）

- 新增独立表 `library_achievement_milestone`（`entry_id` 主键外键级联删除、`active_goal`、`achieved_goals`、`trigger_viewing_id`、`awarded_at`、`claimed`、`updated_at`），不修改 `library_achievement.goal` 或触发其 `initial_size >= goal` 约束。
- 新增 `PUT /profile/v2/achievements/{key}/milestone`，接受 `{"action": "advance" | "cancel"}`：
  - 仅在基础目标已解锁、未收起且当前片库可达下一档时允许开启；
  - 观影写入通过 `capture_library_viewing` 核验（含导演/类型规范合并别名追踪），跨越进阶目标后记录触发记录并在统一 `/notifications/claim` 中推送一次通知；
  - 撤回观影跌破进阶目标时仅回退进阶阶数，不撤销已解锁的基础徽章和已佩戴称号。
- 备份恢复与全清数据（`clear_all_data`）均完整涵盖新表。

## 5. 验证与剩余风险

- 自动化验证覆盖：后端全量迁移与成就测试套件（含 A13–A20、v18 进阶生命周期、覆盖率诊断与 JSON 目录校验）、前端单测 / lint / typecheck / build、以及 Playwright 真实 API 浏览器测试（含 20 枚透明徽章、片库覆盖提示与二阶进阶闭环）。
- **剩余风险**：真实个人片库下的身份覆盖率、大型片库实际写入耗时与用户实机体验仍需在个人环境持续观察；`A13`、`A14`、`A18`、`A19`、`A20` 五枚徽章在图像模型配额暂不可用时采用分层光影珐琅 SVG 渲染为透明 RGBA WebP，后续如希望统一替换成照片级模型生成图可直接原地替换对应 `.webp` 文件而不影响任何代码或规则。
