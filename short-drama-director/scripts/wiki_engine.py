#!/usr/bin/env python3
"""漫剧老李 AIGC · LLM Wiki 轻量知识检索与索引引擎（V9.5.21 · 零第三方依赖）

用法：
    python3 short-drama-director/scripts/wiki_engine.py --build          # 重新编译根目录 WIKI_INDEX.md
    python3 short-drama-director/scripts/wiki_engine.py --lint           # 检查索引死链、孤儿规则文件与同步性
    python3 short-drama-director/scripts/wiki_engine.py --query "五视图 同室"  # 按关键词精准召回 Top 规则词条
    python3 short-drama-director/scripts/wiki_engine.py --topic 打斗     # 按主题域列出全部权威词条
    python3 short-drama-director/scripts/wiki_engine.py --self-test      # 运行内置自检
"""
import argparse
import os
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PKG_ROOT = SCRIPT_DIR.parent.parent  # manju-laoli-skill/
WIKI_INDEX_PATH = PKG_ROOT / "WIKI_INDEX.md"

SKIP_NAMES = {"CHANGELOG.md", "RELEASE_NOTES_V8.6.0.md", "RELEASE_NOTES_V9.1.0.md", "README.md", "WIKI_INDEX.md", "LICENSE"}

# 8 大核心主题域路由规则（按目录与文件名自动归类）
TOPIC_RULES = [
    ("01 · 立项锁控与总控路由", lambda rel: rel.endswith("SKILL.md") or any(k in rel for k in (
        "asset-first-pipeline", "master-handbook", "production-ledger", "agent-platform-adapters",
        "platform-safety", "style-lock", "style-bible", "sd-recon-engine", "sd-decision-engine"
    ))),
    ("02 · 剧本开发与台词节奏", lambda rel: "sd-script-engine/" in rel or any(k in rel for k in (
        "dialogue", "screenplay", "vo-os-weaving", "emotion-beat"
    ))),
    ("03 · 资产图与场景三选一", lambda rel: "sd-asset-engine/" in rel or any(k in rel for k in (
        "scene-grid", "character-", "prop-template", "asset-delivery", "color-card", "three-list"
    ))),
    ("04 · 文戏分镜与快节奏", lambda rel: "sd-storyboard-engine/" in rel or any(k in rel for k in (
        "wenxi-", "facs-", "acting-direction", "camera-", "creative-transition", "cinematic-dramaturgy", "storyboard-"
    ))),
    ("05 · 打斗 T1–T5 与动作运镜", lambda rel: any(d in rel for d in (
        "sd-combat-engine/", "sd-xuanhuan-engine/", "sd-real-engine/"
    )) or any(k in rel for k in ("combat", "martial", "anime-ultimate", "xuanhuan", "hit-structure"))),
    ("06 · 空间站位与防穿帮军规", lambda rel: any(k in rel for k in (
        "spatial", "blocking", "blooper", "cross-segment", "segment-splicing", "crowd-behavior"
    ))),
    ("07 · 投喂适配与剪辑交付", lambda rel: "sd-feed-engine/" in rel or any(k in rel for k in (
        "model-adapters", "seedance-render", "prompt-feeding", "comfyui", "lighting-and-antifake"
    ))),
    ("08 · 质检门禁与迷你工作台", lambda rel: "sd-qc-engine/" in rel or any(k in rel for k in (
        "quality-gate", "machine-check", "continuity"
    ))),
]

