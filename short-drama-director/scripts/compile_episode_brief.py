#!/usr/bin/env python3
"""
compile_episode_brief.py — V9.5.21 开场锁动态执行宪法编译器

按用户选定的开场锁（模型 / 画幅 / 段缝 / 文武赛道 / 影调卡 / 场景类型 / 素材形态 / 时长），
实时从权威源抽取本集唯一生效条款、物理裁剪全部无关分支，编译输出 ≤6000 字的
《本集精简执行指令》（Episode Brief），解决全能大包上下文过载与多分支注意力稀释。

防漂移铁律：
  1. 9 条烧钱 P0 硬红线实时读取自 SKILL.md（不硬编码副本）；
  2. 影调美术卡实时读取自 references/style-bible/style-prefix-blocks.md（只抽 1 张）；
  3. 仅输出本集选定分支，彻底屏蔽未选模型、未选段缝、未选打斗档与历史沿革。
"""

import argparse
import json
import math
import os
import re
import sys
from pathlib import Path

VERSION = "9.5.21"
DEFAULT_MAX_CHARS = 6000

SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent
SKILL_MD = BASE_DIR / "SKILL.md"
STYLE_BLOCKS_MD = BASE_DIR / "references" / "style-bible" / "style-prefix-blocks.md"

MODEL_SPECS = {
    "2.6": {
        "name": "Seedance 2.6",
        "max_seg": 45,
        "rec_seg": 30,
        "img_limit": 50,
        "char_limit": 3600,
        "min_shots_combat": {15: 8, 25: 13, 30: 16, 45: 22},
        "note": "支持 5~45s（整 5 秒倍数），单段至多 50 张参考图；45s 内短切片可单段直出免段缝；台词严禁套【】防烧白字幕。",
    },
    "2.5": {
        "name": "Seedance 2.5",
        "max_seg": 30,
        "rec_seg": 30,
        "img_limit": 30,
        "char_limit": 3000,
        "min_shots_combat": {15: 8, 25: 13, 30: 16},
        "note": "支持 5~30s（整 5 秒倍数，主段吃满 25s/30s 减少段缝），单段至多 30 张参考图；台词严禁套【】防烧白字幕。",
    },
    "2.0": {
        "name": "Seedance 2.0",
        "max_seg": 15,
        "rec_seg": 15,
        "img_limit": 9,
        "char_limit": 2400,
        "min_shots_combat": {10: 6, 15: 8},
        "note": "支持 5~15s（整 5 秒倍数），单段至多 9 张参考图；不支持首尾帧，严禁出现首尾帧字样；台词严禁套【】。",
    },
}

