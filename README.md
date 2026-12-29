<div align="center">

# 🎬 漫剧老李 · AIGC 短剧全流程工业化 Skill

**V9.5.25 正式版** · 1 总控 + 10 子技能 · 55 份规则库 · 一条链跑到投喂稿

![Version](https://img.shields.io/badge/版本-V9.5.25-6a5acd?style=for-the-badge)
![Structure](https://img.shields.io/badge/结构-1%20总控%20%7C%2010%20子技能-8e44ad?style=for-the-badge)
![Rulebooks](https://img.shields.io/badge/规则库-55%20份-00b4d8?style=for-the-badge)
![Files](https://img.shields.io/badge/文件-188-2ec4b6?style=for-the-badge)
![QC](https://img.shields.io/badge/机检-C1~C41-ff6b6b?style=for-the-badge)

![Models](https://img.shields.io/badge/模型-Seedance%202.6%20%7C%202.5%20%7C%202.0-9d4edd?style=for-the-badge)
![Platform](https://img.shields.io/badge/平台-OpenClaw%20%7C%20Coze%20%7C%20Dify%20%7C%20WorkBuddy-ff9f43?style=for-the-badge)
![License](https://img.shields.io/badge/License-MIT-ffca3a?style=for-the-badge)
![Stars](https://img.shields.io/github/stars/lixiaoxiao9888-create/manju-laoli-skill?style=for-the-badge)

**简体中文** ｜ [English](#english-overview)

</div>

> **版本**：V9.5.25 正式版 · 现行唯一版本口径 · 1 总控 + 10 子技能 · 四层纵深
> **一句话**：给 AI 助手执行的 AIGC 短剧工业化流水线——开场锁 → 剧本 → 资产 → 分镜 → 投喂稿 → 机检 → 迷你工作台出片。

---

<div align="center">

| ① 开场锁 | ② 剧本 | ③ 资产 | ④ 分镜 | ⑤ 投喂稿 | ⑥ 机检 | ⑦ 出片 |
|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| 三组 8 项 + D 段缝 | 六阶段编剧链 | Asset-First | 文武三轨 + 故事板 | 七段式 | C1~C41 | 迷你工作台 |

</div>

---

## 🆕 V9.5.25 重点升级

| 升级 | 做了什么 |
|:---|:---|
| **Seedance 2.0 防翻车四铁律** | 新增机检 `C20p`（单镜禁 3 人过肩 · 防 180° 越轴，硬阻断）· `C20q`（2.0 单镜禁复合绕行 · 防迷路）· `C20r`（全景禁拍小道具动作）· `C20s`（2.0 内外双景切近景必复锚室内背景），同步接入 3D 白模实时预检红灯 |
| **3D 白模预演升级** | 多人逐镜动态走动 · 两拐点绕桌避障 · 起坐 / 跪地姿势过渡 · 跨段末态继承与地面轨迹线（V9.5.21） |
| **迷你工作台修复** | 双协议生图按 endpoints 过滤，不再白撞 `/chat/completions` 404 · 3D 白模站位继承与跨集隔离 · 顶栏窄屏不再压叠 · 界面「实体」统一为「资产」（V9.5.22~25） |
| **动态精简指令编译** | 新增 `compile_episode_brief.py`：开场锁齐备后，把当集规则编译成 **≤6,000 字零分支执行指令**，实时同步 9 条 P0 红线与单张影调卡；已接入总检第 11 项 |
| **9 条烧钱 P0 硬红线** | 9 条全部升格为代码级 `FAIL`（`exit 1`），出稿前触发任一即打回 |
| **Seedance 2.6 / 2.5 / 2.0 全通跑** | 三档模型全量拉平：2.6（单段 45s·可改稿/续写）/ 2.5（30s）/ 2.0（15s），语法契约彻底分流 |
| **制片级迷你工作台** | `board_studio.py`：HTTP Range 206 跳秒播放、一键高光连续选段、148MB 剪映草稿带字幕轨；主档 `.md` 拖进去一键出图 / 生视频 / 导出看板 |
| **LLM Wiki 检索** | 根目录 `WIKI_INDEX.md` + `wiki_engine.py`（`--query` 精准召回 / `--build` 刷新 / `--lint` 死链体检），不再首轮全量灌上下文 |
| **全包冲突清零** | 统一 D 锁编号、场景出图口径（锁 7 三选一 + 室外 16:9 / 室内 21:9）、对话开口阈值（15s ≥3 次）；全包 0 CRLF |

## 🏆 赞助商

感谢以下赞助商对本项目的支持：

| LOGO | 类型 | 赞助商名称 | 说明 | 网站 |
| --- | --- | --- | --- | --- |
| <img src="assets/metaso.jpg" alt="秘塔科技 MiniMax H3" width="160"> | 企业 | 秘塔科技 | 视频生成 API｜【MiniMax H3】视频生成 1 分钱一秒，我们准备了 8000 张 GPU 支撑服务：768P 低至 0.01 元/秒，1080P 低至 0.016 元/秒。支持直出 30 秒视频、API 兼容 OpenAI 协议、ComfyUI，比本地部署还便宜。【HappyWan】限时折扣：5.8 折！🎁 通过[专属链接注册](https://metaso.cn/minimax-h3/?s=laoli)，即可享受赠送额度及专属优惠 | [metaso.cn](https://metaso.cn/minimax-h3/?s=laoli) |
| <img src="assets/hotapi.png" alt="HotAPI" width="160"> | 企业 | HotAPI | 海外低风控多模态视频 API：单 Key 直连 Seedance 2.6 / 2.5、Wan 3.0 / 2.7、HappyWan、MiniMax H3（低至 $0.02/秒）、Seedream 5.5（低至 $0.035/张），出海短剧与漫剧素材更少误杀黑屏。全球 USDT 与银行卡按量直充（$10 起），失败任务 100% 自动退款。🎁 通过[漫剧老李专属链接](https://hotapi.ai/en?ref=LAOLI&utm_source=github&utm_medium=sponsorship&utm_campaign=manju-laoli-skill&utm_content=readme_zh)注册，首充满 $20 自动加赠 +$3 · [查看价格](https://hotapi.ai/en?ref=LAOLI&utm_source=github&utm_medium=sponsorship&utm_campaign=manju-laoli-skill&utm_content=readme_zh) | [hotapi.ai](https://hotapi.ai/en?ref=LAOLI&utm_source=github&utm_medium=sponsorship&utm_campaign=manju-laoli-skill&utm_content=readme_zh) |
| <img src="assets/omniboard.jpg" alt="OmniBoard" width="160"> | 企业 | OmniBoard | 字字动画推出专业漫剧创作工具，从剧本到发行变现全渠道一站式，年卡 Seedance 2.5 低至 0.19/秒 | [omniboard.tv/register?ref=GITHUBADD7DZ](https://omniboard.tv/register?ref=GITHUBADD7DZ) |
| <img src="assets/himadrama.png" alt="浮瑞万相AI" width="160"> | 企业 | 浮瑞万相AI | 浮瑞万相AI旗下喜马抓马 AI 视听全链路综合服务平台，HimaStudio 多模态 AI 视听创作平台及线上 OPC 社区 · 深度适配漫剧老李 Skill | [himadrama.com](https://www.himadrama.com) |
| <img src="assets/dianzhong.png" alt="点众" width="160"> | 企业 | 点众 | 开放全 IP 库，超创与公司自制权限相同，可看到典藏版、爆款剧、精品剧的 IP | [点众开放 IP 库](https://vcnti1p0lovd.feishu.cn/wiki/W3zvwKqzJiVRDqkvooEckIZgnFh) |
| <img src="assets/dogcoding.png" alt="DogCoding" width="140"> | 企业 | DogCoding | 大模型 API 中转网关：统一标准化接口，聚合多家大模型，提供请求转发、协议转换、密钥管理、配额控制、用量统计、故障降级能力 | [dogcoding.cn](https://dogcoding.cn/) |
| *（LOGO 占位）* | — | 虚位以待 | 赞助位开放中——让你的产品出现在众多 AI 短剧创作者面前 | [联系我们](mailto:lixiaoxiao9888@gmail.com) |

> 💡 **招商说明**：赞助位对模型渠道、算力平台、API 服务商及创作团队开放。
> 合作请联系：邮箱 `lixiaoxiao9888@gmail.com` · 微信 `lisenlin998`

### 🎬 分镜引擎专项赞助用户

感谢以下用户赞助分镜引擎的开发（开放中）：

*你的头像将出现在这里。*

| 赞助用户 | 联系方式 |
| --- | --- |
| 汤圆（用老李 skills 出剧 · 包算力 · 包发行） | 微信：fush989 |

---

## 🔥 9 条烧钱 P0 硬红线（任一触发 = `validate_prompt.py` FAIL，不准出稿）

| # | 码 | 红线 | 一句话记法 |
|:---:|:---|:---|:---|
| 1 | `C1b-SUBTITLE-BRACKET` | 禁字幕括号 | 台词写 `台词：@角色（语气）：“……”`，严禁外层套 `【】` |
| 2 | `C1b-HARDCUT-FREEZE` | 硬切禁定格 | 换机位硬切演满到最后一帧；只有尾帧定格才写末 0.5s 稳停 |
| 3 | `C1b-WIDE-MISSING-CHR` | 全景全员点名 | 全景逐个点名在场 `@CHR` 与方位，禁「众人 / 两翼」 |
| 4 | `C86-FREEZERUN` | 打斗禁站桩 | 禁连续 ≥3 镜（≥6s）无攻防无台词 |
| 5 | `C1b-COMBAT-SLOW` / `C1b-OPEN-EMPTY` | 文武双轨时钟 | 打斗镜短促；开篇禁连切 ≥2 个空镜 |
| 6 | `C1b-DLG-MISMATCH` | 口播硬上限 | >1.2s 镜头台词 ≤6.0 字/秒，且必须口语 |
| 7 | `C24d-BAN-OVERLOAD` | 段 7 极简 4 项 | 只锁：画面禁字幕/禁水印，音频禁 BGM/禁旁白 |
| 8 | `A2-OUTDOOR-219` | 场景图比例 | 室外大场景 16:9；横屏大中型室内优先 21:9 |
| 9 | `A4-LAYOUT` / `A6-ONE-PROP` | 版式 | 角色四格 1×4 横排；道具默认 16:9 单体静物 |

## 🧭 这是什么

一套**给 AI 助手执行的 AIGC 全流程创作规则库**（OpenClaw Skill / Agent 技能包）：**1 个总控**（`short-drama-director`）+ **10 个子技能**（`sd-*-engine`），**四层纵深**——可路由、可挂载、可机检。

> **核心理念**：**用户看到 5 个问题，AI 内部跑 100 条规则。** 锁、路由、子技能挂载、机检全部由总控内部完成，用户只回答「做什么 / 从哪来 / 什么模型 / 什么画幅 / 要什么结果」——但开场锁必须弹出来让你勾。

它解决三件事：

| 痛点 | 解法 | 结果 |
|:---|:---|:---|
| 人设 / 场景一镜一变 | Asset-First：角色 / 场景 / 道具先锁定再进分镜 | 跨镜、跨段、跨集不漂移 |
| 生成完才发现不能投 | 开场锁 + 投喂必查清单 + P0~P2 门禁 + 机检 C1~C41 | 错误拦在生成之前 |
| 拼不出可投喂的稿 | 七段式结构化提示词 + 素材接线单 + 迷你工作台 | 从想法到能跑零改写 |

> 🔑 **本包不持有图**：交付的是「提示词 + 接线说明书」。默认 M1（图号占位），主档 `.md` 本来就有资产提示词 + 图号 + 接线单，拖进迷你工作台一键出图。参考图方案分三档：**M0 纯提示词 / M1 编号占位（默认）/ M2 已入库**。

## 🔒 开场三组 8 项必选锁（多段任务 + D 段缝 = 9 项）

| 组 | 锁 | 选项 / 说明 |
|:---:|:---|:---|
| **立项方向** | **市场合规轨** | ① 国内精品（12.1 全量合规）② 海外发行 — ★ 未指定 = 停下询问 |
| | **〇·1 素材来源** | ① 原创 ② 改编 ③ 对标爆款 ④ 热点速成（③④ 先出《对标情报卡》） |
| **成片规格** | **A 模型版本** | ① Seedance 2.6（45s）② Seedance 2.5（30s）③ Seedance 2.0（15s）三选一 |
| | **B 画幅** | 16:9 / 9:16 / 21:9 |
| | **D 段缝衔接**（仅多段） | ① 换机位硬切（首选）② 尾帧定格承接（末 0.5s 稳停）；多段必选 |
| **视觉预演** | **角色板式** | 四格纯图板 / 八格拼版，二选一互斥 |
| | **场景方案** | 双图方案 C+（模板图 + 白模轴测）/ 二合一方案 C++，二选一互斥 |
| | **黑白素描故事板** | ① 需要（2×2~4×3 自动配格）② 暂不需要 |
| | **I 画风锁** | 候选卡内勾选（含「按你的推荐走」），选定即冻结 |

> 交付形态已**取消前置锁**：统一交付标准 `.md` 主档，离线看板与 MD 导出都在迷你工作台里一键完成。
> 另含动作强度三档：`R1 写实克制` / `R2 商业高燃（默认）` / `R3 玄幻大招`。

## 🧩 四层纵深架构

| 层 | 技能 | 职责 |
|:---:|:---|:---|
| **L0 总控** | `short-drama-director` | 锁系统 · 55 份规则库 · 七段式 · 机检 C1~C41 · 动态指令编译 · Wiki 检索 |
| **L1 决策** | `sd-decision-engine` | 情境映射 E01~E15 + 80/15/5 权重 + 情绪锚点 + 构图雷区白名单 |
| **L2 生产** | `sd-recon-engine` | 素材采风与对标情报（《对标情报卡》） |
| | `sd-script-engine` | 剧本创作与小说改编（六阶段编剧链 + 圆桌审核 + 台词拟人化） |
| | `sd-asset-engine` | 资产锁定（三清单 · 场景五宫格 · 道具单实例锁 · 人群调度） |
| | `sd-storyboard-engine` | 文戏 / 日常戏分镜（故事板图 · 剧情分镜格 · 段内衔接） |
| | `sd-combat-engine` | 通用打戏分镜 |
| | `sd-xuanhuan-engine` | 玄幻仙侠打戏（黄金颗粒度 · 双向攻防 · 收束闭环） |
| | `sd-real-engine` | 真人写实打戏（R1 克制档 · 11 环动力链） |
| **L3 交付** | `sd-feed-engine` | 投喂层闸门 G1~G8 + 素材接线单 + 多段衔接 + 工程语言清洗 |
| | `sd-qc-engine` | 成片质检与连续性管理（台账 · 转场 · 声音设计 · BGM Cue Sheet） |

## ⚙️ 30 秒上手

```bash
# 包级自检（11 项全流程总检 · 55 份规则库）
python run_all_checks.py

# 开场锁齐备后，编译本集精简执行指令（≤6000 字零分支）
python short-drama-director/scripts/compile_episode_brief.py --model 2.5 --aspect 16:9 --seam hardcut

# 出稿质检（一次跑完：投喂层闸门 + C 系机检，FAIL 清零才交付）
python sd-feed-engine/scripts/gate_check.py <稿>.md --model 2.5 --aspect 16:9

# 打开制片级迷你工作台（一键出图 / 生视频 / AI 改词 / 导剪映）
python short-drama-director/scripts/board_studio.py <主档.md>

# 全包 Wiki 检索
python short-drama-director/scripts/wiki_engine.py --query "开场锁"
```

Windows 用户可直接双击根目录 **`启动迷你工作台.bat`**；macOS 用 **`启动迷你工作台.command`**。

## 📦 项目结构

```
manju-laoli-skill/
├── README.md / WIKI_INDEX.md          📖 本页 / 全包总图
├── 启动迷你工作台.bat / .command      🚀 工作台启动器
├── run_all_checks.py / run_stage.py   ✅ 11 项总检 / 阶段门禁入口
├── short-drama-director/              L0 总控（80 文件 · 55 份规则库 · 脚本全家桶）
│   ├── SKILL.md / README.md / CHANGELOG.md
│   ├── references/                    55 份规则库（含 style-bible 8 份）
│   └── scripts/                       compile_episode_brief / board_studio / wiki_engine / validate_prompt …
├── sd-decision-engine/                L1 决策
├── sd-recon-engine/                   L2 素材采风
├── sd-script-engine/                  L2 剧本
├── sd-asset-engine/                   L2 资产
├── sd-storyboard-engine/              L2 文戏分镜 + 故事板
├── sd-combat-engine/                  L2 通用打戏
├── sd-xuanhuan-engine/                L2 玄幻仙侠打戏
├── sd-real-engine/                    L2 真人写实打戏
├── sd-feed-engine/                    L3 投喂
└── sd-qc-engine/                      L3 质检 / 连续性 / 声音
```

## 🖥️ 平台与模型

| | 支持 |
|---|---|
| **Agent 平台** | OpenClaw · WorkBuddy · 豆包智能体 / 扣子（Coze）· Dify · Claude Code · Cursor · Codex |
| **视频模型** | **Seedance 2.6 / 2.5 / 2.0**（强制三选一，语法契约彻底分流；包内唯一模型线） |
| **输出** | 七段式投喂提示词 · `.md` 主档 · 离线看板 · 剪映草稿 · 情绪曲线 |

## 📜 更新历史

- **V9.5.25**（2026-12-29）— Seedance 2.0 防翻车四铁律 `C20p`~`C20s` · 3D 白模预检升级 · 迷你工作台双协议与 UI 修复 · run_stage 新增 P3/P5 阶段门
- **V9.0.0**（2026-12-22）— 动态指令编译 · 9 条烧钱 P0 硬红线 · Seedance 2.6/2.5/2.0 全通跑 · 迷你工作台 Range/一键高光/剪映字幕轨 · Wiki 检索 · 11 项总检全绿
- **V8.9.18**（2026-12-15）— 全平台通跑架构收口：16 种运镜主库 · D 锁二选一回归 · 慢动作冲突清零 · 2.0/2.5 拉平
- **V8.2.0**（2026-11-24）— 文武三轨分镜 · 场景五宫格 · 站位方案 C+/C++ · 机检扩至 C1~C41
- 更早版本见 [`short-drama-director/CHANGELOG.md`](short-drama-director/CHANGELOG.md)

---

---

---

<div align="center">

# 🇬🇧 English Overview

## Manju Laoli · AIGC Short-Drama Industrial Pipeline Skill

**V9.5.25 Official Release** · 1 router + 10 sub-skills · 55 rulebooks · one chain from brief to feed-ready prompts

![Version](https://img.shields.io/badge/version-V9.5.25-6a5acd?style=flat-square)
![Structure](https://img.shields.io/badge/structure-1%20router%20%7C%2010%20sub--skills-8e44ad?style=flat-square)
![Models](https://img.shields.io/badge/models-Seedance%202.6%20%7C%202.5%20%7C%202.0-9d4edd?style=flat-square)
![QC](https://img.shields.io/badge/QC-C1~C41-ff6b6b?style=flat-square)

> **What it is**: an executable rulebase for AI agents (OpenClaw Skill / Agent Skill package) that turns a short-drama idea into production-ready Shot prompts — locks, routing, sub-skill mounting and machine QC run inside the router; the user only answers five questions.

</div>

### 🆕 What's new in V9.5.25

| Upgrade | What it does |
|:---|:---|
| **Seedance 2.0 anti-fail four rules** | New lint gates `C20p` (no 3-person over-the-shoulder in one shot — 180° axis guard, FAIL) · `C20q` (no compound orbiting in a 2.0 shot) · `C20r` (no small-prop actions in wide shots) · `C20s` (2.0 cross-scene cut to close-up must re-anchor the interior background), wired into the 3D white-model pre-check |
| **3D white-model previs** | Multi-character walk-through per shot · two-turnpoint table avoidance · sit/kneel pose transitions · cross-segment end-state inheritance with floor tracks (V9.5.21) |
| **Mini workbench fixes** | Dual-protocol image endpoints filter (no more `/chat/completions` 404) · 3D white-model position inheritance and cross-episode isolation · narrow-screen header overlap fix · 'entity' → 'asset' wording (V9.5.22–25) |
| **Dynamic brief compiler** | `compile_episode_brief.py` compiles the episode's rules into a ≤6,000-character branchless instruction sheet after the opening locks, syncing the 9 P0 red lines; part of the 11-item suite check |
| **9 cost-burning P0 red lines** | all nine promoted to code-level `FAIL` (`exit 1`) before a draft can ship |
| **Seedance 2.6 / 2.5 / 2.0** | three model tiers fully aligned: 2.6 (45 s segment, revise/continue), 2.5 (30 s), 2.0 (15 s) |
| **Mini workbench** | `board_studio.py`: HTTP Range 206 seeking, one-click highlight reel, 148 MB Jianying draft with subtitle track; drag the master `.md` in to generate images / videos / offline board |
| **LLM Wiki retrieval** | root `WIKI_INDEX.md` + `wiki_engine.py` (`--query` recall, `--build` refresh, `--lint` dead-link check) |
| **Zero cross-package conflict** | D-lock naming, scene aspect rules (outdoor 16:9 / indoor 21:9), dialogue-open threshold (15 s ≥ 3) unified; package-wide 0 CRLF |

### 🔒 Opening locks (3 groups × 8 items; multi-segment adds D = 9 items)

| Group | Locks |
|:---|:---|
| **Project direction** | Market compliance track (domestic / overseas) · Source (original / adaptation / benchmark / trend) |
| **Specs** | A Model (Seedance 2.6 / 2.5 / 2.0) · B Aspect (16:9 / 9:16 / 21:9) · D Seam (multi-segment only: hard camera cut / end-frame hold) |
| **Visual previs** | Character sheet layout · Scene scheme (C+ two images / C++ one image) · Black-and-white sketch storyboard · I Style lock |

> Delivery format is no longer a pre-lock: the standard `.md` master is always delivered; offline board and MD export live inside the mini workbench.

### ⚙️ Quick start

```bash
python run_all_checks.py                                   # 11-item suite check
python short-drama-director/scripts/compile_episode_brief.py --model 2.5 --aspect 16:9 --seam hardcut
python sd-feed-engine/scripts/gate_check.py draft.md --model 2.5 --aspect 16:9
python short-drama-director/scripts/board_studio.py master.md
python short-drama-director/scripts/wiki_engine.py --query "opening locks"
```

### 🖥️ Platforms & models

| | Support |
|---|---|
| **Agent platforms** | OpenClaw · WorkBuddy · Doubao Agent / Coze · Dify · Claude Code · Cursor · Codex |
| **Video models** | **Seedance 2.6 / 2.5 / 2.0** (choose one; syntax contracts fully split — the only model line in this package) |
| **Outputs** | 7-section feed prompts · `.md` master · offline board · Jianying draft · emotion curve |

### 📄 License

**MIT**

---

## 🙌 贡献者与团队

感谢参与产品设计、开发、测试、内容与社区建设的成员：

<table>
<tr>
<td width="50%" valign="top">
  <img src="https://github.com/lixiaoxiao9888-create.png?size=64" alt="老李" width="56" align="left">
  <strong>老李<br><sub>项目发起者 · 总编导 · 微信：lisenlin998</sub></strong><br>
  <a href="mailto:lixiaoxiao9888@gmail.com">lixiaoxiao9888@gmail.com</a><br>
  <em>用作品说话。</em>
  <br clear="left">
</td>
<td width="50%" valign="top">
  <img src="https://github.com/coco38622.png?size=64" alt="evo" width="56" align="left">
  <strong>evo<br><sub>格式支线贡献者 · GitHub：coco38622</sub></strong><br>
  <a href="https://github.com/coco38622">@coco38622</a><br>
  <em>让格式支线与官方文档逐字对齐。</em>
  <br clear="left">
</td>
</tr>
<tr>
<td width="50%" valign="top">
  <strong>JY<br><sub>子技能规范贡献者</sub></strong><br>
  <em>好故事，不分国界。</em>
  <br clear="left">
</td>
<td width="50%" valign="top">
  <em>虚位以待 —— 期待你加入。</em>
</td>
</tr>
</table>

## V9.5.25 稳定性能力与边界

新增完整章节分页、JSON/text 统一门禁、多对白累计及 JSON 单源导出。使用单源项目时必读 `short-drama-director/references/project-bundle-contract.md`。导出仅含资产提示词与 P3CLEAN_GRID 计划；不是已生成图片，也不是已经过 P4 模型适配的投喂稿。旧示例回归和未解决项见包外交付说明，不以机检 PASS 代替语义与实拍验收。