# 高频实操场景速查表（Agent 首轮读到即可直接跳页，省去盲搜）
SCENARIO_JUMP_MAP = [
    ("开场立项 / 3 组 8 项前置锁", "short-drama-director/SKILL.md", "确认 8 项必选锁（含市场合规/场景三选一/素描故事板；交付统一走迷你工作台）与锁凭证落盘"),
    ("单张 16:9 场景图 / 五宫格同室锁 / 彩棋白模 / 融合图", "sd-asset-engine/references/scene-grid-template.md", "§三 五视图同室物理常量硬锁；§10.0 单张16:9；§10.3 彩棋白模"),
    ("单实体道具设定图（防双手锯/多实体）", "sd-asset-engine/references/prop-template.md", "默认 16:9 单实体纯净静物图规范"),
    ("角色定妆板（四格 / 八格）与防撞脸", "sd-asset-engine/references/character-portrait-templates.md", "角色面部标记、五官锁定与声纹标签"),
    ("短剧快节奏分镜（15s 6-7镜 / 30s 12-14镜）", "short-drama-director/references/wenxi-wuxi-storyboard-logic.md", "§六 对齐实测快切节奏、打破一镜一句与防模型降速三招"),
    ("T1–T5 五阶战力打斗与六维动作运镜", "sd-combat-engine/references/tier-and-finisher-system.md", "§〇·补 T1-T5 路由、1-1.5s 极速接战、单镜2-3招、六维运镜与合规受力"),
    ("玄幻 R3 大招与法宝群战", "sd-xuanhuan-engine/references/core-combat-laws.md", "T3 建筑/T4 山峰/T5 法则级破坏与三层延迟能量"),
    ("多段跨段站位防漂移与空间交接卡", "short-drama-director/references/cross-segment-spatial-handoff.md", "G8-HANDOFF 跨段空间交接卡与机位侧/固定可见锚"),
    ("成片穿帮防治与防分身双标站位", "short-drama-director/references/blooper-prevention-playbook.md", "高频实拍穿帮拦截与顶部单次 @图N 绑定"),
    ("Seedance 2.6 / 2.5 / 2.0 七段式投喂与清洗", "short-drama-director/references/model-adapters.md", "七段式权威骨架、台词语音与负面词收口"),
    ("迷你工作台（模型拉取一键生图 + 剪映草稿直连）", "short-drama-director/scripts/board_studio.py", "本地零依赖画板、模型接口生图、剪映草稿直写与 ffmpeg 粗剪"),
]


def discover_rule_files(pkg_root: Path = PKG_ROOT) -> list:
    """发现全包所有活跃规则 Markdown 文件（返回按相对路径排序的列表）。"""
    out = []
    for p in sorted(pkg_root.rglob("*.md")):
        if p.name in SKIP_NAMES:
            continue
        rel = p.relative_to(pkg_root).as_posix()
        if rel.startswith(".") or "__pycache__" in p.parts:
            continue
        out.append((rel, p))
    return out


def classify_topic(rel: str) -> str:
    for topic, pred in TOPIC_RULES:
        if pred(rel):
            return topic
    return "08 · 其他参考规范"


def extract_page_meta(rel: str, path: Path) -> dict:
    """提取单个 Markdown 规则页的标题、摘要关键词、大小与关联链接。"""
    raw = path.read_text(encoding="utf-8", errors="ignore")
    # 剥离 YAML frontmatter
    body = raw
    if body.startswith("---"):
        parts = body.split("---", 2)
        if len(parts) == 3:
            body = parts[2]

    title = ""
    h2s = []
    for ln in body.splitlines():
        s = ln.strip()
        if not title and s.startswith("# "):
            title = s[2:].strip()
        elif s.startswith("## "):
            h = re.sub(r"^[一二三四五六七八九十〇\d]+[、.．\s]*", "", s[3:].strip())
            h = re.sub(r"[`*_#]", "", h)
            if h and len(h2s) < 4:
                h2s.append(h[:24])
    if not title:
        title = Path(rel).stem
    title = re.sub(r"[`*_]", "", title)
    if len(title) > 48:
        title = title[:47] + "…"

    # 提取交叉引用的其他 .md 文件名（用于双向链接）
    linked = sorted(set(re.findall(r"([a-z0-9_-]+\.md)", body)))
    self_name = Path(rel).name
    linked = [x for x in linked if x != self_name and x not in SKIP_NAMES][:4]

    return {
        "rel": rel,
        "title": title,
        "topic": classify_topic(rel),
        "sections": h2s,
        "chars": len(raw),
        "linked": linked,
    }