COMBAT_SPECS = {
    "none": {
        "label": "纯文戏 / 情绪对话轨（无打斗）",
        "validate_flag": "off",
        "rules": [
            "主力镜长 **2.5–4.5s**；反应镜/道具切镜 **~1.0s** 立马切回主讲人，绝不让镜头脱离人物太久。",
            "**开篇禁双全景空镜**（`C1b-OPEN-EMPTY` FAIL）：首句台词前严禁连续 ≥2 个全景/远景/空镜。",
            "台词语速严守 **`≤6.0 字/秒`**，全程活人口语（禁书面腔、禁生造怪词），每句带语气情绪与微动作反应。",
            "全景/大全景/远景镜行必逐个点名全部在场 `@CHR-XX` 及画面方位，严禁「众人/几人/两翼」模糊群称。",
            "单镜 ≥2 人必须写明各自视线落点；单人特写/近景严禁点名画外他角（`C20f`）。",
        ],
    },
    "R1": {
        "label": "R1 真人写实格斗轨（零特效 · 物理肉搏）",
        "validate_flag": "auto",
        "rules": [
            "打斗镜长：**起步 ~1.0s**，冲刺/瞬击/躲闪帧 **0.2–0.5s**，单镜严禁 >3.5s；30s ≥16 镜 / 15s ≥8 镜 / 45s ≥22 镜。",
            "严禁连续 ≥3 镜（≥6.0s）既无攻防又无台词的哑巴站桩/瞪眼空镜（`C86-FREEZERUN` FAIL）。",
            "严格执行 **11 环动力链**（蹬地→拧胯→转腰→送肩→出拳/出腿→真实受击形变/滑退），**零玄幻粒子/光效/法阵**。",
            "打斗段声轨：**只要高密拳肉/衣料/环境碰撞音效，禁 BGM**；台词短促爆发、严守 `≤6.0 字/秒`。",
            "全景/远景镜行必逐个点名本段全部在场 `@CHR-XX` 及方位，严禁「几人/打手们/众人」漏写角色。",
        ],
    },
    "R2": {
        "label": "R2 冷兵器武侠轨（零法术特效 · 招式与兵刃碰撞）",
        "validate_flag": "auto",
        "rules": [
            "打斗镜长：**起步 ~1.0s**，拔刀/冲刺/架招撞击帧 **0.2–0.5s**，单镜严禁 >3.5s；30s ≥16 镜 / 15s ≥8 镜 / 45s ≥22 镜。",
            "严禁连续 ≥3 镜（≥6.0s）既无攻防又无台词的站桩对峙（`C86-FREEZERUN` FAIL）；禁相持架招空耗。",
            "物理冷兵器优先：刀剑轨迹、火星溅射、衣袂受风、步法错位与破防反馈，**零法阵/法相/能量波**。",
            "打斗段声轨：**金铁交鸣 + 破风 + 碎石脚步音效，禁 BGM**；短句交锋口播 `≤6.0 字/秒`。",
            "全景/远景镜行必逐个点名本段全部在场 `@CHR-XX` 及武器方位，严禁「双翼/众人」模糊代指。",
        ],
    },
    "R3": {
        "label": "R3 玄幻仙侠斗法轨（法武合一 · 实体特效）",
        "validate_flag": "auto",
        "rules": [
            "打斗镜长：**起步 ~1.0s**，瞬身冲刺/法术爆点帧 **0.2–0.5s**，单镜严禁 >3.5s；30s ≥16 镜 / 15s ≥8 镜 / 45s ≥22 镜。",
            "严禁连续 ≥3 镜（≥6.0s）既无攻防又无台词的哑巴站桩/瞪眼空镜（`C86-FREEZERUN` FAIL）。",
            "特效须写**三层实体材质+物理毁伤**（外层气浪/中层形体/内层高亮核 + 碎石裂地/烟尘），禁空泛「灵力光效」。",
            "法武合一：术法释放必须绑定人物蓄势/挥剑/踏步等身体发力链，禁站桩隔空对波；**纯高密音效、禁 BGM**。",
            "全景/远景镜行必逐个点名本段全部在场 `@CHR-XX` 及各自方位与兵刃，严禁「双翼/众人/众弟子」模糊代指。",
        ],
    },
}

SEAM_SPECS = {
    "hardcut": {
        "label": "D锁① · 换机位硬切（首选 · 无定格无余量）",
        "rules": [
            "每段末镜**直接演满真实动作或台词尾音到最后一帧硬切**，下一段首镜更换景别与机位承接。",
            "⛔ **严禁出现 `末 0.5s 稳停定格`、`动作完全静止`、`接口余量 0.5 秒` 等任何定格/留白句式**（触发 `C1b-HARDCUT-FREEZE` 硬 FAIL）。",
            "⛔ 严禁写已废止的 `【接续状态】` 尾行（触发 `C11` 硬 FAIL）；剪辑余量交由剪映后期裁帧处理。",
        ],
    },
    "freeze": {
        "label": "D锁② · 尾帧定格承接（首尾帧 / 截帧续接）",
        "rules": [
            "非末段的段末镜写明「末 0.5 秒全体保持姿态与站位、动作稳停定格」（前置 0.5s 收束窗），且该末镜 0.5s 定格区不排台词。",
            "末镜景别须装下在场主要人物（禁大远景/贴脸特写），便于直接截取清晰尾帧作为下段首帧参考。",
            "下段首镜以 0 级同档景别承接该尾帧；⛔ 仍严禁写已废止的 `【接续状态】` 尾行（触发 `C11` 硬 FAIL）。",
        ],
    },
}

