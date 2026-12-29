#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""漫剧老李 AIGC 全流程 Skill · 统一阶段门禁入口 (run_stage.py · V9.5.25)

将分散在各引擎的阶段检查收口为单入口，避免长流程中漏跑某一环：
    python run_stage.py --stage P0  <00_立项包.md> [--multi-segment]
    python run_stage.py --stage P1  <01_剧本.md> [--market domestic|overseas]
    python run_stage.py --stage P2  <02_资产交付.md>
    python run_stage.py --stage P4  <05_项目主档.md> [--model 2.6|2.5|2.0] [--aspect 16:9|9:16|21:9] [--board]
    python run_stage.py --stage P45 <预演故事板.md>
    python run_stage.py --self-test
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))

SCRIPTS = {
    "check_locks": os.path.join(ROOT, "short-drama-director/scripts/check_locks.py"),
    "validate_episode": os.path.join(ROOT, "sd-script-engine/scripts/validate_episode.py"),
    "check_asset_blocks": os.path.join(ROOT, "short-drama-director/scripts/check_asset_blocks.py"),
    "gate_check": os.path.join(ROOT, "sd-feed-engine/scripts/gate_check.py"),
    "audit_contract": os.path.join(ROOT, "short-drama-director/scripts/audit_contract.py"),
    "check_p45": os.path.join(ROOT, "sd-storyboard-engine/scripts/check_p45.py"),
    "build_board_lite": os.path.join(ROOT, "short-drama-director/scripts/build_board_lite.py"),
    "board_studio": os.path.join(ROOT, "short-drama-director/scripts/board_studio.py"),
    "validate_seedance_segment_map": os.path.join(ROOT, "sd-qc-engine/scripts/validate_seedance_segment_map.py"),
}


def _run(label, cmd):
    print(f"\n=== [{label}] ===")
    res = subprocess.run(cmd)
    if res.returncode != 0:
        print(f"[-] FAILED: {label} (exit={res.returncode})")
        return False
    print(f"[+] PASSED: {label}")
    return True


def self_test():
    missing = [k for k, p in SCRIPTS.items() if not os.path.isfile(p)]
    if missing:
        print(f"[-] run_stage.py self-test FAILED: missing scripts {missing}")
        return 1
    print(f"[+] run_stage.py self-test PASSED ({len(SCRIPTS)} stage scripts wired)")
    return 0



def _infer_project_locks(target_file):
    """自动从同目录 00_立项包.md 或目标文件自身读取市场/模型/画幅锁，避免未传 CLI 参数时误覆盖。"""
    import re
    inferred = {"market": "domestic", "model": "2.5", "aspect": "16:9"}
    cands = []
    d = os.path.dirname(os.path.abspath(target_file))
    for fn in ("00_立项包.md", "00_立项锁.md"):
        fp = os.path.join(d, fn)
        if os.path.isfile(fp):
            cands.append(fp)
    cands.append(target_file)
    for fp in cands:
        try:
            txt = open(fp, encoding="utf-8", errors="ignore").read()
        except OSError:
            continue
        if re.search(r"海外|overseas", txt, re.I) and re.search(r"赛道|市场|market", txt, re.I):
            inferred["market"] = "overseas"
        m_mod = re.search(r"Seedance\s*(2\.6|2\.5|2\.0)|模型版本[^\n]{0,20}(2\.6|2\.5|2\.0)", txt, re.I)
        if m_mod:
            inferred["model"] = m_mod.group(1) or m_mod.group(2)
        m_asp = re.search(r"(9:16|21:9|16:9)", txt)
        if m_asp:
            inferred["aspect"] = m_asp.group(1)
        if fp != target_file:
            break
    return inferred