def build_wiki_index(pkg_root: Path = PKG_ROOT) -> str:
    """编译生成轻量级全包 LLM Wiki 导航地图 WIKI_INDEX.md。"""
    files = discover_rule_files(pkg_root)
    pages = [extract_page_meta(rel, p) for rel, p in files]

    grouped = {}
    for pg in pages:
        grouped.setdefault(pg["topic"], []).append(pg)

    lines = [
        "# 漫剧老李 AIGC 全流程 Skill · LLM Wiki 检索总图（`WIKI_INDEX.md`）",
        "",
        "> **使用方式（Karpathy LLM Wiki 检索协议）**：本包共收录 **%d** 份活跃规则词条。Agent 执行任务时**严禁首轮全量通读全部文件**——请先用 3 秒扫描本索引，或运行 `python3 short-drama-director/scripts/wiki_engine.py --query \"<关键词>\"` 精准命中 **3–5 份**目标词条后按需打开阅读。" % len(pages),
        "",
        "## 一、高频实操场景直达地图（Scenario Jump Map）",
        "",
        "| 遇到什么需求 / 痛点 | 直达权威词条（路径） | 查阅重点 |",
        "|---|---|---|",
    ]
    for sc, path_str, note in SCENARIO_JUMP_MAP:
        lines.append(f"| **{sc}** | `{path_str}` | {note} |")

    lines.extend([
        "",
        "## 二、全包八大主题域原子词条索引",
        "",
    ])

    for topic in sorted(grouped.keys()):
        items = grouped[topic]
        lines.append(f"### {topic}（{len(items)} 篇）")
        lines.append("")
        lines.append("| 词条路径 | 标题摘要 | 核心章节 / 触发点 | 关联词条 |")
        lines.append("|---|---|---|---|")
        for pg in items:
            sec_str = " / ".join(pg["sections"][:3]) if pg["sections"] else "—"
            lnk_str = ", ".join(f"`{x}`" for x in pg["linked"][:3]) if pg["linked"] else "—"
            lines.append(f"| `{pg['rel']}` | {pg['title']} | {sec_str} | {lnk_str} |")
        lines.append("")

    lines.extend([
        "## 三、Wiki 索引维护命令",
        "",
        "- **按关键词即时检索**：`python3 short-drama-director/scripts/wiki_engine.py --query \"五视图 同室\"`",
        "- **改动规则后自动刷新本索引**：`python3 short-drama-director/scripts/wiki_engine.py --build`",
        "- **死链与孤儿文件体检**：`python3 short-drama-director/scripts/wiki_engine.py --lint`",
        "",
    ])
    return "\n".join(lines)


def query_wiki(query: str, pkg_root: Path = PKG_ROOT, top_k: int = 6) -> list:
    """零依赖关键词加权检索：标题(×5) + 路径(×4) + 章节名(×3) + 正文频次(×1)。"""
    tokens = [t.strip().lower() for t in re.split(r"[\s,，、/+]+", query or "") if len(t.strip()) >= 1]
    if not tokens:
        return []
    scored = []
    for rel, path in discover_rule_files(pkg_root):
        raw = path.read_text(encoding="utf-8", errors="ignore")
        low = raw.lower()
        rel_low = rel.lower()
        meta = extract_page_meta(rel, path)
        title_low = meta["title"].lower()
        sec_low = " ".join(meta["sections"]).lower()
        score = 0
        matched_tokens = []
        for tok in tokens:
            hit = False
            if tok in title_low:
                score += 12
                hit = True
            if tok in rel_low:
                score += 10
                hit = True
            if tok in sec_low:
                score += 6
                hit = True
            cnt = low.count(tok)
            if cnt:
                score += min(cnt, 8)
                hit = True
            if hit:
                matched_tokens.append(tok)
        if score > 0:
            # 多词全部命中加权
            if len(matched_tokens) == len(tokens) and len(tokens) > 1:
                score += 15
            scored.append((score, meta, matched_tokens))
    scored.sort(key=lambda x: (-x[0], x[1]["rel"]))
    return scored[:top_k]


