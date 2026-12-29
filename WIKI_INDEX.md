# 漫剧老李 AIGC 全流程 Skill · LLM Wiki 检索总图（`WIKI_INDEX.md`）

> **使用方式（Karpathy LLM Wiki 检索协议）**：本包共收录 **139** 份活跃规则词条。Agent 执行任务时**严禁首轮全量通读全部文件**——请先用 3 秒扫描本索引，或运行 `python3 short-drama-director/scripts/wiki_engine.py --query "<关键词>"` 精准命中 **3–5 份**目标词条后按需打开阅读。

## 一、高频实操场景直达地图（Scenario Jump Map）

| 遇到什么需求 / 痛点 | 直达权威词条（路径） | 查阅重点 |
|---|---|---|
| **开场立项 / 3 组 8 项前置锁** | `short-drama-director/SKILL.md` | 确认 8 项必选锁（含市场合规/场景三选一/素描故事板；交付统一走迷你工作台）与锁凭证落盘 |
| **单张 16:9 场景图 / 五宫格同室锁 / 彩棋白模 / 融合图** | `sd-asset-engine/references/scene-grid-template.md` | §三 五视图同室物理常量硬锁；§10.0 单张16:9；§10.3 彩棋白模 |
| **单实体道具设定图（防双手锯/多实体）** | `sd-asset-engine/references/prop-template.md` | 默认 16:9 单实体纯净静物图规范 |
| **角色定妆板（四格 / 八格）与防撞脸** | `sd-asset-engine/references/character-portrait-templates.md` | 角色面部标记、五官锁定与声纹标签 |
| **短剧快节奏分镜（15s 6-7镜 / 30s 12-14镜）** | `short-drama-director/references/wenxi-wuxi-storyboard-logic.md` | §六 对齐实测快切节奏、打破一镜一句与防模型降速三招 |
| **T1–T5 五阶战力打斗与六维动作运镜** | `sd-combat-engine/references/tier-and-finisher-system.md` | §〇·补 T1-T5 路由、1-1.5s 极速接战、单镜2-3招、六维运镜与合规受力 |
| **玄幻 R3 大招与法宝群战** | `sd-xuanhuan-engine/references/core-combat-laws.md` | T3 建筑/T4 山峰/T5 法则级破坏与三层延迟能量 |
| **多段跨段站位防漂移与空间交接卡** | `short-drama-director/references/cross-segment-spatial-handoff.md` | G8-HANDOFF 跨段空间交接卡与机位侧/固定可见锚 |
| **成片穿帮防治与防分身双标站位** | `short-drama-director/references/blooper-prevention-playbook.md` | 高频实拍穿帮拦截与顶部单次 @图N 绑定 |
| **Seedance 2.6 / 2.5 / 2.0 七段式投喂与清洗** | `short-drama-director/references/model-adapters.md` | 七段式权威骨架、台词语音与负面词收口 |
| **迷你工作台（模型拉取一键生图 + 剪映草稿直连）** | `short-drama-director/scripts/board_studio.py` | 本地零依赖画板、模型接口生图、剪映草稿直写与 ffmpeg 粗剪 |

## 二、全包八大主题域原子词条索引