def main():
    ap = argparse.ArgumentParser(description="漫剧老李 Skill 统一阶段门禁入口")
    ap.add_argument("--stage", choices=["P0", "P1", "P2", "P3", "P4", "P45", "P5"], help="目标阶段")
    ap.add_argument("file", nargs="?", help="待检查的 Markdown 文件路径")
    ap.add_argument("--multi-segment", action="store_true", help="P0 多段任务（追加 D 锁必填）")
    ap.add_argument("--market", default=None, choices=["domestic", "overseas"], help="P1 发行市场合规轨（省略时自动继承 00_立项包.md，默认 domestic）")
    ap.add_argument("--model", default=None, choices=["2.6", "2.5", "2.0"], help="P4 模型版本（省略时自动继承 00_立项包.md，默认 2.5）")
    ap.add_argument("--aspect", default=None, help="P4 成片画幅（省略时自动继承 00_立项包.md，默认 16:9）")
    ap.add_argument("--no-board", action="store_true", help="跳过自动编译侧边栏直开预览 HTML")
    ap.add_argument("--no-bundle", action="store_true", help="跳过自动打包《本地迷你工作台.zip》")
    ap.add_argument("--self-test", action="store_true", help="自检脚本接线完整性")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    if not args.stage or not args.file:
        ap.print_help()
        return 2

    if not os.path.isfile(args.file):
        print(f"[!] 文件不存在：{args.file}")
        return 2

    _locks = _infer_project_locks(args.file)
    if args.market is None:
        args.market = _locks["market"]
    if args.model is None:
        args.model = _locks["model"]
    if args.aspect is None:
        args.aspect = _locks["aspect"]

    ok = True
    if args.stage == "P0":
        cmd = [sys.executable, SCRIPTS["check_locks"], args.file]
        if args.multi_segment:
            cmd.append("--multi-segment")
        ok = _run("P0 锁凭证硬检 (check_locks.py)", cmd)
    elif args.stage == "P1":
        ok = _run(f"P1 剧本 12.1 合规与可拍性机检 (validate_episode.py --market {args.market})",
                  [sys.executable, SCRIPTS["validate_episode"], args.file, "--market", args.market])
    elif args.stage == "P2":
        ok = _run("P2 资产块结构机检 (check_asset_blocks.py)",
                  [sys.executable, SCRIPTS["check_asset_blocks"], args.file])
    elif args.stage == "P3":
        # ★F11 补齐 P3 分镜/故事板阶段门：校验段/镜结构与核心镜头字段，若含故事板网格则联动 check_p45
        import re as _re
        _txt = open(args.file, "r", encoding="utf-8", errors="ignore").read()
        _has_seg = bool(_re.search(r"(?m)^#{2,4}\s+(?:【?投喂单元|段\s*\d|第\s*\d+\s*段|U\d+\b|SEG[-_]?\d+\b)", _txt, _re.I))
        _has_shot = bool(_re.search(r"(?:\d{2}:\d{2}\s*[-–~]\s*\d{2}:\d{2}|\[\d+\s*[-–~]\s*\d+s?\]|\[镜\s*\d+|###\s*(?:镜|SHOT|S)\s*\d+)", _txt, _re.I))
        _has_cam = bool(_re.search(r"(特写|近景|中景|全景|远景|推镜|拉镜|摇镜|移镜|跟镜|固定|平视|仰拍|俯拍|过肩)", _txt))
        print("\n=== [P3 分镜结构与视听要素预检] ===")
        if not (_has_seg or _has_shot) or not _has_cam:
            print(f"[-] FAILED: P3 分镜稿缺少有效段/镜结构或景别/运镜字段 (has_seg={_has_seg}, has_shot={_has_shot}, has_cam={_has_cam})")
            ok = False
        else:
            print("[+] PASSED: P3 分镜结构与景别/运镜要素齐全")
            if _re.search(r"(P4\.5|故事板|CLEAN_GRID|九宫格|四宫格|面板链)", _txt, _re.I):
                ok = _run("P3 联动故事板规范机检 (check_p45.py)", [sys.executable, SCRIPTS["check_p45"], args.file])
    elif args.stage == "P5":
        # ★F11 补齐 P5 成片质检与最终交付门：JSON 分段映射表走 validate_seedance_segment_map，MD 终稿走契约核销 + 工作台预检
        if args.file.lower().endswith(".json"):
            ok = _run("P5 分段映射表机检 (validate_seedance_segment_map.py)",
                      [sys.executable, SCRIPTS["validate_seedance_segment_map"], args.file])
        else:
            ok1 = _run("P5 终稿交付契约核销 (audit_contract.py)",
                       [sys.executable, SCRIPTS["audit_contract"], args.file])
            ok2 = _run("P5 迷你工作台终检 (board_studio.py --check)",
                       [sys.executable, SCRIPTS["board_studio"], args.file, "--check"])
            ok = ok1 and ok2
    elif args.stage == "P45":
        ok = _run("P4.5 预演故事板机检 (check_p45.py)",
                  [sys.executable, SCRIPTS["check_p45"], args.file])
    elif args.stage == "P4":
        ok1 = _run("P4 投喂层闸门 + C系机检 (gate_check.py)",
                   [sys.executable, SCRIPTS["gate_check"], args.file,
                    "--model", args.model, "--aspect", args.aspect])
        ok2 = _run("P4 交付契约核销 (audit_contract.py)",
                   [sys.executable, SCRIPTS["audit_contract"], args.file])
        ok = ok1 and ok2
        if ok and not args.no_bundle:
            # 迷你工作台衔接硬核验：若主档含图号/资产引用且未声明资产另册，解析出「资产 0 项」即拦截告警
            _chk = subprocess.run(
                [sys.executable, SCRIPTS["board_studio"], args.file, "--check"],
                capture_output=True, text=True
            )
            print(_chk.stdout.strip())
            if _chk.returncode != 0:
                print(f"[-] FAILED: 迷你工作台解析预检未通过 ({_chk.stderr.strip()})")
                ok = False
            else:
                _md_txt = open(args.file, "r", encoding="utf-8", errors="ignore").read()
                _has_ref = ("图1" in _md_txt or "@SCN-" in _md_txt or "@CHR-" in _md_txt)
                _has_sidecar = ("资产另册：" in _md_txt or "资产另册:" in _md_txt)
                if _has_ref and not _has_sidecar and "资产 0 项" in _chk.stdout:
                    print("[!] WARN: 主档含资产引用但迷你工作台解析为「资产 0 项」——请用 `## P2 · 资产清单` 与 `## P2.5 · 资产出图提示词`（`### @编码 · 名称`）组织主档，避免工作台资产栏空白！")
            if ok:
                ok = _run("P4 本地可运行迷你工作台打包 (board_studio.py --export-bundle)",
                          [sys.executable, SCRIPTS["board_studio"], args.file, "--export-bundle"])
        if ok and not args.no_board:
            ok = _run("P4 离线看板编译 (build_board_lite.py)",
                      [sys.executable, SCRIPTS["build_board_lite"], args.file, "--model", args.model])

    if args.stage == "P4" and ok:
        print(
            "\n[NEXT_STEP_REQUIRED] P4 交付已就绪！严禁只给压缩包就结束，请向用户弹出二选一选项：\n"
            f"  ① 打开「迷你工作台」（推荐·一站式出图/生视频/导剪映）：本地环境运行 `python3 short-drama-director/scripts/board_studio.py \"{args.file}\"` 启动浏览器；网页端引导下载《项目_本地迷你工作台.zip》解压后双击 `一键启动工作台.bat`（Win）或 `一键启动工作台.command`（Mac）。\n"
            "  ② 只要纯 Markdown 文档（.md）：直接交付本集主档供手工复制使用。"
        )
    _next_map = {
        "P0": "P1 剧本创作",
        "P1": "P2 资产拆解与出图提示词",
        "P2": "P3 分镜与故事板",
        "P3": "P4 投喂提示词与工作台打包",
        "P4": "P5 成片质检 / 迷你工作台交付",
        "P5": "最终成片发布",
        "P45": "预演故事板交付",
    }
    _nxt = _next_map.get(args.stage, "下一阶段")
    if ok:
        print(f"[GATE_PASS] 阶段 {args.stage} 前置质检清零 → 准予进入【{_nxt}】")
    else:
        print(f"[GATE_BLOCK] 阶段 {args.stage} 存在未清零 FAIL → 严禁进入【{_nxt}】，请先修复并重跑 `--stage {args.stage}`！")
    print(f"\n=== 阶段 {args.stage} 总结论：{'PASSED' if ok else 'FAILED'} ===")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