SCENE_SPECS = {
    "outdoor": "本集以**室外/街景/自然大场景**为主：场景资产图一律 **`16:9`**，保留完整天际线与纵向纵深（严禁用 `21:9`，防图生视频顶部硬补马赛克）。",
    "indoor": "本集以**室内中大型封闭空间**为主：场景资产图优先 **`21:9`** 宽幅全景以交代完整空间格局（小空间如轿厢/洗手间仍用 `16:9`）。",
    "mixed": "本集含室内外切换：**室外/街景/自然大场景一律 `16:9`**（保天际线）；仅横屏**室内中大型空间**使用 `21:9`。",
}

MODE_SPECS = {
    "M1": "默认 M1（编号占位+接线单）：主档同步交付角色/场景/道具出图提示词、投喂 `@CHR/@SCN/@PRP（参考图N）` 与文末《素材接线单》，不索要成品图。",
    "M0": "M0 纯文字模式：不使用 `图N` 编号与接线单，改用文字外观锚定锁保持跨镜一致。",
    "M2": "M2 已出图核验模式：基于用户已登记资产图册核验编号与视觉一致，仅在确实看过图时做图像级核验断言。",
}


def extract_p0_redlines(skill_path: Path = SKILL_MD) -> str:
    """Live-extract the 9 P0 red lines from SKILL.md to prevent any drift."""
    text = skill_path.read_text(encoding="utf-8")
    m = re.search(
        r"(## 🔥 出稿前 9 条烧钱 P0 硬红线.*?)(?=\n## |\Z)",
        text,
        re.S,
    )
    if not m:
        raise ValueError(f"未在 {skill_path} 中找到「## 🔥 出稿前 9 条烧钱 P0 硬红线」章节")
    block = m.group(1).strip()
    # Keep only the numbered list lines (> 1. ... > 9. ...) for compact high-SNR output
    lines = [ln.lstrip("> ").strip() for ln in block.splitlines() if re.match(r"^>\s*\d+\.", ln)]
    if len(lines) < 9:
        raise ValueError(f"SKILL.md 烧钱 P0 红线不足 9 条（仅检出 {len(lines)} 条）")
    return "\n".join(lines)


def extract_style_card(style_arg: str, blocks_path: Path = STYLE_BLOCKS_MD) -> tuple[str, str]:
    """Live-extract exactly 1 style card (01..24) or return custom style text."""
    s = (style_arg or "").strip()
    if s.lower().startswith("custom:"):
        custom = s.split(":", 1)[1].strip()
        if not custom:
            raise ValueError("custom: 后必须填写自定义画风描述")
        return "自定义手写画风", f"```text\n【STYLE｜影调美术 · 全片锁死】\n{custom}\n```"
    m_num = re.fullmatch(r"0?([1-9]|1\d|2[0-4])", s)
    if not m_num:
        raise ValueError(f"无效的 --style 参数：{style_arg}（请填 01~24 编号，或 custom:自定义描述）")
    code = f"{int(m_num.group(1)):02d}"
    text = blocks_path.read_text(encoding="utf-8")
    m = re.search(rf"(### {code} · [^\n]+)\n(.*?)(?=\n### |\Z)", text, re.S)
    if not m:
        raise ValueError(f"未在 {blocks_path} 中找到编号 {code} 的影调美术卡")
    title = m.group(1).replace("### ", "").strip()
    body = m.group(2).strip()
    return title, body