### 01 · 立项锁控与总控路由（30 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-asset-engine/SKILL.md` | sd-asset-engine · 资产生图引擎 | 角色定位 / 与总控的关系（共享契约，禁止另立） / 触发词 | `asset-delivery-modes.md`, `asset-first-pipeline.md`, `asset-spatial-ledger.md` |
| `sd-combat-engine/SKILL.md` | sd-combat-engine · 打戏分镜专精引擎 | 角色定位 / 与总控 short-drama-director / 触发与调用时机 | `blocking-direction.md`, `combat-cheatsheet.md`, `combat-construction.md` |
| `sd-decision-engine/SKILL.md` | sd-decision-engine · 决策引擎（导演选型依据层） | 角色定位 / 与总控的关系（套装契约） / 术语口径（最高优先级） | `camera-specs-15rules.md`, `context-mapping.md`, `emotion-anchor-table.md` |
| `sd-decision-engine/references/context-mapping.md` | 情境映射库（Context Mapping · E01~E15 + 80/15/5 权重） | 定位与边界 / 80/15/5 权重机制（核心） / 基础情境速查表（12 个 ID） | `camera-specs-15rules.md`, `emotion-anchor-table.md`, `forbidden-zone-whitelist.md` |
| `sd-decision-engine/references/emotion-anchor-table.md` | 情绪锚点表（Emotion Anchor Table · 6 列标准格式） | 这是什么 / 解决什么问题 / 标准格式（6 列） / 硬约束（违反即重做） | `context-mapping.md`, `emotion-beat-curve.md` |
| `sd-decision-engine/references/forbidden-zone-whitelist.md` | 构图雷区白名单库（Forbidden Zone · A/B 双态系统） | 两类雷区的本质区别 / A 类 · 艺术性雷区（7 条 · 可解锁） / B 类 · 工程性雷区（7 条 · 永不解锁） | `prompt-feeding-checklist.md` |
| `sd-feed-engine/SKILL.md` | sd-feed-engine · 投喂引擎（交付层 · 最后一道关） | 角色定位 / ★ 三维镜头物理 4 公理（P3→P4 源头统一 / 与总控的关系（套装契约） | `asset-delivery-modes.md`, `asset-mapping-and-rules.md`, `director-param-library.md` |
| `sd-qc-engine/SKILL.md` | sd-qc-engine · 成片质检与连续性管理专精引擎 | 角色定位 / 与总控的关系（权威边界，必读） / 触发与路由 | `asset-delivery-modes.md`, `continuity-ledger.md`, `editing-transition-gate.md` |
| `sd-real-engine/SKILL.md` | sd-real-engine · 真人写实打斗专精引擎 | 角色定位 / 与总控 short-drama-director / 触发与调用时机 | `blocking-direction.md`, `camera-action-specs.md`, `combat-intensity-guardrails.md` |
| `sd-recon-engine/SKILL.md` | sd-recon-engine · 素材采风与对标情报引擎（〇·1 素材来源锁 · 轻量版） | 角色定位 / 与总控和套装的关系 / 触发词与进入 | `intel-card.md`, `recon-evidence.md`, `source-ladder.md` |
| `sd-recon-engine/references/intel-card.md` | 对标情报卡（intel-card） | · 这是什么 / · 十三项字段总表 / · 逐字段填写口径 | `recon-evidence.md`, `source-ladder.md` |
| `sd-recon-engine/references/recon-evidence.md` | 采风证据纪律（recon-evidence） | · 为什么单独写一份纪律 / · 六条铁律 / · 分级判定速查（判"这算几手"） | `intel-card.md`, `source-ladder.md` |
| `sd-recon-engine/references/source-ladder.md` | 短剧信源分级清单（source-ladder） | · 怎么用这份清单 / · 三级分级判定口径 / · 国内信源 | `intel-card.md`, `recon-evidence.md` |
| `sd-script-engine/SKILL.md` | sd-script-engine · 剧本创作与小说改编引擎 | 角色定位 / 与总控和套装的关系 / 触发词与进入 | `dialogue-naturalization.md`, `episode-planning.md`, `external-script-polish.md` |
| `sd-storyboard-engine/SKILL.md` | sd-storyboard-engine · 分镜引擎（短剧视感版） | 角色定位 / 与总控的关系（套装契约） / 术语口径 | `blocking-direction.md`, `crowd-behavior-direction.md`, `duration-and-pacing-law.md` |
| `sd-xuanhuan-engine/SKILL.md` | sd-xuanhuan-engine · 玄幻仙侠打戏专精引擎 | 角色定位 / 与总控 short-drama-director / 触发与调用时机 | `arsenal-moves-library.md`, `arsenal-parameter-library.md`, `blocking-direction.md` |
| `short-drama-director/SKILL.md` | 漫剧老李 AIGC 全流程 Skill · V9.5.25 正式版（四层纵深架构 · 全平台… | 🔥 出稿前 9 条烧钱 P0 硬红线（任一触发即 / ★ 使用入口（先读这条 · 用户视角） / ·补、 快速加载与宿主预算路由（省上下文 · 零 | `3.md`, `acting-direction.md`, `agent-platform-adapters.md` |
| `short-drama-director/references/agent-platform-adapters.md` | 多平台 Agent 架构与国产工作流适配规范 (Multi-Agent Platform Ad… | 平台差异与核心适配机制 / 平台专属适配规范 / 全平台通用指令路由一览 | `aspect-ratio-adaptation.md` |
| `short-drama-director/references/asset-first-pipeline.md` | AI 短剧全流程 Asset-First 六阶段生产管线 (Asset-First Pipel… | 核心原则（铁律） / 六阶段总览 / P2 数字资产包执行细则 | `agent-platform-adapters.md`, `aspect-ratio-adaptation.md`, `asset-delivery-modes.md` |
| `short-drama-director/references/master-handbook.md` | 漫剧老李 AIGC 全流程导演手册（V9.5.25 · 总控精简下沉权威） | 核心工业法则全集（法则 1~28） | `aspect-ratio-adaptation.md`, `asset-delivery-modes.md`, `asset-first-pipeline.md` |
| `short-drama-director/references/platform-safety-compliance-guide.md` | AI 视频平台安全风控规避与物理合规转译指南 (Platform Safety Complia… | 风控敏感词与合规安全转译字典 / ★ 广电 16 号令与 12.1 微短剧专项治理 | — |
| `short-drama-director/references/production-ledger-handbook.md` | 《剧组资产图册》与工业化台账总控规范 (Production Ledger Handbook) | 资产图册核心架构（Markdown 标准结构） / 六大资产标准化编码规范 / 指令交互与输出流程 | `asset-delivery-modes.md`, `asset-first-pipeline.md`, `asset-spatial-ledger.md` |
| `short-drama-director/references/style-bible/director-param-library.md` | 影调美术卡参数库 · 24 张全量参数源（I 画风锁 · 7 视觉槽位 + 禁项） | 张影调美术卡全量参数表 | `style-prefix-blocks.md` |
| `short-drama-director/references/style-bible/director-style-catalog-74.md` | 影调美术卡总览目录（24 张 · 6 大赛道 × 4 细分 · I 锁选卡表） | 6 大赛道 × 24 张影调美术卡全表 / 选卡与使用说明 | `style-prefix-blocks.md` |
| `short-drama-director/references/style-bible/director-to-prompt-protocol.md` | 导演风格 → 提示词植入规程（I 画风锁落地的核心件：转译 + 植入 + 校验） | 先明确：导演名为什么不能直接用（这一步不是多余的 / 两层五段架构（名字在哪一层、参数在哪一层） / 一个导演风格的完整拆分结构（11 槽位） | `director-param-library.md`, `director-style-catalog-74.md`, `style-bible-spec.md` |
| `short-drama-director/references/style-bible/style-archetype-taxonomy.md` | 风格原型分类法（六原型 × 七个NOT × 九类独立视觉变量） | 风格识别公式（识别用 · 不进提示词） / 六个风格原型 × 七个 NOT（跑偏点） / 九类独立视觉变量（描述任何风格的通用坐标系） | `director-param-library.md`, `director-style-catalog-74.md`, `style-lock-protocol.md` |
| `short-drama-director/references/style-bible/style-bible-spec.md` | 画风锁交付规范（选项层 → 交付层 · C23 判据 · 实拍复盘教训） | 两层架构铁律 / 段 8 / 段 9 植入出口 / 三条硬规则（选定即冻结的全流程纪律） | `director-param-library.md`, `director-to-prompt-protocol.md`, `style-lock-protocol.md` |
| `short-drama-director/references/style-bible/style-fit-and-combat-matrix.md` | 24 张影调美术卡 × 题材与打斗/特效适配矩阵 | 强动作/高燃打戏推荐档（打斗 ★2~★3，共 1 / 文戏/情感/日常/轻喜专精档（打斗 ★0~★1， | — |
| `short-drama-director/references/style-bible/style-lock-protocol.md` | I 画风锁（方案通称 F 锁）· 影调美术卡选择与冻结规程 | 前置锁位置与冻结规则 / 6 大画风赛道与 24 张影调美术卡分组表（与引 / 落位与零越界铁律 | `style-prefix-blocks.md` |
| `short-drama-director/references/style-bible/style-prefix-blocks.md` | 影调美术前缀块 · 24 张可粘贴成品（I 画风锁交付层） | T1 · 国漫 3D 赛道（次世代国漫3D半写实 / T2 · 2D 动漫与手绘赛道（日系赛璐璐/2. / T3 · 古装武侠与年代实拍赛道（冷峻武侠/厚重 | `style-lock-protocol.md` |

### 02 · 剧本开发与台词节奏（13 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-script-engine/references/dialogue-naturalization.md` | 台词拟人化引擎（Dialogue Naturalization · ★权威） | 先读：本文件管什么，不管什么 / 称呼系统（★ 本包空白 · 最高优先） / 书面语 → 口语（★ 先分题材，口径不同） | `18_20261013.md`, `acting-direction.md`, `dialect-voice-control-dictionary.md` |
| `sd-script-engine/references/episode-planning.md` | 观众留存分集规划 | 岗位定位与边界 / 模式门禁与上游门禁 / 九遍策划流程 | `segment-splicing.md`, `six-stage-pipeline.md`, `story-bible-and-ip.md` |
| `sd-script-engine/references/external-script-polish.md` | 外部剧本润色层（EXTERNALSCRIPTPOLISH · 剧本适配前置环节） | 这一层为什么必须存在（结构性断链） / 触发条件（何时必须走润色层） / 润色边界（硬约束 · 不可越权） | `episode-planning.md`, `six-stage-pipeline.md` |
| `sd-script-engine/references/roundtable-review.md` | 五席圆桌审核制与叙事连续性 | 1 核心结果 / 2 门禁与输入 / 3 固定五席 | `dialogue-doctor-7d.md`, `six-stage-pipeline.md` |
| `sd-script-engine/references/shootability-and-pacing-v51.md` | 剧本视听可拍性门禁与爆款节奏升级（V9.5.25 · 融合 short-drama-factor… | 剧本视听可拍性四门禁（E37~E40 · 进分镜 / 爆款开局与长剧防注水骨架 / 长剧防崩与「优化 ≠ 改编」路径消歧 | `rolling-state.md` |
| `sd-script-engine/references/six-stage-pipeline.md` | 六阶段编剧链总流程 | 六阶段总览 / 两种制作模式 / 阶段①来源登记（摘要） | `dialogue-naturalization.md`, `episode-planning.md`, `roundtable-review.md` |
| `sd-script-engine/references/source-registration.md` | 来源登记与源头处理 | 来源登记 / 源头人物挖掘：全篇角色证据扫描 / 源本改编与裁剪：原作主导改编与删减审计 | — |
| `sd-script-engine/references/story-bible-and-ip.md` | IP 与角色开发 · 全剧开发圣经 | 1 门禁与输入 / 2 开发顺序 / 3 项目承诺卡 | `dialogue-naturalization.md`, `episode-planning.md`, `machine-check-manual.md` |
| `short-drama-director/references/dialogue-doctor-7d.md` | 台词专科七维全量诊断与重构引擎 (Dialogue Doctor 7D) | 台词七维全量诊断扫描体系 / 输出契约：三段式重构与改写依据 | — |
| `short-drama-director/references/dialogue-speed-check.md` | 台词语速自检引擎 (Dialogue Speed Check Engine) | 语速四档标准 / ·补、 语气 → 语速档联动 / ·补二、 每镜字数密度互校表（并入 · 与语速档 | `dialogue-doctor-7d.md`, `episode-planning.md`, `model-adapters.md` |
| `short-drama-director/references/emotion-beat-curve.md` | 12 节拍全片情绪张力与可视化曲线引擎 (Emotion Beat Curve Engine) | 12 关键节拍点量化模型（0 ~ 10 分） / 剧本含金量判定法则 / 可视化与输出形式 | — |
| `short-drama-director/references/screenplay-gate-engine.md` | 工业级五阶门控剧本引擎与去 AI 机械感视听法则 (Screenplay Gate Engin… | 工业五阶门控开发流水线 (5-Stage Gat / 去 AI 机械感三大法则 (Natural Sc | — |
| `short-drama-director/references/vo-os-weaving.md` | 旁白（VO）与内心独白（OS）视听编织规范 (Voice-Over & Off-Screen … | 三大编织纪律 / 七段式投喂写法（格式权威 · 对齐 model- / 使用时机与禁令 | `facs-micro-expression.md`, `model-adapters.md`, `production-ledger-handbook.md` |

### 03 · 资产图与场景三选一（11 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-asset-engine/references/character-aesthetic-styling-engine.md` | 高格调角色美学与配色造型引擎（Character Aesthetic & Couture St… | 主角 vs 配角「美学双轨分流」（严禁一刀切把主 / 影棚背景与电影级三点柔光升级（彻底告别死白平光证 / 高格调低饱和配色与材质对撞库（禁「黑西装/大红裙 | `character-diversity-engine.md` |
| `sd-asset-engine/references/character-diversity-engine.md` | 角色多元化设计引擎（Character Diversity & Anti-Cloning En… | 为什么会跑出「千人一面」？（三大根因与反制原则） / 禁用均值套话黑名单（严禁单独出现，必须替换为具体 / 面容·发型·服装三维差异化词库（抽屉式选配，禁止 | `character-aesthetic-styling-engine.md`, `character-lineage-and-sheets.md` |
| `sd-asset-engine/references/character-portrait-templates.md` | 人物立绘提示词模板（写实 / 3D / 2D 三风格） | 使用说明（硬性规则） / 共用骨架 / 〔角色名〕角色设定表（资产图编号：图〔N〕） | `asset-spatial-ledger.md`, `character-aesthetic-styling-engine.md`, `character-diversity-engine.md` |
| `sd-asset-engine/references/continuity-and-crowd.md` | 资产连续性与群像体系（Continuity & Crowd · 场景 / 道具 / 群像资产 … | 为什么需要这份文件 / 场景空间连续性（防穿帮） / 道具单实例锁（★ 高频出错点） | `aspect-ratio-adaptation.md`, `asset-first-pipeline.md`, `asset-mapping-and-rules.md` |
| `sd-asset-engine/references/prop-template.md` | 关键道具提示词模板 | 使用说明 / 模板正文 / 〔道具名〕道具设定图 | `three-list-extraction.md` |
| `sd-asset-engine/references/scene-grid-template.md` | 五宫格场景拼接图提示词模板（V9.5.25 · 回归 经典「左 2/3 室内无剖面高角全景 + … | 场景锚点坐标系（Scene Anchor Coo / 使用说明 / 五宫格摄影机矩阵（左 2/3 鸟瞰 + 右 1/ | `asset-spatial-ledger.md`, `color-card-and-image-models.md` |
| `sd-asset-engine/references/three-list-extraction.md` | 三清单提取法（角色外观 / 道具设计清单 / 场景设计清单） | 角色定位 / 核心原则 / 输出结构总览 | `character-portrait-templates.md`, `prop-template.md`, `scene-grid-template.md` |
| `sd-xuanhuan-engine/references/character-scene-presets.md` | 08 · 角色设定、武学绑定与场景风格预设库 (Character & Scene Prese… | 九大经典打戏角色资产卡与武学绑定 / 二十大经典打戏场景参考库 / 五大核心视觉风格全局声明模版 | — |
| `short-drama-director/references/asset-delivery-modes.md` | 素材存在形态与素材接线单（Asset Delivery Modes & Wiring Shee… | 一句话定位（先读这段） / 三种存在形态（M0 / M1 / M2） / 门禁分级生效（覆盖 asset-first-pi | `asset-first-pipeline.md`, `asset-mapping-and-rules.md`, `asset-spatial-ledger.md` |
| `short-drama-director/references/character-lineage-and-sheets.md` | 角色资产板与亲缘/多梯队遗传推导规范 (Character Lineage & Asset S… | 标准角色 4 View 资产卡构成（CURREN / 亲缘与多梯队角色推导引擎 / 输出指令规范 | `asset-first-pipeline.md`, `character-portrait-templates.md` |
| `short-drama-director/references/color-card-and-image-models.md` | 全局 · 小苏记五色 HEX 唯美色卡体系与全平台一稿通用生图规范 | 核心铁律：每项资产只输出 1 条通用生图提示词（ / 六大标杆五色 HEX 唯美色卡库（Color C / 三大资产通用单块提示词标准样板（直接复制生图） | `character-portrait-templates.md`, `prop-template.md` |

### 04 · 文戏分镜与快节奏（20 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-real-engine/references/camera-action-specs.md` | 打斗镜头规格与空间铁律 (Camera & Action Specs) · ★权威总控 | 镜头规格五要素（设计检查表 · 每次镜必想） / 空间感两大铁律 / 双画幅构图（B 锁锁定后按此执行） | `aspect-ratio-adaptation.md`, `multi-opponent-rules.md` |
| `sd-storyboard-engine/references/p45-previs-storyboard.md` | P4.5 · 预演故事板（Previs Storyboard）· 交付附件 · ★权威 | 它与 P3「故事板图提示词」不是一回事（必须先分 / 什么时候出（★ 默认必出 · 交付标配；CT5- / 产物形态（放在哪、叫什么） | `asset-delivery-modes.md`, `asset-first-pipeline.md`, `storyboard-sheet-template.md` |
| `sd-storyboard-engine/references/plot-deduction-grid.md` | 剧情分镜格（推演宫格）· ★权威 | 定位与分工：它是什么、不是什么 / 规则（V4.0 原文 · 全部保留） / 默认叙事结构（按格数缩放） | `scene-grid-template.md`, `storyboard-sheet-template.md` |
| `sd-storyboard-engine/references/scene-space-adaptation.md` | 场景空间适配与画面质感（空间类型 · 光线 · 色彩） | 场景空间类型与镜头适配 / 光线约束（出戏禁令之一：无源光） / 色彩约束（出戏禁令之三：塑料感皮肤） | — |
| `sd-storyboard-engine/references/segment-linkage.md` | 段内衔接与运镜衔接规则（Segment Linkage）— 已收归总控 | — | `segment-splicing.md` |
| `sd-storyboard-engine/references/short-drama-camera-system.md` | 短剧视感机位体系（景别 · 焦段 · 机位 · 运镜 · 景深 · 群像 · 四轴联动矩阵） | 景别约束 / 焦段约束 / 短剧视感机位体系 | `camera-action-specs.md`, `camera-specs-15modes.md`, `combat-rhythm-and-load-guardrails.md` |
| `sd-storyboard-engine/references/shot-economy-and-acting.md` | 镜头经济性与表演克制（经济性 · 人脸稀缺 · 表演 · 台词镜神态铁律＋供给库 · 站桩禁令… | 镜头经济性与节奏 / 人物出现节制（人脸稀缺资源论） / 台词约束 | `_2026-10-11.md`, `acting-direction.md`, `asset-spatial-ledger.md` |
| `sd-storyboard-engine/references/storyboard-sheet-template.md` | 故事板图（面板链）标准与模板 · ★权威 | 先划清：本文件管的是"故事板图"，不是另外三样东 / 六条硬规则（先记这六条） / 面板链：一张图里装什么 | `asset-spatial-ledger.md`, `blocking-direction.md`, `editing-transition-gate.md` |
| `sd-xuanhuan-engine/references/camera-specs-15modes.md` | 02 · 镜头规格五要素强制系统与15种实战运镜模式 (Camera Specs & Cine… | 镜头规格五要素强制系统 (Camera Spec / 十五种专业实战运镜方式速查表（★ 通用 16 种 / 实战镜头模式 A ~ K 深度解析 | `wenxi-wuxi-storyboard-logic.md` |
| `short-drama-director/references/acting-direction.md` | 表演指导层（Acting Direction · 行为与动机 · ★权威） | 与包内既有表演规则的分工（★ 先读这条，防重复造 / 核心公理（整层的出发点） / 五支柱（每个角色、每一场，五项齐全才立得住） | `crowd-behavior-direction.md`, `dialogue-naturalization.md`, `facs-au-dictionary.md` |
| `short-drama-director/references/camera-specs-15rules.md` | 15 秒完播率镜头规格、空间斜角与防穿模铁律 (Camera Specs & 15-Sec R… | 15 秒完播率黄金公式 / 镜头规格五要素（每次必写） / 空间感两大铁律 | `aspect-ratio-adaptation.md`, `model-adapters.md`, `tier-and-finisher-system.md` |
| `short-drama-director/references/camera-transitions-6types.md` | “三手法六式”镜头衔接与电影级视听省略体系 (Camera Transitions & Vis… | 衔接三手法 (The 3 Techniques) / 镜头切接六式 (The 6 Transition / 视听省略（Visual Ellipsis）法则 | `creative-transition-library.md`, `segment-splicing.md` |
| `short-drama-director/references/cinematic-dramaturgy-rules.md` | 电影级视听文法、剪辑六律与反形容词转译 (Cinematic Dramaturgy Rules) | 视听镜头“三任务法则” (The Three-J / 大师风格倾向参考（非行业定律） (Master  / 默奇剪辑六律与视线落点连续性 (Walter M | `asset-spatial-ledger.md`, `model-adapters.md` |
| `short-drama-director/references/creative-transition-library.md` | 创意转场手法库（Creative Transition Library · 大师技巧辑录） | 总原则（改前必读） / 文戏技巧型转场六式（对话/情感/悬疑/日常） / 打戏技巧型转场（补充索引 · 详见各打戏引擎） | `camera-transitions-6types.md`, `combat-cheatsheet.md`, `combat-iron-laws.md` |
| `short-drama-director/references/facs-au-dictionary.md` | FACS 动作单元（AU）完整字典 | 上半脸（眉与额、眼） / 下半脸（鼻、颧颊、嘴、下颌） / 眼睑/眨眼补充 | `acting-direction.md`, `facs-emotion-recipes.md`, `facs-micro-expression.md` |
| `short-drama-director/references/facs-emotion-recipes.md` | 情绪 → AU 配方库（七大基本情绪 + 复杂微表情） | A. 七大基本情绪 / B. 笑的家族（最常用，务必区分真/假） / C. 控制与压抑类（适合克制型/口是心非角色） | `acting-direction.md`, `facs-au-dictionary.md`, `facs-micro-expression.md` |
| `short-drama-director/references/facs-micro-expression.md` | FACS 微表情引擎：情绪 = 可测量的面部肌肉动作 (FACS Micro-Expressi… | 触发分级（FACS 是增强模块，不是所有任务的固 / 五步工作流 / 必记铁律（高频翻车点） | `acting-direction.md`, `asset-first-pipeline.md`, `asset-spatial-ledger.md` |
| `short-drama-director/references/storyboard-board-lite.md` | 轻量离线分镜看板（Storyboard Board Lite） | 四条轻量铁律（K-lite 1~4） / 用法 / 输入 md 契约（章节名与 6.8.3 对齐，存 | `asset-spatial-ledger.md`, `character-portrait-templates.md`, `model-adapters.md` |
| `short-drama-director/references/wenxi-micro-expression.md` | 文戏情绪六阶段生理递进与对白保护 (Wenxi Drama & Micro-Expressio… | 情绪六阶段生理递进 / 对白时间预算与保护机制 / 表演/舞蹈逐拍分解语法（吸收 · 表演域扩边界） | `acting-direction.md`, `facs-micro-expression.md`, `seedance-render-engine.md` |
| `short-drama-director/references/wenxi-wuxi-storyboard-logic.md` | 文武三轨分镜逻辑与电影级调度纯骨架规范（V9.5.25 · 通用全题材实拍封板） | 文武三轨独立时钟（先判轨道，再定镜数与单镜时长） / 空间物理隔离与「双人同框防站桩」五条实拍硬律（★ / 45° 斜角过肩纵深 + 5–8 人多人/群像四 | `spatial-blocking-ironlaws.md` |

### 05 · 打斗 T1–T5 与动作运镜（32 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-combat-engine/references/combat-cheatsheet.md` | 打戏速查库（Combat Cheatsheet · 运镜锁 / 动作库 / 类型专库） | 使用原则（7 条） / 摄影机行为锁速查（★ 扩展词库 · 通用 16  / 运镜选择流程 | `combat-iron-laws.md`, `episode-planning.md`, `moves-library.md` |
| `sd-combat-engine/references/combat-construction.md` | 打斗构思层（铁律46 展开 · 先于一切动作层规则执行） | 底层设定四件套（先定这个，再写动作） / 五段式打斗节奏（情绪起伏，禁从头打到尾） / 感官描写（身临其境，禁只写"他一刀砍过去，对方躲 | — |
| `sd-combat-engine/references/combat-intensity-guardrails.md` | 打戏激烈度硬护栏与节奏零件库（拉片实证层） | 第一原则：分层管理「能变的」和「不能变的」 / ★ 对抗激烈度硬护栏【实测校正 · 治"站桩摆拍 / 减速器配额（上限护栏 · 与下限成对） | `combat-iron-laws.md`, `combat-rhythm-and-load-guardrails.md`, `core-combat-laws.md` |
| `sd-combat-engine/references/combat-iron-laws.md` | 打戏铁律精选（铁律 0~51 精选 · 15/16 号未收录 · 打戏核心条目） | 铁律0【标杆作者写作脑·八步链+镜头任务+八类自 / 铁律0.5【新规则溯源·分歧选择·词汇回落句·优 / 铁律1【四段式输出·禁止多余板块】 | `combat-construction.md`, `combat-rhythm-and-load-guardrails.md`, `eight-sentence-masters.md` |
| `sd-combat-engine/references/combat-rhythm-and-load-guardrails.md` | 打戏节奏与渲染负载护栏 | 为什么建这份库（病根档案 · 勿删） / 渲染负载硬上限（病根①④ 的唯一口径） / 镜内速度四拍（病根② 的唯一口径） | `combat-iron-laws.md`, `grand-scale-domains.md`, `machine-check-manual.md` |
| `sd-combat-engine/references/eight-sentence-masters.md` | 八类自然句母版（唯一输出句式标准） | ) 宏观揭示句 / ) 动作-特效释放句 / ) 打击反馈句 | `syntax-corpus.md` |
| `sd-combat-engine/references/impact-frame-and-banlist.md` | 冲击帧分级与战斗负面词库 | 冲击帧分级（Impact Frame Gradi / 战斗段负面词库（Battle Banlist） / 出稿自检清单 | `camera-specs-15rules.md`, `combat-cheatsheet.md`, `core-combat-laws.md` |
| `sd-combat-engine/references/moves-library.md` | 招式库与武学绑定（基础库50招 + 大型法阵10种 + 案例入库38招 + 九大角色卡 + 体… | 调用铁律（铁律36①/铁律12） / 双轨制说明 / 剑法（10招·水墨黑白三层：外层水墨晕染+中层青 | `seedance-dual-engine.md`, `syntax-corpus.md` |
| `sd-combat-engine/references/presets-library.md` | 预设库：二十大经典打戏场景 + 五大核心视觉风格 | 库定位 / 二十大经典打戏场景参考库 / 五大核心视觉风格全局声明模版 | `moves-library.md`, `seedance-dual-engine.md` |
| `sd-combat-engine/references/seedance-dual-engine.md` | Seedance 双档转译引擎与双轨制判定 | 中枢定位 / Seedance 双档提示词转译引擎（2.0 v / 双轨制判定逻辑与参数替换规则 | `model-adapters.md`, `moves-library.md` |
| `sd-combat-engine/references/spell-system.md` | 法术与大场面专项（Spell & Grand-Scale System） | 法术输出五件套（缺一不可） / 法术三段式时序 / 法术等级→尺寸/消耗总表 | `combat-iron-laws.md`, `moves-library.md`, `seedance-dual-engine.md` |
| `sd-combat-engine/references/syntax-corpus.md` | 分镜句法母版库（铁律0/0.5 的句法骨架源） | 第一部分 · 通用句法母版（六类基础句式） / 第二部分 · 按题材分类的句式模式（十一类） / 第三部分 · 7种标准收束模式库 | `combat-iron-laws.md`, `model-adapters.md`, `moves-library.md` |
| `sd-combat-engine/references/tier-and-finisher-system.md` | 动作强度三档与大招终结技体系（承接总控历史遗留件独家内容） | 动作强度三档（先定档再套规则） / 15 秒打戏完播潜力评分（启发式，非平台预测模型 / 视觉巅峰五要素（最高触发原则） | `action-previs-15grid.md`, `action-ultimate-finisher.md`, `camera-specs-15modes.md` |
| `sd-combat-engine/references/ultimate-array-library.md` | 大招·阵法法相参考库（五套符文剑阵 + 阵法加持法相五段式） | 库定位与调用规则 / ⚠44 光柱转译总则（先于本库一切内容执行） / 第一部分：五套符文剑阵（对比速查 + 五段连贯成 | `moves-library.md`, `syntax-corpus.md` |
| `sd-combat-engine/references/vfx-rendering-mandate.md` | 特效手绘化铁律与三层分层写法（拉片实证层） | ★ 特效手绘化铁律【实测校正 · 治"特效不像自 / 手绘化速查对照表（★出稿前逐条过） / ★ 三层分层写法（照抄骨架 · 实测效果最好的特 | `combat-intensity-guardrails.md`, `combat-rhythm-and-load-guardrails.md`, `epic-battlefield-protocols.md` |
| `sd-real-engine/references/defense-evasion-rules.md` | 防守三态与闪避大幅化 (Defense 3-States & Evasion) · ★权威总控 | 防守三态溃败链条 / 闪避大幅化法则 / 防守方零碎抵抗写法（过渡态弹药库） | `camera-action-specs.md` |
| `sd-real-engine/references/impact-physics.md` | 真实受力反馈、空气动力与终结技 (Impact Physics & Finishers) · … | 原则：轻≠弱，轻=快而重 / 受力反馈四层级（按击打烈度选用） / 空气动力四层级（R1 弱化气爆，保留真实空气感） | `r1-combat-core.md` |
| `sd-real-engine/references/kinetic-chain-11.md` | 11 环动作动力链 (Kinetic Chain · 11 Links) · ★权威总控 | 11 环完整链条 / 写法规格（投喂时可压缩为 4 要件） / 发力机制分类（选招时对号入座） | `defense-evasion-rules.md`, `render-adapters.md` |
| `sd-real-engine/references/martial-styles-extended.md` | 武学详解扩展库 (Martial Styles Extended) | 取用原则（★只取神，不取形 —— 先读） / ·后、 技法总览（角色绑定索引） / 武学核心技法详解 | `camera-action-specs.md`, `impact-physics.md`, `kinetic-chain-11.md` |
| `sd-real-engine/references/multi-opponent-rules.md` | 小规模多点战斗调度 (Multi-Opponent Choreography) · ★多人战斗… | 适用边界与人数上限（硬约束） / 主角唯一锚点法则（★核心，违者 P0） / 多轴管理（替代 1v1 的单轴锁定） | `camera-action-specs.md`, `r1-combat-core.md`, `render-adapters.md` |
| `sd-real-engine/references/r1-combat-core.md` | R1 打斗核心法则 (R1 Combat Core) · ★权威总控 | R1 写实克制档定位 / R1 完播潜力评分（启发式自检） / 单场战斗节拍弧（防平推） | `camera-action-specs.md`, `impact-physics.md`, `kinetic-chain-11.md` |
| `sd-real-engine/references/real-fight-techniques.md` | 真实格斗招式库 (Real Fight Techniques) · ★权威总控 | 现代搏击体系（都市/警匪/写实格斗首选） / 传统国术体系（民国武行/动作片首选） / 兵器体系（犯罪片武器戏） | `defense-evasion-rules.md`, `impact-physics.md`, `martial-styles-extended.md` |
| `sd-real-engine/references/render-adapters.md` | Seedance 2.6 / 2.5 / 2.0 投喂封装 (Render Adapters)… | 时长预算协议 / 版本语法对照（投喂前核对） / 七段式主格式（唯一权威定义） | `camera-action-specs.md`, `impact-physics.md`, `kinetic-chain-11.md` |
| `sd-real-engine/references/technique-combo-library.md` | 技法合规库 (Technique & Combo Library) | R1 转译门（本库专用，先读） / 角色技法分层分配（主战/破招/终结） / 四类高价值打戏技法范式（R1 通用） | `impact-physics.md`, `kinetic-chain-11.md`, `martial-styles-extended.md` |
| `sd-xuanhuan-engine/references/arsenal-moves-library.md` | 06 · 法武合一招式与神通总库 (Martial & Magic Complete Arse… | 零、 杀人技 11 环动作动力链 (Lethal / 经典拳法与打击武学 / 关节锁定与投摔绝技 | — |
| `sd-xuanhuan-engine/references/arsenal-parameter-library.md` | 07 · 招式全量物理参数库与 Seedance 双档转换引擎 (Arsenal Parame… | Seedance 双档提示词转译引擎 (2.0  / 双轨制判定逻辑与参数替换规则 / 剑法招式库（10招 · 双轨制超详细执行级参数） | — |
| `sd-xuanhuan-engine/references/close-quarters-engine.md` | 03 · 近景机枪对招引擎与微观动力学 (Close-Quarters Combat Engi… | 为什么近景对招是打戏的灵魂？ / 近景机枪节奏三模式 / 招式序列化强制执行规范 | — |
| `sd-xuanhuan-engine/references/core-combat-laws.md` | 01 · 核心铁律与实战防穿帮协议 (Core Combat Laws & Anti-Glit… | 15秒打戏完播率黄金律 / 【实测核心铁律】攻守轮次互换与力量交换（彻底杜绝 / 【实测核心铁律】终结收束三大空间闭环协议（彻底杜 | — |
| `sd-xuanhuan-engine/references/epic-battlefield-protocols.md` | 史诗战场协议（R3 玄幻 · 一镜到底群战专章） | 适用场景 / 阵营色彩锁（Faction Color Lock / 超音速位移 · Z 型折线三件套（Superso | `close-quarters-engine.md`, `core-combat-laws.md`, `grand-scale-domains.md` |
| `sd-xuanhuan-engine/references/grand-scale-domains.md` | 05 · 大场面法阵、万剑鱼群与法天象地 (Grand Scale Domains & For… | 尺度四件套与画面几何九要素 / 万剑归宗三维鱼群生态系统 / 大型法阵多层反向飞旋体系 | — |
| `sd-xuanhuan-engine/references/xuanhuan-elements-vfx.md` | 04 · 十三类三层复合元素与玄幻特效体系 (Xuanhuan Elements & VFX … | 能量四态系统（先定形再有光） / 三混合配比法则 (The Tri-Blend V / 十三类三层复合元素标准库全解 | — |
| `short-drama-director/references/anime-ultimate-vfx-paradigm.md` | AI 漫剧·人物大招与视觉巅峰法术提示词范式 (Anime Ultimate & Domain… | 15 秒大招三段式节奏结构 / 双色粒子与高级质感配色铁律 / 标准输出模板（以 15 秒大招为例） | `seedance-render-engine.md` |

### 06 · 空间站位与防穿帮军规（9 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `short-drama-director/references/asset-spatial-ledger.md` | 角色资产锁定、4 View 资产板与 3D 空间快照规范 (Asset & Spatial L… | 角色资产 16 项硬性锁定规范 / 角色分批出图执行规范（P2c·第一批） / 3D 空间快照与 180 度轴线锁 (Spati | `3.md`, `aspect-ratio-adaptation.md`, `asset-first-pipeline.md` |
| `short-drama-director/references/blocking-direction.md` | 场面调度与站位决策层（Blocking Direction）· ★权威 | 定位与边界（先读这条，防与既有文件打架） / 场景坐标系与文字平面图（解禁 · 这是站位老大难 / 权力几何（谁高谁低，用空间说，不用台词说） | `asset-spatial-ledger.md`, `continuity-and-crowd.md`, `crowd-behavior-direction.md` |
| `short-drama-director/references/blooper-prevention-playbook.md` | 成片穿帮防治军规（Blooper Prevention Playbook） | 总纲：三条第一性原则（先背这个） / 连续动作拆解军规（治「敷衍」） / 姿态交接军规（治「姿态悬空甩锅」） | `cross-segment-spatial-handoff.md`, `feed-mode-and-gates.md`, `prop-grip-lock.md` |
| `short-drama-director/references/cross-segment-spatial-handoff.md` | P4·补、跨段空间交接卡（Cross-Segment Spatial Handoff）· ★ … | 病灶：旧规则管的是「逐段自洽」，缺的是「跨段坐标 / 《跨段空间交接卡》格式（每段【站位声明】末尾追加 / 轴线交接锁（与交接卡配套） | `asset-spatial-ledger.md`, `blocking-direction.md`, `quality-gate-review.md` |
| `short-drama-director/references/crowd-behavior-direction.md` | 群像行为调度（Crowd Behavior Direction · ★权威） | 为什么需要这份文件（缺口由来 · 三条病根全部核 / 总纲 / 第一层闸门：本段要不要群像（A / B / C） | `acting-direction.md`, `blocking-direction.md`, `continuity-and-crowd.md` |
| `short-drama-director/references/segment-splicing.md` | 段缝衔接与空镜过渡规程 · 段内衔接（Segment Splicing & Linkage ·… | 病根：模型每段零记忆 / 尾帧锚定法（粉丝实测反馈并入） / 段缝末态继承（核心规程 · 由「双保险」改为「单 | `camera-transitions-6types.md`, `creative-transition-library.md`, `quality-gate-review.md` |
| `short-drama-director/references/spatial-blocking-ironlaws.md` | 「站位 × 机位调度 × 构图 × 视线」四位一体铁律（V9.5.25 全画幅通用吸收版） | 资产绑定与语义净化 / 动态机位调度与四重推导法 / 「镜头 × 视线」二元统一模型 | `blocking-direction.md`, `segment-splicing.md` |
| `short-drama-director/references/spatial-reference-system-V3.md` | 空间参考系统 V3（历史版 · 索引说明页） | 何时才需要本系统 / 与现行规则的关系（防走错路 · 分两层） | `asset-spatial-ledger.md`, `blocking-direction.md`, `model-adapters.md` |
| `short-drama-director/references/spatial-topview-camera.md` | 空间顶视图与机位调度图规范 (Spatial Top-View & Camera Blocki… | 空间四图合一网格架构（2x2 布局） / 机位命名与调度三铁律 / 输出指令规范 | `blocking-direction.md`, `segment-splicing.md` |

### 07 · 投喂适配与剪辑交付（9 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-feed-engine/references/asset-mapping-and-rules.md` | 素材映射与引用红线（Asset Mapping & Reference Rules） | 核心原则：先素材，后画面 / 素材编号体系 / 素材映射表模板 | `asset-delivery-modes.md`, `character-lineage-and-sheets.md`, `feed-mode-and-gates.md` |
| `sd-feed-engine/references/engineering-language-cleanup.md` | 工程语言清洗规则（Engineering-to-Visual Translation） | 为什么需要清洗 / 工程语言 → 画面语言 对照表 / 摄影机行为锁 — 必须写成可执行句 | — |
| `sd-feed-engine/references/feed-mode-and-gates.md` | 投喂输出模式与投喂层闸门（Feed Mode & Gates） | 定位与边界 / A/B/C 三种输出模式 / ★ 输出前闸门（核心） | `asset-delivery-modes.md`, `asset-mapping-and-rules.md`, `blooper-prevention-playbook.md` |
| `sd-feed-engine/references/segment-continuity-strategy.md` | 多段衔接策略（Segment Continuity Strategy）— 已收归总控 | — | `blocking-direction.md`, `segment-splicing.md` |
| `short-drama-director/references/comfyui-canvas-automation.md` | 闭源模型与 Canvas 工作流自动化对接引擎 (Cloud Models & Canvas … | 闭源云端模型三层对接架构 / Canvas / 云端 API 批量调度模版 ( / 平台生成批次与资产前置预估规范 | `aspect-ratio-adaptation.md` |
| `short-drama-director/references/lighting-and-antifake.md` | 真实光线物理引擎与日景防冷光规范 (Lighting & Anti-Fake) | 真实光线物理来源铁律 / 日景防冷光防御机制 (Daylight Cold / 三点布光与光型体系（Lighting Geome | `character-portrait-templates.md`, `combat-iron-laws.md`, `scene-space-adaptation.md` |
| `short-drama-director/references/model-adapters.md` | 闭源视频模型适配层规范 (Seedance 2.6 / 2.5 / 2.0) | 任务前置强制锁定：A·模型版本 / B·画幅（最 / ·五、 Seedance 2.6 专属适配与镜头 / Seedance 2.5 专属适配与核心特性 | `3.md`, `aspect-ratio-adaptation.md`, `asset-delivery-modes.md` |
| `short-drama-director/references/prompt-feeding-checklist.md` | 投喂提示词生成 · 必查清单 (Prompt Feeding Checklist) | 执行铁律 / ·补、 融合规则生成前必查（并入 · 外部包规则 / ·补2、 六维审计生成前必查（逐段稿与运镜执行载 | `01.md`, `acting-direction.md`, `aspect-ratio-adaptation.md` |
| `short-drama-director/references/seedance-render-engine.md` | 视频模型三层解耦、双画幅渲染与时长预算协议 (Seedance 2.6 / 2.5 / 2.0… | 物理硬约束与时长预算协议 / 三层信息解耦框架 (3-Layer Decoup / ·五、 微步进时间轴切片四要素公式（长段高动态专 | `aspect-ratio-adaptation.md`, `camera-specs-15rules.md`, `dialogue-speed-check.md` |

### 08 · 其他参考规范（7 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `short-drama-director/references/aspect-ratio-adaptation.md` | 画幅自适应路由规范 (Aspect-Ratio Adaptation Router) | 画幅锁定流程（任何任务开始前强制执行） / 全流程画幅路由总表 / 横屏 / 竖屏构图对照细则 | `anime-ultimate-vfx-paradigm.md`, `asset-spatial-ledger.md`, `camera-specs-15rules.md` |
| `short-drama-director/references/audiovisual-aesthetic-presets.md` | 全题材六大电影级视听美学预设库 (Audiovisual Aesthetic Presets) | 东方诗意写实风格 (Eastern Poetic / 民国纪实冷灰风格 (Republic Docum / 生猛工业港派动作风格 (Hardcore Hon | — |
| `short-drama-director/references/delivery-pitfalls.md` | 交付翻车清单（实战回写 · ） | 交付形态：件数、分层、命名 / 提示词自包含：五条铁律 / 资产提示词：结构与格数 | `storyboard-sheet-template.md` |
| `short-drama-director/references/dialect-voice-control-dictionary.md` | 全国方言 AI 配音控制词典（★外挂参考） | 使用原则（原表头） / 全国方言 AI 配音总控（12 条 · 先读） / 50 套方言控制词典 | `model-adapters.md` |
| `short-drama-director/references/duration-and-pacing-law.md` | 时长裁定与分段节奏律（V9.5.25 · 全流程唯一权威口径） | 单段总时长「整 5 秒倍数」全局硬律（兼容整档模 / Seedance 2.0 分段节奏铁律 / 强关联节点合并原则（防碎段与硬凑） | `dialogue-speed-check.md`, `model-adapters.md`, `seedance-render-engine.md` |
| `short-drama-director/references/project-bundle-contract.md` | 可选 JSON 项目包契约 | 边界 / JSON 字段 / 机械校验 | `assets-prompts.md` |
| `short-drama-director/references/prop-grip-lock.md` | 道具持握锁（PROP-GRIP-LOCK · 治「手机一直在漂移」） | 病根与第一性原则 / 持握五要素（道具在场即须齐） / 迁移三律（道具只允许这三种状态变化） | `asset-prompt-spec.md`, `asset-spatial-ledger.md`, `blooper-prevention-playbook.md` |

### 08 · 质检门禁与迷你工作台（8 篇）

| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |
|---|---|---|---|
| `sd-qc-engine/references/continuity-ledger.md` | 连续性台账（跨镜/跨集一致性管理） | 定位与边界 / 人物账（跨镜/跨集） / 场景账 | `asset-delivery-modes.md`, `blocking-direction.md`, `p45-previs-storyboard.md` |
| `sd-qc-engine/references/editing-transition-gate.md` | 剪辑转场设计与 Seedance 15 秒分段门 | 定位与边界 / 导演镜头策略（每场唯一，四选一，不得并存） / 转场设计 | `continuity-ledger.md`, `creative-transition-library.md`, `machine-check-manual.md` |
| `sd-qc-engine/references/machine-check-manual.md` | 出稿机检使用手册（C1~C26） | 定位 / 命令行用法 / C1~C26 门禁清单（Seedance 侧） | `acting-direction.md`, `asset-delivery-modes.md`, `asset-spatial-ledger.md` |
| `sd-qc-engine/references/post-music-sound-design.md` | 后期音乐与声音设计（Post Music & Sound Design · BGM Cue S… | 定位与边界 / 什么时候调用 / 输出模式（4 种） | `quality-gate-review.md`, `segment-splicing.md`, `sound-design-template.md` |
| `sd-qc-engine/references/rule-taxonomy-and-verdict.md` | 规则三分类与统一裁决（rule-taxonomy-and-verdict） | 为什么必须三分类 / 三分类：定义 · 判定法 · 包内实例 / 冲突裁决顺序（四级优先链） | `machine-check-manual.md` |
| `sd-qc-engine/references/sound-design-template.md` | 声音设计模板（音效/人声/环境音/BGM 层级） | 定位与边界 / 声音层级与混音电平（与总控同一口径） / 人声分类（严禁互换） | `model-adapters.md`, `post-music-sound-design.md` |
| `sd-qc-engine/references/stage-acceptance-table.md` | 阶段交付验收表（Stage Acceptance Table） | 校验方式三分类（先分清，再验收） / 六阶段验收表 / 怎么用（执行者三步） | `machine-check-manual.md`, `rule-taxonomy-and-verdict.md` |
| `short-drama-director/references/quality-gate-review.md` | P0~P2 独立审查门禁与声音三层架构 (Quality Review Gate & Audi… | P0 ~ P2 三级质量拦截门禁 / ·补、 跨项目污染专检（并入） / 声音三层架构与混音电平规范 | `aspect-ratio-adaptation.md`, `asset-delivery-modes.md`, `asset-first-pipeline.md` |

## 三、Wiki 索引维护命令

- **按关键词即时检索**：`python3 short-drama-director/scripts/wiki_engine.py --query "五视图 同室"`
- **改动规则后自动刷新本索引**：`python3 short-drama-director/scripts/wiki_engine.py --build`
- **死链与孤儿文件体检**：`python3 short-drama-director/scripts/wiki_engine.py --lint`