def lint_wiki(pkg_root: Path = PKG_ROOT) -> tuple:
    """校验 WIKI_INDEX.md 与全包实际规则文件是否 100% 同步（零死链、零漏登）。"""
    index_path = pkg_root / "WIKI_INDEX.md"
    errors = []
    if not index_path.exists():
        return False, ["根目录缺失 WIKI_INDEX.md，请先运行 --build 生成"]

    idx_txt = index_path.read_text(encoding="utf-8")
    # 抽取表格中登记的相对路径（带 / 且以 .md 结尾）
    indexed = set(re.findall(r"`([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.md)`", idx_txt))
    actual = {rel for rel, _ in discover_rule_files(pkg_root)}

    dead = sorted(indexed - actual)
    orphans = sorted(actual - indexed)
    for d in dead:
        errors.append(f"死链（索引有但文件不存在）：{d}")
    for o in orphans:
        errors.append(f"孤儿规则文件（未登记进 WIKI_INDEX.md）：{o}")

    # 检查直达地图里的非 .md 脚本路径也真实存在
    for _, p_str, _ in SCENARIO_JUMP_MAP:
        if not (pkg_root / p_str).exists():
            errors.append(f"直达地图目标不存在：{p_str}")

    return len(errors) == 0, errors


def self_test() -> int:
    ok, errs = lint_wiki(PKG_ROOT)
    assert ok, f"Wiki lint failed: {errs}"
    r1 = query_wiki("五视图 同室", PKG_ROOT)
    assert r1 and any("scene-grid-template.md" in m["rel"] for _, m, _ in r1), f"Query 1 missed: {r1}"
    r2 = query_wiki("T1 T5 战力 打斗", PKG_ROOT)
    assert r2 and any("tier-and-finisher-system.md" in m["rel"] for _, m, _ in r2), f"Query 2 missed: {r2}"
    r3 = query_wiki("快节奏 镜长", PKG_ROOT)
    assert r3 and any("wenxi-wuxi-storyboard-logic.md" in m["rel"] for _, m, _ in r3), f"Query 3 missed: {r3}"
    print(f"[+] wiki_engine.py self-test PASSED ({len(discover_rule_files(PKG_ROOT))} pages indexed, 0 dead links, 3/3 queries hit)")
    return 0


def main():
    ap = argparse.ArgumentParser(description="漫剧老李 AIGC · LLM Wiki 轻量检索与索引引擎")
    ap.add_argument("--build", action="store_true", help="重新编译生成根目录 WIKI_INDEX.md")
    ap.add_argument("--lint", action="store_true", help="检查索引死链与漏登词条")
    ap.add_argument("--query", type=str, help="按关键词检索最相关的规则词条")
    ap.add_argument("--topic", type=str, help="按主题关键词过滤词条列表")
    ap.add_argument("--top", type=int, default=6, help="返回条数上限（默认 6）")
    ap.add_argument("--self-test", action="store_true", help="运行内置自检")
    args = ap.parse_args()

    if args.build:
        content = build_wiki_index(PKG_ROOT)
        WIKI_INDEX_PATH.write_text(content, encoding="utf-8")
        print(f"[+] Built {WIKI_INDEX_PATH.name} ({len(content)/1024:.1f} KB, {len(discover_rule_files(PKG_ROOT))} pages)")
        return
    if args.self_test:
        sys.exit(self_test())
    if args.lint:
        ok, errs = lint_wiki(PKG_ROOT)
        if ok:
            print(f"[+] WIKI_INDEX.md lint PASSED ({len(discover_rule_files(PKG_ROOT))} pages synced, 0 dead links)")
            sys.exit(0)
        for e in errs:
            print(f"[-] {e}")
        sys.exit(1)
    if args.query:
        hits = query_wiki(args.query, PKG_ROOT, top_k=args.top)
        if not hits:
            print("[i] 未命中相关词条，建议换更短的关键词重试。")
            return
        print(f"[+] Wiki 检索命中 Top {len(hits)}（查询：{args.query}）：")
        for score, m, toks in hits:
            print(f"  - [{score:2d}分] `{m['rel']}` — {m['title']}（命中: {','.join(toks)}）")
        return
    if args.topic:
        kw = args.topic.lower()
        pages = [extract_page_meta(rel, p) for rel, p in discover_rule_files(PKG_ROOT)]
        matched = [pg for pg in pages if kw in pg["topic"].lower() or kw in pg["title"].lower()]
        print(f"[+] 主题「{args.topic}」共 {len(matched)} 篇词条：")
        for pg in matched:
            print(f"  - `{pg['rel']}` — {pg['title']}")
        return
    ap.print_help()


if __name__ == "__main__":
    main()