def compile_brief(
    model: str = "2.5",
    aspect: str = "16:9",
    seam: str = "hardcut",
    combat: str = "none",
    style: str = "03",
    scene_type: str = "mixed",
    mode: str = "M1",
    duration: int = 90,
    episode: str = "未命名剧集·第01集",
    max_chars: int = DEFAULT_MAX_CHARS,
) -> str:
    if model not in MODEL_SPECS:
        raise ValueError(f"不支持的 --model: {model}（仅支持 2.6 / 2.5 / 2.0）")
    if aspect not in ("16:9", "9:16", "21:9"):
        raise ValueError(f"不支持的 --aspect: {aspect}（支持 16:9 / 9:16 / 21:9）")
    if seam not in SEAM_SPECS:
        raise ValueError(f"不支持的 --seam: {seam}（仅支持 hardcut / freeze）")
    if model == "2.0" and seam == "freeze":
        # 2.0 has no first/last frame; freeze falls back to single reference frame note
        seam_note_extra = "（注：Seedance 2.0 无首尾帧，截帧仅作普通参考图传入，占单段 9 图名额。）"
    else:
        seam_note_extra = ""
    if combat not in COMBAT_SPECS:
        raise ValueError(f"不支持的 --combat: {combat}（仅支持 none / R1 / R2 / R3）")
    if scene_type not in SCENE_SPECS:
        raise ValueError(f"不支持的 --scene-type: {scene_type}（仅支持 outdoor / indoor / mixed）")
    if mode not in MODE_SPECS:
        raise ValueError(f"不支持的 --mode: {mode}（仅支持 M1 / M0 / M2）")

    mspec = MODEL_SPECS[model]
    cspec = COMBAT_SPECS[combat]
    sspec = SEAM_SPECS[seam]

    seg_len = min(duration, mspec["rec_seg"])
    seg_len = max(5, int(math.ceil(seg_len / 5.0) * 5))
    seg_len = min(seg_len, mspec["max_seg"])
    seg_count = max(1, math.ceil(duration / seg_len))
    multi_seg = seg_count > 1

    p0_redlines = extract_p0_redlines()
    style_title, style_body = extract_style_card(style)

    aspect_cn = {"16:9": "16:9 横屏", "9:16": "9:16 竖屏", "21:9": "21:9 电影宽银幕"}.get(aspect, aspect)
    seam_line = sspec["label"] if multi_seg else "单段直出（无需跨段段缝）"
    seam_rules_md = (
        "\n".join(f"- {r}" for r in sspec["rules"]) + (f"\n- {seam_note_extra}" if seam_note_extra else "")
        if multi_seg
        else "- 本集目标时长在单段上限内，一镜/单段直出，不设跨段段缝，严禁写定格余量或【接续状态】。"
    )
    combat_rules_md = "\n".join(f"- {r}" for r in cspec["rules"])

    # Pre-built skeleton matching ONLY chosen locks
    if seam == "freeze" and multi_seg:
        last_shot_hint = f"00:{seg_len-3:02d}.0-00:{seg_len:02d}.0 [镜头N] 中景 · 50mm · 平视 · 缓停。@CHR-01 与 @CHR-02 保持站位，末 0.5 秒全体保持姿态与站位、动作稳停定格。声音：[SFX: 环境余响]。台词：无。"
    else:
        last_shot_hint = f"00:{seg_len-2:02d}.0-00:{seg_len:02d}.0 [镜头N] 近景 · 85mm · 侧45度 · 急推。@CHR-01 动作/台词演满至最后一帧直接硬切（不写定格与接口余量）。声音：[SFX: 动作收束音效]。台词：@CHR-01（冷沉）：“……”"

    sfx_hint = "纯高密物理/环境音效，无BGM" if combat != "none" else "环境底噪与动作细微音效，按需极克制情绪铺底或无BGM"
    seg_type_tag = "战斗动作段" if combat != "none" else "文戏对话段"

    brief = f"""# 《{episode}》本集精简执行指令（V{VERSION} 动态编译 · 零分支纯净版）

> **使用方式**：本文件已按本集开场锁完成分支裁剪。写分镜与投喂稿时**只需严格执行本文**，不必回头翻阅无关模型/赛道/历史文档；写完后立刻运行文末一键机检命令，**`FAIL=0` 才允许拿去生视频**。

## 一、本集锁定规格（唯一生效）
- **模型**：{mspec['name']}（单段上限 `{mspec['max_seg']}s` · 建议 `{seg_len}s × {seg_count} 段` ≈ `{seg_len * seg_count}s` · 单段参考图 `≤{mspec['img_limit']} 张` · 单段字数 `≤{mspec['char_limit']} 字`）
- **模型要点**：{mspec['note']}
- **画幅 / 赛道**：{aspect_cn} ｜ {cspec['label']}
- **段缝策略**：{seam_line}
- **素材形态**：{MODE_SPECS[mode]}
- **影调锁**：{style_title}

## 二、出稿前 9 条烧钱 P0 硬红线（实时同步自 SKILL.md · 任一触发即 FAIL）
{p0_redlines}

## 三、本集唯一影调美术卡（全片锁死，不塞入段 7 禁项）
{style_body}

## 四、本集唯一节奏与镜头铁律（{cspec['label']}）
{combat_rules_md}

## 五、本集唯一段缝与资产出图规范
{seam_rules_md}
- **场景画幅**：{SCENE_SPECS[scene_type]}
- **角色与道具板式**：角色四格板一律 **`1×4` 横向并排**（无脸全身+图底声纹波形与 ≤8 词英文音色标签，禁 `2×2` 压扁）；道具默认**单张 `16:9` 纯净单体静物**（仅双面/复杂机关按需 4 格，禁人手入镜）。

## 六、本集唯一七段式投喂骨架（直接照抄 · 严禁旧格式）
```text
【画幅风格】{aspect_cn}，[时代/核心视觉调性]，{seg_type_tag}（aspect_ratio={aspect}）
【场景资产】@SCN-01（参考图N）；时段光影：[主光方向/色温/光比/空气介质≤2层]；@PRP-01（参考图M）
【核心人物】@CHR-01（参考图1，声线锁：[音色/语速/情绪底色]）；@CHR-02（参考图2，声线锁：……）
【站位声明】@CHR-01（画面左 · 具体锚点 · 朝右 · 姿态）；@CHR-02（画面右 · 具体锚点 · 朝左 · 姿态）；之外无其他人物 | 机位侧=基准机位侧 | 固定可见锚=[场景背景锚]
【时间轴分镜】
00:00.0-00:02.5 [镜头1] 全景 · 35mm · 平视 · 缓推。画面左 @CHR-01（具体动作），画面右 @CHR-02（具体动作）……（凡全景必点名本段全部在场 @CHR）。声音：[SFX: 具体环境/动作声]。台词：@CHR-01（语气）：“口语台词，严格≤6.0字/秒。”
……（中段按本集节奏时钟切镜，严禁台词外层套【】）……
{last_shot_hint}
【音效】{sfx_hint}
【强制禁止项】画面：禁字幕、禁水印（含 Logo）；音频：禁背景音乐、禁旁白。
```

## 七、分阶段前置过站门禁（每步出完即检 · 0 FAIL 才进下一步）
严禁拖到最后才统一大体检！每完成一个阶段立刻运行对应命令，照 `FAIL` 定点修复至清零再进入下一阶段：
```bash
python3 run_stage.py --stage P0 <00_立项包.md> --multi-segment                     # 过 P0 锁门 → 准进 P1 剧本
python3 run_stage.py --stage P1 <01_剧本.md> --market domestic                     # 过 P1 剧本门 → 准进 P2 资产
python3 run_stage.py --stage P2 <02_资产交付.md>                                   # 过 P2 资产门 → 准进 P3/P4 分镜
python3 run_stage.py --stage P4 <本集主档.md> --model {model} --aspect {aspect}    # 过 P4 分镜门(含C系+契约+工作台) → 准交付
```
"""
    brief = brief.strip() + "\n"
    if len(brief) > max_chars:
        raise ValueError(f"编译产物超预算：{len(brief)} 字 > 上限 {max_chars} 字")
    return brief


