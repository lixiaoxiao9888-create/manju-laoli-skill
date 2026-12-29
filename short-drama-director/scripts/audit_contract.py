#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
audit_contract.py — 漫剧老李 Short-Drama Director Suite 全流程交付契约与权威源核销器 (V7.5.0-SLIM · 沿革见 CHANGELOG)

专治外部 Agent 三大通病（2026-10-14 实测根因封堵）：
  1. 「拿 validate_prompt.py 机检全绿当任务完成」——只写 P4 投喂稿，漏掉 P0B 情绪锚点表、P1 表演档案/世界锚/人物锚、P3 场面调度/故事板图、P5 连续性台账/素材接线单；
  2. 「按当下最小口径糊弄过关，不按权威源落字」——P2/P2.5 资产提示词写成几行简笔摘要（未回 sd-asset-engine 三大模板落 4 格无脸立绘 / 母版+九宫格 8 字段 / 道具 4 格板），I 锁美学短语凭常识手搓（未回 style-bible 取 72 卡正主短语与 11 槽位）；
  3. 「你抓一次我修一次，挤牙膏式被动返工」——开工前不建契约清单，交付前不逐项核销。

修复记录（2026-10-14 · 实测《北境隐王》回归发现）：
  • P1：auto 模式误判——满配档案含 P2.5 即被降级 board-lite，静默跳过 CT1/CT4/CT6-LED 六项；改为先探满配阶段标记，无标记才降级。
  • P2：指纹匹配空白归一化——「3×3 九宫格」「45° 侧视图」「Voice Description」等空格/大小写变体不再误杀；CT6-WIR 放宽「只控制什么」为「控制什么+不控制什么」等价变体。

用法：
  1. 开工前生成《交付契约核销表》（含每阶段硬产出 + 权威源文件路径 + 必现结构指纹 + 指定导演卡正主短语）：
     python3 short-drama-director/scripts/audit_contract.py --init [--mode full|board-lite] [--director 07|路阳|33|朴赞郁]
  2. 交付前对稿件执行全流程契约与权威源指纹审计（未通过严禁宣布「任务完成」）：
     python3 short-drama-director/scripts/audit_contract.py <稿件.md> [--mode auto|full|board-lite] [--director 07|路阳]
  3. 自测：
     python3 short-drama-director/scripts/audit_contract.py --self-test