def run_self_test() -> int:
    cases = [
        dict(model="2.5", aspect="16:9", seam="hardcut", combat="R3", style="03", scene_type="outdoor", mode="M1", duration=90, episode="断碑试剑·第01集"),
        dict(model="2.5", aspect="9:16", seam="hardcut", combat="none", style="17", scene_type="indoor", mode="M1", duration=60, episode="都市文戏测试·第01集"),
        dict(model="2.0", aspect="9:16", seam="freeze", combat="R1", style="14", scene_type="mixed", mode="M1", duration=45, episode="现代搏击·第01集"),
        dict(model="2.6", aspect="16:9", seam="hardcut", combat="R2", style="01", scene_type="outdoor", mode="M0", duration=45, episode="单段武侠·第01集"),
        dict(model="2.5", aspect="16:9", seam="freeze", combat="none", style="custom:胶片暖调写实，35mm颗粒感", scene_type="indoor", mode="M2", duration=60, episode="自定义画风·第01集"),
    ]
    for idx, kw in enumerate(cases, 1):
        out = compile_brief(**kw)
        assert len(out) <= DEFAULT_MAX_CHARS, f"case {idx} too long: {len(out)}"
        assert "台词：【" not in out, f"case {idx} leaked 台词：【"
        assert "C1b-SUBTITLE-BRACKET" in out, f"case {idx} missing live P0 redlines"
        assert "画面：禁字幕、禁水印（含 Logo）；音频：禁背景音乐、禁旁白。" in out, f"case {idx} missing 4-item ban"
        if kw["combat"] == "none":
            assert "三层实体材质" not in out and "11 环动力链" not in out, f"case {idx} leaked combat rules into drama"
        if kw["combat"] == "R3":
            assert "11 环动力链" not in out, f"case {idx} leaked R1 into R3"
        if kw["seam"] == "hardcut":
            assert "动作稳停定格。声音" not in out, f"case {idx} leaked freeze shot into hardcut"
        if kw["duration"] <= MODEL_SPECS[kw["model"]]["max_seg"]:
            assert "单段直出" in out, f"case {idx} should detect single-segment"
    print(f"[PASS] compile_episode_brief.py --self-test ({len(cases)}/{len(cases)} cases passed, max_chars <= {DEFAULT_MAX_CHARS})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="按开场锁动态编译 ≤6000 字《本集精简执行指令》")
    ap.add_argument("--model", default="2.5", choices=["2.6", "2.5", "2.0"], help="A锁：模型版本")
    ap.add_argument("--aspect", default="16:9", choices=["16:9", "9:16", "21:9"], help="B锁：画幅")
    ap.add_argument("--seam", default="hardcut", choices=["hardcut", "freeze"], help="D锁：段缝（hardcut=①换机位硬切 / freeze=②尾帧定格）")
    ap.add_argument("--combat", default="none", choices=["none", "R1", "R2", "R3"], help="文武赛道（none/R1/R2/R3）")
    ap.add_argument("--style", default="03", help="I锁：影调卡编号 01~24，或 custom:自定义画风描述")
    ap.add_argument("--scene-type", default="mixed", choices=["outdoor", "indoor", "mixed"], help="场景空间类型（影响 16:9 / 21:9）")
    ap.add_argument("--mode", default="M1", choices=["M1", "M0", "M2"], help="素材形态（默认 M1）")
    ap.add_argument("--duration", type=int, default=90, help="目标单集总时长（秒）")
    ap.add_argument("--episode", default="未命名剧集·第01集", help="剧集与集数标题")
    ap.add_argument("--json-state", default="", help="可选：从 project_state.json 自动读取开场锁")
    ap.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="输出字符硬上限（默认 6000）")
    ap.add_argument("--out", default="", help="输出文件路径（留空则打印到 stdout）")
    ap.add_argument("--self-test", action="store_true", help="运行内置多锁组合自测")
    args = ap.parse_args()

    if args.self_test:
        return run_self_test()

    kw = dict(
        model=args.model,
        aspect=args.aspect,
        seam=args.seam,
        combat=args.combat,
        style=args.style,
        scene_type=args.scene_type,
        mode=args.mode,
        duration=args.duration,
        episode=args.episode,
        max_chars=args.max_chars,
    )
    if args.json_state:
        st = json.loads(Path(args.json_state).read_text(encoding="utf-8"))
        locks = st.get("locks", {})
        if locks.get("model") in MODEL_SPECS:
            kw["model"] = str(locks["model"])
        if locks.get("aspect") in ("16:9", "9:16", "21:9"):
            kw["aspect"] = str(locks["aspect"])
        if str(locks.get("seam", "")) in ("1", "hardcut"):
            kw["seam"] = "hardcut"
        elif str(locks.get("seam", "")) in ("2", "freeze"):
            kw["seam"] = "freeze"
        if locks.get("mode") in MODE_SPECS:
            kw["mode"] = str(locks["mode"])

    brief = compile_brief(**kw)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(brief, encoding="utf-8", newline="\n")
        print(f"[OK] 已生成《本集精简执行指令》：{out_p}（共 {len(brief)} 字，上限 {args.max_chars} 字）")
    else:
        sys.stdout.write(brief)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