"""

import argparse
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR)
SUITE_DIR = os.path.dirname(BASE_DIR)

# 10 张满配主力导演卡正主短语与关键指纹（与 style-bible/director-param-library.md & style-prefix-blocks.md 同源）
CANONICAL_DIRECTOR_CARDS = {
    "01": {"name": "清俊古风国漫3D", "keywords": ('清俊', '天青', '月白', '次表面散射', '3D半写实', '轻烟')},
    "02": {"name": "东方奇幻仙侠国漫3D", "keywords": ('奇幻', '青绿', '赤金', '云海', '体积光', 'PBR')},
    "03": {"name": "暗黑诡修国漫3D", "keywords": ('暗黑', '玄黑', '冷钢青', '战损', '灰烬', '高反差')},
    "04": {"name": "国潮赛博机甲国漫3D", "keywords": ('赛博', '机甲', '硬表面', '冷钢灰', '霓虹', '电弧')},
    "05": {"name": "日系清新治愈2D", "keywords": ('日系', '赛璐璐', '晴空蓝', '细线稿', '暖阳', '光晕')},
    "06": {"name": "唯美古风2.5D半厚涂", "keywords": ('2.5D', '半厚涂', '浅暖白', '冷灰暗部', '窗纱', '浮尘')},
    "07": {"name": "暗黑热血硬派2D", "keywords": ('硬派', '墨线', '重阴影', '猩红', '手绘', '气浪')},
    "08": {"name": "东方水墨青绿写意", "keywords": ('水墨', '宣纸', '飞白', '松烟墨', '石青', '朱砂')},
    "09": {"name": "冷峻暗黑武侠实拍", "keywords": ('武侠', '青灰', '玄黑', '火把暖橙', '冷雨', '钢刀')},
    "10": {"name": "厚重权谋古装实拍", "keywords": ('权谋', '绛红', '暗金', '烛火', '织锦', '沉香')},
    "11": {"name": "清雅宋明古偶实拍", "keywords": ('清雅', '藕荷', '月白', '天青', '纱幔', '自然天光')},
    "12": {"name": "80/90年代怀旧实拍", "keywords": ('年代', '暖黄', '复古胶片', '搪瓷', '炊烟', '质朴')},
    "13": {"name": "都市轻喜明快实拍", "keywords": ('明快', '通透', '暖白', '莫兰迪', '低反差', '现代都市')},
    "14": {"name": "韩系唯美都市豪门实拍", "keywords": ('韩系', '奶油光', '香槟暖金', '高级灰', '散景', '落地窗')},
    "15": {"name": "港风复古暖黄霓虹实拍", "keywords": ('港风', '胶片颗粒', '钨丝暖黄', '霓虹青绿', '光晕', '潮湿反光')},
    "16": {"name": "现实主义市井烟火实拍", "keywords": ('市井', '烟火', '纪实', '实用光', '生活纹理', '自然原色')},
    "17": {"name": "现代冷青刑侦悬疑实拍", "keywords": ('刑侦', '悬疑', '冷青', '钢灰', '单源实用光', '硬阴影')},
    "18": {"name": "低照度规则怪谈实拍", "keywords": ('规则怪谈', '低照度', '惨绿', '应急红光', '霉斑', '压抑')},
    "19": {"name": "硬核冷调科幻废土实拍", "keywords": ('科幻', '废土', '冷青', '沙尘锈橙', '工业磨损', '体积光')},
    "20": {"name": "赛博朋克雨夜霓虹实拍", "keywords": ('赛博朋克', '雨夜', '霓虹', '蓝紫青红', '镜面反光', '蒸汽')},
    "21": {"name": "3D盲盒潮玩手办", "keywords": ('盲盒', '潮玩', '哑光PVC', '马卡龙', '棚拍柔光', 'Q版')},
    "22": {"name": "温暖3D动画电影", "keywords": ('3D动画', '黄金时刻', '毛绒纤维', '次表面散射', '童话', '温暖')},
    "23": {"name": "定格粘土毛毡微缩", "keywords": ('定格', '粘土', '毛毡', '微缩', '手工指纹', '复古手工艺')},
    "24": {"name": "美漫波普强对比", "keywords": ('美漫', '波普', '半调网点', '高饱和撞色', '硬阴影', '轮廓光')},
}

CONTRACT_ITEMS_FULL = [
    ("CT1-P0A", "P0A 前置五道锁基准表", "short-drama-director/SKILL.md §〇",
     "含 〇·1 素材来源 / A 模型 / B 画幅 / C 交付 / D 段缝 / I 画风锁 / M 素材形态"),
    ("CT1-P0B", "P0B 导演决策《情绪锚点表》", "sd-decision-engine/references/emotion-anchor-table.md + forbidden-zone-whitelist.md",
     "含 情境 ID (E01~E15) + 80/15/5 机位组合锁 + 构图雷区 A 类解锁 / B 类规避"),
    ("CT1-P1A", "P1 《世界锚卡》与《人物锚卡》", "sd-script-engine/references/story-bible-and-ip.md §1.11",
     "世界锚卡含年代/地域/禁用与必现元素；人物锚卡含年龄锚 + 体型锚(身高/头身比) + 身份外观三件套 + 反漂移清单"),
    ("CT1-P1B", "P1 《因果与关系表》与《称呼账本》", "sd-script-engine/references/dialogue-naturalization.md",
     "因果表每场必写明确「溃败方」（公理7）；称呼账本含前态/后态/禁称"),
    ("CT1-P1C", "P1/P3 《角色表演主档案》", "short-drama-director/references/acting-direction.md",
     "每位主要角色一份：含内在驱动引擎 + Voice Lock 英文声线标签 + 习惯动作账本 + 眼神生命 + 「然而，当…」破功句"),
    ("CT2-P2L", "P2 资产三清单与状态汇总表", "sd-asset-engine/references/three-list-extraction.md",
     "文档A 角色清单 / 文档B 道具清单 / 文档C 场景清单 + Step 3.5 素材清单状态汇总表"),
    ("CT2-CHR", "P2 角色四格无脸立绘提示词（防简笔糊弄）", "sd-asset-engine/references/character-portrait-templates.md",
     "每角色必含：全图共 4 格 + ①面部特写唯一清晰脸 + ②③④无脸全身(featureless face,含头含鞋) + 身份外观三件套 + 五官10项锁定 + 图底声纹锚 + Voice Description 英文标签 + 负向词"),
    ("CT2-SCN", "P2 场景母版 + 3×3 九宫格 8 字段提示词（防简笔糊弄）", "sd-asset-engine/references/scene-grid-template.md + asset-spatial-ledger.md §四",
     "必含：场景空间事实五件事(坐标系/SET_STATE/空气介质/尺度/年代锚) + ① 16:9 无人场景母版 + ② 3×3 九宫格完整 8 字段(含摄影机矩阵与标注降级条款)"),
    ("CT2-PRP", "P2 道具四格设定图提示词（防简笔糊弄）", "sd-asset-engine/references/prop-template.md",
     "每个核心道具必含：全图共 4 格(①正面/②45°侧视/③顶部俯视/④细节特写) + 禁止出现手/人物剪影 + negative prompt"),
    ("CT3-STY", "I 锁画风正主出处核验（防常识手搓假短语）", "short-drama-director/references/style-bible/director-param-library.md + style-prefix-blocks.md",
     "选定导演卡时必须原样提取 style-bible 对应卡号的正主美学短语与 11 槽位段8/段9，严禁凭印象手搓近似词"),
    ("CT4-BLK", "P3 场面调度层（坐标系·权力几何·道具台账）", "short-drama-director/references/blocking-direction.md",
     "含全场唯一空间坐标系文字平面图 + 各段初始位与位移增量 + 权力几何演进表 + 关键道具持有/手位/落点台账"),
    ("CT4-SBD", "P3 九字段分镜与故事板图 CLEAN_GRID + 图形化交付清单", "sd-storyboard-engine/SKILL.md §五 + storyboard-sheet-template.md",
     "逐镜九字段标准分镜 + 每段一张故事板图 CLEAN_GRID(文戏2×2四宫格/打戏2×3六宫格，面板1~4/6) + P3 图形化交付清单"),
    ("CT5-P4F", "P4 相邻段边界推荐表 + 七段式投喂词 + 外挂回执头", "short-drama-director/references/segment-splicing.md + model-adapters.md §5",
     "顶部三行【外挂激活回执头】+ 相邻段边界推荐表(含段缝景别差) + N 组完整七段式投喂词"),
    ("CT5-P45", "P4.5 《预演故事板》· 条件必出（★审计补丁P1 新增）", "sd-storyboard-engine/references/p45-previs-storyboard.md",
     "触发条件（任一命中）：① 单段【站位声明】具名 ≥3 人同框 ② 全集 ≥2 个不同 @//scn/ 场景（跨空间）③ 单段内跨 2 场。"
     "触发则必附 {项目名}-预演故事板.md，并在主稿交付清单列「预演故事板：段n~段m ✅ / ⛔未附（理由）」；未触发须显式写豁免理由"),
    ("CT6-P5Q", "P5 《素材接线单》+ 机检报告 + 《跨镜连续性台账》", "short-drama-director/references/asset-delivery-modes.md + sd-qc-engine/references/continuity-ledger.md",
     "M1 必附《素材接线单》(含只控制什么/不控制什么) + 双门机检结果 + 逐段《跨镜连续性台账》(SET_STATE/CHAR_STATE/出口帧)"),
]


def print_init_checklist(mode="full", director=None, delivery=None):
    print("# 📋 Short-Drama Director 全流程交付契约核销表（开工必建 · 交付必核）")
    print("")
    print("> **铁律**：`validate_prompt.py` 报 `PASSED` 只代表「P4 投喂块语法合格」，**绝不代表全流程交付完成**！")
    print("> 开工前必须先建本表；每写完一节必须回对照「权威源文件路径」与「必现结构指纹」打 `[x]`；")
    print("> 交付前必须跑 `python3 short-drama-director/scripts/audit_contract.py <稿件.md>` 全绿放行。")
    print("")
    print("| 状态 | 契约码 | 阶段交付物 | 唯一权威源文件（必须回读，禁凭印象手搓） | 必现结构指纹（机检核销项） |")
    print("| :--- | :--- | :--- | :--- | :--- |")
    print(f"> 检查范围：{delivery or mode}；本工具仅检查结构指纹，不证明语义核销。")
    for code, title, ref_path, fp in CONTRACT_ITEMS_FULL:
        if delivery == "feed-only" and code not in ("CT5-P4F", "CT6-P5Q"):
            continue
        if delivery == "agent-bundle" and not code.startswith(("CT2-", "CT3-", "CT5-", "CT6-")):
            continue
        if delivery in ("feed-only", "agent-bundle") and code == "CT6-P5Q":
            code, title = "CT6-WIR", "M1 素材接线单"
            fp = "仅检查素材接线单及控制什么/不控制什么指纹；不要求完整 P5 台账"
        if mode == "board-lite" and code in ("CT1-P0B", "CT1-P1B", "CT4-BLK"):
            continue
        print(f"| `[ ]` | `{code}` | **{title}** | `{ref_path}` | {fp} |")
    if director:
        print("\n## 🎨 指定导演卡正主参数提取指引（严禁凭常识手搓）")
        d_key = str(director).strip().zfill(2) if str(director).strip().isdigit() else str(director).strip()
        matched = None
        for k, v in CANONICAL_DIRECTOR_CARDS.items():
            if d_key == k or d_key in v["name"] or v["name"] in d_key:
                matched = (k, v)
                break
        if matched:
            k, v = matched
            print(f"- **锁定卡号**：`{k} {v['name']}`")
            print(f"- **权威源位置**：`short-drama-director/references/style-bible/director-param-library.md` + `style-prefix-blocks.md`")
            print(f"- **必现正主指纹词**：`{' / '.join(v['keywords'])}`")
            print(f"- **自动提取命令**：`python3 short-drama-director/scripts/style-lock-ladder.py --card {k}`")
        else:
            print(f"- 请运行 `python3 short-drama-director/scripts/style-lock-recommend.py` 或查阅 `director-style-catalog-74.md` 提取 `{director}` 的正主槽位。")


# ★P2 补丁：投喂单元默认也要带资产提示词（SKILL L141「md 正文只放两样：资产提示词 + 分镜提示词」）。
#   只有在主稿显式声明"资产已另册"时才免核 CT2——否则"另册"和"根本没写"在文字上无法区分。
ASSET_ELSEWHERE_RE = re.compile(
    r"资产另册|资产提示词见|资产提示词分|人物立绘提示词|场景提示词\.md|人物与场景提示词")
# ★F05 补漏：声明「资产另册：<文件名>」时必须核查该文件真实存在，防止写一行假另册名豁免全部 CT2
ASSET_ELSEWHERE_FILE_RE = re.compile(
    r"(?:资产另册|资产提示词见|资产提示词分|人物立绘提示词|场景提示词)[：:]\s*([^\s|，,（）()「」《》]+)")


def _asset_elsewhere(text, base_dir=None):
    """是否已把资产拆到另册。给出 base_dir 时，声明了具体文件名就必须真实存在才认。"""
    if not ASSET_ELSEWHERE_RE.search(text or ""):
        return False
    if not base_dir:
        return True  # 无目录上下文（纯文本/单测）沿用旧口径
    refs = [x.strip().strip("`") for x in ASSET_ELSEWHERE_FILE_RE.findall(text or "") if x.strip()]
    if not refs:
        return True  # 泛化描述（未指定文件名），维持旧口径
    base_real = os.path.realpath(base_dir)
    for cand in refs:
        if os.path.isabs(cand):
            continue
        cand_real = os.path.realpath(os.path.join(base_real, cand))
        try:
            if os.path.commonpath([base_real, cand_real]) != base_real:
                continue  # 越界路径不认
        except ValueError:
            continue
        if os.path.isfile(cand_real):
            return True
    return False


def _audit_p0a_locks(text, mode="full", base_dir=None):
    """CT1-P0A 实现（2026-11-25 补 · 原为仅声明无实现的幽灵项）。

    核销口径：P0A 锁台账必须存在，且每项锁 src=user（用户勾选/用户原话凭证）。
    代填（src=default/agent/infer/preset）、无凭证、值域非法 → FAIL。
    board-lite 模式（单文件看板稿）降级为 WARN，不阻断历史短稿。

    单一事实源：台账只写一份（00_立项包）。主档/其它分册写「锁台账见：00_立项包.md」
    即可按路径解析，避免同一份锁表抄两处、抄出两个口径（SKILL.md L533 记录的
    摘要层漂移事故，就是副本层先被读到导致规则失效）。
    """
    try:
        if SCRIPT_DIR not in sys.path:
            sys.path.insert(0, SCRIPT_DIR)
        import check_locks
    except Exception as exc:  # pragma: no cover
        return [], ["CT1-P0A 无法加载 check_locks.py（%s）——锁凭证核销不可用" % exc], []

    ledger_text = text or ""
    if "<!-- LOCK-LEDGER:BEGIN -->" not in ledger_text:
        # ★F05 补漏：主档未抄台账但同目录有单一事实源 00_立项包.md 时自动读入核销，
        #   既坚持「无台账不放行」，又不必把锁表抄两份造成口径漂移。
        if base_dir:
            _p0_cand = os.path.realpath(os.path.join(os.path.realpath(base_dir), "00_立项包.md"))
            if os.path.isfile(_p0_cand):
                try:
                    ledger_text += "\n" + open(_p0_cand, encoding="utf-8").read()
                except Exception:
                    pass
        ref = re.search(r"锁台账见[:：]\s*([^\s|，,（）()」]+)", ledger_text)
        if ref and base_dir:
            cand_raw = ref.group(1)
            base_real = os.path.realpath(base_dir)
            if os.path.isabs(cand_raw):
                return [], [f"CT1-P0A 锁台账路径越界（禁止绝对路径：{cand_raw}）"], []
            cand_real = os.path.realpath(os.path.join(base_real, cand_raw))
            if os.path.commonpath([base_real, cand_real]) != base_real:
                return [], [f"CT1-P0A 锁台账路径越界（禁止跳出项目目录：{cand_raw}）"], []
            if os.path.isfile(cand_real):
                try:
                    ledger_text += "\n" + open(cand_real, encoding="utf-8").read()
                except Exception:
                    pass

    multi = bool(
        re.search(r"投喂单元\s*[2-9]", ledger_text)
        or re.search(r"段\s*[2-9]\s*[·:：]", ledger_text)
        or re.search(r"段\s*[2-9]\s*\(", ledger_text)
    )
    ok, fails, warns = check_locks.audit_text(ledger_text, multi_segment=multi)

    passed, issues, out_warns = [], [], []
    for w in warns:
        out_warns.append("CT1-P0A " + w)

    if not fails:
        lock_cnt = sum(1 for x in ok if x.startswith("L3 "))
        passed.append("CT1-P0A P0A 锁台账凭证核销通过（%d 项锁全部 src=user）" % lock_cnt)
        return passed, issues, out_warns

    if mode == "board-lite":
        for f in fails:
            out_warns.append("CT1-P0A（board-lite 降级告警）" + f)
    else:
        for f in fails:
            issues.append("CT1-P0A " + f)
    return passed, issues, out_warns


def _extract_lock_value(text, aliases):
    """从文本的 [LOCK] 台账行提取指定锁的值（未命中返回空字符串）。"""
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("[LOCK]"):
            continue
        row = {}
        for part in s[len("[LOCK]"):].split("|"):
            if "=" in part:
                k, v = part.split("=", 1)
                row[k.strip().lower()] = v.strip()
        nm = row.get("name", "")
        if any(nm == a or (len(a) >= 2 and a in nm) for a in aliases):
            return row.get("value", "")
    return ""


def audit_markdown(text, mode="auto", director=None, delivery=None, base_dir=None, strict_p0a=False):
    """仅检查结构指纹；不证明内容正确、逐项完整或语义核销。"""
    if delivery not in (None, "full-project", "agent-bundle", "feed-only"):
        raise ValueError(f"未知交付范围：{delivery}")
    if mode not in ("auto", "full", "board-lite"):
        raise ValueError(f"未知审计模式：{mode}")
    if delivery == "full-project":
        mode = "full"
    issues = []
    warns = []
    passed = []

    if mode == "auto":
        # Detect whether this is a board-lite single-file doc or a full production archive
        # 2026-10-14 修复（P1 级 · 实测《北境隐王》回归发现）：满配生产档案同样含 P2.5——
        # 旧逻辑「见 P2.5 即 board-lite」会静默跳过 CT1-P0B/P1A/P1B/P1C、CT4-BLK/SBD、CT6-LED 六项，
        # 恰好放走「漏 P1/P3/P5」这类最典型的漏项。改为：检出任一满配阶段标记即按 full 审计，
        # 仅当全文缺失所有满配标记且含 P2.5/看板标记时才降级 board-lite（宁可多查，不可静默漏查）。
        _full_markers = (
            "世界锚卡", "人物锚卡", "表演主档案", "故事板图",
            "连续性台账", "场面调度", "空间坐标系", "场景坐标系",
        )
        _has_full_marker = any(m in text for m in _full_markers) or bool(
            re.search(r"^##\s*P[135]\b", text, re.M) or re.search(r"^###\s*P3-", text, re.M)
        )
        if not _has_full_marker and ("P2.5" in text or ("导演参考块" in text and "【时间轴分镜】" in text)):
            mode = "board-lite"
        else:
            mode = "full"

    # 1. CT1: P0 & P1 anchors and acting profiles
    # ★ 2026-11-25 补实现：CT1-P0A 原为「幽灵项」——契约表第 1 条声明 P0A 前置五道锁基准表，
    #   但全文件只有声明、没有一行实现代码，于是「执行者自己写一张锁表就 PASS」。
    #   用户连续三次追责「强制锁未弹卡、按默认值代填」的根因即在于此。现改由 check_locks.py 硬核销。
    # ★F05 补漏：CLI 自动识别精简交付（strict_p0a）时按 full 口径硬核销 CT1-P0A，
    #   不允许 board-lite 降级告警把「无锁台账」放成 WARN 绕过。
    _p0a_p, _p0a_i, _p0a_w = _audit_p0a_locks(text, "full" if strict_p0a else mode, base_dir)
    passed.extend(_p0a_p)
    issues.extend(_p0a_i)
    warns.extend(_p0a_w)

    if mode == "full":
        if "情绪锚点表" in text and re.search(r"E0[1-9]|E1[0-5]", text) and "80%" in text:
            passed.append("CT1-P0B P0B《情绪锚点表》（含情境ID与80/15/5机位锁）在位")
        else:
            issues.append("CT1-P0B 缺失 P0B《情绪锚点表》（须含情境 ID E01~E15 与 80/15/5 机位锁，权威见 sd-decision-engine）")

        if "世界锚卡" in text and "人物锚卡" in text and "身份外观三件套" in text:
            passed.append("CT1-P1A P1《世界锚卡》与《人物锚卡》（含身份外观三件套）在位")
        else:
            issues.append("CT1-P1A 缺失 P1《世界锚卡》或《人物锚卡》（须含年龄锚/体型锚/身份外观三件套，权威见 story-bible-and-ip.md §1.11）")

        if ("角色表演" in text or "表演主档案" in text or "表演档案" in text) and "然而，当" in text:
            passed.append("CT1-P1C 《角色表演主档案》（含 Voice 声线锁与「然而，当…」破功句）在位")
        else:
            issues.append("CT1-P1C 缺失《角色表演主档案》或漏写「然而，当…」破功句（权威见 acting-direction.md）")

    # 2. CT2: P2 / P2.5 Asset Prompts — strictly block sketchy 1-line summaries!
    # 2026-10-14 修复（P2 级）：指纹匹配统一做空白归一化（_tn=去全半角空白 / _tnl=再转小写），
    # 「全图共 4 格 / 3×3 九宫格 / 45° 侧视图 / Voice Description」等空格与大小写变体不再误杀，
    # 与 CHR 检查原有的双变体口径对齐（SCN/PRP 此前只认单一带空格写法，口径不一）。
    _tn = re.sub(r"[\s\u3000]+", "", text)
    _tnl = _tn.lower()
    _is_m0_pure = bool(re.search(r"素材形态\s*[:：]\s*M0\b", text)) and not re.search(r"图\s*\d+", text)
    if _is_m0_pure:
        passed.append("CT2-M0 纯提示词形态（M0 · 无图号）豁免资产出图提示词")
    else:
      has_chr_template = (
          (
              "全图共4格" in _tn
              and ("无脸全身" in _tn or "featurelessface" in _tnl)
              and "五官10项" in _tn
              and ("voicedescription" in _tnl or "图底音色速览标签" in _tn)
          )
          or (
              "八格拼版" in _tn
              and ("面部标记" in _tn or "五官10项" in _tn)
              and ("声线锚定" in _tn or "voicedescription" in _tnl)
          )
      )
      if has_chr_template:
          passed.append("CT2-CHR 角色四格无脸立绘提示词命中结构指纹（4格/无脸全身/五官10项/Voice标签；不证明模板完整性）")
      else:
          issues.append(
              "CT2-CHR 角色资产提示词未按权威模板展开（疑似简笔糊弄版！）——必须回读 "
              "`sd-asset-engine/references/character-portrait-templates.md`，写出「全图共 4 格 + ①面部特写唯一清晰脸 + "
              "②③④无脸全身(featureless face,含头含鞋) + 身份外观三件套 + 五官10项锁定 + 图底声纹锚 + Voice Description 英文标签 + 负向词」"
              "；若资产已拆册交付，请在本稿写明「资产另册：{文件名}」"
          )

      _scn_lock = _extract_lock_value(text, ("场景方案", "场景站位方案", "场景站位"))
      _is_scn_single_lock = any(k in _scn_lock for k in ("正常单场景", "正常场景", "单场景", "不带白模", "纯场景"))
      _is_scn_fused_lock = any(k in _scn_lock for k in ("融合", "二合一", "C++", "单张实景"))

      has_scn_grid = (
          ("场景母版" in _tn or "无人空镜基准图" in _tn or "五宫格" in _tn)
          and (
              "五宫格摄影机矩阵" in _tn
              or ("五宫格" in _tn and "参考场景锁定模式" in _tn)
              or "九宫格摄影机矩阵" in _tn
              or ("3×3九宫格" in _tn and "参考场景锁定模式" in _tn)
          )
          and ("标注降级条款" in _tn or "画面纯净要求" in _tn or "对照表" in _tn)
      )
      has_scn_single = (
          ("正常单场景" in _tn or "单场景图" in _tn or "实拍空镜" in _tn or "场景母版" in _tn or "无人空镜基准图" in _tn)
          and ("16:9" in _tn or "21:9" in _tn)
          and ("空镜" in _tn or "无人" in _tn or "实拍" in _tn)
      )
      has_scn_fused = (
          ("融合图" in _tn or "等轴测彩棋" in _tn or "彩棋单图" in _tn or "实景45°等轴测" in _tn)
          and ("16:9" in _tn or "21:9" in _tn)
      )

      if _is_scn_single_lock:
          has_scn_template = has_scn_single
          _scn_pass_msg = "CT2-SCN 场景资产按锁 7「① 正常单场景图」命中 16:9 完整实拍空镜指纹"
      elif _is_scn_fused_lock:
          has_scn_template = has_scn_fused or has_scn_grid
          _scn_pass_msg = "CT2-SCN 场景资产按锁 7「③ 五宫格与白模融合图」命中结构指纹"
      else:
          has_scn_template = has_scn_grid or has_scn_single or has_scn_fused
          _scn_pass_msg = "CT2-SCN 场景资产提示词命中权威模板结构指纹（不证明模板完整性）"

      if has_scn_template:
          passed.append(_scn_pass_msg)
      else:
          issues.append(
              "CT2-SCN 场景资产提示词未按锁 7 选定方案的权威模板展开——请回读 "
              "`sd-asset-engine/references/scene-grid-template.md`："
              "①正常单场景图按 §10.0 输出单张 16:9 完整实拍空镜；"
              "②五宫格+白模输出五宫格 8 字段+3D彩棋白模；"
              "③融合图输出 16:9 实景45°等轴测彩棋单图。"
              "若资产已拆册交付，请在本稿写明「资产另册：{文件名}」"
          )

      has_prp_template = (
          ("道具设定图" in _tn or "道具提示词" in _tn or "道具四格" in _tn or "道具设定板" in _tn)
          and ("单体静物" in _tn or "单张" in _tn or "正面视图" in _tn and "45°侧视图" in _tn and "俯视图" in _tn)
          and ("禁止手持" in _tn or "不出现人物、人手" in _tn)
      )
      if has_prp_template:
          passed.append("CT2-PRP 道具设定图提示词命中结构指纹（默认单张单体静物或按需4格；不证明模板完整性）")
      else:
          issues.append(
              "CT2-PRP 道具资产提示词未按权威模板展开（疑似简笔糊弄版或缺失！）——必须回读 "
              "`sd-asset-engine/references/prop-template.md`，写出「道具设定图 + 16:9 单张纯净单体静物（一物一图·默认）或复杂机关4格（正面/45°侧/俯视/特写）+ 禁止手持展示 + negative prompt」"
              "；若资产已拆册交付，请在本稿写明「资产另册：{文件名}」"
          )

    # 3. CT3: Style-Bible canonical verification
    detected_card = director
    if not detected_card:
        m_card = re.search(r"(?:导演卡|风格卡|I\s*锁)[^\n]{0,30}?\b(0[13467]|12|33|39|52|64)\b", text)
        if m_card:
            detected_card = m_card.group(1)
        else:
            for k, v in CANONICAL_DIRECTOR_CARDS.items():
                if v["name"] in text:
                    detected_card = k
                    break
    if detected_card:
        d_key = str(detected_card).strip().zfill(2) if str(detected_card).strip().isdigit() else str(detected_card).strip()
        for k, v in CANONICAL_DIRECTOR_CARDS.items():
            if d_key == k or d_key in v["name"] or v["name"] in d_key:
                hits = [kw for kw in v["keywords"] if kw in text]
                if len(hits) >= 2:
                    passed.append(f"CT3-STY I 锁画风命中 style-bible 结构指纹（非语义核销） [{k} {v['name']}] 正主槽位词 {hits[:4]}")
                else:
                    issues.append(
                        f"CT3-STY I 锁画风疑似手搓近似词：检测到导演卡 [{k} {v['name']}]，但正文未命中 style-bible 正主槽位指纹词 "
                        f"{v['keywords']}（仅命中 {hits}）——严禁凭常识手搓风格词，必须从 `director-param-library.md` / `style-prefix-blocks.md` 取正主！"
                    )
                break

    # 4. CT4: P3 Blocking, Storyboard Sheet CLEAN_GRID & Graphical Delivery Checklist
    if mode == "full":
        if ("场景坐标系" in text or "空间坐标系" in text) and "权力几何" in text:
            passed.append("CT4-BLK P3 场面调度层（空间坐标系 + 权力几何）在位")
        else:
            issues.append("CT4-BLK 缺失 P3 场面调度层（须含空间坐标系文字平面图与权力几何演进表，权威见 blocking-direction.md）")

        _sb_lock = _extract_lock_value(text, ("故事板", "黑白素描故事板", "素描故事板"))
        _skip_sb = bool(_sb_lock and any(k in _sb_lock for k in ("不需要", "暂不", "不出", "②")))
        if _skip_sb:
            passed.append("CT4-SBD 黑白素描故事板已按开场锁 8「② 暂不需要」自动豁免")
        elif "故事板图" in text and ("面板 1" in text or "格1" in text or "宫格" in text) and "图形化交付清单" in text:
            passed.append("CT4-SBD P3 黑白素描故事板图 CLEAN_GRID 与《P3 图形化交付清单》在位")
        else:
            issues.append(
                "CT4-SBD 缺失 P3《黑白素描故事板图 CLEAN_GRID》（含面板/宫格拆解）或《P3 图形化交付清单》"
                "（权威见 sd-storyboard-engine/references/storyboard-sheet-template.md；若用户不需要请在开场锁 8 选「② 暂不需要」）"
            )

    # 5. CT5: P4 Feed blocks & segment boundary table
    if "【时间轴分镜】" in text and "【站位声明】" in text:
        passed.append("CT5-P4F P4 七段式投喂提示词主体在位")
    else:
        issues.append("CT5-P4F 缺失 P4 七段式投喂提示词主体")

    # 5b. CT5-P45 预演故事板（★审计补丁P1 新增 · 治「规则写了但没有任何门，永远不出」）
    #   旧态：P4.5 在 SKILL.md 里被定义为「可选附加件 · 默认不附」，契约 14 项里没有它，
    #   机检也不数同框人数 → 用户不点名就 100% 不出（实测漏出）。
    #   现态：把它的三个触发条件**机检化**，命中不出即 FAIL。
    _p45_names, _p45_scns, _p45_crossseg = set(), set(), 0
    for _blk45 in re.findall(r"【站位声明】[：:]?([^\n]*)", text):
        _ns45 = set(re.findall(r"@([^\s@（）()【】，、；;：:]+)", _blk45))
        if len(_ns45) >= 3:
            _p45_names.add(frozenset(_ns45))
    # ★P4：场景识别不再只认 `@//scn/ - ` 前缀。
    #   `@//scn/` 仅在平台真挂载了 chr/scn/prp 资产文件夹时使用；未挂载（资产还是
    #   md 待出图）时，投喂稿写「场景名（图N / 图M）」纯图号双挂形态——旧正则对后者
    #   返回空集，「跨 N 个场景」触发器静默失效（2026-10-22 实测：《三天》3 个场景
    #   识别为 0，全靠「≥3 人同框」另一条触发兜着，2 人 2 场景剧本会整条漏杀）。
    #   场景 = 双挂（母版 + 九宫格），道具 = 单挂，故按「（图N / 图M）」判场景。
    _p45_scns = set(re.findall(r"@//scn/\s*-\s*([^（(；;\n]+)", text))  # 旧语法兼容
    for _sblk45 in re.findall(r"【场景资产】[：:]?([^\n]+)", text):
        for _sn45 in re.findall(r"([^；;。，、\n]+?)（图\s*\d+\s*/\s*图\s*\d+", _sblk45):
            _p45_scns.add(_sn45.strip())
    _p45_crossseg = text.count("【画幅风格】")
    _p45_hit = []
    if _p45_names:
        _p45_hit.append("单段≥3 人同框")
    if len(_p45_scns) >= 2:
        _p45_hit.append(f"跨 {len(_p45_scns)} 个场景")
    if _p45_crossseg >= 2 and _p45_hit:
        pass
    _sb_lock_p45 = _extract_lock_value(text, ("故事板", "黑白素描故事板", "素描故事板"))
    _skip_sb_p45 = bool(_sb_lock_p45 and any(k in _sb_lock_p45 for k in ("不需要", "暂不", "不出", "②")))
    if _p45_hit:
        if _skip_sb_p45:
            passed.append("CT5-P45 《预演故事板》已按开场锁 8「② 暂不需要」自动豁免")
        elif "预演故事板：⛔未附" in text or "预演故事板: ⛔未附" in text:
            passed.append("CT5-P45 《预演故事板》已显式声明豁免理由")
        elif ("预演故事板" in text) and ("要看" in text or "本段要验" in text):
            passed.append("CT5-P45 《预演故事板》在位（触发：" + "、".join(_p45_hit) + "）")
        else:
            issues.append(
                "CT5-P45 缺《预演故事板》（触发：" + "、".join(_p45_hit) + "）——"
                "P4.5 是**条件必出**，不是可选：≥3 人同框 / 跨 2 场景 / 跨段长镜 任一命中就要附，"
                "体例见 sd-storyboard-engine/references/p45-previs-storyboard.md"
                "（一段一节 = 本段要验什么 + 叙述体故事板提示词 + 看图先看这三点）。"
                "确实不需要时，在主稿显式写「预演故事板：⛔未附（理由）」"
            )

    # 6. CT6: P5 M1 Wiring Table & Continuity Ledger
    # 2026-10-14 修复（P2 级）：「只控制什么」放宽为「控制什么+不控制什么」等价变体
    # （「只控制什么」是「控制什么」的超集串，权威正主写法仍优先命中，不再因少一个「只」字误杀）。
    if "素材接线单" in text and "控制什么" in text and "不控制什么" in text:
        passed.append("CT6-WIR M1《素材接线单》（含只控制什么/不控制什么）在位")
    elif "M0" not in text[:400]:
        issues.append("CT6-WIR 缺失 M1《素材接线单》（须含图号、引用段落、只控制什么、不控制什么，权威见 asset-delivery-modes.md）")

    if mode == "full":
        if ("连续性台账" in text or "Continuity Ledger" in text) and "SET_STATE" in text:
            passed.append("CT6-LED P5《跨镜连续性台账（Continuity Ledger）》在位")
        else:
            issues.append("CT6-LED 缺失 P5《跨镜连续性台账（Continuity Ledger）》（须逐段登记 SET_STATE / CHAR_STATE / 道具落点 / 出口帧，权威见 continuity-ledger.md）")

    # 精简交付只核对其承诺范围，不要求 P0/P1/P3/P5 全项目档案。
    if delivery in ("feed-only", "agent-bundle"):
        prefixes = ("CT5-", "CT6-WIR")   # CT5- 前缀已含 CT5-P4F 与 CT5-P45
        # V9.5.21: 若文档含锁台账声明或存在同目录 00_立项包.md，则严审 CT1-P0A（防止伪造/代填锁值借精简模式逃检）
        _has_ledger_or_p0 = (
            "LOCK-LEDGER" in text
            or "锁台账" in text
            or (base_dir and os.path.isfile(os.path.join(os.path.abspath(base_dir), "00_立项包.md")))
        )
        if _has_ledger_or_p0 or strict_p0a:
            prefixes += ("CT1-P0A",)
        if delivery == "agent-bundle":
            prefixes += ("CT2-", "CT3-")
        elif not _asset_elsewhere(text, base_dir):
            # ★P2：投喂单元的正文按 SKILL L141 必须含资产提示词；未声明"资产另册"（或声明的另册文件不存在）就照核 CT2。
            #   旧行为把 CT2 一并过滤 → 「只交投喂稿」永远 PASS（2026-10-22 实测漏出资产层）。
            prefixes += ("CT2-",)
            if base_dir and ASSET_ELSEWHERE_RE.search(text or "") and not _asset_elsewhere(text, base_dir):
                issues.append("CT2-SIDE 声明的「资产另册」文件在项目目录中不存在——假另册不得豁免 CT2 资产核销")
        issues = [item for item in issues if item.startswith(prefixes)]
        warns = [item for item in warns if item.startswith(prefixes)]
        passed = [item for item in passed if item.startswith(prefixes)]
    return issues, warns, passed


def _self_test():
    # 1. Verify init checklist generation works
    from io import StringIO
    old_stdout = sys.stdout
    buf = StringIO()
    sys.stdout = buf
    try:
        print_init_checklist("full", "09")
    finally:
        sys.stdout = old_stdout
    out = buf.getvalue()
    assert "CT2-CHR" in out and "冷峻暗黑武侠实拍" in out, "init checklist self-test failed"

    # 2. Verify full compliant sample passes 0 issues
    #    ★ 2026-11-25：compliant 样本必须带锁台账，否则 CT1-P0A 会（正确地）判 FAIL
    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    import check_locks as _cl
    _ledger = "\n" + _cl.TEMPLATE.replace("YYYY-MM-DDTHH:MM", "2026-11-25T14:20") + "\n"
    compliant_sample = (
        "素材形态：M1\n情绪锚点表 E04 80%\n世界锚卡 人物锚卡 身份外观三件套\n"
        "角色表演主档案 然而，当\n"
        "全图共 4 格 无脸全身 featureless face 五官 10 项 Voice Description\n"
        "场景母版 九宫格摄影机矩阵 3×3 九宫格 参考场景锁定模式 标注降级条款\n"
        "道具设定图 正面视图 45° 侧视图 俯视图 禁止手持\n"
        "场景坐标系 权力几何 故事板图 面板 1 图形化交付清单\n"
        "【站位声明】 【时间轴分镜】\n"
        "素材接线单 只控制什么 不控制什么 连续性台账 SET_STATE\n"
        + _ledger
    )
    iss, _, pas = audit_markdown(compliant_sample, mode="full")
    assert not iss and len(pas) >= 8, f"compliant sample should pass, got {iss}"

    # 3. Verify sketchy / incomplete sample is caught on CT1, CT2, CT3, CT4, CT6
    sketchy_sample = (
        "# 某剧分镜看板\n"
        "影调美术卡：09 冷峻暗黑武侠实拍\n"
        "## P2.5 资产提示词\n- 霍擎：50岁，穿绯袍。\n"
        "【站位声明】@霍擎（画面左）\n【时间轴分镜】\n"
    )
    iss2, _, _ = audit_markdown(sketchy_sample, mode="full", director="09")
    codes = " ".join(iss2)
    for req_code in ("CT1-P0B", "CT2-CHR", "CT2-SCN", "CT2-PRP", "CT3-STY", "CT4-SBD", "CT6-WIR", "CT6-LED"):
        assert req_code in codes, f"sketchy sample should trigger {req_code}, got {iss2}"

    print("[+] audit_contract.py self-test PASSED")
    return 0


def main():
    ap = argparse.ArgumentParser(description="全流程交付契约与权威源核销器")
    ap.add_argument("file", nargs="?", help="待核销的 Markdown 稿件路径")
    ap.add_argument("--init", action="store_true", help="开工前输出《全流程交付契约核销表》")
    ap.add_argument("--mode", default="auto", choices=["auto", "full", "board-lite"], help="交付模式")
    ap.add_argument("--director", default=None, help="锁定的导演卡编号或姓名（如 07 / 路阳 / 33 / 朴赞郁）")
    ap.add_argument("--delivery", choices=["full-project", "agent-bundle", "feed-only"],
                    help="结构指纹范围：全项目 / 资产加投喂与接线 / 仅投喂与接线；省略保留旧模式")
    ap.add_argument("--self-test", action="store_true", help="运行内置自测")
    args = ap.parse_args()

    if args.self_test:
        sys.exit(_self_test())

    if args.init or not args.file:
        print_init_checklist(mode="full" if args.mode == "auto" or args.delivery == "full-project" else args.mode,
                             director=args.director, delivery=args.delivery)
        sys.exit(0)

    if not os.path.isfile(args.file):
        print(f"[-] 文件不存在: {args.file}", file=sys.stderr)
        sys.exit(2)

    with open(args.file, "r", encoding="utf-8") as f:
        txt = f.read()

    # ★审计补丁P1/V9.5.21：CLI 自动识别「投喂单元」与「干净交付主档（agent-bundle）」
    #   1) 剔除「资产另册：...」声明行后再检测正文中是否真含资产模板段，防止「资产另册：03_资产提示词.md」误触发 full-project；
    #   2) 若稿件按 C·补 规范只含「资产提示词 + 投喂提示词」而不含内部工作档案（世界锚卡/情绪锚点表/表演主档案），
    #      自动按 agent-bundle 核销，避免与「内部档案不进交付主档」规则互相打架。
    _txt_no_sidecar = re.sub(r"(?m)^.*资产另册[：:].*$", "", txt)
    _auto_delivery = False
    if args.delivery is None and (txt.count("【画幅风格】") >= 1):
        _has_asset_sec = bool(re.search(
            r"资产提示词|角色四格板|八格拼版|场景母版|单场景图|五宫格提示词|九宫格提示词", _txt_no_sidecar))
        _has_internal_sec = bool(re.search(r"世界锚卡|人物锚卡|情绪锚点表|角色表演主档案", _txt_no_sidecar))
        if not _has_asset_sec:
            args.delivery = "feed-only"
            _auto_delivery = True
            print("[i] 识别为「投喂单元」（≥1 组七段式、正文无资产模板段）→ 按 feed-only 核销（核 CT5-/CT6-WIR/CT1-P0A；"
                  "仅在「资产另册」文件真实存在时豁免 CT2）；要做全项目核销请显式加 --delivery full-project")
        elif not _has_internal_sec:
            args.delivery = "agent-bundle"
            _auto_delivery = True
            print("[i] 识别为「标准交付主档（资产+投喂，不含内部工作档案）」→ 按 agent-bundle 核销（核 CT1-P0A/CT2/CT5/CT6-WIR）；"
                  "要做全项目内部档案核销请显式加 --delivery full-project")
    issues, warns, passed = audit_markdown(txt, mode=args.mode, director=args.director, delivery=args.delivery,
                                           base_dir=os.path.dirname(os.path.abspath(args.file)),
                                           strict_p0a=_auto_delivery)
    print(f"=== 📋 全流程交付契约核销报告 ({os.path.basename(args.file)} | mode={args.mode}) ===")
    for p in passed:
        print(f"  [PASS] {p}")
    for w in warns:
        print(f"  [WARN] {w}")
    for i in issues:
        print(f"  [FAIL] {i}")
    if issues:
        print(f"\n[-] 交付契约未通过：共 {len(issues)} 项契约/权威源缺失！严禁把 validate_prompt 格式全绿当成任务完成！")
        sys.exit(1)
    print(f"\n[+] 交付契约结构指纹检查通过（共 {len(passed)} 项；不代表语义核销、模板完整或全流程完成）")
    sys.exit(0)


if __name__ == "__main__":
    main()
