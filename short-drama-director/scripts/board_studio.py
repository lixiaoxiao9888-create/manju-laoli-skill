#!/usr/bin/env python3
"""漫剧老李 AIGC · 迷你工作台（本地可视化资产画板与剪映直连）（V9.3.0 · 零第三方依赖）

用法：
    python3 short-drama-director/scripts/board_studio.py <剧集主档.md> [--port 8765] [--no-browser]
    python3 short-drama-director/scripts/board_studio.py --self-test

核心能力（纯 Python 3 标准库，仅绑定 127.0.0.1）：
1. 资产画板三通道入图：① 一键批量导入图片（智能匹配图号/角色名） ② 单卡拖拽/Ctrl+V 粘贴 ③ API 自动生图与依赖链自动垫图（支持火山方舟/即梦兼容、OpenAI兼容、Gemini原生）
2. 分镜投喂台：按段参考图齐套红绿灯校验 + 单段/全集一键打包投喂 ZIP + 本地成片拖入时间码高亮对照 + 一键截尾帧
3. 可视化自动剪辑台 & 剪映专业版草稿直连：双轨可视化时间轴（视频轨 + 字幕轨）+ 本地 ffmpeg 一键合成粗剪 MP4 + 一键直写本机剪映草稿目录 / 下载完整剪映草稿工程包 ZIP（含 draft_content.json / draft_info.json / draft_meta_info.json / Resources 媒体包 / 路径修复脚本）+ .srt / .csv
4. 离线分发：一键导出完整 MD 文档（.md）与带图纯静态离线看板 HTML（不含 API Key）
"""
import argparse
import base64
import csv
import html
import io
import hashlib
import json
import mimetypes
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import concurrent.futures
import threading
import time
import urllib.error
import urllib.parse
import gzip
import ssl
import urllib.request
import uuid
import webbrowser
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import build_board_lite as bbl  # noqa: E402


IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
VID_EXTS = {".mp4", ".mov", ".webm", ".mkv"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac", ".webm"}


class VideoPendingError(Exception):
    """视频任务仍在平台生成（本地轮询到期，但远端未失败）——不是失败，交后台看护。

    status_url / task_id 必须带出去：进程重启后 _resume_pending_video_jobs 靠它续跑。
    """
    def __init__(self, msg: str, status_url: str = "", task_id: str = "", last_status: str = ""):
        super().__init__(msg)
        self.status_url = status_url or ""
        self.task_id = task_id or ""
        self.last_status = last_status or ""


def safe_json_for_script(obj) -> str:
    return (
        json.dumps(obj, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _safe_filename(name: str) -> str:
    base = os.path.basename(name or "").strip()
    base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", base)
    return base or "unnamed"


def _ensure_under(base_dir: Path, target: Path) -> Path:
    base_real = base_dir.resolve()
    target_real = target.resolve()
    target_real.relative_to(base_real)
    return target_real


def _us(sec: float) -> int:
    """将秒转换为剪映微秒整数（1s = 1,000,000 us）。"""
    return max(0, int(round(float(sec) * 1_000_000)))


def _utf16_len(s: str) -> int:
    """计算剪映文本 styles.range 所需的 UTF-16 code unit 长度。"""
    return len((s or "").encode("utf-16-le")) // 2


def detect_local_jianying_dir() -> str:
    """尝试探测本机常见的剪映专业版草稿根目录（只读探测，不修改任何文件）。"""
    home = Path.home()
    candidates = [
        home / "Movies" / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft",
        home / "Movies" / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft",
        home / "AppData" / "Local" / "JianyingPro" / "User Data" / "Projects" / "com.lveditor.draft",
        home / "AppData" / "Local" / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft",
    ]
    for c in candidates:
        if c.exists() and c.is_dir():
            return str(c)
    return ""


def probe_video_meta(video_path: Path) -> dict:
    """使用 ffprobe 获取真实视频时长与宽高；不可用时回退默认值。"""
    meta = {"duration": None, "width": 1920, "height": 1080}
    if not shutil.which("ffprobe") or not video_path.exists():
        return meta
    try:
        pr = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration",
                "-of", "json",
                str(video_path),
            ],
            capture_output=True, text=True, timeout=10,
        )
        if pr.returncode == 0 and pr.stdout.strip():
            info = json.loads(pr.stdout)
            dur = info.get("format", {}).get("duration")
            if dur:
                meta["duration"] = round(float(dur), 2)
            streams = info.get("streams") or []
            if streams:
                w = int(streams[0].get("width") or 1920)
                h = int(streams[0].get("height") or 1080)
                if w > 0 and h > 0:
                    meta["width"], meta["height"] = w, h
    except Exception:
        pass
    return meta


def match_filename_to_code(filename: str, assets: list) -> str:
    """智能将导入的图片文件名匹配到资产图号（如 图1 / 图2B / 03_沈苍山.jpg）。"""
    stem = Path(filename).stem.strip()
    if not stem or not assets:
        return ""
    codes = [a.get("code", "") for a in assets if a.get("code")]

    m = re.search(r"图\s*(\d+[A-Za-z]?)", stem, re.I)
    if m:
        cand = "图" + m.group(1).upper()
        for c in codes:
            if c.upper() == cand:
                return c

    m2 = re.match(r"^0*(\d+[A-Za-z]?)(?:[\s_\-.]|$)", stem)
    if m2:
        cand = "图" + m2.group(1).upper()
        for c in codes:
            if c.upper() == cand:
                return c

    best_code, best_len = "", 0
    for a in assets:
        code = a.get("code", "")
        name = a.get("name", "")
        tokens = [t.strip() for t in re.split(r"[（()）·、，,\s/]+", name) if len(t.strip()) >= 2]
        for tok in tokens:
            if tok in stem and len(tok) > best_len:
                best_code, best_len = code, len(tok)
    return best_code



_ASSET_HEADER_CODES = {"图号", "编码", "编号", "序号", "资产编码", "素材编号", "ID", "CODE", "项", "字段"}
_ASSET_HEADER_NAMES = {"素材类型", "引用段落", "名称", "资产名称", "只控制什么", "类型", "说明"}

def sanitize_asset_prompt(text: str) -> str:
    """清洗生图提示词里的延续备注、文档标题、完整版音色说明与自检行，只保留纯净可出图提示词。"""
    if not text:
        return ""
    out = []
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            if out and out[-1] != "":
                out.append("")
            continue
        # 剔除服装延续/跨集延续/接续备注行
        if re.match(r"^(?:\*{1,2})?(?:服装延续备注|跨集延续备注|延续备注|本集造型延续|接续状态|跨集服装延续)[：:\*]", s):
            continue
        # 剔除独立 Markdown 小标题行（如 **立绘提示词** / **场景提示词**）
        if re.match(r"^(?:\*{1,2}|#+)?\s*(?:立绘提示词|角色提示词|场景提示词|道具提示词|生图提示词|出图提示词)\s*(?:\*{1,2})?$", s):
            continue
        # 剔除仅作配音参考、不进图的完整版 Voice Description 及自检行
        if re.match(r"^(?:\*{1,2})?(?:Voice\s+Description\s*完整版|完整版音色|自检|质检|备注|说明)[：:\*]", s, re.I):
            continue
        if s.startswith("> ") and ("延续" in s or "自检" in s or "不进图" in s):
            continue
        out.append(raw_line)
    cleaned = "\n".join(out).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned

def sanitize_video_prompt(text: str) -> str:
    """清洗视频提示词里的接续状态/外挂回执/延续备注等非画面元信息。"""
    if not text:
        return ""
    out = []
    skip_block = False
    for raw_line in text.splitlines():
        s = raw_line.strip()
        if re.match(r"^【(?:接续状态|外挂激活回执|跨段交接|延续备注|自检回执)】", s):
            skip_block = True
            continue
        if skip_block and re.match(r"^【[^】]+】", s):
            skip_block = False
        if skip_block:
            continue
        if re.match(r"^(?:\*{1,2})?(?:服装延续备注|跨集延续备注|延续备注|接续状态)[：:\*]", s):
            continue
        out.append(raw_line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out).strip())


_RATIO_TO_SIZE = {
    "16:9": "1344x768",
    "21:9": "1536x640",
    "9:16": "768x1344",
    "3:2": "1248x832",
    "4:3": "1152x896",
    "3:4": "896x1152",
    "1:1": "1024x1024",
}
# ★V9.5.24 标准兼容尺寸白名单（星桥/OpenAI 网关仅认 auto / 1024x1024 / 1536x1024 / 1024x1536，禁传 1344x768）
_RATIO_TO_STD_SIZE = {
    "16:9": "1536x1024",
    "21:9": "1536x1024",
    "3:2": "1536x1024",
    "4:3": "1536x1024",
    "9:16": "1024x1536",
    "3:4": "1024x1536",
    "1:1": "1024x1024",
}

def infer_asset_ratio(code: str, kind: str, prompt: str) -> str:
    txt_all = f"{code} {kind} {prompt}"
    m = re.search(r"【比例[：:]\s*(\d+:\d+)】", prompt or "")
    if m:
        return m.group(1)
    if "21:9" in txt_all:
        return "21:9"
    if "9:16" in txt_all or ("竖屏" in txt_all and "16:9" not in txt_all):
        return "9:16"
    if "3:2" in txt_all or "八格" in txt_all:
        return "3:2"
    if "1:1" in txt_all:
        return "1:1"
    return "16:9"

def prepend_ratio_and_style(prompt: str, ratio: str, style: str = "") -> str:
    """把【比例：XX:XX】与【画风：...】明确放在资产图提示词最前面，确保生图 API 直接识别。"""
    p = sanitize_asset_prompt(prompt)
    if not p:
        return ""
    r = (ratio or "16:9").strip()
    st = (style or "").strip()
    # 先剥离旧的【比例：...】【画风：...】前缀避免重复叠加
    p = re.sub(r"^(?:【比例[：:][^】]+】\s*)+(?:【画风[：:][^】]+】\s*)*\n?", "", p).strip()
    head = f"【比例：{r}】" + (f"【画风：{st}】" if st else "")
    return f"{head}\n{p}"

def sanitize_script_text(text: str) -> str:
    """剧本框只留纯剧本正文：剔除前置锁、合规检测、机检报告、外挂回执等内部工程信息。"""
    if not text:
        return ""
    out = []
    skip_internal = False
    for line in text.splitlines():
        s = line.strip()
        # 跳过内部工程小节（前置锁 / 合规自检 / 预算报账 / 交付清单 / 锁台账 / 世界锚卡等）
        if re.match(r"^#{1,4}\s*.*?(?:前置锁|锁台账|合规自检|合规检测|预算报账|交付清单|素材来源回显|外挂激活|机检报告|世界锚卡|人物锚卡|因果与关系|称呼账本|角色表演主档案)", s):
            skip_internal = True
            continue
        if skip_internal and re.match(r"^#{1,4}\s+", s):
            skip_internal = False
        if skip_internal:
            continue
        # 跳过单行内部标记（[LOCK]、激活外挂、已读子库、12.1 全量合规说明等）
        if re.match(r"^>?\s*(?:\[LOCK\]|激活外挂|已读子库|动作强度档|本轮锁状态|发行市场与合规轨|〇·1\s*素材来源)", s):
            continue
        if s == "---" and not out:
            continue
        out.append(line)
    res = "\n".join(out).strip()
    res = re.sub(r"\n{3,}", "\n\n", res)
    return res


def _is_wiring_or_header_asset(code: str, name: str, ptext: str, pmap: dict) -> bool:
    c = (code or "").strip()
    n = (name or "").strip()
    if not c or c in _ASSET_HEADER_CODES or n in _ASSET_HEADER_NAMES:
        return True
    # 《素材接线单》或《只控制什么》中的 图1 / 图1 林越 行，本身无出图提示词，不是独立资产
    if re.match(r"^图\s*\d+", c) and not ptext:
        return True
    # 如果文档里已有明确的 asset_prompts，过滤掉没有提示词且不是标准 CHR/SCN/PRP 编码的杂表行
    if pmap and not ptext and c not in pmap and not re.match(r"^(?:@)?(?:CHR|SCN|PRP|GRP|CHAR|SCENE|PROP)[-_A-Z0-9]+$", c, re.I):
        return True
    return False


def extract_asset_deps(prompt_text: str, self_code: str, valid_codes: list) -> list:
    """从资产提示词中提取其依赖垫图（如 @图1、@图9），用于依赖链自动垫图生图。"""
    deps = []
    for m in re.finditer(r"@\s*(图\s*\d+[A-Za-z]?)", prompt_text or ""):
        code = re.sub(r"\s+", "", m.group(1)).upper()
        if code != self_code.upper() and code in valid_codes and code not in deps:
            deps.append(code)
    return deps


_AUTO_SUB_NEW_RE = re.compile(
    r"台词[：:]\s*(?!无(?:[。\s]|$))[@＠]?(?:[A-Za-z]{2,8}[-_][A-Za-z0-9]+)?\s*"
    r"([^（(：：“\"【】\n]+?)\s*(?:（[^）]*）)?\s*[：:]\s*[“\"]([^”\"\n]+)[”\"]"
)
_AUTO_SUB_OLD_RE = re.compile(r"【([^】：“\"]+?)(?:（[^）]*）)?[:：]\s*[“\"]([^”\"]+)[”\"]】")


def extract_subtitles(segments: list) -> list:
    """从分镜段落中自动提取带时间码的纯净台词字幕轨。

    2026-12-22 修：兼容新台词格式 `台词：@CHR-01陆沉舟（低沉压火）：“……”`（无外层【】、带 @编码），
    同时保留旧 `台词：【角色（语气）：“…”】` 兼容——旧正则只认【】包住的台词，新主档恒提取 0 条，
    导致导出剪映草稿没有字幕轨。
    """
    subs = []
    offset = 0.0
    for seg in segments:
        seg_no = seg.get("no", 1)
        seg_dur = 0.0
        for sh in seg.get("shots", []):
            st = float(sh.get("start", 0.0))
            en = float(sh.get("end", st + 3.0))
            if en > seg_dur:
                seg_dur = en
            txt = sh.get("text", "") or ""
            hits = list(_AUTO_SUB_NEW_RE.finditer(txt)) or list(_AUTO_SUB_OLD_RE.finditer(txt))
            for m in hits:
                role = m.group(1).strip().lstrip("@＠")
                line = m.group(2).strip()
                if line:
                    subs.append({
                        "id": f"sub_{len(subs)+1}",
                        "seg": seg_no,
                        "shot": sh.get("no", 1),
                        "rel_start": round(st, 2),
                        "rel_end": round(en, 2),
                        "start": round(offset + st, 2),
                        "end": round(offset + en, 2),
                        "speaker": role,
                        "text": line,
                    })
        offset += seg_dur if seg_dur > 0 else 25.0
    return subs


def _fmt_srt_time(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def compute_timeline_layout(clips: list, subtitles: list) -> dict:
    """统一计算视频轨与字幕轨在时间轴上的精确起止时间（供 SRT / ffmpeg / 剪映草稿共用）。"""
    v_items = []
    seg_offsets = {}
    cur = 0.0
    for idx, c in enumerate(clips):
        seg_no = int(c.get("seg", idx + 1))
        raw_dur = max(0.5, float(c.get("duration", 28.0)))
        trim_s = max(0.0, float(c.get("trim_start", 0.0)))
        trim_e = max(0.0, float(c.get("trim_end", 0.0)))
        eff_dur = max(0.5, raw_dur - trim_s - trim_e)
        tr = c.get("transition", "cut") if idx > 0 else "cut"
        trans_dur = 0.35 if tr in ("crossfade", "fadeblack") else 0.0
        start_at = max(0.0, cur - trans_dur)
        v_items.append({
            **c,
            "seg": seg_no,
            "raw_duration": round(raw_dur, 3),
            "trim_start": round(trim_s, 3),
            "trim_end": round(trim_e, 3),
            "eff_duration": round(eff_dur, 3),
            "target_start": round(start_at, 3),
            "target_end": round(start_at + eff_dur, 3),
            "transition": tr,
            "trans_dur": trans_dur,
        })
        seg_offsets[seg_no] = (start_at, trim_s, eff_dur)
        cur = start_at + eff_dur

    sub_items = []
    for sub in subtitles:
        text = (sub.get("text") or "").strip()
        if not text:
            continue
        seg_no = int(sub.get("seg", 0))
        if seg_no in seg_offsets:
            base_t, trim_s, max_d = seg_offsets[seg_no]
            rel_s = max(0.0, float(sub.get("rel_start", 0.0)) - trim_s)
            rel_e = min(max_d, float(sub.get("rel_end", rel_s + 2.5)) - trim_s)
            if rel_e <= rel_s + 0.1:
                continue
            st, en = base_t + rel_s, base_t + rel_e
        else:
            st, en = float(sub.get("start", 0.0)), float(sub.get("end", 2.0))
        sub_items.append({
            **sub,
            "abs_start": round(st, 3),
            "abs_end": round(en, 3),
            "text": text,
        })
    return {"videos": v_items, "subtitles": sub_items, "total_duration": round(cur, 3)}


def build_srt(subtitles: list, clips: list = None) -> str:
    """根据当前剪辑轨顺序与前后裁剪量，计算准确的全片 .srt 字幕内容。"""
    layout = compute_timeline_layout(clips or [], subtitles or [])
    lines = []
    for idx, s in enumerate(layout["subtitles"], 1):
        lines.append(f"{idx}\n{_fmt_srt_time(s['abs_start'])} --> {_fmt_srt_time(s['abs_end'])}\n{s['text']}\n")
    return "\n".join(lines)


def build_jianying_draft_payloads(
    draft_name: str,
    clips_info: list,
    subtitles: list,
    draft_fold_path: str,
    draft_root_path: str,
    canvas_w: int = 1920,
    canvas_h: int = 1080,
    fps: int = 30,
) -> tuple:
    """构建标准剪映专业版草稿 JSON（draft_content.json 与 draft_meta_info.json）。

    遵循剪映专业版核心规范：
    - 所有时间值使用微秒（1s = 1,000,000 us）
    - 视频轨（render_index=0）附带 speeds / canvases / sound_channel_mappings / vocal_separations 伴生素材
    - 字幕轨（render_index=15000，底部安全区 y=-0.78）文本 content 为 JSON-in-JSON，styles[].range 采用 UTF-16 偏移
    - 段间叠化/黑场转场写入 materials.transitions[] 并通过 extra_material_refs 挂载
    """
    draft_id = str(uuid.uuid4()).upper()
    now_us = int(time.time() * 1_000_000)
    layout = compute_timeline_layout(clips_info, subtitles)
    total_us = _us(layout["total_duration"])

    videos_mat = []
    speeds_mat = []
    canvases_mat = []
    scm_mat = []
    vs_mat = []
    transitions_mat = []
    texts_mat = []
    meta_videos = []

    video_segments = []
    for idx, item in enumerate(layout["videos"]):
        mat_id = str(uuid.uuid4()).upper()
        seg_id = str(uuid.uuid4()).upper()
        spd_id = str(uuid.uuid4()).upper()
        cnv_id = str(uuid.uuid4()).upper()
        scm_id = str(uuid.uuid4()).upper()
        vs_id = str(uuid.uuid4()).upper()

        res_path = str(item["resource_path"])
        raw_dur_us = _us(item["raw_duration"])
        src_start_us = _us(item["trim_start"])
        eff_dur_us = _us(item["eff_duration"])
        tgt_start_us = _us(item["target_start"])
        w = int(item.get("width") or canvas_w)
        h = int(item.get("height") or canvas_h)

        videos_mat.append({
            "id": mat_id,
            "type": "video",
            "material_name": item.get("resource_name", Path(res_path).name),
            "path": res_path,
            "duration": raw_dur_us,
            "width": w,
            "height": h,
            "has_audio": True,
            "local_material_id": mat_id,
            "category_name": "local",
            "check_flag": 62978047,
            "crop": {
                "lower_left_x": 0.0, "lower_left_y": 1.0,
                "lower_right_x": 1.0, "lower_right_y": 1.0,
                "upper_left_x": 0.0, "upper_left_y": 0.0,
                "upper_right_x": 1.0, "upper_right_y": 0.0,
            },
            "crop_ratio": "free",
            "crop_scale": 1.0,
            "extra_type_option": 0,
            "media_path": "",
            "source_platform": 0,
        })
        speeds_mat.append({"curve_speed": None, "id": spd_id, "mode": 0, "speed": 1.0, "type": "speed"})
        canvases_mat.append({
            "album_image": "", "blur": 0.0, "color": "", "id": cnv_id,
            "image": "", "image_id": "", "image_name": "", "source_platform": 0, "type": "canvas_color",
        })
        scm_mat.append({"audio_channel_mapping": 0, "id": scm_id, "is_config_open": False, "type": ""})
        vs_mat.append({"choice": 0, "id": vs_id, "production_path": "", "time_range": None, "type": "vocal_separation"})

        extra_refs = [spd_id, cnv_id, scm_id, vs_id]
        # 若下一段配置了叠化或闪黑转场，挂在当前片段尾部
        if idx + 1 < len(layout["videos"]):
            nxt_tr = layout["videos"][idx + 1].get("transition", "cut")
            if nxt_tr in ("crossfade", "fadeblack"):
                tr_id = str(uuid.uuid4()).upper()
                tr_name = "黑场" if nxt_tr == "fadeblack" else "叠化"
                transitions_mat.append({
                    "category_id": "",
                    "category_name": "",
                    "duration": 350000,
                    "effect_id": "321493" if nxt_tr == "crossfade" else "321494",
                    "id": tr_id,
                    "is_overlap": True,
                    "name": tr_name,
                    "path": "",
                    "platform": "all",
                    "request_id": "",
                    "resource_id": "",
                    "type": "transition",
                })
                extra_refs.append(tr_id)

        video_segments.append({
            "id": seg_id,
            "material_id": mat_id,
            "source_timerange": {"start": src_start_us, "duration": eff_dur_us},
            "target_timerange": {"start": tgt_start_us, "duration": eff_dur_us},
            "extra_material_refs": extra_refs,
            "clip": {
                "alpha": 1.0,
                "flip": {"horizontal": False, "vertical": False},
                "rotation": 0.0,
                "scale": {"x": 1.0, "y": 1.0},
                "transform": {"x": 0.0, "y": 0.0},
            },
            "enable_adjust": True,
            "enable_color_curves": True,
            "enable_color_match_adjust": False,
            "enable_color_wheels": True,
            "enable_lut": True,
            "enable_smart_color_adjust": False,
            "hdr_settings": {"intensity": 1.0, "mode": 1, "nits": 1000},
            "intensifies_audio": False,
            "is_placeholder": False,
            "is_tone_modify": False,
            "last_nonzero_volume": 1.0,
            "render_index": 0,
            "reverse": False,
            "speed": 1.0,
            "track_attribute": 0,
            "track_render_index": 0,
            "uniform_scale": {"on": True, "value": 1.0},
            "visible": True,
            "volume": 1.0,
        })

        meta_videos.append({
            "create_time": int(time.time()),
            "duration": raw_dur_us,
            "extra_info": item.get("resource_name", Path(res_path).name),
            "file_Path": res_path,
            "height": h,
            "id": mat_id,
            "import_time": int(time.time()),
            "import_time_ms": now_us,
            "metetype": "video",
            "roughcut_time_range": {"duration": raw_dur_us, "start": 0},
            "sub_time_range": {"duration": -1, "start": -1},
            "type": 0,
            "width": w,
        })

    text_segments = []
    for sub in layout["subtitles"]:
        txt = sub["text"]
        t_mat_id = str(uuid.uuid4()).upper()
        t_seg_id = str(uuid.uuid4()).upper()
        st_us = _us(sub["abs_start"])
        dur_us = max(200_000, _us(sub["abs_end"] - sub["abs_start"]))
        content_obj = {
            "styles": [
                {
                    "fill": {
                        "alpha": 1.0,
                        "content": {
                            "render_type": "solid",
                            "solid": {"alpha": 1.0, "color": [1.0, 1.0, 1.0]},
                        },
                    },
                    "font": {"id": "", "path": ""},
                    "range": [0, _utf16_len(txt)],
                    "size": 7.5,
                    "strokes": [
                        {
                            "content": {"solid": {"alpha": 1.0, "color": [0.0, 0.0, 0.0]}},
                            "width": 0.08,
                        }
                    ],
                }
            ],
            "text": txt,
        }
        texts_mat.append({
            "id": t_mat_id,
            "type": "subtitle",
            "alignment": 1,
            "background_alpha": 1.0,
            "background_color": "",
            "bold_width": 0.0,
            "border_alpha": 1.0,
            "border_color": "#000000",
            "border_width": 0.08,
            "check_flag": 7,
            "content": json.dumps(content_obj, ensure_ascii=False),
            "font_size": 7.5,
            "global_alpha": 1.0,
            "has_shadow": True,
            "letter_spacing": 0.0,
            "line_spacing": 0.02,
            "shadow_alpha": 0.85,
            "shadow_angle": -45.0,
            "shadow_color": "#000000",
            "shadow_distance": 4.0,
            "shadow_smoothing": 0.45,
            "text_alpha": 1.0,
            "text_color": "#FFFFFF",
            "text_size": 30,
        })
        text_segments.append({
            "id": t_seg_id,
            "material_id": t_mat_id,
            "source_timerange": None,
            "target_timerange": {"start": st_us, "duration": dur_us},
            "extra_material_refs": [],
            "clip": {
                "alpha": 1.0,
                "flip": {"horizontal": False, "vertical": False},
                "rotation": 0.0,
                "scale": {"x": 1.0, "y": 1.0},
                "transform": {"x": 0.0, "y": -0.78},
            },
            "enable_adjust": False,
            "render_index": 15000,
            "speed": 1.0,
            "track_attribute": 0,
            "track_render_index": 0,
            "uniform_scale": {"on": True, "value": 1.0},
            "visible": True,
            "volume": 1.0,
        })

    tracks = [
        {"attribute": 0, "flag": 0, "id": str(uuid.uuid4()).upper(), "is_default_name": True, "name": "", "segments": video_segments, "type": "video"}
    ]
    if text_segments:
        tracks.append(
            {"attribute": 0, "flag": 0, "id": str(uuid.uuid4()).upper(), "is_default_name": True, "name": "", "segments": text_segments, "type": "text"}
        )

    ratio_str = "9:16" if canvas_h > canvas_w else "16:9"
    draft_content = {
        "canvas_config": {"background": None, "height": canvas_h, "ratio": ratio_str, "width": canvas_w},
        "color_space": 0,
        "config": {
            "adjust_max_index": 1,
            "attachment_info": [],
            "combination_max_index": 1,
            "export_range": None,
            "extract_audio_last_index": 1,
            "lyrics_recognition_id": "",
            "lyrics_sync": True,
            "lyrics_taskinfo": [],
            "maintrack_adsorb": True,
            "material_save_mode": 0,
            "original_sound_last_index": 1,
            "record_audio_last_index": 1,
            "sticker_max_index": 1,
            "subtitle_recognition_id": "",
            "subtitle_sync": True,
            "subtitle_taskinfo": [],
            "system_font_list": [],
            "video_mute": False,
            "zoom_info_params": None,
        },
        "cover": None,
        "create_time": int(time.time()),
        "duration": total_us,
        "extra_info": None,
        "fps": float(fps),
        "free_render_index_mode_on": False,
        "group_container": None,
        "id": draft_id,
        "keyframe_graph_list": [],
        "keyframes": {
            "adjusts": [], "audios": [], "effects": [], "filters": [],
            "handwrites": [], "stickers": [], "texts": [], "videos": [],
        },
        "last_modified_platform": {"app_id": 3704, "app_source": "lv", "app_version": "5.9.0", "os": "mac" if platform.system() == "Darwin" else "windows"},
        "materials": {
            "ai_translates": [],
            "audio_balances": [],
            "audio_effects": [],
            "audio_fades": [],
            "audio_track_indexes": [],
            "audios": [],
            "beats": [],
            "canvases": canvases_mat,
            "chromas": [],
            "color_curves": [],
            "digital_humans": [],
            "drafts": [],
            "effects": [],
            "flowers": [],
            "green_screens": [],
            "handwrites": [],
            "hsl": [],
            "images": [],
            "log_color_wheels": [],
            "loudnesses": [],
            "manual_deformations": [],
            "masks": [],
            "material_animations": [],
            "material_colors": [],
            "multi_language_refs": [],
            "placeholders": [],
            "plugin_effects": [],
            "primary_color_wheels": [],
            "realtime_denoises": [],
            "shapes": [],
            "smart_crops": [],
            "smart_relights": [],
            "sound_channel_mappings": scm_mat,
            "speeds": speeds_mat,
            "stickers": [],
            "tail_leaders": [],
            "text_templates": [],
            "texts": texts_mat,
            "time_marks": [],
            "transitions": transitions_mat,
            "video_effects": [],
            "video_trackings": [],
            "videos": videos_mat,
            "vocal_beautifys": [],
            "vocal_separations": vs_mat,
        },
        "mutable_config": None,
        "name": draft_name,
        "new_version": "110.0.0",
        "platform": {"app_id": 3704, "app_source": "lv", "app_version": "5.9.0", "os": "mac" if platform.system() == "Darwin" else "windows"},
        "relationships": [],
        "render_index_track_mode_on": False,
        "retouch_cover": None,
        "source": "default",
        "static_cover_image_path": "",
        "time_marks": None,
        "tracks": tracks,
        "update_time": int(time.time()),
        "version": 360000,
    }

    draft_meta_info = {
        "cloud_package_completed_time": "",
        "draft_cloud_capcut_purchase_info": "",
        "draft_cloud_last_action_download": False,
        "draft_cloud_materials": [],
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": "",
        "draft_deeplink_url": "",
        "draft_enterprise_info": {"draft_enterprise_extra": "", "draft_enterprise_id": "", "draft_enterprise_name": "", "enterprise_material": []},
        "draft_fold_path": draft_fold_path,
        "draft_id": draft_id,
        "draft_is_ai_packaging_used": False,
        "draft_is_ai_shorts": False,
        "draft_is_ai_translate": False,
        "draft_is_article_video_draft": False,
        "draft_is_from_deeplink": "false",
        "draft_is_invisible": False,
        "draft_materials": [
            {"type": 0, "value": meta_videos},
            {"type": 1, "value": []},
            {"type": 2, "value": []},
            {"type": 3, "value": []},
            {"type": 6, "value": []},
            {"type": 7, "value": []},
            {"type": 8, "value": []},
        ],
        "draft_materials_copied_info": [],
        "draft_name": draft_name,
        "draft_new_version": "",
        "draft_removable_storage_device": "",
        "draft_root_path": draft_root_path,
        "draft_segment_extra_info": [],
        "draft_timeline_materials_size_": sum(int(Path(i["resource_path"]).stat().st_size) for i in layout["videos"] if Path(i["resource_path"]).exists()),
        "draft_type": "",
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_modified": 0,
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_draft_removed": 0,
        "tm_duration": total_us,
    }
    return draft_content, draft_meta_info


RELOCATE_SCRIPT = r'''#!/usr/bin/env python3
"""将本剪映草稿文件夹移动到新目录后，运行此脚本自动把 draft_content.json / draft_meta_info.json 中的路径修正为当前目录。"""
import json
from pathlib import Path

here = Path(__file__).resolve().parent
root = here.parent
res_dir = here / "Resources"

for fname in ("draft_content.json", "draft_info.json"):
    p = here / fname
    if not p.exists():
        continue
    data = json.loads(p.read_text(encoding="utf-8"))
    for v in data.get("materials", {}).get("videos", []):
        name = v.get("material_name") or Path(v.get("path", "")).name
        cand = res_dir / name
        if cand.exists():
            v["path"] = str(cand)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

mp = here / "draft_meta_info.json"
if mp.exists():
    meta = json.loads(mp.read_text(encoding="utf-8"))
    meta["draft_fold_path"] = str(here)
    meta["draft_root_path"] = str(root)
    meta["draft_name"] = here.name
    for grp in meta.get("draft_materials", []):
        for item in grp.get("value", []):
            name = item.get("extra_info") or Path(item.get("file_Path", "")).name
            cand = res_dir / name
            if cand.exists():
                item["file_Path"] = str(cand)
    mp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

print(f"[+] 剪映草稿路径已修正至：{here}")
print("[i] 请重启剪映专业版即可在首页草稿箱看到本项目。")
'''


def _probe_video_meta(fp: Path) -> tuple:
    """返回 (width, height, has_audio)；ffprobe 不可用时安全回退 (1920, 1080, True)。"""
    if not shutil.which("ffprobe"):
        return 1920, 1080, True
    try:
        pr = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height", "-of", "json", str(fp)],
            capture_output=True, text=True, timeout=10,
        )
        if pr.returncode == 0 and pr.stdout:
            streams = (json.loads(pr.stdout) or {}).get("streams") or []
            w, h, has_a = 1920, 1080, False
            for st in streams:
                if st.get("codec_type") == "video" and st.get("width") and st.get("height"):
                    w, h = int(st["width"]), int(st["height"])
                elif st.get("codec_type") == "audio":
                    has_a = True
            return w, h, has_a
    except Exception:
        pass
    return 1920, 1080, True


def build_ffmpeg_render_cmd(clips_info: list, out_mp4: Path, srt_path: Path = None, burn_sub: bool = False) -> list:
    """构建多段裁剪 + 硬切/叠化/闪黑转场 + 可选硬烧字幕的 ffmpeg 命令（自适应横竖屏 + 兼容无音轨视频）。"""
    cmd = ["ffmpeg", "-y"]
    metas = []
    for c in clips_info:
        cmd += ["-i", str(c["path"])]
        metas.append(_probe_video_meta(Path(c["path"])))
    w0, h0, _ = metas[0] if metas else (1920, 1080, True)
    if h0 > w0:
        out_w, out_h = 1080, 1920
    elif w0 / max(1, h0) > 2.1:
        out_w, out_h = 2560, 1080
    else:
        out_w, out_h = 1920, 1080

    f_parts = []
    n = len(clips_info)
    for i, c in enumerate(clips_info):
        ts = max(0.0, float(c.get("trim_start", 0.0)))
        dur = max(0.5, float(c.get("duration", 28.0)) - ts - max(0.0, float(c.get("trim_end", 0.0))))
        f_parts.append(
            f"[{i}:v]trim=start={ts:.2f}:duration={dur:.2f},setpts=PTS-STARTPTS,"
            f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease,"
            f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2,fps=25,format=yuv420p[v{i}]"
        )
        has_a = metas[i][2] if i < len(metas) else True
        if has_a:
            f_parts.append(f"[{i}:a]atrim=start={ts:.2f}:duration={dur:.2f},asetpts=PTS-STARTPTS[a{i}]")
        else:
            f_parts.append(f"anullsrc=r=44100:cl=stereo,atrim=duration={dur:.2f},asetpts=PTS-STARTPTS[a{i}]")

    if n == 1:
        v_last, a_last = "[v0]", "[a0]"
    else:
        has_xfade = any(c.get("transition") in ("crossfade", "fadeblack") for c in clips_info[1:])
        if not has_xfade:
            concat_in = "".join(f"[v{i}][a{i}]" for i in range(n))
            f_parts.append(f"{concat_in}concat=n={n}:v=1:a=1[vout][aout]")
            v_last, a_last = "[vout]", "[aout]"
        else:
            cur_v, cur_a = "[v0]", "[a0]"
            d0 = max(0.5, float(clips_info[0].get("duration", 28.0)) - float(clips_info[0].get("trim_start", 0.0)) - float(clips_info[0].get("trim_end", 0.0)))
            cum_dur = d0
            for i in range(1, n):
                tr = clips_info[i].get("transition", "cut")
                tdur = 0.35 if tr in ("crossfade", "fadeblack") else 0.05
                xf_name = "fadeblack" if tr == "fadeblack" else "fade"
                offset = max(0.0, cum_dur - tdur)
                nxt_v, nxt_a = f"[vx{i}]", f"[ax{i}]"
                f_parts.append(f"{cur_v}[v{i}]xfade=transition={xf_name}:duration={tdur:.2f}:offset={offset:.2f}{nxt_v}")
                f_parts.append(f"{cur_a}[a{i}]acrossfade=d={tdur:.2f}{nxt_a}")
                di = max(0.5, float(clips_info[i].get("duration", 28.0)) - float(clips_info[i].get("trim_start", 0.0)) - float(clips_info[i].get("trim_end", 0.0)))
                cum_dur = offset + di
                cur_v, cur_a = nxt_v, nxt_a
            v_last, a_last = cur_v, cur_a

    if burn_sub and srt_path and srt_path.exists():
        esc_srt = str(srt_path).replace("\\", "/").replace(":", "\\:")
        style = "FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,BorderStyle=3,Outline=2,MarginV=36"
        f_parts.append(f"{v_last}subtitles='{esc_srt}':force_style='{style}'[vsub]")
        v_last = "[vsub]"

    cmd += [
        "-filter_complex", ";".join(f_parts),
        "-map", v_last, "-map", a_last,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-c:a", "aac", "-b:a", "192k",
        str(out_mp4),
    ]
    return cmd


class StudioProject:
    """管理单个剧集 Markdown 的工作台持久化状态（资产图 / 段视频 / 剪辑轨 / 剪映直连 / API 配置）。"""

    def __init__(self, md_path: Path, readonly: bool = False):
        self.md_path = md_path.resolve()
        self.base_dir = self.md_path.parent
        self.readonly = bool(readonly)
        self.studio_dir = self.base_dir / f"{self.md_path.stem}_studio"
        self.assets_dir = self.studio_dir / "assets"
        self.videos_dir = self.studio_dir / "videos"
        self.exports_dir = self.studio_dir / "exports"
        self.frames_dir = self.studio_dir / "frames"
        self.audio_dir = self.studio_dir / "audio"
        if not self.readonly:
            for d in (self.assets_dir, self.videos_dir, self.exports_dir, self.frames_dir, self.audio_dir):
                d.mkdir(parents=True, exist_ok=True)
        self.state_file = self.studio_dir / "studio_state.json"
        self._state_lock = threading.RLock()
        self._job_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="studio-job")
        self._autopilot_stop = threading.Event()
        self._md_cache = (0.0, 0, "")
        self.data = self._load_md()
        self.state = self._load_state()
        if not self.readonly:
            self._resume_pending_video_jobs()

    def _resume_pending_video_jobs(self):
        """P0-3：工作台重启后，自动续跑带有 remote_status_url 的后台视频任务，完成后自动下载挂载。"""
        api = self.state.get("api") or {}
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        if not api_key or not base_url:
            return
        for job in list(self.state.get("jobs") or []):
            if job.get("kind") == "video" and job.get("status") == "running" and job.get("remote_status_url"):
                seg_no = int(job.get("seg_no") or 0)
                surl = str(job.get("remote_status_url") or "")
                if seg_no <= 0 or not surl:
                    continue
                def _resume_one(j=job, sn=seg_no, su=surl):
                    # 走长时看护：跑完自动挂载；真失败/超 6 小时才落 failed
                    self._push_log(f"🔁 接管重启前的视频任务：第 {sn} 段（{su}）", "后台接管")
                    self._watch_video_job(sn, su, str(j.get("remote_task_id") or ""), j)
                self._job_pool.submit(_resume_one)

    def _watch_video_job(self, seg_no: int, status_url: str, task_id: str = "",
                         job: dict = None, horizon_s: int = 6 * 3600) -> None:
        """长期看护一个远端视频任务：跑完自动下载挂载；真失败才标 failed。

        为什么需要它（2026-12-08 实测）：30s 视频在忙时平台要 20~60 分钟，
        本地 15 分钟硬超时会把「还在生成」判成失败，平台随后出片也没人再拉。
        """
        api = self.state.get("api") or {}
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        if not api_key or not base_url or not status_url:
            return
        begin = time.time()
        fails = 0
        while time.time() - begin < horizon_s:
            try:
                raw = self._poll_video_task({"status_url": status_url, "id": task_id or ""},
                                            api_key, base_url, timeout_s=1800)
                if not raw or len(raw) < 1024:
                    raise ValueError(f"视频产物异常（{len(raw) if raw else 0} 字节）")
                saved = self.save_video_bytes(seg_no, f"seg{seg_no}.mp4", raw)
                if isinstance(job, dict):
                    with self._state_lock:
                        job["status"] = "done"
                        job["result_file"] = str(saved)
                        job["phase"] = "已完成并挂载"
                        job["finished_at"] = int(time.time())
                        self.save_state()
                self._push_log(f"✅ 第 {seg_no} 段视频由后台看护拉回并挂载（{Path(str(saved)).name}）", "后台接管")
                return
            except VideoPendingError:
                continue                      # 远端还在跑，继续等
            except Exception as exc:
                fails += 1
                if fails >= 5:
                    if isinstance(job, dict):
                        with self._state_lock:
                            job["status"] = "failed"
                            job["error"] = f"后台看护失败（{fails} 次）：{exc}"
                            job["finished_at"] = int(time.time())
                            self.save_state()
                    self._push_log(f"❌ 第 {seg_no} 段后台看护放弃：{exc}", "后台接管")
                    return
                time.sleep(min(30 * fails, 120))
        if isinstance(job, dict):
            with self._state_lock:
                job["status"] = "failed"
                job["error"] = f"后台看护超过 {horizon_s // 3600} 小时仍未出片，请到模型接口后台确认"
                job["finished_at"] = int(time.time())
                self.save_state()

    def _push_log(self, msg: str, phase: str = None) -> None:
        """把后台看护的进展写进工作台日志（自动出片在跑就并进它的日志，否则单开一条）。"""
        line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        try:
            with self._state_lock:
                ap = self.state.setdefault("autopilot", {})
                logs = ap.setdefault("logs", [])
                logs.append(line)
                del logs[:-400]
                if phase and not ap.get("phase"):
                    ap["phase"] = phase
                self.save_state()
        except Exception:
            pass

    def _spawn_video_watcher(self, seg_no: int, status_url: str, task_id: str = "", job: dict = None) -> None:
        """去重后丢进线程池，避免同一任务多名看护者。"""
        key = f"seg{seg_no}:{task_id or status_url}"
        seen = getattr(self, "_watch_seen", None)
        if seen is None:
            seen = self._watch_seen = set()
        if key in seen:
            return
        seen.add(key)
        self._job_pool.submit(self._watch_video_job, seg_no, status_url, task_id, job)

    def _read_md_cached(self) -> str:
        """按 (mtime, size) 缓存主档 Markdown 文本，避免热路径反复读盘。"""
        if not self.md_path.exists():
            return ""
        st = self.md_path.stat()
        key = (st.st_mtime, st.st_size)
        if self._md_cache[0] == key[0] and self._md_cache[1] == key[1]:
            return self._md_cache[2]
        raw = self.md_path.read_text(encoding="utf-8")
        self._md_cache = (key[0], key[1], raw)
        return raw

    def _load_md(self) -> dict:
        raw = self._read_md_cached()
        d = bbl.parse_md(raw)
        side_rel = bbl._sidecar_decl(raw)
        if side_rel:
            cand = Path(side_rel)
            if not cand.is_absolute():
                resolved = (self.base_dir / cand).resolve()
                try:
                    resolved.relative_to(self.base_dir.resolve())
                    if resolved.exists():
                        side_raw = resolved.read_text(encoding="utf-8")
                        s_assets, s_prompts = bbl.load_sidecar_assets(side_raw)
                        # ★WB-02 补漏：另册表格常以「图N」作 code，主档则用标准编码（CHR-001 等）；
                        #   先把另册的图号按主档/另册全文里的显式别名归一化到规范编码再合并去重，
                        #   避免同一资产被拆成「编码卡」+「图N 重复卡」。
                        _alias = {}
                        for __m in re.finditer(
                            r"(图\s*\d+[A-Za-z]?)[^\n|]{0,60}?((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)",
                            raw + "\n" + side_raw, re.I):
                            _alias[re.sub(r"\s+", "", __m.group(1)).upper()] = __m.group(2).upper()
                        for __m in re.finditer(
                            r"((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)[^\n|]{0,60}?(图\s*\d+[A-Za-z]?)",
                            raw + "\n" + side_raw, re.I):
                            _alias.setdefault(re.sub(r"\s+", "", __m.group(2)).upper(), __m.group(1).upper())
                        def _norm_code(c):
                            return _alias.get((c or "").strip().upper(), (c or "").strip())
                        have = {x.get("code") for x in d["assets"]}
                        for x in s_assets:
                            x["code"] = _norm_code(x.get("code"))
                            if x["code"] not in have:
                                d["assets"].append(x); have.add(x["code"])
                        have_p = {x.get("code") for x in d["asset_prompts"]}
                        for x in s_prompts:
                            x["code"] = _norm_code(x.get("code"))
                            if x["code"] not in have_p:
                                d["asset_prompts"].append(x); have_p.add(x["code"])
                        for x in d["assets"]:
                            x["refs"] = bbl.refs_of(x.get("code", ""), d["segments"])
                except ValueError:
                    pass
        pmap = {p.get("code"): p for p in d.get("asset_prompts", [])}
        # 先从《素材接线单》/《只控制什么》表回收 图N -> kind / refs，再过滤掉杂表假资产
        fig_meta = {}
        for a in d.get("assets", []):
            _c = (a.get("code") or "").strip()
            _m_fig = re.match(r"^图\s*(\d+)", _c)
            if _m_fig:
                _fnum = _m_fig.group(1)
                _entry = fig_meta.setdefault(_fnum, {"kind": "", "refs": []})
                _nm = (a.get("name") or "").strip()
                if any(k in _nm for k in ("角色", "立绘", "四格", "八格", "场景", "空镜", "母版", "道具", "设定图")):
                    _entry["kind"] = _nm
                if a.get("refs"):
                    _entry["refs"] = sorted(set(_entry["refs"] + list(a.get("refs"))))
                elif re.search(r"段\s*\d+", _nm):
                    _entry["refs"] = sorted(set(_entry["refs"] + [int(x) for x in re.findall(r"段\s*(\d+)", _nm)]))

        valid_codes = list({
            (x.get("code") or "").upper()
            for x in d.get("asset_prompts", [])
            if x.get("code")
        })
        if not valid_codes:
            valid_codes = list({
                (x.get("code") or "").upper()
                for x in d.get("assets", [])
                if x.get("code") and not _is_wiring_or_header_asset(x.get("code", ""), x.get("name", ""), "", {})
            })

        merged_assets = []
        seen = set()
        for a in d.get("assets", []):
            code = (a.get("code") or "").strip()
            name = (a.get("name") or "").strip()
            pr = pmap.get(code, {})
            raw_pt = pr.get("raw") or pr.get("prompt") or ""
            ptext = sanitize_asset_prompt(raw_pt)
            if _is_wiring_or_header_asset(code, name, ptext, pmap):
                continue
            if code in seen:
                continue
            seen.add(code)
            # 从 pr 标题或 name 中提取图号（如 图1）以补回接线单里的 kind 与 refs
            _fig_m = re.search(r"图\s*(\d+)", (pr.get("name") or "") + " " + (pr.get("_match") or "") + " " + (a.get("img") or ""))
            _fm = fig_meta.get(_fig_m.group(1), {}) if _fig_m else {}
            _kind = a.get("kind") or a.get("view") or pr.get("kind") or _fm.get("kind") or ""
            if not _kind or _kind == "资产":
                _cu = code.upper()
                if _cu.startswith("CHR") or _cu.startswith("CHAR"):
                    _kind = "角色四格纯图板"
                elif _cu.startswith("SCN") or _cu.startswith("SCENE"):
                    _kind = "场景空镜母版"
                elif _cu.startswith("PRP") or _cu.startswith("PROP"):
                    _kind = "道具设定图"
                elif _cu.startswith("GRP"):
                    _kind = "群像参考图"
                else:
                    _kind = "资产"
            _refs = list(a.get("refs") or _fm.get("refs") or [])
            if not _refs:
                # 兜底按 @角色名 / 编码 扫描段落引用
                for _seg in d.get("segments", []):
                    _sr = _seg.get("raw") or ""
                    if (code and code in _sr) or (name and ("@" + name) in _sr):
                        _refs.append(int(_seg.get("no", 0)))
                _refs = sorted(set(x for x in _refs if x > 0))
            _ratio = infer_asset_ratio(code, _kind, ptext)
            _pstyle = ((self.state.get("project_style") or "").strip() if hasattr(self, "state") and isinstance(self.state, dict) else "") or self._extract_initial_style()
            _final_pt = prepend_ratio_and_style(ptext, _ratio, _pstyle) if ptext else ""
            merged_assets.append({
                "code": code,
                "name": name or pr.get("name", code),
                "kind": _kind,
                "ratio": _ratio,
                "refs": _refs,
                "prompt": _final_pt,
                "deps": extract_asset_deps(_final_pt, code, valid_codes),
            })
        for p in d.get("asset_prompts", []):
            code = (p.get("code") or "").strip()
            if code and code not in seen:
                seen.add(code)
                ptext = sanitize_asset_prompt(p.get("raw") or p.get("prompt") or "")
                _cu = code.upper()
                _kind = p.get("kind") or ("角色四格纯图板" if _cu.startswith(("CHR", "CHAR")) else ("场景空镜母版" if _cu.startswith(("SCN", "SCENE")) else ("道具设定图" if _cu.startswith(("PRP", "PROP")) else ("群像参考图" if _cu.startswith("GRP") else "资产"))))
                _ratio = infer_asset_ratio(code, _kind, ptext)
                _pstyle = ((self.state.get("project_style") or "").strip() if hasattr(self, "state") and isinstance(self.state, dict) else "") or self._extract_initial_style()
                _final_pt = prepend_ratio_and_style(ptext, _ratio, _pstyle) if ptext else ""
                merged_assets.append({
                    "code": code,
                    "name": p.get("name", code),
                    "kind": _kind,
                    "ratio": _ratio,
                    "refs": bbl.refs_of(code, d.get("segments", [])),
                    "prompt": _final_pt,
                    "deps": extract_asset_deps(_final_pt, code, valid_codes),
                })
        d["merged_assets"] = merged_assets
        m_dlock = re.search(r"\[LOCK\]\s*name\s*=\s*D[^\n|]*\|\s*value\s*=\s*([^|\n]+)", raw)
        if not m_dlock:
            m_dlock = re.search(r"(?:段缝衔接|D\s*锁)\s*[：:]\s*([^\n]+)", raw)
        if not m_dlock:
            m_dlock = re.search(r"D\s*锁\s*([①②③④][^\n·|，；]{0,24})", raw)
        d["d_lock"] = m_dlock.group(1).strip() if m_dlock else ""
        return d

    def _load_state(self) -> dict:
        default_clips = []
        for seg in self.data.get("segments", []):
            shots = seg.get("shots", [])
            dur = max([float(s.get("end", 0.0)) for s in shots], default=28.0)
            default_clips.append({
                "seg": seg.get("no", len(default_clips) + 1),
                "name": seg.get("name", f"第{len(default_clips)+1}段"),
                "duration": round(dur, 2),
                "width": 1920,
                "height": 1080,
                "trim_start": 0.0,
                "trim_end": 0.0,
                "transition": "cut",
            })
        default_state = {
            "asset_files": {},
            "unassigned": [],
            "video_files": {},
            "video_history": {},
            "seg_tail_frames": {},
            "media_id_cache": {},
            "jobs": [],
            "shot_frames": {},
            "seg_ref_disabled": {},
            "seg_use_sbd": {},
            "autopilot": {"status": "idle", "phase": "", "pct": 0, "current": "", "logs": [], "output_mp4": "", "output_jianying": ""},
            "highlight_stars": [],
            "asset_prompts_override": {},
            "cached_models": {"image": [], "video": [], "llm": []},
            "clips": default_clips,
            "subtitles": extract_subtitles(self.data.get("segments", [])),
            "jianying": {
                "drafts_root": detect_local_jianying_dir(),
                "draft_name": f"{self.md_path.stem}_剪映草稿",
                "fps": 30,
            },
            "script_text": "",
            "core_plot": "",
            "project_style": "",
            "current_ep": "EP01",
            "episodes": [],
            "api": {
                "provider": "relay_images",
                "base_url": "https://sen.tk66.cn/v1",
                "model": "",
                "api_key": "",
                "size": "auto",
                "llm_model": "gemini-2.5-flash",
            },
        }
        if self.state_file.exists():
            try:
                saved = json.loads(self.state_file.read_text(encoding="utf-8"))
                for k in default_state:
                    if k in saved:
                        if isinstance(default_state[k], dict) and isinstance(saved[k], dict):
                            default_state[k].update(saved[k])
                        else:
                            default_state[k] = saved[k]
            except Exception:
                pass
        for j in default_state.get("jobs", []):
            if j.get("status") in ("queued", "running"):
                if j.get("kind") == "video" and j.get("remote_status_url"):
                    j["status"] = "running"
                    j["error"] = ""
                else:
                    j["status"] = "interrupted"
                    j["error"] = "工作台曾重启，请在模型接口后台确认或重新提交"
        # 2026-12-22 修：字幕轨自动同步——存档里 subtitles 缺失/为空（旧台词格式提取不到、或空数组占位）时，
        #   按当前分镜台词重新提取（兼容新格式 台词：@角色（语气）：“…”），否则导出剪映草稿恒无字幕轨。
        if not default_state.get("subtitles"):
            try:
                _auto_subs = extract_subtitles(self.data.get("segments", []))
                if _auto_subs:
                    default_state["subtitles"] = _auto_subs
            except Exception:
                pass
        # V9.3.0: 全局默认配置继承（跨集免重填星桥 API Key 与剪映目录）
        try:
            gcfg_p = Path.home() / ".manju_laoli_studio_config.json"
            if gcfg_p.exists():
                gcfg = json.loads(gcfg_p.read_text(encoding="utf-8"))
                gapi = gcfg.get("api") or {}
                if not (default_state["api"].get("api_key") or "").strip() and (gapi.get("api_key") or "").strip():
                    for ak in ("provider", "base_url", "model", "video_model", "api_key", "size", "video_ref_mode", "llm_model"):
                        if gapi.get(ak):
                            default_state["api"][ak] = gapi[ak]
                gjy = (gcfg.get("jianying_drafts_root") or "").strip()
                if not (default_state["jianying"].get("drafts_root") or "").strip() and gjy:
                    default_state["jianying"]["drafts_root"] = gjy
        except Exception:
            pass
        # 清理旧项目残留的 dogcoding.cn，统一回落至星桥 sen.tk66.cn
        if "dogcoding" in str(default_state["api"].get("llm_base_url") or "").lower():
            default_state["api"].pop("llm_base_url", None)
            default_state["api"].pop("llm_api_key", None)
        # 若 script_text / project_style 为空，自动从主档 .md 提取初值
        _cur_scr = (default_state.get("script_text") or "").strip()
        if (not _cur_scr) or ("前置锁基准表" in _cur_scr) or ("合规自检" in _cur_scr) or ("激活外挂" in _cur_scr):
            default_state["script_text"] = self._extract_initial_script()
        if not (default_state.get("core_plot") or "").strip():
            default_state["core_plot"] = self._extract_initial_core_plot(default_state.get("script_text", ""))
        if not (default_state.get("project_style") or "").strip():
            default_state["project_style"] = self._extract_initial_style()
        # V9.5.0: 多集状态初始化与单集无缝兼容（若已有长文本含多集标题自动拆集）
        if not isinstance(default_state.get("episodes"), list) or not default_state["episodes"]:
            _init_scr = default_state.get("script_text", "")
            _init_plot = default_state.get("core_plot", "")
            _split_eps = self._split_multi_episode_text(_init_scr)
            if len(_split_eps) >= 2:
                default_state["episodes"] = _split_eps
                default_state["current_ep"] = _split_eps[0]["id"]
                default_state["script_text"] = _split_eps[0]["script_text"]
                default_state["core_plot"] = _split_eps[0]["core_plot"]
            else:
                default_state["episodes"] = [{
                    "id": "EP01",
                    "title": "第1集",
                    "script_text": _init_scr,
                    "core_plot": _init_plot,
                }]
                default_state["current_ep"] = "EP01"
        else:
            _cur_id = default_state.get("current_ep") or default_state["episodes"][0].get("id", "EP01")
            _match = next((e for e in default_state["episodes"] if e.get("id") == _cur_id), default_state["episodes"][0])
            default_state["current_ep"] = _match.get("id", "EP01")
            default_state["script_text"] = _match.get("script_text", default_state.get("script_text", ""))
            default_state["core_plot"] = _match.get("core_plot", default_state.get("core_plot", ""))
        return default_state

    def save_state(self):
        """线程安全 + 临时文件原子替换落盘，彻底杜绝并发任务写坏 studio_state.json。"""
        with self._state_lock:
            payload = json.dumps(self.state, ensure_ascii=False, indent=2)
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.state_file)


    def _save_global_prefs(self):
        """将星桥 API 配置与本机剪映目录同步保存到用户级全局配置，新开剧集自动免重填。"""
        try:
            gcfg_p = Path.home() / ".manju_laoli_studio_config.json"
            cur = {}
            if gcfg_p.exists():
                try:
                    cur = json.loads(gcfg_p.read_text(encoding="utf-8"))
                except Exception:
                    cur = {}
            api = self.state.get("api") or {}
            if (api.get("api_key") or "").strip():
                cur["api"] = {
                    k: api.get(k, "")
                    for k in ("provider", "base_url", "model", "video_model", "api_key", "size", "video_ref_mode", "llm_model")
                }
            jy_root = ((self.state.get("jianying") or {}).get("drafts_root") or "").strip()
            if jy_root:
                cur["jianying_drafts_root"] = jy_root
            gcfg_p.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _extract_initial_script(self) -> str:
        """只提取纯剧本正文（跳过前置锁、合规检测、机检报告等内部工程内容）。"""
        try:
            raw = self._read_md_cached()
        except Exception:
            return ""
        # 优先精确匹配「单集剧本正文 / 剧本正文 / 本集剧本 / 分集剧本 / 故事原文」
        m = re.search(
            r"(?:^|\n)##+\s*(?:[一二三四五六七八九十\d]+[、.\s]*)?(?:单集剧本正文|剧本正文|本集剧本|分集剧本|故事原文)[^\n]*\n(.*?)(?=\n##+\s+|\Z)",
            raw, re.S
        )
        if m and len(m.group(1).strip()) > 30:
            return sanitize_script_text(m.group(1).strip())
        # 次选：从 P1 章节中剥离锚卡与内部标签后取纯剧本
        m2 = re.search(
            r"(?:^|\n)##\s*P1[^\n]*\n(.*?)(?=\n##\s*(?:P2|二、|三、|世界锚|人物锚)|\Z)",
            raw, re.S
        )
        if m2 and len(m2.group(1).strip()) > 30:
            return sanitize_script_text(m2.group(1).strip())
        return ""

    def _extract_initial_core_plot(self, script_text: str = "") -> str:
        """从纯剧本正文自动提炼结构化「核心情节」卡，打开工作台即刻可见。"""
        src = (script_text or "").strip() or self._extract_initial_script()
        if not src:
            return ""
        def _grab(label_pat: str) -> str:
            m = re.search(rf"【(?:{label_pat})】\s*([^\n｜|]+)", src)
            return m.group(1).strip() if m else ""
        hook = _grab("黄金前3秒钩子|开场3秒钩子|开场钩子|前3秒钩子")
        arc = _grab("情绪流变|核心冲突|情绪推进|主线冲突")
        payoff = _grab("本集结算|本集断章|结尾留钩|断章卡点")
        dur = _grab("本集时长")
        ctype = _grab("冲突形态")
        rival = _grab("质疑者配角|核心反派|核心对手")
        scenes = re.findall(r"^\[场景\]\s*([^\n]+)", src, re.M)
        lines = []
        if arc:
            lines.append(f"【核心冲突】{arc}")
        if hook:
            lines.append(f"【开场3秒钩子】{hook}" + (f"（对手：{rival}）" if rival else ""))
        if payoff:
            lines.append(f"【本集结算】{payoff}")
        meta = [x for x in (dur, ctype, " / ".join(scenes[:2])) if x]
        if meta:
            lines.append("【时长与场次】" + " · ".join(meta))
        if lines:
            return "\n".join(lines)
        # 兜底：若普通剧本无【...】标签，按场景头+关键动作行提炼 3~4 行摘要
        body_lines = [ln.strip() for ln in src.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        picked = []
        for ln in body_lines:
            if ln.startswith("[场景]") or ln.startswith("△") or "：" in ln or ":" in ln:
                picked.append(ln[:64])
            if len(picked) >= 4:
                break
        return "\n".join(picked)

    def _split_multi_episode_text(self, raw_text: str) -> list:
        """智能按「第X集 / EP0X / Episode X」把多集长文本拆成独立分集数组。"""
        raw = (raw_text or "").strip()
        if not raw:
            return []
        pat = re.compile(r"(?:^|\n)(?:#{1,4}\s*)?(?:第\s*[0-9一二三四五六七八九十百两]+\s*集|EP\s*\d{1,3}|Episode\s*\d{1,3})[^\n]*", re.I)
        matches = list(pat.finditer(raw))
        if len(matches) < 2:
            return []
        eps = []
        for idx, m in enumerate(matches):
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw)
            chunk = sanitize_script_text(raw[start:end].strip())
            first_ln = chunk.splitlines()[0].strip().lstrip("#").strip() if chunk else f"第{idx+1}集"
            ep_id = f"EP{idx+1:02d}"
            eps.append({
                "id": ep_id,
                "title": first_ln[:28] or f"第{idx+1}集",
                "script_text": chunk,
                "core_plot": self._extract_initial_core_plot(chunk),
            })
        return eps

    def save_episodes_state(self, episodes: list, current_ep: str = "") -> dict:
        """保存全剧分集数组与当前选中集，并同步当前集正文到 script_text/core_plot。"""
        with self._state_lock:
            clean_eps = []
            for idx, e in enumerate(episodes or []):
                if not isinstance(e, dict):
                    continue
                eid = str(e.get("id") or f"EP{idx+1:02d}").strip()
                stxt = str(e.get("script_text") or "")
                cplot = str(e.get("core_plot") or "")
                title = str(e.get("title") or f"第{idx+1}集").strip()[:36]
                clean_eps.append({"id": eid, "title": title, "script_text": stxt, "core_plot": cplot})
            if not clean_eps:
                clean_eps = [{"id": "EP01", "title": "第1集", "script_text": "", "core_plot": ""}]
            cur = current_ep or self.state.get("current_ep") or clean_eps[0]["id"]
            active = next((x for x in clean_eps if x["id"] == cur), clean_eps[0])
            self.state["episodes"] = clean_eps
            self.state["current_ep"] = active["id"]
            self.state["script_text"] = active["script_text"]
            self.state["core_plot"] = active["core_plot"]
            self.save_state()
            return {"ok": True, "current_ep": active["id"], "count": len(clean_eps)}

    def _extract_initial_style(self) -> str:
        """从项目主档 .md 自动识别干净的项目画风名称。"""
        try:
            raw = self._read_md_cached()
        except Exception:
            return ""
        for pat in (
            r"I\s*锁\s*(?:\d+\s*)?([^｜|\n]{2,30})",
            r"【画幅风格】[^,，\n]+[,，]\s*([^：:\n]{2,32})",
            r"(?:画风锁|项目画风|视觉风格|影调卡)[^：\n:]*[：:]\s*([^\n｜|]{2,36})",
        ):
            m = re.search(pat, raw)
            if m:
                val = re.sub(r"[`*【】\[\]（）()]", "", m.group(1)).strip()
                val = re.sub(r"^[：:\-\s]+", "", val)
                val = re.sub(r"^\d+\s+", "", val).strip()
                if val and "用户卡片" not in val:
                    return val[:32]
        return ""

    _RELAY_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

    def _normalize_relay_base(self, base_url: str, provider: str = "") -> str:
        """V9.5.21 通用中转站地址归一化：自动补 https://、剥离误粘端点后缀、OpenAI 兼容站自动补 /v1。"""
        u = (base_url or "").strip().rstrip("/")
        if not u:
            return ""
        if not u.startswith(("http://", "https://")):
            u = "https://" + u
        for suf in ("/chat/completions", "/images/generations", "/images/edits", "/video/generations", "/videos", "/models"):
            if u.lower().endswith(suf):
                u = u[:-len(suf)].rstrip("/")
        if provider == "gemini":
            return u
        if not re.search(r"/(?:v\d+(?:beta\d*)?|openai|api/paas/v\d+)$", u, re.I):
            u = u + "/v1"
        return u

    def _relay_headers(self, api_key: str, content_type: str = "application/json") -> dict:
        """V9.5.21 统一中转站请求头（全链路带浏览器 UA + Accept，防 Cloudflare/宝塔 WAF 403）。"""
        h = {
            "Authorization": f"Bearer {(api_key or '').strip()}",
            "Accept": "application/json",
            "User-Agent": self._RELAY_UA,
        }
        if content_type:
            h["Content-Type"] = content_type
        return h

    def _parse_chat_text(self, raw_text: str, model: str = "") -> str:
        """V9.5.21 通用 /chat/completions 响应解析：兼容标准 JSON、多模态 list content、强制 SSE 流式、HTTP 200 隐藏 error 与 reasoning_content。"""
        txt = (raw_text or "").strip()
        if not txt:
            raise ValueError(f"中转站返回空响应（{model}）")
        if txt.startswith("<") and ("<html" in txt[:200].lower() or "<!doctype" in txt[:200].lower()):
            raise ValueError("中转站返回了网页 HTML 而非 JSON（请检查 Base URL 是否以 /v1 结尾或被防火墙拦截）")
        if txt.startswith("data:") or "\ndata:" in txt[:400]:
            chunks = []
            for ln in txt.splitlines():
                ln = ln.strip()
                if not ln.startswith("data:"):
                    continue
                payload_s = ln[5:].strip()
                if not payload_s or payload_s == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload_s)
                except Exception:
                    continue
                if isinstance(obj, dict) and obj.get("error"):
                    err = obj["error"]
                    msg = err.get("message") if isinstance(err, dict) else str(err)
                    raise ValueError(f"中转站返回错误（{model}）：{msg}")
                ch0 = (obj.get("choices") or [{}])[0] if isinstance(obj, dict) else {}
                delta = ch0.get("delta") or ch0.get("message") or {}
                c = delta.get("content") or delta.get("reasoning_content") or ch0.get("text") or ""
                if isinstance(c, list):
                    c = "".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
                if c:
                    chunks.append(str(c))
            out = "".join(chunks).strip()
            if out:
                return out
            raise ValueError(f"中转站返回了 SSE 流但未提取到正文内容（{model}）")
        res = json.loads(txt)
        if isinstance(res, dict) and res.get("error"):
            err = res["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise ValueError(f"中转站返回错误（{model}）：{msg}")
        if isinstance(res, dict) and str(res.get("code") or "") not in ("", "0", "200") and not res.get("choices"):
            raise ValueError(f"中转站业务报错（code={res.get('code')}）：{res.get('message') or res.get('msg') or txt[:200]}")
        ch0 = (res.get("choices") or [{}])[0] if isinstance(res, dict) else {}
        msg_obj = ch0.get("message") or {}
        content = msg_obj.get("content")
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, str):
                    parts.append(p)
                elif isinstance(p, dict) and p.get("text"):
                    parts.append(str(p["text"]))
            content = "".join(parts)
        out = str(content or msg_obj.get("reasoning_content") or ch0.get("text") or res.get("output_text") or "").strip()
        if not out:
            raise ValueError(f"语言模型未返回有效内容（{model}）")
        return out

    def _extract_image_from_generations_res(self, res: dict, api_key: str) -> bytes:
        """V9.5.21 兼容多种中转站生图返回格式（b64_json / url / data.data / 顶层 url / data:image URI）。"""
        if not isinstance(res, dict):
            raise ValueError("生图接口返回非 JSON 对象")
        if res.get("error"):
            err = res["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise ValueError(f"生图接口返回错误：{msg}")
        data_field = res.get("data")
        if isinstance(data_field, dict) and isinstance(data_field.get("data"), list):
            data_field = data_field["data"]
        item = (data_field or [{}])[0] if isinstance(data_field, list) and data_field else (data_field if isinstance(data_field, dict) else {})
        if not isinstance(item, dict):
            item = {}
        b64_val = item.get("b64_json") or item.get("b64") or item.get("image_base64") or res.get("b64_json") or ""
        if b64_val:
            if "," in b64_val and b64_val.startswith("data:"):
                b64_val = b64_val.split(",", 1)[1]
            return base64.b64decode(b64_val)
        img_url = item.get("url") or item.get("image_url") or res.get("url") or res.get("image_url") or ""
        if isinstance(img_url, dict):
            img_url = img_url.get("url") or ""
        if img_url:
            if img_url.startswith("data:image/") and "," in img_url:
                return base64.b64decode(img_url.split(",", 1)[1])
            req2 = urllib.request.Request(img_url, headers={"User-Agent": self._RELAY_UA})
            with self._urlopen_safe(req2, timeout=60) as r2:
                return r2.read()
        raise ValueError("标准生图接口未返回 b64_json 或 url")

    def _get_llm_creds(self, llm_model: str = "") -> tuple:
        """统一使用星桥单通道（sen.tk66.cn/v1）凭据，彻底告别双平台配置。"""
        api = self.state.get("api") or {}
        base_url = self._normalize_relay_base(api.get("base_url") or "https://sen.tk66.cn/v1")
        api_key = (api.get("api_key") or "").strip()
        if not api_key:
            api_key = (api.get("llm_api_key") or "").strip()
        model = (llm_model or api.get("llm_model") or "gemini-2.5-flash").strip()
        return base_url, api_key, model

    def save_script_workspace(self, script_text: str = None, core_plot: str = None, project_style: str = None) -> dict:
        if script_text is not None:
            self.state["script_text"] = str(script_text)
        if core_plot is not None:
            self.state["core_plot"] = str(core_plot)
        if project_style is not None:
            self.state["project_style"] = str(project_style).strip()[:60]
        _eps = self.state.get("episodes")
        if isinstance(_eps, list) and _eps:
            _cid = self.state.get("current_ep") or _eps[0].get("id", "EP01")
            for _e in _eps:
                if _e.get("id") == _cid:
                    if script_text is not None:
                        _e["script_text"] = self.state["script_text"]
                    if core_plot is not None:
                        _e["core_plot"] = self.state["core_plot"]
                    break
        self.save_state()
        return {
            "ok": True,
            "script_len": len(self.state.get("script_text") or ""),
            "project_style": self.state.get("project_style") or "",
        }

    def llm_script_action(self, action: str, script_text: str, instruction: str = "", llm_model: str = "") -> dict:
        """通过星桥统一语言模型执行：extract_plot（提取核心情节）/ rewrite（AI 改剧本精修）/ generate（从梗概生成一集剧本）。"""
        base_url, api_key, model = self._get_llm_creds(llm_model)
        if not api_key or not base_url:
            raise ValueError("请先点击右上角接入星桥（sen.tk66.cn）API Key，一套 Key 通吃生图、生视频与语言模型")
        src = (script_text or "").strip()
        if not src and action != "generate":
            raise ValueError("请先在左侧输入或导入剧本原文")
        if action == "extract_plot":
            sys_prompt = (
                "你是资深爆款短剧主编。请从用户提供的故事/剧本原文中提炼清晰精炼的「核心情节卡」，"
                "按以下 4 行结构输出（纯文本，不要 Markdown 代码块）：\n"
                "【一句话核心冲突】...\n"
                "【开场3秒钩子】...\n"
                "【中段反转与情绪爆点】...\n"
                "【结尾断章留钩】..."
            )
            user_msg = f"请提取以下剧本的核心情节：\n\n{src[:24000]}"
        elif action == "generate":
            idea = (instruction or src).strip()
            if not idea:
                raise ValueError("请输入你想生成的故事点子或梗概")
            sys_prompt = (
                "你是顶级竖屏/横屏爆款短剧编剧。请根据用户的题材点子，直接写出一集紧凑、强冲突、全大白话、带动作与神态描写（△）的短剧剧本正文。"
                "只输出剧本正文，不要开场白和总结。"
            )
            user_msg = f"故事点子/要求：\n{idea}"
        else:
            ins = (instruction or "把台词改得更像真人大白话，去掉书面语与机械感，补足关键神态动作，节奏更紧凑").strip()
            sys_prompt = (
                "你是资深短剧剧本医生。请严格按用户的修改要求精修下方剧本："
                "只输出修改后的完整剧本正文，保留原有场次结构与人物关系，不要任何开场白、解释或代码块围栏。"
            )
            user_msg = f"【修改要求】\n{ins}\n\n【原剧本】\n{src[:24000]}"
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        }
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.55 if action in ("rewrite", "generate") else 0.3,
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with self._urlopen_safe(req, timeout=120) as resp:
                raw_txt = self._read_resp_text(resp)
        except urllib.error.HTTPError as e:
            _b = ""
            try:
                _b = e.read().decode("utf-8", "ignore")
            except Exception:
                pass
            raise ValueError(f"语言模型返回 HTTP {e.code}（{model}）：{_b[:260] or e.reason}")
        out = self._parse_chat_text(raw_txt, model=model)
        out = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", out.strip())
        out = re.sub(r"\n?```$", "", out).strip()
        if not out:
            raise ValueError("语言模型未返回有效内容")
        if action == "extract_plot":
            self.save_script_workspace(core_plot=out)
        else:
            # ★F23 补漏：AI 改写/生成此前只写 script_text，重启加载时会被 episodes 当前集旧文本覆盖丢稿；
            #   统一走 save_script_workspace 同步写回 episodes 当前集并落盘。
            self.save_script_workspace(script_text=out)
        return {"ok": True, "action": action, "text": out, "model": model}


    def copilot_assist(self, scope: str, target_id: str, current_text: str, instruction: str, llm_model: str = "") -> dict:
        """随页感知的星桥精修小助手：按当前页（script/core_plot/asset/segment）局部精修并返回候选稿供一键应用或撤销。"""
        base_url, api_key, model = self._get_llm_creds(llm_model)
        if not api_key or not base_url:
            raise ValueError("请先配置星桥（sen.tk66.cn）API Key，即可直接使用右侧精修小助手")
        ins = (instruction or "").strip()
        if not ins:
            raise ValueError("请先输入你的修改要求")
        src = (current_text or "").strip()
        scope_map = {
            "script": ("剧本正文", "你是资深短剧剧本医生。请严格按用户指令局部精修这份剧本正文，保留原有场次结构与人物关系，只输出修改后的完整剧本正文，不要任何开场白、解释或代码块围栏。"),
            "core_plot": ("核心情节与大纲", "你是资深短剧主编。请严格按用户指令优化这份核心情节/分集大纲，保持结构紧凑、冲突鲜明，只输出修改后的正文，不要任何开场白或代码块围栏。"),
            "asset": ("资产出图提示词", "你是顶级 AI 短剧美术指导与角色造型师。请按用户要求定向微调这条资产提示词，保留原有构图版式（如四格/八格、无脸全身、图底声纹锚或场景五宫格）与风格一致，只输出修改后的完整提示词正文，不要解释或代码块围栏。"),
            "segment": ("分镜与视频投喂提示词", "你是资深 Seedance 2.5/2.0 电影分镜导演。请按用户要求定向修补本段分镜提示词（只动有问题的镜头或台词，保留其余满意镜头、@资产引用、站位与时码结构；严守摄影物理联动：高空俯冲必配全景/大远景+俯拍，双人正面禁近/特写，第一人称POV禁环绕/俯冲/摇臂/希区柯克，顶拍禁特写，修改景别须同步更新对应焦段mm），只输出修改后的完整提示词正文，不要任何开场白或代码块围栏。"),
        }
        scope_lbl, sys_prompt = scope_map.get(scope, scope_map["script"])
        p_style = (self.state.get("project_style") or "").strip()
        if p_style:
            sys_prompt += f" 本项目锁定画风为「{p_style}」，请保持视觉风格统一。"
        user_msg = f"【当前目标】{scope_lbl}（{target_id or '当前项'}）\n【用户修改要求】\n{ins}\n\n【当前内容】\n{src[:9000] if src else '（当前为空，请根据修改要求直接起草）'}"
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        }
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.45,
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with self._urlopen_safe(req, timeout=120) as resp:
                raw_txt = self._read_resp_text(resp)
        except urllib.error.HTTPError as e:
            _b = ""
            try:
                _b = e.read().decode("utf-8", "ignore")
            except Exception:
                pass
            raise ValueError(f"精修小助手返回 HTTP {e.code}（{model}）：{_b[:260] or e.reason}")
        out = self._parse_chat_text(raw_txt, model=model)
        out = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", out.strip())
        out = re.sub(r"\n?```$", "", out).strip()
        if not out:
            raise ValueError("星桥语言模型未返回有效修改内容")
        return {
            "ok": True,
            "scope": scope,
            "target_id": target_id,
            "proposed": out,
            "model": model,
        }

    def match_voice_code(self, filename: str) -> str:
        """批量拖入音色音频时，按文件名里的 CHR-001 编号或角色姓名自动匹配角色 code。"""
        fn_up = Path(filename or "").stem.upper()
        m = re.search(r"(CHR-\d+[A-Z]?)", fn_up)
        if m:
            cand = m.group(1)
            for a in self.data.get("merged_assets", []):
                if str(a.get("code", "")).upper() == cand:
                    return a["code"]
        fn_raw = Path(filename or "").stem
        for a in self.data.get("merged_assets", []):
            code = str(a.get("code", ""))
            if not code.upper().startswith("CHR"):
                continue
            nm = str(a.get("name", "")).strip()
            if nm and len(nm) >= 2 and nm in fn_raw:
                return code
        return ""

    def save_asset_bytes(self, code: str, orig_name: str, raw: bytes) -> str:
        ext = Path(orig_name).suffix.lower()
        if ext not in IMG_EXTS:
            ext = ".png"
        stamp = f"{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
        fname = _safe_filename(f"{code or 'unassigned'}_{stamp}{ext}")
        dest = _ensure_under(self.assets_dir, self.assets_dir / fname)
        dest.write_bytes(raw)
        if code:
            prev = self.state["asset_files"].get(code) or {}
            hist = list(prev.get("history") or [])
            if prev.get("file") and prev["file"] not in hist:
                hist.append(prev["file"])
            if fname not in hist:
                hist.append(fname)
            self.state["asset_files"][code] = {
                "file": fname,
                "status": "generated",
                "history": hist[-12:],
            }
        else:
            if fname not in self.state["unassigned"]:
                self.state["unassigned"].append(fname)
        self.save_state()
        return fname


    def save_voice_bytes(self, code: str, orig_name: str, raw: bytes) -> dict:
        """保存人物参考音色音频（mp3/wav/m4a/ogg/flac/aac/webm，≤25MB）并绑定到角色资产 code。"""
        if not code:
            raise ValueError("缺少角色资产编号 code")
        if not raw or len(raw) < 64:
            raise ValueError("音频文件为空或已损坏")
        if len(raw) > 25 * 1024 * 1024:
            raise ValueError(f"音频文件过大（{len(raw)/1024/1024:.1f}MB），单条参考音色请控制在 25MB 以内")
        ext = Path(orig_name or "voice.mp3").suffix.lower()
        if ext not in AUDIO_EXTS:
            ext = ".mp3"
        stamp = f"{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
        fname = _safe_filename(f"voice_{code}_{stamp}{ext}")
        dest = _ensure_under(self.audio_dir, self.audio_dir / fname)
        dest.write_bytes(raw)
        rec = {"file": fname, "orig_name": Path(orig_name or fname).name, "size": len(raw)}
        self.state.setdefault("voice_files", {})[code] = rec
        self.save_state()
        return rec

    def delete_voice(self, code: str) -> bool:
        """解除角色参考音色音频绑定。"""
        vf = self.state.setdefault("voice_files", {})
        rec = vf.pop(code, None)
        if rec and rec.get("file"):
            try:
                fp = _ensure_under(self.audio_dir, self.audio_dir / rec["file"])
                if fp.exists():
                    fp.unlink()
            except Exception:
                pass
        self.save_state()
        return rec is not None

    def _collect_seg_voices(self, ref_codes: list) -> list:
        """收集本段所引用角色中已上传的参考音色音频 [(code, Path), ...]。"""
        vf = self.state.get("voice_files") or {}
        out = []
        seen = set()
        for rc in (ref_codes or []):
            if not rc or rc in seen:
                continue
            rec = vf.get(rc)
            if not rec or not rec.get("file"):
                continue
            fp = _ensure_under(self.audio_dir, self.audio_dir / rec["file"])
            if fp.exists() and 0 < fp.stat().st_size <= 25 * 1024 * 1024:
                out.append((rc, fp))
                seen.add(rc)
        return out

    def select_asset_version(self, code: str, fname: str) -> str:
        clean = _safe_filename(fname)
        _ensure_under(self.assets_dir, self.assets_dir / clean)
        rec = self.state["asset_files"].get(code)
        if not rec:
            raise ValueError(f"未找到资产 {code}")
        hist = list(rec.get("history") or [])
        if rec.get("file") and rec["file"] not in hist:
            hist.append(rec["file"])
        if clean not in hist:
            hist.append(clean)
        rec["file"] = clean
        rec["history"] = hist[-12:]
        self.save_state()
        return clean

    def save_shot_frame_bytes(self, seg_no: int, shot_no: int, orig_name: str, raw: bytes) -> str:
        ext = Path(orig_name).suffix.lower()
        if ext not in IMG_EXTS:
            ext = ".png"
        stamp = f"{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}"
        fname = _safe_filename(f"s{seg_no}_sh{shot_no}_{stamp}{ext}")
        dest = _ensure_under(self.frames_dir, self.frames_dir / fname)
        dest.write_bytes(raw)
        self.state.setdefault("shot_frames", {})[f"{seg_no}_{shot_no}"] = fname
        self.save_state()
        return fname

    def _poll_video_task(self, res, api_key: str, base_url: str, timeout_s: int = 900) -> bytes:
        """视频版异步任务轮询：返回 MP4 原始字节。

        V9.3.0 加固：
        1) 统一使用 _urlopen_safe() + 浏览器 User-Agent，杜绝 WAF 403 或 Windows SSL 校验静默卡死；
        2) 兼容 content_url / video_url / download_url / result_url / data[0].url / output.video_url；
        3) 若接口返回 JSON 包裹的真实 MP4 链接自动二跳下载；若外链 CDN 拒收 Authorization 自动剥离重试。
        """
        if not isinstance(res, dict):
            raise ValueError("视频接口返回非 JSON 对象")
        root = base_url[:-3] if base_url.endswith("/v1") else base_url
        ua = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

        def _abs(p: str) -> str:
            p = str(p or "").strip()
            if p.startswith("http"):
                return p
            return root + (p if p.startswith("/") else "/" + p)

        def _extract_url(obj) -> str:
            if not isinstance(obj, dict):
                return ""
            for k in ("content_url", "video_url", "download_url", "url", "result_url"):
                v = obj.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
            for nest in ("result", "output", "video", "generation"):
                sub = obj.get(nest)
                if isinstance(sub, dict):
                    u = _extract_url(sub)
                    if u:
                        return u
            d = obj.get("data")
            if isinstance(d, list) and d and isinstance(d[0], dict):
                return _extract_url(d[0])
            if isinstance(d, dict):
                return _extract_url(d)
            return ""

        def _download_mp4(raw_url: str) -> bytes:
            full_u = _abs(raw_url)
            same_host = full_u.startswith(root)
            hdrs_list = (
                [{"Authorization": f"Bearer {api_key}", "User-Agent": ua, "Accept": "*/*"},
                 {"User-Agent": ua, "Accept": "*/*"}]
                if same_host else
                [{"User-Agent": ua, "Accept": "*/*"},
                 {"Authorization": f"Bearer {api_key}", "User-Agent": ua, "Accept": "*/*"}]
            )
            last_dl_err = None
            for hdrs in hdrs_list:
                try:
                    req2 = urllib.request.Request(full_u, headers=hdrs)
                    with self._urlopen_safe(req2, timeout=300) as r2:
                        ct = (r2.headers.get("Content-Type") or "").lower()
                        buf = bytearray()
                        while True:
                            chunk = r2.read(262144)
                            if not chunk:
                                break
                            buf.extend(chunk)
                        data = bytes(buf)
                    # 若返回的是 JSON 包裹的真实 MP4 下载链接，自动二跳拉取
                    if ("json" in ct or data.lstrip().startswith(b"{")) and len(data) < 200000:
                        try:
                            j2 = json.loads(data.decode("utf-8", "ignore"))
                            u2 = _extract_url(j2)
                            if u2 and _abs(u2) != full_u:
                                return _download_mp4(u2)
                        except Exception:
                            pass
                    if data and len(data) >= 1024 and not data.lstrip().startswith(b"<"):
                        return data
                    last_dl_err = f"返回内容非有效视频（{len(data)}B, ct={ct}）"
                except Exception as exc:
                    last_dl_err = str(exc)
            raise ValueError(f"拉取成品视频失败（{full_u}）：{last_dl_err}")

        # 同步直出场景：提交接口直接返回了视频 URL
        direct_u = _extract_url(res)
        if direct_u and not res.get("status_url") and str(res.get("status") or "").lower() not in ("queued", "pending", "processing", "running", "in_progress"):
            return _download_mp4(direct_u)

        status_url = res.get("status_url")
        if not status_url:
            tid = res.get("id") or res.get("task_id")
            if tid:
                status_url = f"/v1/tasks/{tid}"
            else:
                raise ValueError(f"视频接口未返回任务号：{json.dumps(res, ensure_ascii=False)[:220]}")

        headers = {"Authorization": f"Bearer {api_key}", "User-Agent": ua, "Accept": "application/json"}
        cur = _abs(status_url)
        deadline = time.time() + timeout_s
        last = ""
        consec_err = 0
        last_poll_err = ""
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cur, headers=headers)
                with self._urlopen_safe(req, timeout=30) as r:
                    j = json.loads(self._read_resp_text(r))
                consec_err = 0
            except Exception as exc:
                consec_err += 1
                last_poll_err = str(exc)
                if consec_err >= 8:
                    raise ValueError(f"轮询视频任务连续失败 8 次（{cur}）：{last_poll_err}")
                time.sleep(5)
                continue
            last = str(j.get("status") or "").lower()
            if last in ("completed", "succeeded", "success", "done"):
                dl_url = _extract_url(j)
                if not dl_url:
                    tid = j.get("id") or j.get("task_id") or res.get("id") or ""
                    if tid:
                        dl_url = f"/v1/tasks/{tid}/content"
                    else:
                        raise ValueError(f"视频任务已完成但未返回下载链接：{json.dumps(j, ensure_ascii=False)[:220]}")
                return _download_mp4(dl_url)
            if last in ("failed", "error", "cancelled", "canceled"):
                err = j.get("error") or {}
                msg = err.get("message") if isinstance(err, dict) else str(err)
                tid = j.get("id") or j.get("task_id") or ""
                detail = json.dumps(j, ensure_ascii=False)[:260]
                raise ValueError(f"视频生成失败（任务 {tid or '未知'}）：{msg or '未知原因'}｜原始返回：{detail}")
            # 自适应间隔：前 3 分钟 5s、3~10 分钟 10s、之后 20s（长任务不再每小时轰 720 次）
            _elapsed = time.time() - (deadline - timeout_s)
            time.sleep(5 if _elapsed < 180 else (10 if _elapsed < 600 else 20))
        # 到期但远端没有 failed → 不是失败，交接给后台看护（可能还要跑很久）
        raise VideoPendingError(
            f"视频仍在平台生成（本地轮询已到 {timeout_s}s 上限，远端最后状态 {last or '未知'}），已转后台接管，出片后自动挂载",
            status_url=cur, task_id=str(res.get("id") or res.get("task_id") or ""), last_status=last)

    def _fetch_models_raw(self) -> list:
        """拉 /models 原始对象列表（含 pricing / capabilities），带 1 小时文件缓存。"""
        api = self.state.get("api", {})
        key = (api.get("api_key") or "").strip()
        base = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        if not key or not base:
            return []
        cache = self.studio_dir / "_models_cache.json"
        try:
            if cache.exists() and time.time() - cache.stat().st_mtime < 3600:
                return json.loads(cache.read_text(encoding="utf-8"))
        except Exception:
            pass
        try:
            req = urllib.request.Request(base + "/models", headers=self._relay_headers(key, content_type=""))
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = json.loads(r.read().decode("utf-8")).get("data") or []
            try:
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
            return raw
        except Exception:
            return []

    def _get_balance(self):
        """查模型接口余额（失败返回 None，不抛）。"""
        try:
            api = self.state.get("api", {})
            key = (api.get("api_key") or "").strip()
            base = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
            req = urllib.request.Request(base + "/balance", headers={"Authorization": f"Bearer {key}"})
            with urllib.request.urlopen(req, timeout=10) as r:
                v = (json.loads(r.read().decode("utf-8")).get("balances") or {}).get("total")
            return float(v) if v is not None else None
        except Exception:
            return None

    def _allowed_durations(self, model: str) -> list:
        """读模型声明的时长枚举；无声明返回 []。"""
        try:
            for x in self._fetch_models_raw():
                if str(x.get("id") or "") != model:
                    continue
                params = x.get("parameters") or {}
                vparam = params.get("/v1/videos") or params.get("videos") or params
                fields = (vparam.get("fields") or {}) if isinstance(vparam, dict) else {}
                dur_f = fields.get("duration_seconds") or fields.get("duration") or {}
                if isinstance(dur_f, dict):
                    vals = dur_f.get("values") or dur_f.get("enum") or []
                    if isinstance(vals, list) and vals:
                        return sorted({int(v) for v in vals if str(v).isdigit()})
        except Exception:
            pass
        return []

    def _quote_unit(self, model: str, duration: int = 0, has_ref: bool = False,
                    resolution: str = "720p") -> dict:
        """纯单价计算（不查余额），供 quote_price 与 quote_plan 共用。"""
        price = None
        basis = ""
        mode = ""
        out_type = ""
        for x in self._fetch_models_raw():
            if str(x.get("id") or "") != model:
                continue
            out_type = str(x.get("output_type") or "")
            pr = x.get("pricing") or {}
            mode = str(pr.get("billing_mode") or "")
            prices = pr.get("prices") or {}
            if mode == "video_per_generation":
                price = prices.get("per_generation")
                if price is None:
                    by_res = prices.get("per_generation_by_resolution") or {}
                    price = by_res.get(resolution) or (min(by_res.values()) if by_res else None)
                basis = "按次"
            elif mode == "video_per_second":
                try:
                    secs = float(duration or 0)
                except Exception:
                    secs = 0
                by_res = prices.get("per_second_by_resolution") or {}
                rate = by_res.get(resolution) or prices.get("per_second_default") or 0
                vr = prices.get("video_reference_pricing") or {}
                vres = (vr.get("by_resolution") or {}).get(resolution) or {}
                if secs > 0:
                    if has_ref and vr.get("enabled"):
                        g = vres.get("generation") or vr.get("generation_per_second_default") or rate
                        r = vres.get("reference") or vr.get("reference_per_second_default") or rate
                        minim = vr.get("minimum_reference_seconds") or 4
                        price = secs * g + minim * r
                        basis = f"按秒·含参考图（{secs:g}s×{g:.4f} + {minim}s×{r:.4f}）"
                    else:
                        wr = vres.get("without_reference") or vr.get("without_reference_per_second_default") or rate
                        price = secs * wr
                        basis = f"按秒·无参考图（{secs:g}s×{wr:.4f}）"
                else:
                    price = rate
                    basis = f"每秒单价（未指定时长，按 {resolution} 档）"
            else:
                price = prices.get("per_generation")
                basis = "按次"
            break
        if isinstance(price, (int, float)):
            price = round(float(price), 4)
        return {"model": model, "price": price, "mode": mode,
                "out_type": out_type, "basis": basis}

    def quote_price(self, model: str, duration: int = 0, has_ref: bool = False,
                    resolution: str = "720p") -> dict:
        """查某模型这次的预估费用与当前余额。支持「按次」与「按秒」两种计费方式。"""
        u = self._quote_unit(model, duration, has_ref, resolution)
        return {"model": model, "price": u.get("price"), "currency": "credits",
                "balance": self._get_balance(), "output_type": u.get("out_type"),
                "billing_mode": u.get("mode"), "basis": u.get("basis")}

    def quote_plan(self, opts: dict = None) -> dict:
        """一键全自动出片的成本预估：资产张数 × 生图单价 + 各段时长 × 视频单价 + 余额。

        取数与 5 秒档位吸附规则与 start_autopilot 保持一致，预估与实际对齐。
        """
        opts = opts or {}
        api = self.state.get("api") or {}
        run_assets = bool(opts.get("run_assets", True))
        run_videos = bool(opts.get("run_videos", True))
        run_edit = bool(opts.get("run_edit", True))
        snap = bool(opts.get("snap_dur", True))
        im = (opts.get("image_model") or api.get("model") or "").strip()
        vm = (opts.get("video_model") or api.get("video_model") or "").strip()
        only_assets = set(opts.get("only_asset_codes") or [])
        only_segs = {int(x) for x in (opts.get("only_seg_nos") or [])}

        assets = self.data.get("merged_assets") or []
        segs = self.data.get("segments") or []
        af = self.state.get("asset_files") or {}
        vf = self.state.get("video_files") or {}

        miss_a = [a for a in assets if not af.get(a.get("code"))] if run_assets else []
        if only_assets:
            miss_a = [a for a in miss_a if str(a.get("code") or "") in only_assets]
        miss_v = [s for s in segs if not vf.get(str(s.get("no")))] if run_videos else []
        if only_segs:
            miss_v = [s for s in miss_v if int(s.get("no") or 0) in only_segs]

        img_unit = img_basis = None
        if miss_a and im:
            u = self._quote_unit(im)
            img_unit, img_basis = u.get("price"), u.get("basis")
        img_total = round(float(img_unit) * len(miss_a), 4) if isinstance(img_unit, (int, float)) else None

        allowed = self._allowed_durations(vm) if vm else []
        items = []
        v_total = 0.0
        v_unknown = False
        for s in miss_v:
            shots = s.get("shots") or []
            mx = max([float(x.get("end") or 0) for x in shots] or [0])
            raw_dur = max(5, int(round(mx))) if mx > 0 else 15
            dur = raw_dur
            if snap and allowed and dur not in allowed:
                dur = min(allowed, key=lambda x: abs(x - dur))
            u = self._quote_unit(vm, duration=dur, has_ref=True) if vm else {}
            p = u.get("price")
            if isinstance(p, (int, float)):
                v_total += float(p)
            else:
                v_unknown = True
            items.append({"no": s.get("no"), "raw_dur": raw_dur, "dur": dur,
                          "price": p, "basis": u.get("basis") or ""})

        balance = self._get_balance()
        total = None
        if not v_unknown:
            parts = []
            if img_total is not None:
                parts.append(img_total)
            if items:
                parts.append(round(v_total, 4))
            total = round(sum(parts), 4) if parts else 0.0
        enough = None
        if total is not None and isinstance(balance, (int, float)):
            enough = float(balance) >= float(total)

        return {
            "ok": True,
            "image": {"model": im, "count": len(miss_a), "unit": img_unit,
                      "total": img_total, "basis": img_basis},
            "video": {"model": vm, "count": len(miss_v), "items": items,
                      "total": round(v_total, 4), "unknown": v_unknown,
                      "allowed_durations": allowed},
            "edit": {"run": run_edit, "note": "本地打包与合成，不消耗 credits"},
            "total": total, "balance": balance, "enough": enough,
            "currency": "credits",
        }

    def save_segment_raw(self, seg_no: int, new_text: str) -> dict:
        """把某段投喂原文写回主档 md（只替换该段 ```text 围栏内内容，别处一字不动）。

        定位：`### 段N · 名字` → 下一个 `### 段M` / `## ` 之前 → 其中第一个 ```text 围栏。
        返回 {"changed": bool, "chars": int}
        """
        new_text = (new_text or "").replace("\r\n", "\n").strip()
        if not new_text:
            raise ValueError("内容为空，未写入")
        if not self.md_path.exists():
            raise ValueError("主档文件不存在")
        md = self.md_path.read_text(encoding="utf-8")
        _n = int(seg_no)
        head = re.compile(
            r"^#{2,3}\s*(?:【投喂单元\s*%d(?:/\d+)?[^】]*】|【[^】]*?(?:第\s*%d\s*段|段(?:落)?\s*%d)(?!\d)[^】]*】|(?:第\s*%d\s*段|段(?:落)?\s*%d)(?!\d))[^\n]*\n"
            % (_n, _n, _n, _n, _n),
            re.M,
        )
        m = head.search(md)
        if not m:
            raise ValueError(f"主档里找不到第 {seg_no} 段标题（支持 ## 【投喂单元 {seg_no}/N】 / ### 段{seg_no} / ### 第{seg_no}段），无法定位")
        start = m.end()
        nxt = re.search(r"^(?:#{2,3}\s*(?:【投喂单元\s*\d+|第\s*\d+\s*段|段(?:落)?\s*\d+)|##\s)", md[start:], re.M)
        end = start + (nxt.start() if nxt else len(md) - start)
        block = md[start:end]
        fence = re.search(r"```(?:text|markdown|md)?\n(.*?)```", block, re.S)
        if fence:
            old = fence.group(1)
            if old.strip() == new_text:
                return {"changed": False, "chars": len(new_text)}
            new_block = block[:fence.start(1)] + new_text + "\n" + block[fence.end(1):]
        else:
            if block.strip() == new_text:
                return {"changed": False, "chars": len(new_text)}
            new_block = new_text + "\n\n"
        bak = self.md_path.with_name(self.md_path.name + ".bak")
        try:
            shutil.copy2(self.md_path, bak)
        except Exception:
            pass
        _tmp_md = self.md_path.with_name(self.md_path.name + ".tmp")
        _tmp_md.write_text(md[:start] + new_block + md[end:], encoding="utf-8")
        os.replace(_tmp_md, self.md_path)
        for s in self.data.get("segments", []):
            if s.get("no") == int(seg_no):
                s["raw"] = new_text
                # 写回后按新主档重解析该段派生字段（shots/fields/name），
                # 否则前端 renderFeed 用旧的 s.shots 渲染、左下角投喂单元看不到更新
                try:
                    _d = bbl.parse_md(self.md_path.read_text(encoding="utf-8"))
                    for _ns in _d.get("segments", []):
                        if _ns.get("no") == int(seg_no):
                            s["shots"] = _ns.get("shots", [])
                            s["fields"] = _ns.get("fields", {})
                            s["name"] = _ns.get("name", s.get("name", ""))
                            break
                except Exception:
                    pass
        return {"changed": True, "chars": len(new_text)}

    @staticmethod
    def _build_multipart(field_name: str, filename: str, data: bytes, content_type: str) -> tuple:
        boundary = f"----ManjuLaoliBoundary{uuid.uuid4().hex}"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8") + data + f"\r\n--{boundary}--\r\n".encode("utf-8")
        return body, f"multipart/form-data; boundary={boundary}"

    def get_autopilot_status(self) -> dict:
        with self._state_lock:
            return dict(self.state.get("autopilot") or {"status": "idle", "phase": "", "pct": 0, "current": "", "logs": []})

    def stop_autopilot(self) -> dict:
        self._autopilot_stop.set()
        with self._state_lock:
            ap = self.state.setdefault("autopilot", {})
            if ap.get("status") == "running":
                ap["current"] = "正在安全中止（当前单步完成后停止，已完成产物全部保留）…"
                ap.setdefault("logs", []).append(f"[{datetime.now().strftime('%H:%M:%S')}] 收到中止指令，正在安全收尾…")
                self.save_state()
        return {"ok": True}

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        """判断是否为可重试的瞬时故障（429/5xx/超时/连接抖动/远程任务失败）；400/422/401/403 参数鉴权错不重试。"""
        msg = str(exc or "").lower()
        hard_tokens = ("http 400", "http 401", "http 403", "http 422", "bad request", "unauthorized", "api key", "invalid_request", "不支持画幅")
        if any(t in msg for t in hard_tokens):
            return False
        retry_tokens = ("429", "500", "502", "503", "504", "timeout", "timed out", "reset by peer", "eof", "ssl", "temporarily", "远程任务失败", "轮询超时", "connection", "broken pipe", "rate limit")
        return any(t in msg for t in retry_tokens)

    @staticmethod
    def _prioritize_refs(ref_codes: list, max_refs: int) -> tuple:
        """按 尾帧(TAIL) > 人物(CHR) > 场景(SCN) > 道具(PRP) > 群像(GRP) > 其它 优先级裁剪超限参考图。"""
        if max_refs <= 0 or len(ref_codes) <= max_refs:
            return list(ref_codes), []
        def _rank(c: str) -> int:
            u = str(c or "").upper()
            if u.startswith("TAIL"): return 0
            if u.startswith("CHR") or u.startswith("CHAR"): return 1
            if u.startswith("SCN") or u.startswith("SCENE"): return 2
            if u.startswith("PRP") or u.startswith("PROP"): return 3
            if u.startswith("GRP"): return 4
            return 5
        indexed = list(enumerate(ref_codes))
        keep_idx = {i for i, _ in sorted(indexed, key=lambda x: (_rank(x[1]), x[0]))[:max_refs]}
        kept = [c for i, c in indexed if i in keep_idx]
        dropped = [c for i, c in indexed if i not in keep_idx]
        return kept, dropped

    def _extract_tail_frame_png(self, seg_no: int) -> bytes:
        """用本机 ffmpeg 截取第 seg_no 段视频的末帧 PNG 字节（用于 D 锁尾帧自动接力）。"""
        if not shutil.which("ffmpeg"):
            return b""
        rec = (self.state.get("video_files") or {}).get(str(seg_no))
        fn = (rec.get("file") or "") if isinstance(rec, dict) else str(rec or "")
        if not fn:
            return b""
        fp = _ensure_under(self.videos_dir, self.videos_dir / fn)
        if not fp.exists():
            return b""
        try:
            proc = subprocess.run(
                ["ffmpeg", "-y", "-sseof", "-0.15", "-i", str(fp), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                capture_output=True, timeout=25,
            )
            if proc.returncode == 0 and proc.stdout and len(proc.stdout) > 100:
                return proc.stdout
        except Exception:
            pass
        return b""

    def start_autopilot(self, opts: dict = None) -> dict:
        """V9.3.0 一键全自动出片：依赖波次并发补图 → 可选人工确认暂停 → 预检护航/尾帧接力并发生视频 → 自动检测失败项复检重申 → 自动剪辑合成。"""
        opts = opts or {}
        with self._state_lock:
            cur = self.state.get("autopilot") or {}
            if cur.get("status") == "running":
                raise ValueError("全自动出片正在运行中，请先等待完成或点击中止")

        api = self.state.get("api") or {}
        if not (api.get("api_key") or "").strip() or not (api.get("base_url") or "").strip():
            raise ValueError("请先配置图/视频模型接口的 API Key")

        run_assets = bool(opts.get("run_assets", True))
        run_videos = bool(opts.get("run_videos", True))
        run_edit = bool(opts.get("run_edit", True))
        snap_dur = bool(opts.get("snap_dur", True))
        skip_on_err = bool(opts.get("skip_on_err", True))
        burn_sub = bool(opts.get("burn_sub", False))
        auto_retry_failed = bool(opts.get("auto_retry_failed", True))
        pause_after_assets = bool(opts.get("pause_after_assets", False))
        auto_tail_handoff = bool(opts.get("auto_tail_handoff", False))
        # 0 = 自动（按平台能力，见 _run_batch）；>0 = 用户指定路数，均不设代码硬上限
        concurrency = max(0, int(opts.get("concurrency") or 0))
        only_asset_codes = set(opts.get("only_asset_codes") or [])
        only_seg_nos = {int(x) for x in (opts.get("only_seg_nos") or [])}
        video_model = (opts.get("video_model") or api.get("video_model") or "").strip()
        if run_videos and not video_model:
            raise ValueError("请先选择一个默认视频模型（如 Seedance 2.5 特价版 / Seedance-2.5-Flash）")

        # 成本护栏：余额不足直接拒，不进入流水线，避免逐段连续失败
        if opts.get("check_budget", True):
            _plan = self.quote_plan(opts)
            _total, _bal = _plan.get("total"), _plan.get("balance")
            if _plan.get("enough") is False and isinstance(_total, (int, float)):
                raise ValueError(
                    f"余额不足：本次预计需 {_total:.2f} credits，当前仅 {float(_bal):.2f}。"
                    f"请先充值，或在弹窗里取消勾选部分阶段 / 减少待生成段数后再试。"
                )

        saved_opts = {
            "run_assets": run_assets,
            "run_videos": run_videos,
            "run_edit": run_edit,
            "snap_dur": snap_dur,
            "skip_on_err": skip_on_err,
            "burn_sub": burn_sub,
            "auto_retry_failed": auto_retry_failed,
            "pause_after_assets": False,
            "auto_tail_handoff": auto_tail_handoff,
            "concurrency": concurrency,
            "concurrency_mode": "auto" if concurrency <= 0 else "manual",
            "video_model": video_model,
        }

        self._autopilot_stop.clear()
        ap_state = {
            "status": "running",
            "phase": "准备中",
            "pct": 2,
            "current": "正在计算资产与分段任务队列…",
            "logs": [f"[{datetime.now().strftime('%H:%M:%S')}] ⚡ 启动一键全自动出片流水线（并发={'自动·按平台能力' if concurrency <= 0 else str(concurrency) + ' 路'} · 失败自动复检={'开' if auto_retry_failed else '关'}）"],
            "output_mp4": "",
            "output_jianying": "",
            "failed_assets": [],
            "failed_segs": [],
            "last_opts": saved_opts,
            "started_at": int(time.time()),
            "finished_at": 0,
        }
        with self._state_lock:
            self.state["autopilot"] = ap_state
            self.save_state()

        def _log(msg: str, phase: str = None, pct: int = None, current: str = None):
            with self._state_lock:
                ap = self.state.setdefault("autopilot", ap_state)
                ap.setdefault("logs", []).append(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
                if len(ap["logs"]) > 120:
                    del ap["logs"][:-120]
                if phase is not None:
                    ap["phase"] = phase
                if pct is not None:
                    ap["pct"] = max(0, min(100, int(pct)))
                if current is not None:
                    ap["current"] = current
                self.save_state()

        def _set_failed(fa: list, fs: list):
            with self._state_lock:
                ap = self.state.setdefault("autopilot", ap_state)
                ap["failed_assets"] = list(fa)
                ap["failed_segs"] = list(fs)
                self.save_state()

        def _run_one_asset(a: dict, attempt_label: str = "") -> tuple:
            if self._autopilot_stop.is_set():
                raise InterruptedError("用户主动中止")
            code = a.get("code", "")
            pr = (self.state.get("asset_prompts_override") or {}).get(code) or a.get("prompt") or a.get("name") or code
            deps = a.get("deps") or []
            _log(f"正在生成资产 {code}{attempt_label}…", current=f"生图 {code} · {a.get('name','')}{attempt_label}")
            last_exc = None
            for tries in range(2):
                if self._autopilot_stop.is_set():
                    raise InterruptedError("用户主动中止")
                try:
                    fn = self.call_image_api(code, pr, deps)
                    _log(f"✅ 资产 {code} 已自动生成并挂载（{fn}）")
                    return True, ""
                except Exception as exc:
                    last_exc = exc
                    if tries == 0 and self._is_transient_error(exc):
                        _log(f"⚠️ 资产 {code} 遇到网络/限流波动（{exc}），4 秒后自动重试一次…")
                        time.sleep(4)
                        continue
                    break
            err_msg = str(last_exc or "未知错误")
            _log(f"❌ 资产 {code} 生成失败：{err_msg}")
            return False, err_msg

        def _run_one_seg(s: dict, ratio: str, attempt_label: str = "") -> tuple:
            if self._autopilot_stop.is_set():
                raise InterruptedError("用户主动中止")
            seg_no = int(s.get("no", 1))
            shots = s.get("shots") or []
            max_end = max([float(sh.get("end") or 0) for sh in shots] or [0])
            dur = max(5, int(round(max_end))) if max_end > 0 else 15
            try:
                ref_codes, _ = self._collect_seg_files(seg_no)
            except Exception:
                ref_codes = []
            dis = set((self.state.get("seg_ref_disabled") or {}).get(str(seg_no)) or [])
            active_refs = [c for c in ref_codes if c not in dis and (self.state.get("asset_files") or {}).get(c)]
            pf = self.preflight_video(seg_no, video_model, dur, ratio, ref_codes=active_refs)
            if snap_dur:
                allowed = pf.get("allowed_durations") or [5, 10, 15, 20, 25, 30, 35, 40, 45]
                if dur not in allowed and allowed:
                    dur = min(allowed, key=lambda x: abs(x - dur))
            allowed_ratios = pf.get("allowed_ratios") or []
            if allowed_ratios and ratio and ratio not in allowed_ratios:
                err_msg = f"模型 {video_model} 不支持画幅 {ratio}（仅支持 {'/'.join(allowed_ratios)}）"
                _log(f"❌ 第 {seg_no} 段预检拦截：{err_msg}")
                return False, err_msg
            max_refs = int(pf.get("max_refs") or 30)
            if len(active_refs) > max_refs:
                active_refs, dropped = self._prioritize_refs(active_refs, max_refs)
                _log(f"ℹ️ 第 {seg_no} 段参考图超出模型上限 {max_refs} 张，已按优先级保留 {len(active_refs)} 张（自动裁剪：{', '.join(dropped)}）")
            _log(f"正在生成第 {seg_no} 段{attempt_label}（{dur}s · 绑定 {len(active_refs)} 张参考图）…",
                 current=f"生视频 第{seg_no}段（{dur}s · {video_model}）{attempt_label}")
            last_exc = None
            for tries in range(2):
                if self._autopilot_stop.is_set():
                    raise InterruptedError("用户主动中止")
                try:
                    vfn = self.call_video_api(seg_no, s.get("raw") or "", model=video_model, duration=dur, ratio=ratio, ref_codes=active_refs)
                    _log(f"✅ 第 {seg_no} 段视频已自动拉回并挂载（{vfn}）")
                    return True, ""
                except VideoPendingError:
                    _log(f"⏳ 第 {seg_no} 段仍在平台生成（已转后台看护，出片后自动挂载，不算失败）")
                    return "pending", ""
                except Exception as exc:
                    last_exc = exc
                    if tries == 0 and self._is_transient_error(exc):
                        _log(f"⚠️ 第 {seg_no} 段遇到网络/限流波动（{exc}），5 秒后自动重试一次…")
                        time.sleep(5)
                        continue
                    break
            err_msg = str(last_exc or "未知错误")
            _log(f"❌ 第 {seg_no} 段生视频失败：{err_msg}")
            return False, err_msg

        def _worker():
            failed_assets = []
            failed_segs = []
            pending_segs = []
            try:
                assets = self.data.get("merged_assets") or []
                segs = self.data.get("segments") or []
                af = self.state.get("asset_files") or {}
                vf = self.state.get("video_files") or {}
                if only_asset_codes:
                    miss_assets = [a for a in assets if a.get("code") in only_asset_codes and not af.get(a.get("code"))] if run_assets else []
                else:
                    miss_assets = [a for a in assets if not af.get(a.get("code"))] if run_assets else []
                if only_seg_nos:
                    miss_segs = [s for s in segs if int(s.get("no", 0)) in only_seg_nos and not vf.get(str(s.get("no")))] if run_videos else []
                else:
                    miss_segs = [s for s in segs if not vf.get(str(s.get("no")))] if run_videos else []
                total_steps = max(1, len(miss_assets) + len(miss_segs) + (1 if run_edit else 0))
                done_steps = 0
                step_lock = threading.Lock()

                def _run_batch(items, runner, on_result):
                    """按平台能力执行一批任务。

                    自动档（concurrency<=0）先单跑 1 个探路：
                      · 探路成功 → 剩余全量放开（并发 = 剩余任务数，不设上限）
                      · 探路命中限流 → 降为 2 路试探
                      · 其他错误 → 4 路
                    手动档：并发 = min(指定值, 任务数)，不再有 3 的硬顶。
                    """
                    if not items:
                        return
                    n = len(items)

                    def _par(batch, workers):
                        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                            futs = {ex.submit(runner, it): it for it in batch}
                            for fut in concurrent.futures.as_completed(futs):
                                it = futs[fut]
                                ok2, err2 = fut.result()
                                on_result(it, ok2, err2)

                    if concurrency > 0:
                        eff = max(1, min(concurrency, n))
                        if eff <= 1:
                            for it in items:
                                ok2, err2 = runner(it)
                                on_result(it, ok2, err2)
                        else:
                            _par(items, eff)
                        return

                    # —— 自动档：先探路 ——
                    first = items[0]
                    ok1, err1 = runner(first)
                    on_result(first, ok1, err1)
                    rest = items[1:]
                    if not rest:
                        return
                    if ok1:
                        eff = len(rest)
                        _log(f"🔎 平台探路通过，自动放开并发到 {eff} 路（按任务数全开，不做人为限制）")
                    else:
                        low = str(err1 or "").lower()
                        if any(t in low for t in ("429", "rate limit", "too many", "频繁", "限流", "quota")):
                            eff = 2
                            _log(f"⚠️ 探路命中平台限流，自动降为 {eff} 路试探…")
                        else:
                            eff = 4
                            _log(f"⚠️ 探路未成功（{str(err1)[:60]}），保守放开 {eff} 路…")
                    eff = max(1, min(eff, len(rest)))
                    if eff <= 1:
                        for it in rest:
                            ok2, err2 = runner(it)
                            on_result(it, ok2, err2)
                    else:
                        _par(rest, eff)

                if miss_assets:
                    _cmode = "自动·按平台能力" if concurrency <= 0 else f"{concurrency} 路"
                    _log(f"阶段 1/3：开始自动生成 {len(miss_assets)} 张缺失资产图（并发 {_cmode}）", phase="阶段 1/3 · 自动生图", pct=5)

                    def _asset_done(a, ok, err):
                        nonlocal done_steps
                        with step_lock:
                            if not ok:
                                failed_assets.append({"code": a.get("code", ""), "name": a.get("name", ""), "error": err})
                                _set_failed(failed_assets, failed_segs)
                            done_steps += 1
                            _log(f"进度更新：{done_steps}/{total_steps}", pct=int(done_steps * 92 / total_steps))
                        if not ok and not skip_on_err:
                            raise RuntimeError(f"资产 {a.get('code','')} 生成失败：{err}")

                    wave0 = [a for a in miss_assets if not (a.get("deps") or [])]
                    wave1 = [a for a in miss_assets if (a.get("deps") or [])]
                    for wave in (wave0, wave1):
                        if not wave:
                            continue
                        _run_batch(wave, _run_one_asset, _asset_done)

                    if failed_assets and auto_retry_failed and not self._autopilot_stop.is_set():
                        _log(f"🔁 检测到 {len(failed_assets)} 张资产图生成失败，自动重新申请 1 次…", phase="阶段 1/3 · 失败复检补跑")
                        still_fail = []
                        by_code = {a.get("code"): a for a in assets}
                        for item in failed_assets:
                            a = by_code.get(item["code"])
                            if not a:
                                continue
                            ok, err = _run_one_asset(a, attempt_label="（失败复检重申）")
                            if not ok:
                                still_fail.append({"code": item["code"], "name": item["name"], "error": err})
                        failed_assets = still_fail
                        _set_failed(failed_assets, failed_segs)
                        if not failed_assets:
                            _log("✅ 失败资产图复检补跑全部成功！")
                        else:
                            _log(f"⚠️ 仍有 {len(failed_assets)} 张资产图失败，可在弹窗点「重新申请失败项」再次补跑")
                elif run_assets:
                    _log("阶段 1/3：所有资产图已就绪，自动跳过生图", phase="阶段 1/3 · 资产已齐")

                if pause_after_assets and run_videos and miss_segs:
                    with self._state_lock:
                        ap = self.state["autopilot"]
                        ap["status"] = "paused_assets"
                        ap["phase"] = "待确认资产"
                        ap["current"] = "👀 资产图已全部处理完成！请先看一眼人物/场景图无误后，点下方「继续生视频」"
                        self.save_state()
                    _log("⏸️ 已按设置暂停：请确认资产图无误后点击「资产已确认，继续生视频」")
                    return

                if miss_segs:
                    ratio = self.data.get("aspect") or "16:9"
                    use_seq = auto_tail_handoff or len(miss_segs) == 1
                    mode_txt = ("顺序尾帧接力" if auto_tail_handoff
                                else ("自动·按平台能力" if concurrency <= 0 else f"并发 {concurrency} 路"))
                    _log(f"阶段 2/3：开始自动生成 {len(miss_segs)} 段视频（模型：{video_model} · {mode_txt}）", phase="阶段 2/3 · 自动生视频")
                    if use_seq:
                        for idx, s in enumerate(miss_segs):
                            ok, err = _run_one_seg(s, ratio)
                            seg_no = int(s.get("no", idx + 1))
                            if ok and auto_tail_handoff and idx + 1 < len(miss_segs):
                                next_no = int(miss_segs[idx + 1].get("no", seg_no + 1))
                                if next_no == seg_no + 1:
                                    raw_png = self._extract_tail_frame_png(seg_no)
                                    if raw_png:
                                        res_tf = self.set_next_first_frame(seg_no, next_no, raw_png)
                                        _log(f"🔗 已自动截取第 {seg_no} 段末帧并绑定为第 {next_no} 段首帧参考（{res_tf.get('code')}）")
                            if ok == "pending":
                                pending_segs.append(seg_no)
                            elif not ok:
                                failed_segs.append({"seg_no": seg_no, "error": err})
                                _set_failed(failed_assets, failed_segs)
                                if not skip_on_err:
                                    raise RuntimeError(f"第 {seg_no} 段生视频失败：{err}")
                            done_steps += 1
                            _log(f"进度更新：{done_steps}/{total_steps}", pct=int(done_steps * 92 / total_steps))
                    else:
                        def _seg_done(s, ok, err):
                            nonlocal done_steps
                            seg_no = int(s.get("no", 1))
                            with step_lock:
                                if ok == "pending":
                                    pending_segs.append(seg_no)
                                elif not ok:
                                    failed_segs.append({"seg_no": seg_no, "error": err})
                                    _set_failed(failed_assets, failed_segs)
                                done_steps += 1
                                _log(f"进度更新：{done_steps}/{total_steps}", pct=int(done_steps * 92 / total_steps))
                            if ok is False and not skip_on_err:
                                raise RuntimeError(f"第 {seg_no} 段生视频失败：{err}")

                        _run_batch(miss_segs, lambda x: _run_one_seg(x, ratio), _seg_done)

                    if failed_segs and auto_retry_failed and not self._autopilot_stop.is_set():
                        _log(f"🔁 检测到 {len(failed_segs)} 段视频生成失败，自动重新申请 1 次…", phase="阶段 2/3 · 失败复检补跑")
                        still_fail_v = []
                        by_no = {int(s.get("no", 0)): s for s in segs}
                        for item in sorted(failed_segs, key=lambda x: x["seg_no"]):
                            s = by_no.get(item["seg_no"])
                            if not s:
                                continue
                            ok, err = _run_one_seg(s, ratio, attempt_label="（失败复检重申）")
                            if not ok:
                                still_fail_v.append({"seg_no": item["seg_no"], "error": err})
                        failed_segs = still_fail_v
                        _set_failed(failed_assets, failed_segs)
                        if not failed_segs:
                            _log("✅ 失败视频段复检补跑全部成功！")
                        else:
                            _log(f"⚠️ 仍有 {len(failed_segs)} 段视频失败，可随时点击「重新申请失败项」单独补跑")
                elif run_videos:
                    _log("阶段 2/3：全段视频已导入，自动跳过生视频", phase="阶段 2/3 · 视频已齐")

                if run_edit:
                    if self._autopilot_stop.is_set():
                        raise InterruptedError("用户主动中止")
                    _log("阶段 3/3：开始自动打包剪映草稿与合成粗剪成片…", phase="阶段 3/3 · 自动剪辑出片", current="正在合成成品与剪映草稿…")
                    clips_info = self._active_clips_with_paths()
                    if clips_info:
                        try:
                            jy = self.export_jianying_draft(target_root=None)
                            with self._state_lock:
                                self.state["autopilot"]["output_jianying"] = jy.get("zip_name") or ""
                                self.save_state()
                            _log(f"✅ 剪映草稿已自动打包：{jy.get('zip_name')}")
                        except Exception as exc:
                            _log(f"⚠️ 剪映草稿打包跳过：{exc}")
                        if shutil.which("ffmpeg"):
                            try:
                                srt_path = _ensure_under(self.exports_dir, self.exports_dir / "_render.srt")
                                srt_path.write_text(build_srt(self.state.get("subtitles", []), clips_info), encoding="utf-8")
                                out_mp4 = _ensure_under(self.exports_dir, self.exports_dir / f"{self.md_path.stem}_粗剪成片.mp4")
                                cmd = build_ffmpeg_render_cmd(clips_info, out_mp4, srt_path, burn_sub=burn_sub)
                                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                                if proc.returncode == 0 and out_mp4.exists():
                                    with self._state_lock:
                                        self.state["autopilot"]["output_mp4"] = out_mp4.name
                                        self.save_state()
                                    _log(f"✅ 整集粗剪成片已自动合成：{out_mp4.name}")
                                else:
                                    _log(f"⚠️ ffmpeg 合成未成功：{(proc.stderr or '')[-160:]}")
                            except Exception as exc:
                                _log(f"⚠️ 粗剪 MP4 合成跳过：{exc}")
                        else:
                            _log("ℹ️ 本机未检测到 ffmpeg，已自动生成剪映草稿 ZIP（导入剪映即可直接出片）")
                    else:
                        _log("⚠️ 当前尚无可用成片 MP4，跳过自动剪辑合成")

                fail_total = len(failed_assets) + len(failed_segs)
                with self._state_lock:
                    ap = self.state["autopilot"]
                    ap["pending_segs"] = sorted(set(pending_segs))
                    if pending_segs and not fail_total:
                        ap["status"] = "pending"
                        ap["phase"] = f"排队中（{len(pending_segs)} 段视频远端生成中）"
                        ap["pct"] = min(95, max(80, int(ap.get("pct") or 85)))
                        ap["current"] = f"⏳ 尚有 {len(pending_segs)} 段视频在平台排队（段 {','.join(str(x) for x in sorted(set(pending_segs)))}），后台看护拉回后自动挂载"
                    else:
                        ap["status"] = "done"
                        ap["phase"] = "完成（有失败项待补跑）" if fail_total else "全部完成"
                        ap["pct"] = 100
                        ap["current"] = (
                            f"⚠️ 流水线结束，尚有 {len(failed_assets)} 张图 / {len(failed_segs)} 段视频失败，点下方「重新申请失败项」一键补跑"
                            if fail_total else "🎉 一键全自动出片已完成！"
                        )
                        ap["finished_at"] = int(time.time())
                    self.save_state()
                _log("🎉 一键全自动出片流水线执行结束！" if not fail_total else f"⚠️ 执行结束，剩余 {fail_total} 项失败待重新申请")
            except InterruptedError:
                with self._state_lock:
                    ap = self.state["autopilot"]
                    ap["status"] = "stopped"
                    ap["phase"] = "已安全中止"
                    ap["current"] = "已中止，前面完成的资产与视频均已自动保留"
                    ap["finished_at"] = int(time.time())
                    self.save_state()
            except Exception as exc:
                with self._state_lock:
                    ap = self.state["autopilot"]
                    ap["status"] = "failed"
                    ap["phase"] = "执行中断"
                    ap["current"] = f"出错停止：{exc}"
                    ap["finished_at"] = int(time.time())
                    self.save_state()

        self._job_pool.submit(_worker)
        return {"ok": True, "autopilot": self.get_autopilot_status()}

    def resume_autopilot(self) -> dict:
        """从「资产待确认暂停」态直接恢复执行阶段 2（生视频）与阶段 3（剪辑出片）。"""
        with self._state_lock:
            ap = self.state.get("autopilot") or {}
            if ap.get("status") == "running":
                raise ValueError("全自动出片正在运行中")
            opts = dict(ap.get("last_opts") or {})
        opts["run_assets"] = False
        opts["pause_after_assets"] = False
        opts["run_videos"] = True
        return self.start_autopilot(opts)

    def retry_failed_autopilot(self) -> dict:
        """自动检测并仅重新申请上一轮失败的资产图与视频段，成功后自动刷新粗剪与剪映草稿。"""
        with self._state_lock:
            ap = self.state.get("autopilot") or {}
            if ap.get("status") == "running":
                raise ValueError("全自动出片正在运行中")
            fa = [x.get("code") for x in (ap.get("failed_assets") or []) if x.get("code")]
            fs = [int(x.get("seg_no")) for x in (ap.get("failed_segs") or []) if x.get("seg_no")]
            opts = dict(ap.get("last_opts") or {})
        if not fa and not fs:
            af = self.state.get("asset_files") or {}
            vf = self.state.get("video_files") or {}
            fa = [a.get("code") for a in (self.data.get("merged_assets") or []) if not af.get(a.get("code"))]
            fs = [int(s.get("no", 0)) for s in (self.data.get("segments") or []) if not vf.get(str(s.get("no")))]
        if not fa and not fs:
            raise ValueError("当前没有失败或缺失的资产图/视频段，全部已就绪！")
        opts["run_assets"] = bool(fa)
        opts["run_videos"] = bool(fs)
        opts["only_asset_codes"] = fa
        opts["only_seg_nos"] = fs
        opts["pause_after_assets"] = False
        opts["run_edit"] = True
        return self.start_autopilot(opts)

    def submit_background_job(self, kind: str, target: str, label: str, model: str, worker_fn) -> dict:
        """创建持久化后台任务（页面刷新不丢任务，跑完自动挂载到资产/视频卡片）。"""
        job = {
            "id": uuid.uuid4().hex[:10],
            "kind": kind,
            "target": target,
            "label": label,
            "model": model,
            "status": "running",
            "started_at": int(time.time()),
            "finished_at": 0,
            "result_file": "",
            "error": "",
        }
        with self._state_lock:
            jobs = self.state.setdefault("jobs", [])
            jobs.insert(0, job)
            del jobs[40:]
            self.save_state()

        def _run():
            try:
                res_file = worker_fn(job) if getattr(worker_fn, "_wants_job", False) else worker_fn()
                with self._state_lock:
                    job["status"] = "done"
                    job["result_file"] = str(res_file or "")
            except VideoPendingError as pend:
                # 远端还在生成 → 任务保持 running，由后台看护接手，出片后自动挂载
                with self._state_lock:
                    job["status"] = "running"
                    job["phase"] = "平台仍在生成 · 后台接管中"
                    job["remote_status_url"] = str(pend.status_url or job.get("remote_status_url") or "")
                    job["remote_task_id"] = str(pend.task_id or job.get("remote_task_id") or "")
                    self.save_state()
                return
            except Exception as exc:
                with self._state_lock:
                    job["status"] = "failed"
                    job["error"] = str(exc)
            finally:
                with self._state_lock:
                    job["finished_at"] = int(time.time())
                    self.save_state()

        self._job_pool.submit(_run)
        return job

    def select_video_version(self, seg_no: int, fname: str) -> str:
        """切换某段的当前定稿 MP4 版本并同步更新剪辑时长。"""
        safe = _safe_filename(fname)
        dest = _ensure_under(self.videos_dir, self.videos_dir / safe)
        if not dest.exists():
            raise ValueError(f"视频版本文件不存在：{safe}")
        self.state["video_files"][str(seg_no)] = safe
        meta = probe_video_meta(dest)
        for c in self.state.get("clips", []):
            if int(c.get("seg", 0)) == int(seg_no):
                if meta["duration"]:
                    c["duration"] = meta["duration"]
                c["width"] = meta["width"]
                c["height"] = meta["height"]
        self.save_state()
        return safe

    def set_next_first_frame(self, from_seg: int, to_seg: int, raw_png: bytes) -> dict:
        """截取第 from_seg 段尾帧并自动挂载为第 to_seg 段的首帧参考图（TAIL-N）。"""
        code = f"TAIL-{from_seg}"
        fname = _safe_filename(f"tail_seg{from_seg}_to_seg{to_seg}_{uuid.uuid4().hex[:6]}.png")
        dest = _ensure_under(self.assets_dir, self.assets_dir / fname)
        dest.write_bytes(raw_png)
        self.state.setdefault("asset_files", {})[code] = {"file": fname, "status": "locked", "history": [fname]}
        self.state.setdefault("seg_tail_frames", {})[str(to_seg)] = code
        self.save_state()
        return {"code": code, "file": fname}

    def clear_next_first_frame(self, to_seg: int) -> bool:
        """一键取消已挂载到第 to_seg 段的上段尾帧参考图。"""
        stf = self.state.setdefault("seg_tail_frames", {})
        if str(to_seg) in stf:
            del stf[str(to_seg)]
            self.save_state()
            return True
        return False

    def _build_edits_multipart(self, fields: dict, files: list, field_name: str = "image") -> tuple:
        """构建 /v1/images/edits 的 multipart 请求体（文本字段 + image 文件直传）。"""
        boundary = f"----ManjuLaoliEdit{uuid.uuid4().hex}"
        chunks = []
        for k, v in fields.items():
            if v is None or v == "":
                continue
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n".encode("utf-8")
            )
        for idx, item in enumerate(files, 1):
            raw = item.read_bytes() if hasattr(item, "read_bytes") else (
                item[1] if isinstance(item, (tuple, list)) and len(item) > 1 else b"")
            if not raw or len(raw) > 20 * 1024 * 1024:
                continue
            if raw[:8] == b"\x89PNG\r\n\x1a\n":
                mt, ext = "image/png", ".png"
            elif raw[:3] == b"\xff\xd8\xff":
                mt, ext = "image/jpeg", ".jpg"
            else:
                mt, ext = "image/png", ".png"
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="ref_{idx}{ext}"\r\n'
                f"Content-Type: {mt}\r\n\r\n".encode("utf-8")
                + raw + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def _get_image_model_max_refs(self, model: str, default: int = 4) -> int:
        """读取生图模型声明的参考图张数上限（capabilities.image.max_count / input_images.max_count）。"""
        try:
            for x in self._fetch_models_raw():
                if str(x.get("id") or "") != model:
                    continue
                cap = ((x.get("capabilities") or {}).get("image") or {})
                if isinstance(cap.get("max_count"), int) and cap["max_count"] > 0:
                    return cap["max_count"]
                params = x.get("parameters") or {}
                ip = (params.get("/v1/images/generations") or params.get("images") or {})
                f = (ip.get("fields") or {}) if isinstance(ip, dict) else {}
                for key in ("input_image_files", "input_images", "image"):
                    v = (f.get(key) or {})
                    if isinstance(v.get("max_count"), int) and v["max_count"] > 0:
                        return v["max_count"]
                break
        except Exception:
            pass
        return default

    def _model_supports_endpoint(self, model: str, endpoint: str) -> bool:
        """读模型声明的 endpoints；若明确不支持该端点则返回 False，避免拿生图模型去撞 /chat/completions 的 404。无声明时保守返回 True。"""
        try:
            for x in self._fetch_models_raw():
                if str(x.get("id") or "") != model:
                    continue
                eps = x.get("endpoints") or []
                if not eps:
                    return True
                ep = endpoint.lstrip("/")
                return any(str(e).lstrip("/").endswith(ep) for e in eps)
        except Exception:
            pass
        return True

    def _images_edits_bytes(self, prompt: str, files: list) -> bytes:
        """走 /v1/images/edits 直传参考图并返回图片字节。
        该站 /images/generations 的 input_images 只收私有上传的 file_id，JSON 塞 data URL 会被 400 拒绝。"""
        api = self.state.get("api", {})
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        model = (api.get("model") or "").strip()
        if not api_key or not base_url:
            raise ValueError("请先配置模型接口地址与 API Key")
        fields = {"model": model, "prompt": prompt, "n": 1,
                  "size": api.get("size", "auto"), "response_format": "b64_json"}
        body, ctype = self._build_edits_multipart(fields, files)
        req = urllib.request.Request(
            f"{base_url}/images/edits", data=body,
            headers={"Content-Type": ctype, "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with self._urlopen_safe(req, timeout=180) as resp:
            res = json.loads(self._read_resp_text(resp))
        res = self._resolve_async_task(res, api_key, base_url)
        item = (res.get("data") or [{}])[0]
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            with self._urlopen_safe(urllib.request.Request(item["url"]), timeout=60) as r2:
                return r2.read()
        raise ValueError("images/edits 未返回图片数据")

    @staticmethod
    def _build_video_multipart(fields: dict, image_files: list, max_images: int = 30, audio_files: list = None) -> tuple:
        """构建 /v1/videos multipart/form-data 请求体（文本字段 + input_image_files[] 二进制图片直传，张数按模型声明上限、默认最多 30 张、单张 ≤20MB）。"""
        boundary = f"----ManjuLaoliVideo{uuid.uuid4().hex}"
        chunks = []
        for k, v in fields.items():
            if v is None or v == "":
                continue
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n".encode("utf-8")
            )
        for idx, fp in enumerate(image_files[:max_images], 1):
            raw = fp.read_bytes()
            if not raw or len(raw) > 20 * 1024 * 1024:
                continue
            # 按真实文件头魔数识别 MIME，并用纯 ASCII 文件名避免中文文件名触发网关解析失败
            if raw[:8] == b"\x89PNG\r\n\x1a\n":
                mt, ext = "image/png", ".png"
            elif raw[:3] == b"\xff\xd8\xff":
                mt, ext = "image/jpeg", ".jpg"
            elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
                mt, ext = "image/webp", ".webp"
            else:
                mt = mimetypes.guess_type(str(fp))[0] or "image/png"
                if mt not in ("image/jpeg", "image/png", "image/webp"):
                    mt = "image/png"
                ext = ".jpg" if mt == "image/jpeg" else (".webp" if mt == "image/webp" else ".png")
            safe_fn = f"ref_{idx}{ext}"
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="input_image_files[]"; filename="{safe_fn}"\r\n'
                f"Content-Type: {mt}\r\n\r\n".encode("utf-8")
                + raw
                + b"\r\n"
            )
        for aidx, afp in enumerate((audio_files or [])[:8], 1):
            araw = afp.read_bytes()
            if not araw or len(araw) > 25 * 1024 * 1024:
                continue
            aext = afp.suffix.lower()
            if aext not in AUDIO_EXTS:
                aext = ".mp3"
            _amime_map = {
                ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
                ".ogg": "audio/ogg", ".flac": "audio/flac", ".aac": "audio/aac", ".webm": "audio/webm",
            }
            amt = _amime_map.get(aext, "audio/mpeg")
            safe_afn = f"voice_{aidx}{aext}"
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="input_audio_files[]"; filename="{safe_afn}"\r\n'
                f"Content-Type: {amt}\r\n\r\n".encode("utf-8")
                + araw
                + b"\r\n"
            )
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def _build_fig_alias_map(self) -> tuple:
        """从主档与 merged_assets 构建 图N -> 标准资产编号（CHR-001 等）的映射。"""
        assets = self.data.get("merged_assets", [])
        fig_alias = {}
        md_raw = self._read_md_cached() if self.md_path.exists() else ""
        # 1) 优先从 Markdown 表格行匹配（同一行内 CODE 与 图N 严格绑定）
        for ln in md_raw.splitlines():
            if "|" not in ln:
                continue
            mc = re.search(r"((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)", ln, re.I)
            mf = re.search(r"图\s*\d+[A-Za-z]?", ln)
            if mc and mf:
                fig_alias.setdefault(re.sub(r"\s+", "", mf.group(0)).upper(), mc.group(1).upper())
        # 2) 同括号/同分句内匹配，严禁跨 ）；。 等边界误绑到下个角色
        for wm in re.finditer(r"((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)[^\n；;。！？（）()]{0,40}?(图\s*\d+[A-Za-z]?)", md_raw, re.I):
            fig_alias.setdefault(re.sub(r"\s+", "", wm.group(2)).upper(), wm.group(1).upper())
        for wm in re.finditer(r"(图\s*\d+[A-Za-z]?)[^\n；;。！？（）()]{0,40}?((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)", md_raw, re.I):
            fig_alias.setdefault(re.sub(r"\s+", "", wm.group(1)).upper(), wm.group(2).upper())
        for a in assets:
            c = str(a.get("code", "")).upper()
            img_tag = str(a.get("img") or a.get("fig") or "").strip()
            if c and img_tag:
                m_f = re.search(r"图\s*\d+[A-Za-z]?", img_tag)
                if m_f:
                    fig_alias.setdefault(re.sub(r"\s+", "", m_f.group(0)).upper(), c)
        has_fig_codes = any(str(a.get("code", "")).startswith("图") for a in assets)
        if not has_fig_codes:
            for idx, a in enumerate(assets, 1):
                c = str(a.get("code", "")).upper()
                if c:
                    fig_alias.setdefault(f"图{idx}", c)
        return fig_alias, {str(a.get("code", "")).upper(): a for a in assets if a.get("code")}

    def _bind_ref_images_to_prompt(self, prompt: str, ref_fps: list, sbd_meta: dict = None, audio_fps: list = None) -> str:
        """
        将实际上传的 input_image_files[]（按 1..N 顺序）与 prompt 严格一一绑定：
        1) 顶部写入【参考图严格绑定】声明块，显式锁死 @图片1..N 对应的角色/场景/道具形象与防换脸指令；
        2) 若正文已有 @图N / @图片N 引用，且因未传图或挂载上段尾帧导致顺序偏移，自动同步重编号到实际槽位（缺图则回退为角色/素材名，防止错绑到别的角色）。
        """
        if not ref_fps and not audio_fps:
            return prompt
        fig_alias, asset_meta = self._build_fig_alias_map()
        code_to_slot = {str(rc).upper(): idx for idx, (rc, _) in enumerate(ref_fps, 1)}

        def _clean_name(rc_up: str) -> str:
            a = asset_meta.get(rc_up) or {}
            nm = str(a.get("name") or rc_up).strip()
            nm = re.sub(r"^[\s【\[\(（]*((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)[】\]\)）\s：:·｜|-]*", "", nm, flags=re.I).strip()
            return nm or rc_up

        def _remap_fig(m):
            num = m.group(2).upper()
            fig_key = f"图{num}"
            orig_code = fig_alias.get(fig_key, fig_key)
            if orig_code in code_to_slot:
                return f"@图片{code_to_slot[orig_code]}"
            if fig_key in code_to_slot:
                return f"@图片{code_to_slot[fig_key]}"
            if orig_code in asset_meta:
                return _clean_name(orig_code)
            return m.group(0)

        body = re.sub(r"(?<![构视草线原截贴配插成出分画])(@?)图(?:片)?\s*(\d+[A-Za-z]?)", _remap_fig, prompt or "")

        lines = ["【参考图严格绑定（按上传顺序一一对应，严格锁定人物形象与场景道具，严禁换脸/串角）】"]
        for idx, (rc, _) in enumerate(ref_fps, 1):
            rc_up = str(rc).upper()
            meta = asset_meta.get(rc_up) or {}
            kind = str(meta.get("kind") or "")
            nm = _clean_name(rc_up)
            if rc_up.startswith("SBD-"):
                sm = (sbd_meta or {}).get(rc_up) or {}
                sh_no = sm.get("shot", "?")
                tc = sm.get("tc", "")
                tc_txt = f"（{tc}）" if tc else ""
                lines.append(f"- @图片{idx}（第{idx}张参考图）= 镜{sh_no}站位与构图参考{tc_txt}（仅作弱参考）：仅供大致景别与人物方位参考，不要求照搬构图或线条，一切画风、光影、色彩、材质与运镜节奏 100% 以角色/场景资产图及本段【画幅风格】为准；")
            elif rc_up.startswith("TAIL-"):
                lines.append(f"- @图片{idx}（第{idx}张参考图）= 上段尾帧画面（{rc_up}）：作为本段开场首帧衔接参考，延续人物站位、服装与光影；")
            elif rc_up.startswith("CHR-") or ("角" in kind) or ("人" in kind):
                lines.append(f"- @图片{idx}（第{idx}张参考图）= 角色「{nm}」（{rc_up}）：严格绑定该人物面部五官、发型、年龄感与服装造型，出场全程锁脸一致、严禁换脸或串角；")
            elif rc_up.startswith("SCN-") or ("景" in kind):
                lines.append(f"- @图片{idx}（第{idx}张参考图）= 场景「{nm}」（{rc_up}）：严格锁定该场景空间布局、陈设与光影色调；")
            elif rc_up.startswith(("PRP-", "ITM-", "PROP-")) or ("道具" in kind):
                lines.append(f"- @图片{idx}（第{idx}张参考图）= 道具「{nm}」（{rc_up}）：严格锁定该道具外观造型与材质细节；")
            else:
                lines.append(f"- @图片{idx}（第{idx}张参考图）= 「{nm}」（{rc_up}）：严格保持该参考图主体外观一致；")
        # 若携带了故事板强控图（SBD-），同时把 @图片K 自动精准注入到正文对应镜行（0-3s 镜1 等），实现逐镜时码强控
        if sbd_meta:
            for idx, (rc, _) in enumerate(ref_fps, 1):
                rc_up = str(rc).upper()
                if not rc_up.startswith("SBD-"):
                    continue
                sm = sbd_meta.get(rc_up) or {}
                sh_no = sm.get("shot")
                if not sh_no:
                    continue
                # 优先挂在「[镜头N] …」整行末尾（读起来是这条镜的附加约束，不打断画面主体句子）
                m_line = (re.search(rf"^[^\n]*\[镜头\s*{sh_no}\]?[^\n]*$", body, re.M)
                          or re.search(rf"^[^\n]*【镜头\s*{sh_no}】[^\n]*$", body, re.M))
                if m_line and f"@图片{idx}" not in m_line.group(0):
                    body = body[:m_line.end()] + f"（构图方位仅作参考 @图片{idx}）" + body[m_line.end():]
                else:
                    pat = re.compile(rf"(镜(?:头)?\s*{sh_no}(?!\d)[^\n：:]*[：:])")
                    if pat.search(body) and f"@图片{idx}" not in body:
                        body = pat.sub(rf"\1（构图方位仅作参考 @图片{idx}）", body, count=1)
        if any(str(rc).upper().startswith("SBD-") for rc, _ in ref_fps):
            lines.append("")
            lines.append("【画风优先级声明】上述黑白线稿故事板仅作为人物方位与大致景别的弱参考，请完全忽略其黑白线条与平面画风；成片画风、光影、色彩、材质、表演与流畅运镜节奏 100% 以本段【画幅风格】及角色/场景资产图为准。")
        if not ref_fps:
            lines = []
        if audio_fps:
            if lines:
                lines.append("")
            lines.append("【参考音色音频严格绑定（按上传顺序一一对应，严格锁死对应角色声线与语调）】")
            for aidx, (arc, _) in enumerate(audio_fps, 1):
                arc_up = str(arc).upper()
                anm = _clean_name(arc_up)
                lines.append(f"- @音频{aidx}（第{aidx}段参考音频）= 角色「{anm}」（{arc_up}）参考音色：该角色全部台词必须严格贴合此音频音色、质感与年龄感，严禁串音；")
        header = "\n".join(lines)
        body = re.sub(r"^【参考图严格绑定[^】]*】(?:\n-\s*@图片\d+[^\n]*)*\n*", "", body.strip())
        body = re.sub(r"^【参考音色音频严格绑定[^】]*】(?:\n-\s*@音频\d+[^\n]*)*\n*", "", body.strip())
        return f"{header}\n\n{body}"

    def _get_model_max_refs(self, model: str, default: int = 30) -> int:
        """按 /v1/models 真实元数据读取该模型允许的最大参考图张数（未声明时默认 30 张，绝不人为写死 10 张）。"""
        for x in self._fetch_models_raw():
            if str(x.get("id") or "") != model:
                continue
            params = x.get("parameters") or {}
            vparam = params.get("/v1/videos") or params.get("videos") or params
            fields = (vparam.get("fields") or {}) if isinstance(vparam, dict) else {}
            caps = x.get("capabilities") or {}
            cands = []
            for fk in ("input_image_files", "input_image_files[]", "input_images", "reference_images"):
                fv = fields.get(fk)
                if isinstance(fv, dict) and isinstance(fv.get("max_count"), int) and fv["max_count"] > 0:
                    cands.append(fv["max_count"])
            if isinstance(caps, dict):
                for ck in ("image", "reference_images", "input_images"):
                    cv = caps.get(ck)
                    if isinstance(cv, dict) and isinstance(cv.get("max_count"), int) and cv["max_count"] > 0:
                        cands.append(cv["max_count"])
            if cands:
                return max(1, min(cands))
            break
        return default

    def preflight_video(self, seg_no: int, model: str, duration: int, ratio: str,
                        ref_codes: list = None, use_storyboard: bool = False,
                        ref_mode: str = "") -> dict:
        """P0-1 提交前预检：读取 /v1/models 真实能力元数据校验时长、参考图上限、画幅与文件体积，零费用提前拦截。"""
        issues = []
        allowed_durations = []
        allowed_ratios = []
        max_refs = self._get_model_max_refs(model, default=30)
        _rmode = (ref_mode or (self.state.get("api") or {}).get("video_ref_mode") or "auto").strip().lower()
        allowed_ref_modes = []
        model_meta = None
        for x in self._fetch_models_raw():
            if str(x.get("id") or "") == model:
                model_meta = x
                break
        if isinstance(model_meta, dict):
            params = model_meta.get("parameters") or {}
            vparam = params.get("/v1/videos") or params.get("videos") or params
            fields = (vparam.get("fields") or {}) if isinstance(vparam, dict) else {}
            dur_f = fields.get("duration_seconds") or fields.get("duration") or {}
            if isinstance(dur_f, dict):
                vals = dur_f.get("values") or dur_f.get("enum") or []
                if isinstance(vals, list) and vals:
                    allowed_durations = sorted({int(v) for v in vals if str(v).isdigit()})
            rat_f = fields.get("aspect_ratio") or {}
            if isinstance(rat_f, dict):
                rvals = rat_f.get("values") or rat_f.get("enum") or []
                if isinstance(rvals, list) and rvals:
                    allowed_ratios = [str(v) for v in rvals]
            _mf = fields.get("video_reference_frame_mode") or {}
            if isinstance(_mf, dict):
                _mv = _mf.get("values") or _mf.get("enum") or []
                if isinstance(_mv, list) and _mv:
                    allowed_ref_modes = [str(x) for x in _mv]
            img_f = fields.get("input_image_files") or fields.get("input_image_files[]") or {}
            caps = model_meta.get("capabilities") or {}
            cap_img = caps.get("image") if isinstance(caps, dict) else {}
            for cand in (
                img_f.get("max_count") if isinstance(img_f, dict) else None,
                cap_img.get("max_count") if isinstance(cap_img, dict) else None,
            ):
                if isinstance(cand, int) and cand > 0:
                    max_refs = min(max_refs, cand)

        if allowed_ref_modes and _rmode not in ("auto",) and _rmode not in allowed_ref_modes:
            issues.append({
                "level": "error", "field": "ref_mode",
                "msg": f"模型「{model}」不支持参考模式 {_rmode}（该模型可选：{', '.join(allowed_ref_modes)}）",
                "choices": allowed_ref_modes,
            })
        if allowed_durations:
            if int(duration) not in allowed_durations:
                issues.append({
                    "level": "error", "field": "duration",
                    "msg": f"模型「{model}」仅支持以下整秒档位：{', '.join(str(x)+'s' for x in allowed_durations)}（当前 {duration}s 会被 422 拒单）",
                    "choices": allowed_durations,
                })
        else:
            _ml = str(model or "").lower()
            _mcap = 15 if "2.0" in _ml else (30 if "2.5" in _ml else 45)
            _mchoices = list(range(5, _mcap + 1, 5))
            if int(duration) % 5 != 0 or int(duration) > _mcap or int(duration) < 5:
                issues.append({
                    "level": "error" if int(duration) > _mcap else "warn",
                    "field": "duration",
                    "msg": f"当前时长 {duration}s 超出模型「{model or '默认'}」单段上限 {_mcap}s 或非 5 秒整档（允许：{'/'.join(str(x)+'s' for x in _mchoices)}），建议先点下方按钮对齐",
                    "choices": _mchoices,
                })

        if allowed_ratios and ratio and ratio not in allowed_ratios:
            issues.append({
                "level": "error", "field": "aspect_ratio",
                "msg": f"模型「{model}」不支持画幅 {ratio}（允许：{', '.join(allowed_ratios)}）",
            })

        # Count & validate local image files
        af = self.state.get("asset_files") or {}
        total_refs = 0
        for rc in (ref_codes or []):
            rec = af.get(rc)
            if not rec:
                continue
            fp = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
            if fp.exists():
                total_refs += 1
                sz = fp.stat().st_size
                if sz > 20 * 1024 * 1024:
                    issues.append({"level": "error", "field": "refs", "msg": f"参考图 {rc}（{sz/1024/1024:.1f}MB）超过 20MB 单图上限"})
        if use_storyboard:
            sf = self.state.get("shot_frames") or {}
            seg_obj = next((s for s in self.data.get("segments", []) if int(s.get("no", 0)) == int(seg_no)), None)
            sbd_cnt = sum(1 for sh in ((seg_obj or {}).get("shots") or []) if sf.get(f"{seg_no}_{sh.get('no')}"))
            total_refs += sbd_cnt
        if total_refs > max_refs:
            issues.append({
                "level": "warn", "field": "refs",
                "msg": f"勾选参考图共 {total_refs} 张，超过该模型上限 {max_refs} 张（提交时将自动截断保留前 {max_refs} 张，建议先取消不需要的图）",
            })
        return {
            "ok": not any(i["level"] == "error" for i in issues),
            "issues": issues,
            "allowed_durations": allowed_durations or list(range(5, (15 if "2.0" in str(model or "").lower() else (30 if "2.5" in str(model or "").lower() else 45)) + 1, 5)),
            "max_refs": max_refs,
            "allowed_ratios": allowed_ratios,
        }

    def call_video_api(self, seg_no: int, prompt: str, model: str = "", duration: int = 0,
                       ratio: str = "", ref_codes: list = None, use_storyboard: bool = False,
                       job_ref: dict = None, ref_mode: str = "") -> str:
        """调用模型接口生视频并按段号落盘。端点取模型声明的 /v1/videos（非 /videos/generations）。"""
        api = self.state.get("api", {})
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        model = (model or api.get("video_model") or "").strip()
        _ref_mode = (ref_mode or api.get("video_ref_mode") or "auto").strip().lower()
        if _ref_mode not in ("auto", "reference", "first_last"):
            _ref_mode = "auto"
        if not api_key or not base_url:
            raise ValueError("请先配置模型拉取地址（Base URL）与 API Key")
        if not model:
            raise ValueError("请先在设置里「拉取模型」并选择一个视频模型（生视频模型下拉）")

        prompt = sanitize_video_prompt(prompt)
        payload = {"model": model, "prompt": prompt}
        if duration and int(duration) > 0:
            payload["duration_seconds"] = int(duration)
        if ratio:
            payload["aspect_ratio"] = ratio

        # Prepend handoff tail frame from previous segment if linked
        tail_code = (self.state.get("seg_tail_frames") or {}).get(str(seg_no))
        ordered_refs = list(ref_codes or [])
        if tail_code and tail_code not in ordered_refs:
            ordered_refs.insert(0, tail_code)

        ref_fps = []
        for rc in ordered_refs:
            rec = self.state.get("asset_files", {}).get(rc)
            if not rec:
                continue
            fp = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
            if fp.exists():
                sz = fp.stat().st_size
                if sz <= 0:
                    continue
                if sz > 20 * 1024 * 1024:
                    raise ValueError(f"参考图 {rc}（{sz/1024/1024:.1f}MB）超过接口单张 20MB 上限，已拦截提交以防串脸，请先压缩后重传。")
                ref_fps.append((rc, fp))

        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        }
        max_refs = self._get_model_max_refs(model, default=30)
        sbd_meta = {}
        if use_storyboard:
            sf_map = self.state.get("shot_frames") or {}
            seg_obj = next((s for s in self.data.get("segments", []) if int(s.get("no", 0)) == int(seg_no)), None)
            shots_list = (seg_obj or {}).get("shots") or []
            for sh in shots_list:
                if len(ref_fps) >= max_refs:
                    break
                sh_no = int(sh.get("no", 0))
                fname = sf_map.get(f"{seg_no}_{sh_no}")
                if not fname:
                    continue
                fp_sbd = _ensure_under(self.frames_dir, self.frames_dir / fname)
                if fp_sbd.exists() and 0 < fp_sbd.stat().st_size <= 20 * 1024 * 1024:
                    rc_sbd = f"SBD-{seg_no}_{sh_no}"
                    st_s, en_s = float(sh.get("start", 0)), float(sh.get("end", 0))
                    tc_str = f"{st_s:g}-{en_s:g}s" if en_s > st_s else ""
                    sbd_meta[rc_sbd.upper()] = {"shot": sh_no, "tc": tc_str}
                    ref_fps.append((rc_sbd, fp_sbd))

        audio_fps = self._collect_seg_voices(ordered_refs)
        if ref_fps or audio_fps:
            # 实测 /v1/videos 支持 multipart/form-data 直传 input_image_files[] 与 input_audio_files[]，无需 media_id 步骤
            _use_fps = ref_fps[:max_refs]
            if _ref_mode == "first_last":
                # 首尾帧模式：只提交首、末两张（该模式的上限就是 2 张，多图会被拒；同时放弃多图锁脸）
                _use_fps = ([ref_fps[0]] + ([ref_fps[-1]] if len(ref_fps) > 1 else []))[:2]
            # 按实际上传顺序（1..N）强绑定 @图片1..N 到对应人物/场景/道具与逐镜故事板，并同步修正正文 @图N 编号防串脸
            bound_prompt = self._bind_ref_images_to_prompt(prompt, _use_fps, sbd_meta=sbd_meta, audio_fps=audio_fps)
            fields = {"model": model, "prompt": bound_prompt}
            if duration and int(duration) > 0:
                fields["duration_seconds"] = str(int(duration))
            if ratio:
                fields["aspect_ratio"] = str(ratio)
            if _ref_mode in ("reference", "first_last"):
                # auto 时完全不传，保持模型默认（与改造前行为一致）
                fields["video_reference_frame_mode"] = _ref_mode
            body_bytes, ctype = self._build_video_multipart(fields, [fp for _, fp in _use_fps], max_images=max_refs, audio_files=[fp for _, fp in audio_fps])
            headers["Content-Type"] = ctype
        else:
            body_bytes = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"

        headers.setdefault("User-Agent", self._RELAY_UA)
        headers.setdefault("Accept", "application/json")
        def _send_vid(ep_url, b_bytes, hdrs):
            _rq = urllib.request.Request(ep_url, data=b_bytes, headers=hdrs, method="POST")
            with self._urlopen_safe(_rq, timeout=120) as resp:
                return json.loads(self._read_resp_text(resp))
        try:
            try:
                res = _send_vid(f"{base_url}/videos", body_bytes, headers)
            except urllib.error.HTTPError as e1:
                if e1.code in (404, 405):
                    res = _send_vid(f"{base_url}/video/generations", body_bytes, headers)
                elif e1.code in (400, 415) and headers.get("Content-Type", "").startswith("multipart/"):
                    j_hdrs = dict(headers); j_hdrs["Content-Type"] = "application/json"
                    j_body = json.dumps(payload).encode("utf-8")
                    res = _send_vid(f"{base_url}/videos", j_body, j_hdrs)
                else:
                    raise
            if isinstance(res, dict) and res.get("error"):
                _em = res["error"].get("message") if isinstance(res["error"], dict) else str(res["error"])
                raise ValueError(f"视频中转站返回错误（{model}）：{_em}")
        except urllib.error.HTTPError as e:
            _b = ""
            try:
                _b = e.read().decode("utf-8", "ignore")
            except Exception:
                pass
            ref_desc = ", ".join(f"{rc}({fp.stat().st_size//1024}KB)" for rc, fp in ref_fps[:max_refs]) if ref_fps else "无"
            sent_meta = f"[端点={base_url}/videos | 模型={model} | 时长={payload.get('duration_seconds','默认')}s | 参考图={len(ref_fps[:max_refs])}张({ref_desc})]"
            if e.code == 422 and "duration_seconds" in _b:
                raise ValueError(f"{sent_meta} 时长参数不在该模型允许范围内（多数模型仅收 5 的整倍数：5 / 10 / 15 / 20 / 25 / 30 秒，请对齐整 5 秒档位后重试）。原始返回：{_b[:320]}")
            raise ValueError(f"{sent_meta} 接口返回 HTTP {e.code}：{_b[:420] or e.reason}")
        if isinstance(job_ref, dict) and isinstance(res, dict):
            surl = res.get("status_url") or (f"/v1/tasks/{res.get('id') or res.get('task_id')}" if (res.get("id") or res.get("task_id")) else "")
            if surl:
                with self._state_lock:
                    job_ref["seg_no"] = int(seg_no)
                    job_ref["remote_task_id"] = str(res.get("id") or res.get("task_id") or "")
                    job_ref["remote_status_url"] = str(surl)
                    self.save_state()
        try:
            raw = self._poll_video_task(res, api_key, base_url)
        except VideoPendingError as pend:
            # 远端还在生成：把任务挂在 state 上，交后台长期看护，出片自动挂载
            _surl = pend.status_url or (job_ref or {}).get("remote_status_url", "")
            _tid = pend.task_id or (job_ref or {}).get("remote_task_id", "")
            if isinstance(job_ref, dict):
                with self._state_lock:
                    job_ref["status"] = "running"
                    job_ref["phase"] = "平台仍在生成 · 后台接管中"
                    job_ref["remote_status_url"] = str(_surl)
                    job_ref["remote_task_id"] = str(_tid)
                    self.save_state()
            self._spawn_video_watcher(int(seg_no), str(_surl), str(_tid), job_ref if isinstance(job_ref, dict) else None)
            raise
        if not raw or len(raw) < 1024:
            raise ValueError(f"视频产物异常（{len(raw) if raw else 0} 字节）")
        return self.save_video_bytes(seg_no, f"seg{seg_no}.mp4", raw)

    def save_video_bytes(self, seg_no: int, orig_name: str, raw: bytes) -> str:
        ext = Path(orig_name).suffix.lower()
        if ext not in VID_EXTS:
            ext = ".mp4"
        fname = _safe_filename(f"seg{seg_no}_{datetime.now().strftime('%H%M%S')}_{uuid.uuid4().hex[:4]}{ext}")
        dest = _ensure_under(self.videos_dir, self.videos_dir / fname)
        dest.write_bytes(raw)
        self.state["video_files"][str(seg_no)] = fname
        hist = self.state.setdefault("video_history", {}).setdefault(str(seg_no), [])
        if fname not in hist:
            hist.append(fname)
            if len(hist) > 10:
                del hist[:-10]
        meta = probe_video_meta(dest)
        for c in self.state.get("clips", []):
            if int(c.get("seg", 0)) == int(seg_no):
                if meta["duration"]:
                    c["duration"] = meta["duration"]
                c["width"] = meta["width"]
                c["height"] = meta["height"]
        self.save_state()
        return fname

    def _collect_seg_files(self, seg_no: int) -> tuple:
        seg = next((s for s in self.data.get("segments", []) if s.get("no") == seg_no), None)
        if not seg:
            raise ValueError(f"未找到第 {seg_no} 段")
        raw_txt = seg.get("raw", "")
        assets = self.data.get("merged_assets", [])
        ref_codes = []
        def _add(c: str):
            if c and c not in ref_codes:
                ref_codes.append(c)

        # 1) Direct code hits: CHR-001 / SCN-001 / PRP-001 / ITM-001 / 图1
        for m in re.finditer(r"(?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?", raw_txt, re.I):
            _add(m.group(0).upper())
        # Build 图N -> canonical code alias map from md wiring lines + 1-based positional fallback
        fig_alias = {}
        md_raw = self._read_md_cached() if self.md_path.exists() else ""
        for wm in re.finditer(r"(图\s*\d+[A-Za-z]?)[^\n|]{0,40}((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)", md_raw, re.I):
            fig_alias[re.sub(r"\s+", "", wm.group(1)).upper()] = wm.group(2).upper()
        for wm in re.finditer(r"((?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?)[^\n|]{0,40}(图\s*\d+[A-Za-z]?)", md_raw, re.I):
            fig_alias.setdefault(re.sub(r"\s+", "", wm.group(2)).upper(), wm.group(1).upper())
        has_fig_codes = any(str(a.get("code", "")).startswith("图") for a in assets)

        for m in re.finditer(r"图\s*(\d+[A-Za-z]?)", raw_txt):
            fig = "图" + m.group(1).upper()
            mapped = fig_alias.get(fig)
            if not mapped:
                for a in assets:
                    ac = str(a.get("code", "")).upper()
                    if ac == fig or fig in str(a.get("name", "")) or fig in str(a.get("prompt", ""))[:120]:
                        mapped = a.get("code")
                        break
            if not mapped and not has_fig_codes and m.group(1).isdigit():
                idx = int(m.group(1)) - 1
                if 0 <= idx < len(assets):
                    mapped = assets[idx].get("code")
            _add(mapped or fig)

        # 2) Match assets whose canonical code is in seg.refs OR whose base name appears in segment header/body
        for a in assets:
            code = a.get("code", "")
            if not code:
                continue
            if seg_no in (a.get("refs") or []):
                _add(code)
                continue
            base = re.sub(r"[（(][^）)]*[）)]", "", str(a.get("name", ""))).strip()
            base = re.split(r"[·｜|/\s—-]+", base)[0].strip()
            if len(base) >= 2 and base in raw_txt:
                _add(code)
        return seg, raw_txt, ref_codes

    def build_segment_pack_zip(self, seg_no: int) -> Path:
        _, raw_txt, ref_codes = self._collect_seg_files(seg_no)
        zpath = _ensure_under(self.exports_dir, self.exports_dir / f"第{seg_no:02d}段_投喂包.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            seg_voices_pre = self._collect_seg_voices(ref_codes)
            export_txt = self._bind_ref_images_to_prompt(raw_txt, [], audio_fps=seg_voices_pre) if seg_voices_pre else raw_txt
            zf.writestr(f"第{seg_no:02d}段_纯净投喂提示词.txt", export_txt)
            manifest = [f"# 第 {seg_no} 段参考图挂载清单"]
            for idx, code in enumerate(ref_codes, 1):
                rec = self.state["asset_files"].get(code)
                if rec:
                    fpath = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
                    if fpath.exists():
                        arc = f"{idx:02d}_{code}{fpath.suffix}"
                        zf.write(fpath, arc)
                        manifest.append(f"- [已打包] {arc}  ← {code}")
                        continue
                manifest.append(f"- [缺失!] {code}（请先在资产画板挂载该图）")
            seg_voices = self._collect_seg_voices(ref_codes)
            if seg_voices:
                manifest.append("")
                manifest.append(f"# 第 {seg_no} 段人物参考音色音频清单")
                for aidx, (vcode, vpath) in enumerate(seg_voices, 1):
                    varc = f"voices/{aidx:02d}_{vcode}_参考音色{vpath.suffix}"
                    zf.write(vpath, varc)
                    manifest.append(f"- [已打包] {varc}  ← @音频{aidx} · {vcode}")
            zf.writestr("00_挂载核对清单.txt", "\n".join(manifest))
        return zpath

    def build_all_segments_pack_zip(self) -> Path:
        """一键将全集所有段落的提示词与参考图按段分文件夹打包成单个总投喂包 ZIP。"""
        zpath = _ensure_under(self.exports_dir, self.exports_dir / f"{self.md_path.stem}_全集分段投喂包.zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            summary = [f"# {self.md_path.stem} · 全集分段投喂总清单\n"]
            for seg in self.data.get("segments", []):
                seg_no = seg.get("no", 1)
                _, raw_txt, ref_codes = self._collect_seg_files(seg_no)
                folder = f"第{seg_no:02d}段"
                _sv_pre = self._collect_seg_voices(ref_codes)
                _exp_txt = self._bind_ref_images_to_prompt(raw_txt, [], audio_fps=_sv_pre) if _sv_pre else raw_txt
                zf.writestr(f"{folder}/第{seg_no:02d}段_纯净投喂提示词.txt", _exp_txt)
                miss = []
                for idx, code in enumerate(ref_codes, 1):
                    rec = self.state["asset_files"].get(code)
                    if rec:
                        fpath = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
                        if fpath.exists():
                            zf.write(fpath, f"{folder}/{idx:02d}_{code}{fpath.suffix}")
                            continue
                    miss.append(code)
                seg_voices = self._collect_seg_voices(ref_codes)
                for aidx, (vcode, vpath) in enumerate(seg_voices, 1):
                    zf.write(vpath, f"{folder}/voices/{aidx:02d}_{vcode}_参考音色{vpath.suffix}")
                v_note = f" + {len(seg_voices)}条音色音频" if seg_voices else ""
                status = (f"全齐（{len(ref_codes)}张）" if not miss else f"缺失：{' / '.join(miss)}") + v_note
                summary.append(f"- 第 {seg_no:02d} 段：{status}")
            zf.writestr("00_全集齐套总览.txt", "\n".join(summary))
        return zpath

    def _active_clips_with_paths(self) -> list:
        clips_info = []
        for c in self.state.get("clips", []):
            vf = self.state["video_files"].get(str(c["seg"]))
            if vf:
                vp = _ensure_under(self.videos_dir, self.videos_dir / vf)
                if vp.exists():
                    clips_info.append({**c, "path": vp})
        return clips_info

    def _highlight_candidates(self):
        """构建高光候选镜头（仅含已导入 MP4 的段；时长用真实 en-start，不再把 0.5s 镜头虚报成 0.8s）。"""
        vf = self.state.get("video_files") or {}
        stars = set(self.state.get("highlight_stars") or [])
        segs = self.data.get("segments") or []
        hot_kw = ("高光", "反转", "钩子", "卡点", "爆", "砸", "摔", "扇", "撕", "跪", "拔", "冲", "炸",
                  "警笛", "证据", "真相", "揭穿", "怒", "血", "泪", "冷笑", "僵住", "推开", "对不上",
                  "断", "碎", "裂", "劈", "刺", "斩", "撞", "飞", "震", "吼", "喝", "抢", "夺", "扑", "杀")
        total_segs = len(segs)
        by_seg, all_items = [], []
        for s_idx, seg in enumerate(segs):
            seg_no = int(seg.get("no", s_idx + 1))
            if not vf.get(str(seg_no)):
                continue
            shots = seg.get("shots") or []
            arr = []
            for sh_idx, sh in enumerate(shots):
                sh_no = int(sh.get("no", sh_idx + 1))
                st = float(sh.get("start", 0.0))
                en = float(sh.get("end", st + 2.5))
                dur = max(0.1, round(en - st, 2))
                txt = str(sh.get("text") or "")
                key = f"{seg_no}_{sh_no}"
                score = 10.0
                reason = []
                if key in stars:
                    score += 120.0; reason.append("手动标星")
                if any(tag in txt for tag in ("[高光]", "【高光】", "[反转]", "【反转】", "[钩子]", "【钩子】")):
                    score += 80.0; reason.append("脚本高光标")
                if s_idx == 0 and sh_idx == 0:
                    score += 40.0; reason.append("开篇钩子")
                if s_idx == total_segs - 1 and sh_idx == len(shots) - 1:
                    score += 45.0; reason.append("断章卡点")
                hits = [k for k in hot_kw if k in txt]
                if hits:
                    score += min(48.0, len(hits) * 12.0); reason.append("强冲突画面")
                if re.search(r"[“\"][^”\"\n]{1,40}[！!]", txt):
                    score += 6.0; reason.append("爆发台词")
                # 0.5s 微镜不配当高光锚点（可被邻接补镜带入）；1.5~4.5s 适中镜更稳
                if dur < 1.0:
                    score -= 12.0
                elif 1.5 <= dur <= 4.5:
                    score += 4.0
                item = {
                    "key": key, "seg": seg_no, "shot": sh_no,
                    "start": round(st, 2), "end": round(en, 2), "dur": dur,
                    "text": txt[:90], "score": round(score, 2), "has_vid": True,
                    "reason": " / ".join(reason) or "节奏衔接",
                }
                arr.append(item); all_items.append(item)
            if arr:
                by_seg.append((seg_no, arr))
        return by_seg, all_items

    def _fill_highlight_selection(self, picked, target_sec, by_seg, all_items, limit_ratio=1.05):
        """在不超过 target*limit_ratio 的前提下，优先用已选镜头前后相邻镜头补足总时长（保证段落连贯）。"""
        used = {x["key"] for x in picked}
        acc = sum(x["dur"] for x in picked)
        limit = float(target_sec) * limit_ratio
        while limit - acc >= 0.45:
            remaining = limit - acc
            cand = []
            for seg_no, arr in by_seg:
                pos = {x["key"]: i for i, x in enumerate(arr)}
                for it in picked:
                    if it["seg"] != seg_no:
                        continue
                    i = pos.get(it["key"])
                    if i is None:
                        continue
                    for ni in (i - 1, i + 1):
                        if 0 <= ni < len(arr):
                            nb = arr[ni]
                            if nb["key"] in used and nb["dur"] <= remaining + 1e-6:
                                continue
                            if nb["key"] not in used and nb["dur"] <= remaining + 1e-6:
                                cand.append(nb)
            uniq, seen = [], set()
            for c in cand:
                if c["key"] in seen:
                    continue
                seen.add(c["key"]); uniq.append(c)
            if uniq:
                uniq.sort(key=lambda x: (-x["score"], x["seg"], x["shot"]))
                chosen = dict(uniq[0])
            else:
                rest = [x for x in all_items if x["key"] not in used and x["dur"] <= remaining + 1e-6]
                if not rest:
                    break
                rest.sort(key=lambda x: (-x["score"], x["seg"], x["shot"]))
                chosen = dict(rest[0])
            if chosen["key"] in used:
                break
            if chosen.get("reason") in ("节奏衔接",):
                chosen["reason"] = "连贯补镜"
            used.add(chosen["key"]); picked.append(chosen); acc += chosen["dur"]
            if acc >= target_sec * 0.98:
                break
        picked.sort(key=lambda x: (x["seg"], x["shot"]))
        return picked

    def auto_pick_highlights(self, target_sec: int = 30) -> dict:
        """三档高光自动挑镜：只选已导入 MP4 的段；以连续镜头块为主（不把散碎 0.5s 镜头拼成抽帧集），再按邻接补到目标时长。"""
        target_sec = max(10, min(300, int(target_sec or 30)))
        by_seg, all_items = self._highlight_candidates()
        if not all_items:
            return {"ok": True, "target_sec": target_sec, "total_dur": 0.0, "items": [],
                    "warning": "还没有已导入 MP4 的段落，请先生成或导入成片再挑高光"}
        total_all = sum(x["dur"] for x in all_items)
        if total_all <= target_sec * 1.05:
            picked = [dict(x) for x in sorted(all_items, key=lambda x: (x["seg"], x["shot"]))]
            return {"ok": True, "target_sec": target_sec, "total_dur": round(sum(x["dur"] for x in picked), 2), "items": picked}

        limit = target_sec * 1.05
        # 连续片段块：30s 档 3.6~11.4s；60s 档 7.2~22.8s——保证一段高光是连贯戏而不是碎片蒙太奇
        min_chunk = max(3.0, target_sec * 0.12)
        max_chunk = max(min_chunk + 1.0, target_sec * 0.38)
        windows = []
        for seg_no, arr in by_seg:
            n = len(arr)
            for i in range(n):
                d, sc = 0.0, 0.0
                for j in range(i, n):
                    d += arr[j]["dur"]; sc += arr[j]["score"]
                    if d > max_chunk + 1e-6:
                        break
                    if d >= min_chunk - 1e-6:
                        windows.append({"seg": seg_no, "i": i, "j": j, "dur": round(d, 2), "score": sc})
        picked, used, acc = [], set(), 0.0
        arr_of = {sn: arr for sn, arr in by_seg}
        # 30s/60s 档先锁「开篇钩子块 + 结尾卡点块」，保证高光有头有尾；中段再用高分连续片段填
        if target_sec >= 20 and len(by_seg) >= 2 and total_all > target_sec * 1.2:
            open_budget = min(8.0, max(4.0, target_sec * 0.2))
            take = 0.0
            for it in by_seg[0][1]:
                if picked and take >= 3.0 and take + it["dur"] > open_budget + 0.6:
                    break
                ii = dict(it)
                if ii.get("reason") == "节奏衔接":
                    ii["reason"] = "开篇连贯"
                picked.append(ii); used.add(ii["key"]); acc += ii["dur"]; take += ii["dur"]
                if take >= open_budget - 1e-6:
                    break
            end_budget = min(7.0, max(4.0, target_sec * 0.2))
            take, tail_tmp = 0.0, []
            for it in reversed(by_seg[-1][1]):
                if tail_tmp and take >= 3.0 and take + it["dur"] > end_budget + 0.6:
                    break
                tail_tmp.append(it); take += it["dur"]
                if take >= end_budget - 1e-6:
                    break
            for it in reversed(tail_tmp):
                ii = dict(it)
                if ii.get("reason") == "节奏衔接":
                    ii["reason"] = "收尾连贯"
                picked.append(ii); used.add(ii["key"]); acc += ii["dur"]
        # 手动标星镜头必须入选（旧逻辑只加分不保证选中，可能被连续块挤掉）
        for it in sorted([x for x in all_items if "手动标星" in x["reason"]], key=lambda x: (x["seg"], x["shot"])):
            if it["key"] in used:
                continue
            if acc + it["dur"] <= limit + 1e-6:
                ii = dict(it)
                picked.append(ii); used.add(ii["key"]); acc += ii["dur"]
        while True:
            best, best_val = None, -1e9
            for w in windows:
                arr = arr_of[w["seg"]]
                keys = [arr[k]["key"] for k in range(w["i"], w["j"] + 1)]
                if any(k in used for k in keys):
                    continue
                if acc + w["dur"] > limit + 1e-6:
                    continue
                val = w["score"] + w["dur"] * 2.5
                if val > best_val:
                    best_val, best = val, (w, keys)
            if not best:
                break
            w, keys = best
            arr = arr_of[w["seg"]]
            for k in range(w["i"], w["j"] + 1):
                it = dict(arr[k])
                used.add(it["key"]); picked.append(it); acc += it["dur"]
            if limit - acc < 1.0:
                break
        picked = self._fill_highlight_selection(picked, target_sec, by_seg, all_items, limit_ratio=1.05)
        return {"ok": True, "target_sec": target_sec,
                "total_dur": round(sum(x["dur"] for x in picked), 2), "items": picked}

    def llm_rewrite_prompt(self, target_kind: str, target_id: str, current_prompt: str,
                           instruction: str, llm_model: str = "") -> dict:
        """调用星桥统一语言模型通道（sen.tk66.cn/v1）按用户指令改写资产或分镜提示词。"""
        base_url, api_key, model = self._get_llm_creds(llm_model)
        if not api_key or not base_url:
            raise ValueError("请先配置星桥（sen.tk66.cn）API Key，一套 Key 通吃生图、生视频与语言模型")
        if not (current_prompt or "").strip():
            raise ValueError("当前目标提示词为空，无法改写")
        if not (instruction or "").strip():
            raise ValueError("请先输入你的修改要求，或点上方快捷改词标签")

        kind_lbl = "资产出图提示词" if target_kind == "asset" else "分镜/视频投喂提示词"
        sys_prompt = (
            f"你是资深 AI 短剧视听导演与提示词工程师。用户正在微调一条「{kind_lbl}」（编号：{target_id}）。"
            "请严格按用户的修改要求改写原提示词，并遵守以下铁律："
            "1. 只输出修改后的完整提示词正文，不要任何开场白、解释、总结或 Markdown 代码块围栏（```）；"
            "2. 保留原有的资产编号（CHR/SCN/PRP/GRP/@图N）、分镜栏位结构与关键时码（除非用户明确要求调整时长或删改）；"
            "3. 语言精准、可直接生图或生视频，不添加多余废话。"
        )
        user_msg = f"【用户修改要求】\n{instruction.strip()}\n\n【原提示词】\n{current_prompt.strip()}"
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        }
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            "temperature": 0.4,
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with self._urlopen_safe(req, timeout=90) as resp:
                raw_txt = self._read_resp_text(resp)
        except urllib.error.HTTPError as e:
            _b = ""
            try:
                _b = e.read().decode("utf-8", "ignore")
            except Exception:
                pass
            raise ValueError(f"文本大模型返回 HTTP {e.code}（{model}）：{_b[:260] or e.reason}")
        out = self._parse_chat_text(raw_txt, model=model)
        out = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", out.strip())
        out = re.sub(r"\n?```$", "", out).strip()
        if not out:
            raise ValueError("文本大模型未返回有效改写内容")
        return {"ok": True, "rewritten": out, "model": model}

    def ai_pick_highlights(self, target_sec: int = 30, llm_model: str = "") -> dict:
        """调用文本大模型从「已导入 MP4 的镜头」里挑高光；强校验 keys、去重、控总时长，偏短时按邻接补足。"""
        target_sec = max(10, min(300, int(target_sec or 30)))
        base_url, api_key, model = self._get_llm_creds(llm_model)
        if not api_key or not base_url:
            raise ValueError("请先配置星桥（sen.tk66.cn）API Key，或直接使用免 Key 的「智能规则挑高光」")

        by_seg, all_items = self._highlight_candidates()
        if not all_items:
            return {"ok": True, "target_sec": target_sec, "total_dur": 0.0, "items": [],
                    "warning": "还没有已导入 MP4 的段落，请先生成或导入成片再挑高光"}
        shot_map = {x["key"]: dict(x) for x in all_items}
        lines = []
        for x in all_items:
            lines.append(f"{x['key']} ({x['dur']}s): {x['text'][:80]}")
        prompt = (
            f"你是资深抖音短剧投流剪辑总监。请从下方分镜清单（已剔除无成片镜头）中挑选最吸睛的高光切片组合，总时长控制在约 {target_sec} 秒（允许 ±10%）；"
            f"请优先选相邻镜头组成 2~4 段完整连贯的小高潮，不要拼一堆 0.5 秒碎片；按剧情先后排序以保证观感连贯。"
            f'严格返回纯 JSON：{{"title":"15字以内抖音爆款标题","keys":["1_1","1_2"]}}。\n\n分镜清单：\n' + "\n".join(lines[:150])
        )
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        }
        body = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.3}
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with self._urlopen_safe(req, timeout=60) as resp:
            raw_txt = self._read_resp_text(resp)
        content = self._parse_chat_text(raw_txt, model=model)
        m = re.search(r"\{[\s\S]*\}", content)
        if not m:
            raise ValueError(f"文字模型未返回 JSON：{content[:160]}")
        parsed = json.loads(m.group(0))
        keys = [str(k).strip() for k in (parsed.get("keys") or []) if str(k).strip()]
        picked, seen = [], set()
        for k in keys:
            if k in shot_map and k not in seen:
                it = dict(shot_map[k]); it["reason"] = "AI 精选高光"
                picked.append(it); seen.add(k)
        if not picked:
            return self.auto_pick_highlights(target_sec)
        picked.sort(key=lambda x: (x["seg"], x["shot"]))
        # 超长：按分数从低到高剔除，直到 ≤ target*1.08
        limit = target_sec * 1.08
        while sum(x["dur"] for x in picked) > limit and len(picked) > 1:
            worst = min(picked, key=lambda x: (x["score"], x["seg"], x["shot"]))
            picked.remove(worst)
        # 不足 85%：按邻接补镜补足（仍以 AI 选中的镜头为主）
        if sum(x["dur"] for x in picked) < target_sec * 0.85:
            picked = self._fill_highlight_selection(picked, target_sec, by_seg, all_items, limit_ratio=1.05)
        picked.sort(key=lambda x: (x["seg"], x["shot"]))
        return {
            "ok": True,
            "target_sec": target_sec,
            "title": str(parsed.get("title") or ""),
            "total_dur": round(sum(x["dur"] for x in picked), 2),
            "items": picked,
        }

    def export_highlight_cut(self, items: list, target_sec: int = 30, mode: str = "mp4", burn_sub: bool = True) -> dict:
        """将高光镜头列表一键导出为高光 MP4 成片或剪映高光草稿 ZIP。"""
        if not items:
            raise ValueError("高光镜头列表为空，请先点击「自动挑高光」或标星镜头")
        vf = self.state.get("video_files") or {}
        clips_info, skipped, seen_keys = [], 0, set()
        for it in items:
            try:
                seg_no = int(it["seg"])
            except Exception:
                skipped += 1; continue
            key = f"{seg_no}_{it.get('shot', '')}_{it.get('start', '')}_{it.get('end', '')}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            vname = vf.get(str(seg_no))
            if not vname:
                skipped += 1; continue
            vp = _ensure_under(self.videos_dir, self.videos_dir / vname)
            if not vp.exists():
                skipped += 1; continue
            st = max(0.0, float(it.get("start", 0.0)))
            en = max(st + 0.1, float(it.get("end", st + 2.5)))
            meta = probe_video_meta(vp)
            raw_dur = float(meta.get("duration") or 30.0)
            en = min(en, raw_dur)
            if en <= st + 0.05:
                skipped += 1; continue
            trim_end = max(0.0, raw_dur - en)
            clips_info.append({
                "seg": len(clips_info) + 1,
                "src_seg": seg_no,
                "shot": it.get("shot", ""),
                "name": f"高光{len(clips_info)+1}_段{seg_no}镜{it.get('shot', '')}",
                "path": vp,
                "duration": raw_dur,
                "width": meta.get("width") or 1920,
                "height": meta.get("height") or 1080,
                "trim_start": round(st, 2),
                "trim_end": round(trim_end, 2),
                "transition": "cut",
            })
        if not clips_info:
            raise ValueError("选中的高光镜头所属段落均未导入 MP4，请先在第 2 步生成或拖入对应段落 MP4")
        actual_dur = round(sum(max(0.1, c["duration"] - c["trim_start"] - c["trim_end"]) for c in clips_info), 2)

        tag = f"高光{target_sec}s"
        if mode == "jianying":
            draft_name = f"{self.md_path.stem}_{tag}_剪映草稿"
            draft_dir = _ensure_under(self.exports_dir, self.exports_dir / _safe_filename(draft_name))
            res_dir = draft_dir / "Resources"
            if res_dir.exists():
                shutil.rmtree(res_dir, ignore_errors=True)
            res_dir.mkdir(parents=True, exist_ok=True)
            copied_clips = []
            # 同一段源视频只拷贝一次：高光可能从同一段剪 10+ 个镜头，逐镜拷贝会把 30MB 的源片复制十几次（草稿 ZIP 上 GB）
            src_cache = {}
            for idx, c in enumerate(clips_info, 1):
                srckey = str(c["path"])
                dst = src_cache.get(srckey)
                if dst is None:
                    dst = res_dir / f"hl_src{c.get('src_seg', idx)}_{c['path'].name}"
                    shutil.copy2(c["path"], dst)
                    src_cache[srckey] = dst
                copied_clips.append({**c, "path": dst, "resource_path": str(dst)})
            fps = int((self.state.get("jianying") or {}).get("fps") or 30)
            # 高光草稿也带独立字幕轨：把原段字幕按所选镜头的 [st,en] 裁到对应高光片段上
            all_subs = extract_subtitles(self.data.get("segments") or [])
            hsubs = []
            for idx2, c in enumerate(copied_clips, 1):
                tr_s = float(c.get("trim_start", 0.0))
                tr_e = float(c.get("duration", 0.0)) - float(c.get("trim_end", 0.0))
                for sub in all_subs:
                    if int(sub.get("seg", 0)) != int(c.get("src_seg", 0)):
                        continue
                    rs, re_ = float(sub.get("rel_start", 0.0)), float(sub.get("rel_end", 0.0))
                    if re_ <= tr_s + 0.05 or rs >= tr_e - 0.05:
                        continue
                    ns = dict(sub)
                    ns["seg"] = idx2
                    ns["rel_start"] = round(max(rs, tr_s), 2)
                    ns["rel_end"] = round(min(re_, tr_e), 2)
                    if ns["rel_end"] > ns["rel_start"] + 0.1:
                        hsubs.append(ns)
            dc, dm = build_jianying_draft_payloads(draft_name, copied_clips, hsubs, str(draft_dir), str(draft_dir.parent), canvas_w=int(copied_clips[0].get('width') or 1920), canvas_h=int(copied_clips[0].get('height') or 1080), fps=fps)
            (draft_dir / "draft_content.json").write_text(json.dumps(dc, ensure_ascii=False, indent=2), encoding="utf-8")
            (draft_dir / "draft_info.json").write_text(json.dumps(dc, ensure_ascii=False, indent=2), encoding="utf-8")
            (draft_dir / "draft_meta_info.json").write_text(json.dumps(dm, ensure_ascii=False, indent=2), encoding="utf-8")
            (draft_dir / "relocate_jianying_paths.py").write_text(RELOCATE_SCRIPT, encoding="utf-8")
            zpath = _ensure_under(self.exports_dir, self.exports_dir / f"{_safe_filename(draft_name)}.zip")
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(draft_dir.rglob("*")):
                    if p.is_file():
                        zf.write(p, f"{draft_dir.name}/{p.relative_to(draft_dir).as_posix()}")
            return {"ok": True, "zip_path": zpath, "zip_name": zpath.name, "clips": len(copied_clips), "total_dur": actual_dur, "skipped": skipped, "subtitle_count": len(hsubs)}

        if not shutil.which("ffmpeg"):
            raise ValueError("本机未检测到 ffmpeg，请改用「导出高光剪映草稿 ZIP」")
        out_mp4 = _ensure_under(self.exports_dir, self.exports_dir / f"{self.md_path.stem}_{tag}.mp4")
        cmd = build_ffmpeg_render_cmd(clips_info, out_mp4, srt_path=None, burn_sub=False)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not out_mp4.exists():
            raise ValueError(f"高光 MP4 合成失败：{proc.stderr[-300:]}")
        return {"ok": True, "file": out_mp4.name, "url": f"/files/exports/{urllib.parse.quote(out_mp4.name)}", "clips": len(clips_info), "total_dur": actual_dur, "skipped": skipped}

    def export_jianying_draft(self, target_root: Path = None, draft_name: str = None) -> dict:
        """导出标准剪映专业版草稿工程。

        - 若传入 target_root（本机剪映草稿根目录），则直接在该目录下创建草稿文件夹并写入真实绝对路径；
        - 否则在工作台 exports 目录下创建草稿文件夹并额外打包为可移植 ZIP。
        """
        clips_info = self._active_clips_with_paths()
        if not clips_info:
            raise ValueError("请先在「分镜投喂与复盘」中至少导入 1 段成片 MP4，再导出剪映草稿")

        jy_cfg = self.state.get("jianying", {})
        clean_name = _safe_filename(draft_name or jy_cfg.get("draft_name") or f"{self.md_path.stem}_剪映草稿")
        fps = int(jy_cfg.get("fps") or 30)

        if target_root is not None:
            root_dir = Path(target_root).expanduser().resolve()
            if not root_dir.exists() or not root_dir.is_dir():
                raise ValueError(f"剪映草稿根目录不存在：{root_dir}")
            draft_dir = _ensure_under(root_dir, root_dir / clean_name)
            mode = "direct"
        else:
            root_dir = self.exports_dir.resolve()
            draft_dir = _ensure_under(self.exports_dir, self.exports_dir / clean_name)
            mode = "zip"

        res_dir = draft_dir / "Resources"
        res_dir.mkdir(parents=True, exist_ok=True)

        prepared_clips = []
        canvas_w, canvas_h = 1920, 1080
        for idx, c in enumerate(clips_info, 1):
            src_p = Path(c["path"])
            ext = src_p.suffix or ".mp4"
            res_name = f"{idx:02d}_seg{c['seg']}{ext}"
            dst_p = res_dir / res_name
            shutil.copy2(src_p, dst_p)
            if idx == 1:
                canvas_w = int(c.get("width") or 1920)
                canvas_h = int(c.get("height") or 1080)
            prepared_clips.append({
                **c,
                "resource_name": res_name,
                "resource_path": str(dst_p.resolve()),
            })

        draft_content, draft_meta = build_jianying_draft_payloads(
            draft_name=clean_name,
            clips_info=prepared_clips,
            subtitles=self.state.get("subtitles", []),
            draft_fold_path=str(draft_dir.resolve()),
            draft_root_path=str(root_dir),
            canvas_w=canvas_w,
            canvas_h=canvas_h,
            fps=fps,
        )

        content_txt = json.dumps(draft_content, ensure_ascii=False, indent=2)
        meta_txt = json.dumps(draft_meta, ensure_ascii=False, indent=2)
        (draft_dir / "draft_content.json").write_text(content_txt, encoding="utf-8")
        (draft_dir / "draft_info.json").write_text(content_txt, encoding="utf-8")
        (draft_dir / "draft_meta_info.json").write_text(meta_txt, encoding="utf-8")
        (draft_dir / "字幕备份.srt").write_text(build_srt(self.state.get("subtitles", []), prepared_clips), encoding="utf-8")
        (draft_dir / "relocate_jianying_paths.py").write_text(RELOCATE_SCRIPT, encoding="utf-8")
        guide = (
            f"# {clean_name} · 剪映专业版草稿导入说明\n\n"
            "1. 如果你是通过工作台「一键直写本机剪映草稿目录」导出的：直接重启剪映专业版，首页草稿箱即可看到本项目。\n"
            "2. 如果你是下载 ZIP 压缩包导出的：\n"
            "   - 将本文件夹整体解压放进剪映草稿目录：\n"
            "     - Windows: C:\\Users\\<用户名>\\AppData\\Local\\JianyingPro\\User Data\\Projects\\com.lveditor.draft\\\n"
            "     - macOS: ~/Movies/JianyingPro/User Data/Projects/com.lveditor.draft/\n"
            "   - 在该文件夹内运行一次 `python3 relocate_jianying_paths.py` 自动修正本机绝对路径，然后重启剪映专业版即可。\n"
            "3. 草稿内已自动同步：视频轨（含裁剪与转场）、独立字幕轨（底部安全区白字黑边）及 Resources 本地素材副本。\n"
        )
        (draft_dir / "剪映导入说明.txt").write_text(guide, encoding="utf-8")

        result = {
            "ok": True,
            "mode": mode,
            "draft_name": clean_name,
            "draft_dir": str(draft_dir.resolve()),
            "video_count": len(prepared_clips),
            "subtitle_count": len(draft_content["materials"]["texts"]),
            "duration_sec": round(draft_content["duration"] / 1_000_000.0, 2),
        }

        if mode == "zip":
            zpath = _ensure_under(self.exports_dir, self.exports_dir / f"{clean_name}.zip")
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(draft_dir.rglob("*")):
                    if p.is_file():
                        zf.write(p, f"{clean_name}/{p.relative_to(draft_dir).as_posix()}")
            result["zip_path"] = zpath
            result["zip_name"] = zpath.name
        return result

    @staticmethod
    def _urlopen_safe(req, timeout=20):
        """兼容 macOS 缺少根证书环境的安全 urlopen（优先标准证书校验，仅遇 CERTIFICATE_VERIFY_FAILED 时回退）。"""
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.URLError as ue:
            if "CERTIFICATE_VERIFY_FAILED" in str(ue):
                ctx = ssl._create_unverified_context()
                return urllib.request.urlopen(req, timeout=timeout, context=ctx)
            raise

    @staticmethod
    def _read_resp_text(resp) -> str:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        return raw.decode("utf-8", errors="ignore")

    def list_relay_models(self, base_url: str, api_key: str, provider: str = "relay_images") -> dict:
        """兼容 OpenAI / New API / One API / Gemini 的实时模型拉取（自动补 /v1、防 WAF 403、兼容 gzip 与多格式 JSON）。"""
        base_url = (base_url or "").strip().rstrip("/")
        api_key = (api_key or "").strip()
        if not api_key:
            raise ValueError("请先填写 API Key")
        if provider == "gemini":
            root_u = base_url or "https://generativelanguage.googleapis.com"
            urls = [f"{root_u}/v1beta/models?key={urllib.parse.quote(api_key)}"]
            headers = {"Accept": "application/json"}
        else:
            if not base_url:
                raise ValueError("请先填写模型拉取地址（如 https://sen.tk66.cn/v1）")
            if not base_url.startswith(("http://", "https://")):
                base_url = "https://" + base_url
            if base_url.endswith("/models"):
                urls = [base_url]
            elif base_url.endswith("/v1"):
                urls = [f"{base_url}/models"]
            else:
                urls = [f"{base_url}/v1/models", f"{base_url}/models"]
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            }

        last_err = None
        payload = None
        for url in urls:
            try:
                req = urllib.request.Request(url, headers=headers, method="GET")
                with self._urlopen_safe(req, timeout=20) as resp:
                    txt = self._read_resp_text(resp).strip()
                if not txt or txt.startswith("<"):
                    last_err = f"{url} 返回了网页 HTML 而非模型 JSON（请确认模型拉取地址以 /v1 结尾）"
                    continue
                payload = json.loads(txt)
                break
            except urllib.error.HTTPError as he:
                err_body = ""
                try:
                    err_body = he.read().decode("utf-8", errors="ignore")[:180].strip()
                except Exception:
                    pass
                if he.code == 401:
                    raise ValueError(f"认证失败（HTTP 401）：请检查 API Key 是否有效或有空格 {err_body}")
                if he.code == 403:
                    last_err = f"HTTP 403（模型接口拒绝访问或 Key 无 /models 查询权限，可直接手填模型名）：{err_body}"
                elif he.code == 404:
                    last_err = f"HTTP 404（{url} 路径不存在）"
                else:
                    last_err = f"HTTP {he.code}：{err_body}"
            except Exception as exc:
                last_err = str(exc)

        if payload is None:
            raise ValueError(f"拉取模型失败：{last_err or '未知网络错误'}")

        raw_list = []
        if isinstance(payload, list):
            raw_list = payload
        elif isinstance(payload, dict):
            if isinstance(payload.get("data"), list):
                raw_list = payload["data"]
            elif isinstance(payload.get("models"), list):
                raw_list = payload["models"]
            elif isinstance(payload.get("data"), dict) and isinstance(payload["data"].get("models"), list):
                raw_list = payload["data"]["models"]
            elif payload.get("error"):
                msg = payload["error"].get("message") if isinstance(payload["error"], dict) else str(payload["error"])
                raise ValueError(f"模型接口返回错误：{msg}")

        ids = []
        vids = []
        for x in raw_list:
            if isinstance(x, str) and x.strip():
                ids.append(x.strip())
            elif isinstance(x, dict):
                mid = x.get("id") or x.get("name") or x.get("model") or ""
                if isinstance(mid, str) and mid.strip():
                    mid = mid.strip().removeprefix("models/")
                    ids.append(mid)
                    _eps = x.get("endpoints") or []
                    if (str(x.get("output_type") or "").lower() == "video"
                            or any("/videos" in str(e) for e in _eps)):
                        vids.append(mid)
        ids = sorted(set(ids))
        # 名字兜底：平台常在 /models 里不给 endpoints/output_type，只有名字
        #   实测 `OIAREGBOX-tt-video-*`、`xxx-i2v`、`xxx-t2v` 这类命名原先全被判成生图模型，
        #   结果视频模型根本没进「可选项」，用户只能手打名字。
        _VID_KW = ("video", "-i2v", "i2v-", "t2v", "img2video", "image2video",
                   "seedance", "kling", "veo", "sora", "hailuo", "vidu", "luma", "pika",
                   "runway", "magi", "hunyuan-video", "minimax-video", "wanx-video", "wan-video")
        for m in ids:
            _low = m.lower()
            if any(k in _low for k in _VID_KW) and m not in vids:
                vids.append(m)
        vids_set = set(vids)
        img_kw = ("image", "banana", "tt-image", "seedream", "flux", "jimeng", "midjourney", "mj", "ideogram", "kolors", "qwen-image", "gpt-image", "imagen", "dall")
        img_ids = [m for m in ids if m not in vids_set and any(k in m.lower() for k in img_kw)]
        # 兜底：既不像图也不像视频的，归到「未分类」，由前端放进两个下拉的「全部」组里由用户自选
        
        _resolved = self._normalize_relay_base(base_url, provider)
        return {"ok": True, "image_models": img_ids, "video_models": sorted(set(vids)), "all_models": ids, "resolved_base_url": _resolved}

    def test_image_api(self, api_cfg: dict = None) -> dict:
        """测试外部模型接口连通性与 API Key 有效性（只查 /models，不消耗生图额度）。"""
        api = api_cfg or self.state.get("api", {})
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        provider = api.get("provider", "relay_images")
        if not base_url or not api_key:
            raise ValueError("请先填写模型拉取地址（Base URL）和 API Key")
        if provider == "gemini":
            url = f"{base_url}/v1beta/models?key={urllib.parse.quote(api_key)}"
            req = urllib.request.Request(url, method="GET")
        else:
            url = f"{base_url}/models"
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json", "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"}, method="GET")
        try:
            with self._urlopen_safe(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                try:
                    data = json.loads(raw)
                    cnt = len(data.get("data") or data.get("models") or [])
                    return {"ok": True, "message": f"模型接口连通正常（检测到 {cnt} 个可用模型）"}
                except Exception:
                    return {"ok": True, "message": "模型接口连通正常（HTTP 200）"}
        except urllib.error.HTTPError as he:
            if he.code == 401:
                raise ValueError("认证失败（HTTP 401）：请检查 API Key 是否复制完整")
            if he.code == 404:
                raise ValueError("接口路径 404：请确认模型接口 Base URL 末尾是否需要加上 /v1")
            raise ValueError(f"模型接口返回错误 HTTP {he.code}")
        except Exception as exc:
            raise ValueError(f"无法连接模型接口：{exc}")

    def _extract_image_from_chat_response(self, res: dict) -> bytes:
        """从外部模型接口 /chat/completions 返回中提取图片（支持 base64 / markdown URL / 多模态字段）。"""
        for ch in res.get("choices", []):
            msg = ch.get("message") or {}
            # 1) 部分模型接口直接在 message.images 返回
            for img in (msg.get("images") or []):
                if isinstance(img, dict):
                    u = (img.get("image_url") or {}).get("url") or img.get("url") or ""
                    if u.startswith("data:image/"):
                        return base64.b64decode(u.split(",", 1)[1])
                    if u.startswith("http"):
                        with urllib.request.urlopen(u, timeout=60) as r:
                            return r.read()
            content = msg.get("content")
            if isinstance(content, list):
                for part in content:
                    if isinstance(part, dict):
                        u = (part.get("image_url") or {}).get("url") or ""
                        if u.startswith("data:image/"):
                            return base64.b64decode(u.split(",", 1)[1])
                        if u.startswith("http"):
                            with urllib.request.urlopen(u, timeout=60) as r:
                                return r.read()
                        inl = part.get("inline_data") or part.get("inlineData")
                        if inl and inl.get("data"):
                            return base64.b64decode(inl["data"])
                content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
            if isinstance(content, str):
                m_b64 = re.search(r"data:image/[a-zA-Z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)", content)
                if m_b64:
                    return base64.b64decode(re.sub(r"\s+", "", m_b64.group(1)))
                m_url = re.search(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", content) or re.search(r"(https?://[^\s)\]\"\']+\.(?:png|jpg|jpeg|webp)(?:\?[^\s)\]\"\']*)?)", content, re.I)
                if m_url:
                    with urllib.request.urlopen(m_url.group(1), timeout=60) as r:
                        return r.read()
        raise ValueError("模型接口对话接口未返回可识别的图片数据，请确认所选模型支持出图或切换为「标准生图接口」")

    def _resolve_async_task(self, res, api_key: str, base_url: str, timeout_s: int = 420):
        """兼容「异步任务制」模型接口（提交返回 generation.task 而非 data[]，如 sen.tk66.cn）。"""
        if not isinstance(res, dict) or res.get("data"):
            return res
        status_url = res.get("status_url") or res.get("result_url")
        if not status_url:
            return res

        root = base_url[:-3] if base_url.endswith("/v1") else base_url
        abs_url = lambda p: p if str(p).startswith("http") else root + ("/" + str(p).lstrip("/") if not str(p).startswith("/v1") else str(p))
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        }
        cur = abs_url(status_url)
        deadline = time.time() + timeout_s
        last_status = ""
        while time.time() < deadline:
            try:
                req = urllib.request.Request(cur, headers=headers)
                with self._urlopen_safe(req, timeout=30) as r:
                    j = json.loads(self._read_resp_text(r))
            except Exception:
                time.sleep(3)
                continue
            last_status = str(j.get("status") or "").lower()
            if last_status in ("completed", "succeeded", "success", "done"):
                content_url = j.get("content_url")
                result_url = j.get("result_url")
                for url in (result_url, content_url):
                    if not url:
                        continue
                    try:
                        req2 = urllib.request.Request(abs_url(url), headers=headers)
                        with self._urlopen_safe(req2, timeout=90) as r2:
                            raw = r2.read()
                            ctype = (r2.headers.get("Content-Type") or "").lower()
                        if "json" in ctype or raw[:1] in (b"{", b"["):
                            jj = json.loads(raw.decode("utf-8"))
                            if jj.get("data"):
                                return jj
                        else:
                            return {"data": [{"b64_json": base64.b64encode(raw).decode("ascii")}]}
                    except Exception:
                        continue
                return {"data": []}
            if last_status in ("failed", "error", "cancelled", "canceled"):
                err = j.get("error") or "任务失败"
                raise ValueError(f"模型接口生图任务失败：{err}")
            time.sleep(3)
        raise ValueError(f"模型接口生图任务超时（{timeout_s}s，最后状态 {last_status or '未知'}）——该站点为异步任务制，可稍后在站点后台取图，或换同步返回的模型")

    def call_image_api(self, code: str, prompt: str, ref_codes: list = None) -> str:
        _ratio = infer_asset_ratio(code, "", prompt)
        _pstyle = (self.state.get("project_style") or "").strip()
        prompt = prepend_ratio_and_style(prompt, _ratio, _pstyle)
        _mapped_size = _RATIO_TO_SIZE.get(_ratio, "1344x768")
        api = self.state.get("api", {})
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        model = (api.get("model") or "nano-banana-pro").strip()
        provider = api.get("provider", "relay_images")
        if not api_key or not base_url:
            raise ValueError("请先配置模型拉取地址（Base URL）与 API Key")

        ref_imgs = []
        for rc in (ref_codes or []):
            rec = self.state["asset_files"].get(rc)
            if rec:
                fp = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
                if fp.exists():
                    ref_imgs.append((rc, fp.read_bytes(), mimetypes.guess_type(str(fp))[0] or "image/png"))

        if provider == "gemini":
            url = f"{base_url}/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
            parts = [{"text": prompt}]
            for _, b, mt in ref_imgs:
                parts.append({"inline_data": {"mime_type": mt, "data": base64.b64encode(b).decode("ascii")}})
            body = json.dumps({"contents": [{"parts": parts}]}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=120) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            for cand in res.get("candidates", []):
                for pt in cand.get("content", {}).get("parts", []):
                    inl = pt.get("inlineData") or pt.get("inline_data")
                    if inl and inl.get("data"):
                        raw = base64.b64decode(inl["data"])
                        return self.save_asset_bytes(code, f"{code}.png", raw)
            raise ValueError("Gemini 接口未返回图像数据")
        else:
            # V9.3.0 协议全自动适配：先按首选协议调用，失败自动无缝回退尝试另一协议，彻底解决“选错协议导致资产图不跑”
            def _try_chat() -> bytes:
                url = f"{base_url}/chat/completions"
                user_content = [{"type": "text", "text": prompt}]
                for _, b, mt in ref_imgs:
                    user_content.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:{mt};base64,{base64.b64encode(b).decode('ascii')}"},
                    })
                payload = {"model": model, "messages": [{"role": "user", "content": user_content}], "stream": False}
                req = urllib.request.Request(
                    url, data=json.dumps(payload).encode("utf-8"),
                    headers=self._relay_headers(api_key),
                    method="POST",
                )
                with self._urlopen_safe(req, timeout=150) as resp:
                    res = json.loads(self._read_resp_text(resp))
                return self._extract_image_from_chat_response(res)

            def _fmt_http_exc(exc: Exception) -> str:
                if isinstance(exc, urllib.error.HTTPError):
                    detail = ""
                    try:
                        raw_e = exc.read().decode("utf-8", errors="ignore").strip()
                        if raw_e and not raw_e.lstrip().startswith("<"):
                            detail = raw_e[:220]
                    except Exception:
                        pass
                    return f"HTTP {exc.code}: {detail}" if detail else f"HTTP {exc.code} {exc.reason}"
                return str(exc)

            def _try_images() -> bytes:
                if ref_imgs:
                    # V9.3.0：第 1 步资产垫图同步走 /v1/images/edits multipart 直传（避开 /images/generations 拒收 data URL 的 400 坑）
                    cap = max(1, self._get_image_model_max_refs(model, default=30))
                    return self._images_edits_bytes(prompt, ref_imgs[:cap])
                url = f"{base_url}/images/generations"
                _cfg_sz = (api.get("size") or "auto").strip()
                _std_sz = _RATIO_TO_STD_SIZE.get(_ratio, "1536x1024")
                # ★V9.5.24 严格二选一：绝不同时传 aspect_ratio 与 size（星桥/OpenAI 网关报 422「两者请二选一」）；
                #   400/422 逐级回退改用网关白名单标准尺寸（1536x1024/1024x1536/1024x1024）与 auto，彻底清零 1344x768 非法尺寸。
                candidates = []
                if _cfg_sz not in ("", "auto"):
                    candidates.append({"model": model, "prompt": prompt, "n": 1, "size": _cfg_sz, "response_format": "b64_json"})
                    candidates.append({"model": model, "prompt": prompt, "n": 1, "size": _std_sz})
                else:
                    candidates.append({"model": model, "prompt": prompt, "n": 1, "aspect_ratio": _ratio, "response_format": "b64_json"})
                    candidates.append({"model": model, "prompt": prompt, "n": 1, "size": _std_sz})
                candidates.append({"model": model, "prompt": prompt, "n": 1, "size": "auto"})

                def _post_img(pl):
                    _rq = urllib.request.Request(
                        url, data=json.dumps(pl).encode("utf-8"),
                        headers=self._relay_headers(api_key),
                        method="POST",
                    )
                    with self._urlopen_safe(_rq, timeout=150) as resp:
                        return json.loads(self._read_resp_text(resp))

                res = None
                img_last_err = None
                for ci, pl in enumerate(candidates):
                    try:
                        res = _post_img(pl)
                        break
                    except urllib.error.HTTPError as he:
                        img_last_err = he
                        if he.code in (400, 422) and ci < len(candidates) - 1:
                            continue
                        raise ValueError(_fmt_http_exc(he)) from he
                if res is None:
                    raise ValueError(_fmt_http_exc(img_last_err or RuntimeError("生图请求未返回结果")))
                res = self._resolve_async_task(res, api_key, base_url)
                return self._extract_image_from_generations_res(res, api_key)

            prefer_chat = (provider == "relay_chat") or bool(re.search(r"nano-banana|gemini|gpt-4o", model, re.I))
            order = [("relay_chat", _try_chat), ("relay_images", _try_images)] if prefer_chat else [("relay_images", _try_images), ("relay_chat", _try_chat)]
            # 按模型声明的 endpoints 过滤：生图模型不再白撞 /chat/completions 的 404
            supported = [(p, fn) for p, fn in order if self._model_supports_endpoint(model, "/chat/completions" if p == "relay_chat" else "/images/generations")]
            if supported:
                order = supported
            proto_errs = []
            for p_name, fn in order:
                try:
                    raw = fn()
                    if raw and len(raw) > 100:
                        return self.save_asset_bytes(code, f"{code}.png", raw)
                except Exception as exc:
                    proto_errs.append(f"[{p_name}] {_fmt_http_exc(exc)}")
            raise ValueError(f"生图失败（已自动尝试标准与对话双协议 · 模型={model}）：{' | '.join(proto_errs)}")

    def generate_raw_image_bytes(self, prompt: str, ref_codes: list = None) -> bytes:
        """通过已配置的模型接口生成单张整图并返回原始图片字节（用于素描故事板整图直出与自动切格）。"""
        api = self.state.get("api", {})
        api_key = (api.get("api_key") or "").strip()
        base_url = self._normalize_relay_base(api.get("base_url") or "", api.get("provider", ""))
        model = (api.get("model") or "nano-banana-pro").strip()
        provider = api.get("provider", "relay_images")
        if not api_key or not base_url:
            raise ValueError("请先配置模型拉取地址（Base URL）与 API Key")
        if provider == "gemini":
            url = f"{base_url}/v1beta/models/{urllib.parse.quote(model)}:generateContent?key={urllib.parse.quote(api_key)}"
            body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=150) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            for cand in res.get("candidates", []):
                for pt in cand.get("content", {}).get("parts", []):
                    inl = pt.get("inlineData") or pt.get("inline_data")
                    if inl and inl.get("data"):
                        return base64.b64decode(inl["data"])
            raise ValueError("Gemini 接口未返回图像数据")
        elif provider == "relay_chat":
            url = f"{base_url}/chat/completions"
            payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False}
            body = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers=self._relay_headers(api_key), method="POST")
            with urllib.request.urlopen(req, timeout=150) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            return self._extract_image_from_chat_response(res)
        else:
            url = f"{base_url}/images/generations"
            af = self.state.get("asset_files") or {}
            picked = []
            for rc in (ref_codes or []):
                rec = af.get(str(rc)) or af.get(str(rc).upper())
                if not rec or not rec.get("file"):
                    continue
                try:
                    fp = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
                except Exception:
                    continue
                if fp.exists() and 0 < fp.stat().st_size <= 20 * 1024 * 1024:
                    picked.append((str(rc), fp))
            if picked:
                def _prio(item):
                    c = str(item[0]).upper()
                    return 0 if c.startswith("CHR") else (1 if c.startswith("SCN") else 2)
                cap = max(1, self._get_image_model_max_refs(model, default=4))
                picked = sorted(picked, key=_prio)[:cap]
                return self._images_edits_bytes(prompt, [fp for _, fp in picked])
            _raw_sz = (api.get("size") or "auto").strip()
            _raw_cands = [
                {"model": model, "prompt": prompt, "n": 1, "size": _raw_sz or "auto", "response_format": "b64_json"},
                {"model": model, "prompt": prompt, "n": 1, "size": "1536x1024"},
                {"model": model, "prompt": prompt, "n": 1, "size": "auto"},
            ]
            res = None
            for _ri, _rpl in enumerate(_raw_cands):
                try:
                    req = urllib.request.Request(url, data=json.dumps(_rpl).encode("utf-8"), headers=self._relay_headers(api_key), method="POST")
                    with self._urlopen_safe(req, timeout=150) as resp:
                        res = json.loads(self._read_resp_text(resp))
                    break
                except urllib.error.HTTPError as he:
                    if he.code in (400, 422) and _ri < len(_raw_cands) - 1:
                        continue
                    raise
            res = self._resolve_async_task(res, api_key, base_url)
            item = (res.get("data") or [{}])[0]
            if item.get("b64_json"):
                return base64.b64decode(item["b64_json"])
            if item.get("url"):
                with self._urlopen_safe(urllib.request.Request(item["url"]), timeout=60) as r2:
                    return r2.read()
            raise ValueError("模型接口生图接口未返回 b64_json 或 url")

    def export_static_html(self) -> Path:
        """导出带图纯静态离线 HTML 看板（自动剔除 API Key）。"""
        base_html = bbl.build_html(self.data)
        cards = []
        seen_codes = set()
        name_map = {a["code"]: a.get("name", a["code"]) for a in self.data.get("merged_assets", [])}
        ordered_codes = [a["code"] for a in self.data.get("merged_assets", [])] + [
            c for c in self.state.get("asset_files", {}) if c not in name_map
        ]
        for code in ordered_codes:
            if code in seen_codes:
                continue
            seen_codes.add(code)
            rec = self.state["asset_files"].get(code)
            if rec:
                fp = _ensure_under(self.assets_dir, self.assets_dir / rec["file"])
                if fp.exists():
                    mt = mimetypes.guess_type(str(fp))[0] or "image/png"
                    b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                    label = name_map.get(code, code)
                    cards.append(
                        f'<div style="background:#141925;border:1px solid rgba(255,255,255,.1);border-radius:12px;padding:12px">'
                        f'<div style="font-weight:700;color:#f5a524;margin-bottom:8px">{html.escape(code)} · {html.escape(label)}</div>'
                        f'<img src="data:{mt};base64,{b64}" style="width:100%;border-radius:8px;display:block"></div>'
                    )
        if cards:
            gallery = (
                '<div style="max-width:1280px;margin:24px auto;padding:0 20px">'
                '<h2 style="color:#f5a524;font-weight:700">已锁定视觉资产图册（内嵌离线版）</h2>'
                '<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:16px">'
                + "".join(cards)
                + "</div></div>"
            )
            base_html = base_html.replace("</body>", gallery + "</body>")
        out = _ensure_under(self.exports_dir, self.exports_dir / f"{self.md_path.stem}_带图离线看板.html")
        out.write_text(base_html, encoding="utf-8")
        return out

    def export_markdown(self) -> Path:
        """导出完整项目 Markdown 文档（若工作台内有锁定图片或字幕微调，文末自动附同步记录，绝不含 API Key）。"""
        raw = self._read_md_cached().rstrip()
        extra = []
        assets = self.state.get("asset_files") or {}
        if assets:
            lines = ["### 已锁定本地视觉资产清单"]
            for code, rec in assets.items():
                fname = rec.get("file", "") if isinstance(rec, dict) else str(rec)
                if fname:
                    lines.append(f"- `{code}` → `{fname}`")
            if len(lines) > 1:
                extra.append("\n".join(lines))
        subs = self.state.get("subtitles") or []
        if subs:
            lines = ["### 工作台字幕时间轴快照", "| 段落 | 起(s) | 止(s) | 说话人 | 台词 |", "|---|---|---|---|---|"]
            for s in subs:
                txt = str(s.get("text", "")).replace("|", "｜").replace("\n", " ")
                lines.append(f"| 段{s.get('seg', '')} | {s.get('start', 0)} | {s.get('end', 0)} | {s.get('speaker', '')} | {txt} |")
            extra.append("\n".join(lines))
        if extra:
            raw = raw + "\n\n---\n\n## 迷你工作台导出同步记录（不含 API 密钥）\n\n" + "\n\n".join(extra) + "\n"
        else:
            raw = raw + "\n"
        out = _ensure_under(self.exports_dir, self.exports_dir / f"{self.md_path.stem}_完整文档.md")
        out.write_text(raw, encoding="utf-8")
        return out



    def export_runnable_bundle(self, out_zip: Path = None) -> Path:
        """一键打包本项目的「本地可运行迷你工作台包 (.zip)」：解压后双击即可直接打开本项目，无需拖拽或敲命令。"""
        if out_zip is None:
            out_zip = self.base_dir / f"{self.md_path.stem}_本地迷你工作台.zip"
        out_zip = Path(out_zip).resolve()
        folder = f"{self.md_path.stem}_迷你工作台"
        md_name = self.md_path.name
        script_dir = Path(__file__).resolve().parent
        bbl_path = script_dir / "build_board_lite.py"
        bs_self = Path(__file__).resolve()

        # Pure-ASCII launchers: avoid Windows GBK/UTF-8 garbling on Chinese filenames!
        # board_studio.py auto-detects the project .md in its parent directory when called with no args.
        bat = (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "cd /d \"%~dp0\"\r\n"
            "where python >nul 2>nul && set PY=python || set PY=py -3\r\n"
            "%PY% \"%~dp0scripts\\board_studio.py\"\r\n"
            "if errorlevel 1 pause\r\n"
        )
        cmd_sh = (
            "#!/bin/bash\n"
            "cd \"$(dirname \"$0\")\"\n"
            "python3 \"scripts/board_studio.py\"\n"
        )

        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
            def _add(rel_name: str, data: bytes, exe: bool = False):
                zi = zipfile.ZipInfo(f"{folder}/{rel_name}")
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.create_system = 3
                zi.external_attr = (0o100755 << 16) if exe else (0o100644 << 16)
                zf.writestr(zi, data)

            _add(md_name, self.md_path.read_bytes())
            side_rel = bbl._sidecar_decl(self.md_path.read_text(encoding="utf-8"))
            if side_rel:
                try:
                    cand = _ensure_under(self.base_dir, self.base_dir / side_rel)
                    if cand.exists() and cand.is_file():
                        _add(Path(side_rel).name, cand.read_bytes())
                except ValueError:
                    pass
            _add("scripts/board_studio.py", bs_self.read_bytes())
            if bbl_path.exists():
                _add("scripts/build_board_lite.py", bbl_path.read_bytes())
            _add("一键启动工作台.bat", bat.encode("utf-8"))
            _add("一键启动工作台.command", cmd_sh.encode("utf-8"), exe=True)
        return out_zip


STUDIO_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>漫剧老李 · 迷你工作台</title>
<style>
:root{
  color-scheme:dark;
  --bg:#09090b;
  --surface-1:#111114;
  --surface-2:#16161a;
  --surface-3:#1d1d22;
  --border:rgba(255,255,255,.075);
  --border-hi:rgba(255,255,255,.15);
  --bevel:inset 0 1px 0 rgba(255,255,255,.055);
  --text:#f4f4f5;
  --text-2:#a1a1aa;
  --text-3:#71717a;
  --accent:#46c5d3;
  --accent-soft:rgba(70,197,211,.12);
  --accent-line:rgba(70,197,211,.34);
  --ok:#34d399;
  --ok-soft:rgba(52,211,153,.11);
  --ok-line:rgba(52,211,153,.32);
  --warn:#fb7185;
  --warn-soft:rgba(251,113,133,.11);
  --warn-line:rgba(251,113,133,.32);
  --jy:#60a5fa;
  --jy-soft:rgba(96,165,250,.12);
  --jy-line:rgba(96,165,250,.34);
  --ease:cubic-bezier(.16,1,.3,1);
  --shadow-sm:0 2px 10px rgba(0,0,0,.35);
  --shadow-lg:0 16px 40px rgba(0,0,0,.62);
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
::-webkit-scrollbar{width:6px;height:6px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:rgba(255,255,255,.12);border-radius:999px}
::-webkit-scrollbar-thumb:hover{background:rgba(255,255,255,.22)}
body{
  background:
    radial-gradient(ellipse 75% 40% at 50% -12%, rgba(255,255,255,.055), transparent 70%),
    radial-gradient(ellipse 45% 30% at 15% -5%, rgba(70,197,211,.055), transparent 65%),
    var(--bg);
  color:var(--text);
  font:13.5px/1.6 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","HarmonyOS Sans SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;
  min-height:100vh;
}
.mono{font-family:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;font-variant-numeric:tabular-nums}
.ic{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex-shrink:0}
.ic-sm{width:13.5px;height:13.5px}
.ic-lg{width:18px;height:18px}

/* 顶部极简毛玻璃导航栏 */
header{
  position:sticky;top:0;z-index:40;
  display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:16px;
  padding:13px 28px;
  background:rgba(9,9,11,.78);backdrop-filter:blur(20px) saturate(160%);
  border-bottom:1px solid var(--border);
}
@media(max-width:960px){header{grid-template-columns:1fr;justify-items:start;gap:10px}}
.brand{display:flex;align-items:center;gap:11px;min-width:0}
.brand-mark{
  width:32px;height:32px;border-radius:8px;
  background:var(--surface-2);
  border:1px solid rgba(255,255,255,.14);box-shadow:var(--shadow-sm);
  display:flex;align-items:center;justify-content:center;color:var(--accent);
}
.brand-meta{min-width:0}
.brand-title{font-size:15px;font-weight:650;letter-spacing:-.015em;display:flex;align-items:center;gap:8px;white-space:nowrap}
.brand-sub{font-size:12px;color:var(--text-3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:300px}

.stepper{
  display:inline-flex;align-items:center;gap:3px;padding:3px;
  background:rgba(255,255,255,.035);border:1px solid var(--border);border-radius:12px;
  box-shadow:var(--shadow-sm);
}
.step-btn{
  border:none;background:#16161a;color:#f4f4f5;color:var(--text-2);
  padding:6px 14px;border-radius:8px;cursor:pointer;
  font-size:13.5px;font-weight:550;letter-spacing:-.01em;
  display:inline-flex;align-items:center;gap:7px;transition:all .2s var(--ease);
}
.step-btn:hover{color:var(--text);background:rgba(255,255,255,.04)}
.step-btn.active{
  background:var(--surface-3);color:var(--text);
  box-shadow:var(--shadow-sm);
}
.step-num{
  width:17px;height:17px;border-radius:999px;font-size:11px;font-weight:700;
  display:inline-flex;align-items:center;justify-content:center;
  background:rgba(255,255,255,.08);color:var(--text-2);
}
.step-btn.active .step-num{background:var(--accent);color:#09090b}
.step-cnt{font-size:11px;color:var(--text-3);font-variant-numeric:tabular-nums}
.step-btn.active .step-cnt{color:var(--text-2)}

.head-right{display:flex;align-items:center;justify-content:flex-end;gap:8px}
.save-pill{
  font-size:12px;color:var(--ok);display:inline-flex;align-items:center;gap:5px;
  opacity:0;transition:opacity .25s ease;margin-right:4px;
}
.save-pill.show{opacity:1}

main{max-width:1360px;margin:0 auto;padding:24px 28px 96px}
.pane{display:none;animation:enter .24s var(--ease)}.pane.active{display:block}
@keyframes enter{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}

/* 顶部礼宾式智能引导条 */
.coach{
  display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;
  padding:14px 20px;border-radius:12px;margin-bottom:22px;
  background:var(--surface-2);
  border:1px solid var(--border-hi);box-shadow:var(--shadow-lg);
}
.coach-l{display:flex;align-items:center;gap:13px}
.pulse-dot{
  width:6px;height:6px;border-radius:999px;background:#71717a;
  box-shadow:none;flex-shrink:0;
}
.coach-title{font-size:13.5px;font-weight:600;letter-spacing:-.01em;color:var(--text)}
.coach-sub{font-size:12px;color:var(--text-3);margin-top:1px}

/* 按钮体系：钛白主按钮 + 暗金/冰蓝专属操作 + 极简幽灵按钮 */
.btn{
  display:inline-flex;align-items:center;justify-content:center;gap:6px;
  padding:7.5px 14px;border-radius:8px;font-size:13.5px;font-weight:550;letter-spacing:-.01em;
  border:1px solid var(--border-hi);background:var(--surface-2);color:var(--text);
  box-shadow:var(--shadow-sm);cursor:pointer;text-decoration:none;white-space:nowrap;
  transition:all .16s var(--ease);
}
.btn:hover{background:var(--surface-3);border-color:rgba(255,255,255,.24);transform:translateY(-1px)}
.btn:active{transform:translateY(0)}
.btn.primary{
  background:#f4f4f5;color:#09090b;border-color:transparent;font-weight:650;
  box-shadow:var(--shadow-sm);
}
.btn.primary:hover{background:#ffffff;border-color:transparent}
.btn.accent{
  background:var(--surface-2);color:#09090b;border-color:transparent;font-weight:650;
  box-shadow:var(--shadow-sm);
}
.btn.accent:hover{filter:brightness(1.06)}
.btn.jy{
  background:#3b82f6 !important;color:#ffffff !important;border-color:transparent !important;font-weight:600;
  box-shadow:var(--shadow-sm);
}
.btn.jy:hover{background:#2563eb !important;filter:none}
.btn.ghost{background:transparent;border-color:var(--border);color:var(--text-2);box-shadow:none}
.btn.ghost:hover{background:rgba(255,255,255,.05);color:var(--text);border-color:var(--border-hi)}
.btn.ok{background:var(--ok-soft);border-color:var(--ok-line);color:var(--ok);box-shadow:none}
.btn.sm{padding:5px 10px;font-size:12px;border-radius:8px}
.btn.lg{padding:10px 18px;font-size:13.5px;border-radius:12px}

/* 状态胶囊 */
.pill{
  display:inline-flex;align-items:center;gap:5px;padding:2.5px 9px;border-radius:999px;
  font-size:11px;font-weight:600;border:1px solid var(--border);background:rgba(255,255,255,.04);color:var(--text-2);
}
.pill .dot{width:6px;height:6px;border-radius:999px;background:currentColor}
.pill.ok{background:var(--ok-soft);border-color:var(--ok-line);color:var(--ok)}
.pill.warn{background:var(--warn-soft);border-color:var(--warn-line);color:var(--warn)}
.pill.gold{background:var(--accent-soft);border-color:var(--accent-line);color:var(--accent)}
.pill.jy{background:var(--jy-soft);border-color:var(--jy-line);color:var(--jy)}

/* 整批拖图画廊入口 */
.mega-drop{
  position:relative;border-radius:12px;padding:22px 24px;margin-bottom:20px;
  border:1px dashed rgba(255,255,255,.18);
  background:var(--surface-2);
  display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap;
  cursor:pointer;transition:all .2s var(--ease);
}
.mega-drop:hover,.mega-drop.over{
  border-color:var(--accent-line);
  background:var(--surface-2);
}
.mega-l{display:flex;align-items:center;gap:14px}
.mega-icon{
  width:42px;height:42px;border-radius:12px;
  background:var(--surface-2);border:1px solid var(--border-hi);box-shadow:var(--shadow-sm);
  display:flex;align-items:center;justify-content:center;color:var(--accent);flex-shrink:0;
}
.mega-title{font-size:15px;font-weight:650;letter-spacing:-.015em}
.mega-sub{font-size:12px;color:var(--text-3);margin-top:2px}

.bar-between{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.seg-ctrl{
  display:inline-flex;gap:2px;padding:3px;border-radius:8px;
  background:var(--surface-1);border:1px solid var(--border);
}
.seg-opt{
  border:none;background:#16161a;color:#f4f4f5;color:var(--text-3);padding:5px 12px;border-radius:8px;
  font-size:12px;font-weight:550;cursor:pointer;transition:all .15s;
}
.seg-opt:hover{color:var(--text-2)}
.seg-opt.active{background:var(--surface-3);color:var(--text);box-shadow:var(--shadow-sm)}

/* 美术馆级资产卡片 */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(310px,1fr));gap:18px}
.card{
  background:var(--surface-1);border:1px solid var(--border);border-radius:12px;
  padding:14px;display:flex;flex-direction:column;gap:11px;
  box-shadow:var(--shadow-lg);
  transition:border-color .18s var(--ease), transform .18s var(--ease);
}
.card:hover{border-color:var(--border-hi)}
.card.locked{border-color:var(--ok-line)}
.head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}
.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.code-tag{font-size:12px;font-weight:700;color:var(--accent);padding:2px 7px;border-radius:8px;background:var(--accent-soft)}
.card-name{font-size:13.5px;font-weight:600;letter-spacing:-.01em}

.stage{
  position:relative;aspect-ratio:16/9;border-radius:12px;overflow:hidden;
  background:#0a0a0d;border:1px solid var(--border);
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;
  color:var(--text-3);font-size:12px;text-align:center;padding:12px;cursor:pointer;
  transition:all .18s var(--ease);
}
.stage:hover,.stage.over{border-color:var(--accent-line);background:#0f0f14;color:var(--text-2)}
.stage img{width:100%;height:100%;object-fit:contain;display:block}
.stage-overlay{
  position:absolute;inset:0;background:linear-gradient(180deg,rgba(9,9,11,.55) 0%,transparent 35%,transparent 65%,rgba(9,9,11,.65) 100%);
  opacity:0;transition:opacity .18s ease;display:flex;align-items:flex-start;justify-content:flex-end;padding:8px;gap:6px;
}
.stage:hover .stage-overlay{opacity:1}
.icon-chip{
  width:28px;height:28px;border-radius:8px;border:1px solid rgba(255,255,255,.18);
  background:rgba(9,9,11,.76);backdrop-filter:blur(8px);color:#fff;
  display:inline-flex;align-items:center;justify-content:center;cursor:pointer;
}
.icon-chip:hover{border-color:var(--accent);color:var(--accent)}

details.adv{border-top:1px solid var(--border);padding-top:9px;margin-top:1px}
details.adv summary{
  cursor:pointer;font-size:12px;color:var(--text-3);font-weight:550;list-style:none;
  display:flex;align-items:center;justify-content:space-between;user-select:none;
}
details.adv summary::-webkit-details-marker{display:none}
details.adv summary:hover{color:var(--text-2)}
details.adv[open] summary{color:var(--text);margin-bottom:9px}

textarea,input,select{
  background:#0a0a0d;color:var(--text);border:1px solid var(--border-hi);
  border-radius:8px;padding:8px 11px;font:12.5px/1.55 inherit;width:100%;
  transition:border-color .15s,box-shadow .15s;
}
textarea:focus,input:focus,select:focus{outline:none;border-color:var(--accent-line);box-shadow:0 0 0 2px var(--accent-line)}
textarea{resize:vertical;min-height:84px}
label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--text-2);font-weight:550}

/* 分镜投喂卡 */
.seg-card{
  background:var(--surface-1);border:1px solid var(--border);border-radius:12px;
  padding:20px;margin-bottom:20px;box-shadow:var(--shadow-lg);
}
.seg-grid{display:grid;grid-template-columns:1.15fr .85fr;gap:20px;margin-top:14px}
@media(max-width:940px){.seg-grid{grid-template-columns:1fr}}
.ref-strip{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0 4px}
.ref-chip{
  width:84px;border-radius:8px;border:1px solid var(--ok-line);background:#0b0b0e;
  padding:4px;text-align:center;font-size:11px;font-weight:600;cursor:pointer;transition:transform .14s;
}
.ref-chip:hover{transform:translateY(-1px)}
.ref-chip.missing{border-color:var(--warn-line);color:var(--warn);background:var(--warn-soft)}
.ref-chip img{width:100%;height:44px;object-fit:cover;border-radius:8px;display:block;margin-bottom:3px}
.shot-item{
  padding:11px 14px;border-radius:12px;border:1px solid transparent;
  background:rgba(255,255,255,.026);margin-bottom:8px;font-size:13.5px;line-height:1.68;cursor:pointer;
  transition:all .15s var(--ease);color:#d4d4d8;
}
.seg-more{position:relative;display:inline-block}
.seg-more>summary{list-style:none;cursor:pointer;padding:4px 9px;border-radius:8px;background:#14171f;border:1px solid rgba(255,255,255,.10);color:#a1a1aa;font-size:12px;user-select:none}
.seg-more>summary::-webkit-details-marker{display:none}
.seg-more>summary:hover,.seg-more[open]>summary{border-color:var(--accent-line);color:#f4f4f5}
.seg-more-pop{position:absolute;right:0;top:calc(100% + 6px);z-index:60;min-width:236px;padding:10px;border-radius:12px;background:#111319;border:1px solid rgba(255,255,255,.14);box-shadow:var(--shadow-lg);display:flex;flex-direction:column;gap:8px}
.seg-more-row{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12px;color:#a1a1aa}
.seg-undo-btn{border-color:rgba(250,204,21,.34) !important;color:#fde047 !important}
.shot-item:hover{background:rgba(255,255,255,.045);border-color:var(--border);color:var(--text)}
.shot-item.active{background:var(--accent-soft);border-color:var(--accent-line);color:var(--text)}
.shot-tc{color:var(--accent);font-weight:650;margin-right:6px}

/* 剪映 & 成片双旗舰卡 */
.hero-pair{display:grid;grid-template-columns:1.18fr .82fr;gap:18px;margin-bottom:18px}
@media(max-width:900px){.hero-pair{grid-template-columns:1fr}}
.hero{
  border-radius:12px;padding:22px;display:flex;flex-direction:column;gap:14px;
  background:var(--surface-1);border:1px solid var(--border-hi);
  box-shadow:var(--shadow-lg);
}
.hero.jy{
  background:radial-gradient(circle at 100% 0%,rgba(96,165,250,.11),transparent 55%),var(--surface-1);
  border-color:var(--jy-line);
}
.hero-h{font-size:15px;font-weight:650;letter-spacing:-.02em;display:flex;align-items:center;gap:9px}
.hero-p{font-size:13.5px;color:var(--text-2);margin:0;line-height:1.6}

/* 精密 NLE 双轨时间轴 */
.rhythm-bar{
  display:flex;flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between;
  padding:12px 18px;border-radius:12px;margin-bottom:14px;
  background:var(--surface-1);border:1px solid var(--border);
}
.nle-deck{
  background:#0c0c0f;border:1px solid var(--border-hi);border-radius:12px;
  padding:16px 18px;margin-bottom:18px;overflow-x:auto;box-shadow:var(--shadow-sm);
}
.ruler{
  display:flex;justify-content:space-between;font-size:11px;color:var(--text-3);
  border-bottom:1px solid var(--border);padding-bottom:6px;margin-bottom:12px;
}
.track-row{display:flex;align-items:center;gap:12px;margin-bottom:10px}
.track-id{
  width:46px;flex:0 0 46px;font-size:11px;font-weight:700;text-align:center;
  padding:6px 4px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border);color:var(--text-3);
}
.track-id.v1{color:var(--jy);border-color:var(--jy-line)}
.track-id.t1{color:var(--accent);border-color:var(--accent-line)}
.track-lane{display:flex;gap:6px;align-items:stretch;flex:1;min-height:78px}
.clip-box{
  min-width:190px;background:var(--surface-2);border:1px solid var(--border-hi);
  border-top:2.5px solid var(--text-3);border-radius:8px;padding:10px 12px;
  display:flex;flex-direction:column;justify-content:space-between;gap:7px;
}
.clip-box.has-vid{border-top-color:var(--ok);background:var(--surface-2)}
.trans-node{
  align-self:center;padding:3px 6px;border-radius:8px;
  background:var(--surface-2);border:1px solid var(--border-hi);
}
.sub-lane{
  position:relative;flex:1;height:34px;background:rgba(255,255,255,.02);
  border-radius:8px;border:1px solid var(--border);overflow:hidden;min-width:460px;
}
.sub-bar{
  position:absolute;top:4px;bottom:4px;border-radius:8px;padding:0 7px;
  background:rgba(70,197,211,.16);border:1px solid rgba(70,197,211,.4);
  color:#f3d082;font-size:11px;display:flex;align-items:center;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;
}

table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{border-bottom:1px solid var(--border);padding:8px 8px;text-align:left}
th{color:var(--text-3);font-weight:600;font-size:12px}

/* 居中悬浮极简提示胶囊 */
.toast{
  position:fixed;left:50%;bottom:26px;transform:translateX(-50%);
  background:rgba(24,24,27,.94);backdrop-filter:blur(16px);
  border:1px solid rgba(255,255,255,.16);color:var(--text);
  padding:10px 20px;border-radius:999px;display:none;z-index:99;
  box-shadow:var(--shadow-lg);font-size:13.5px;font-weight:550;
}
.modal{
  position:fixed;inset:0;background:rgba(0,0,0,.72);backdrop-filter:blur(10px);
  display:none;align-items:center;justify-content:center;z-index:70;padding:20px;
}
.modal-box{
  background:var(--surface-1);border:1px solid var(--border-hi);border-radius:12px;
  padding:22px;width:min(540px,100%);display:flex;flex-direction:column;gap:14px;
  box-shadow:var(--shadow-lg);
}
.lightbox-img{max-width:92vw;max-height:86vh;border-radius:12px;border:1px solid var(--border-hi);box-shadow:var(--shadow-lg)}
/* 多版本抽卡池缩略条 */
.pool-strip{display:flex;gap:6px;overflow-x:auto;padding:2px 0 4px}
.pool-thumb{
  position:relative;width:54px;height:32px;border-radius:8px;overflow:hidden;flex:0 0 auto;
  border:1.5px solid var(--border-hi);cursor:pointer;opacity:.68;transition:all .14s;
}
.pool-thumb:hover{opacity:1;border-color:rgba(255,255,255,.35)}
.pool-thumb.active{opacity:1;border-color:var(--accent);box-shadow:var(--shadow-sm)}
.pool-thumb img{width:100%;height:100%;object-fit:cover;display:block}
.pool-ver{position:absolute;left:2px;bottom:1px;font-size:11px;padding:0 3px;border-radius:8px;background:rgba(0,0,0,.75);color:#fff}

/* 故事板预演墙 */
.sb-wall{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px;margin-top:12px}
.sb-card{
  background:#0c0c10;border:1px solid var(--border);border-radius:12px;overflow:hidden;
  display:flex;flex-direction:column;transition:border-color .15s;
}
.sb-card:hover{border-color:var(--border-hi)}
.sb-frame{
  position:relative;aspect-ratio:16/9;background:#070709;border-bottom:1px solid var(--border);
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;
  cursor:pointer;color:var(--text-3);font-size:12px;overflow:hidden;
}
.sb-frame:hover{background:#101016;color:var(--text-2)}
.sb-frame img{width:100%;height:100%;object-fit:cover;display:block}
.sb-tc{position:absolute;left:7px;top:7px;font-size:11px;padding:2px 7px;border-radius:8px;background:rgba(9,9,11,.82);color:var(--accent);border:1px solid rgba(255,255,255,.12)}
.sb-dur{position:absolute;right:7px;top:7px;font-size:11px;padding:2px 6px;border-radius:8px;background:rgba(9,9,11,.82);color:var(--text-2)}
.sb-body{padding:9px 11px;display:flex;flex-direction:column;gap:5px;font-size:12px}
.sb-txt{color:var(--text-2);line-height:1.45;white-space:pre-wrap;word-break:break-word;
  max-height:calc(1.45em * 3);overflow:hidden;cursor:pointer;position:relative;
  transition:max-height .18s ease}
.sb-txt::after{content:"";position:absolute;left:0;right:0;bottom:0;height:1.6em;
  background:linear-gradient(180deg,rgba(12,12,16,0),#0c0c10 78%);pointer-events:none}
.sb-txt.open{max-height:none}
.sb-txt.open::after{display:none}
.sb-more{font-size:11px;color:var(--accent);cursor:pointer;user-select:none;margin-top:2px}
.sb-more:hover{text-decoration:underline}

/* Animatic 电影监视器弹窗 */
.animatic-box{
  background:#09090c;border:1px solid var(--border-hi);border-radius:12px;
  width:min(880px,95vw);padding:18px;display:flex;flex-direction:column;gap:12px;
  box-shadow:var(--shadow-lg);
}
.animatic-screen{
  position:relative;aspect-ratio:16/9;background:#000;border-radius:12px;overflow:hidden;
  border:1px solid var(--border);display:flex;align-items:center;justify-content:center;
}
.animatic-screen img{width:100%;height:100%;object-fit:contain;display:block}
.animatic-fallback{padding:28px 36px;text-align:center;color:var(--text-2);max-width:85%;font-size:15px;line-height:1.7}
.animatic-sub{
  position:absolute;left:50%;bottom:18px;transform:translateX(-50%);
  max-width:86%;padding:7px 16px;border-radius:8px;
  background:rgba(0,0,0,.76);backdrop-filter:blur(6px);color:#fff;
  font-size:18px;font-weight:600;text-align:center;text-shadow:0 1px 3px #000;
}
.animatic-prog{height:4px;background:rgba(255,255,255,.1);border-radius:999px;overflow:hidden}
.animatic-prog-fill{height:100%;background:var(--accent);width:0%;transition:width .1s linear}
.animatic-pills{display:flex;gap:6px;flex-wrap:wrap}

.cat-group{margin-bottom:20px;border:1px solid var(--border);border-radius:12px;background:var(--surface-1);overflow:hidden}
.cat-group>summary{list-style:none;cursor:pointer;display:flex;align-items:center;justify-content:space-between;padding:12px 16px;background:var(--surface-2);border-bottom:1px solid var(--border);font-weight:650;font-size:13.5px;user-select:none}
.cat-group>summary::-webkit-details-marker{display:none}
.cat-group:not([open])>summary{border-bottom:none}
.cat-group-body{padding:14px}
.entity-subhead{grid-column:1/-1;display:flex;align-items:center;gap:8px;padding:6px 10px;border-radius:8px;background:rgba(255,255,255,.03);border:1px solid var(--border);font-size:12px;color:var(--text-2);margin-top:4px}
.entity-subhead strong{color:var(--text);font-size:13.5px}
.var-pill{display:inline-flex;align-items:center;padding:2px 7px;border-radius:8px;font-size:11px;font-weight:600;background:rgba(70,197,211,.14);color:var(--accent);border:1px solid var(--accent-line)}
.var-pill.night{background:rgba(99,102,241,.16);color:#a5b4fc;border-color:rgba(129,140,248,.35)}
.var-pill.day{background:rgba(251,191,36,.15);color:#fcd34d;border-color:rgba(251,191,36,.35)}
.tree-l1{margin-bottom:14px;border:1px solid var(--border);border-radius:12px;background:var(--surface-1);overflow:visible}
.tree-l1>summary{list-style:none;cursor:pointer;display:flex;align-items:center;justify-content:space-between;padding:12px 16px;background:var(--surface-2);font-weight:700;font-size:15px;border-bottom:1px solid var(--border);border-radius:12px 12px 0 0;user-select:none}
.tree-l1>summary::-webkit-details-marker{display:none}
.tree-l1:not([open])>summary{border-bottom:none;border-radius:12px}
.tree-l1-body{padding:12px 14px;display:flex;flex-direction:column;gap:10px}
.tree-l2{border:1px solid var(--border);border-radius:12px;background:rgba(255,255,255,.018);overflow:visible}
.tree-l2>summary{list-style:none;cursor:pointer;display:flex;align-items:center;justify-content:space-between;padding:9px 14px;background:rgba(255,255,255,.025);font-weight:600;font-size:13.5px;color:var(--text-2);border-bottom:1px solid var(--border);border-radius:12px 12px 0 0;user-select:none}
.tree-l2>summary::-webkit-details-marker{display:none}
.tree-l2:not([open])>summary{border-bottom:none;border-radius:12px}
.tree-l2-body{padding:10px;display:flex;flex-direction:column;gap:10px}
.tree-l3{border:1px solid var(--border);border-radius:12px;background:var(--surface-1);overflow:visible}
.tree-l3>summary{list-style:none;cursor:pointer;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:10px 14px;background:var(--surface-2);border-radius:12px 12px 0 0;user-select:none}
.tree-l3:not([open])>summary{border-radius:12px}
.tree-l3>summary::-webkit-details-marker{display:none}
.tree-l3-body{padding:14px;border-top:1px solid var(--border)}
.search-in{padding:6px 11px;border-radius:8px;border:1px solid var(--border);background:var(--surface-2);color:var(--text);font-size:12px;min-width:190px;outline:none}
.search-in:focus{border-color:var(--accent)}
.caret{display:inline-block;transition:transform .15s ease;color:var(--text-3);margin-right:6px;font-size:11px}
details[open]>summary .caret{transform:rotate(90deg)}


.studio-shell{display:block}
.side-rail{display:none}
@media(min-width:1560px){
  .studio-shell{display:grid;grid-template-columns:220px minmax(0,1fr) 244px;gap:18px;max-width:1860px;margin:0 auto;padding:0 18px;align-items:start}
  .studio-shell>main{margin:0;max-width:none;padding-left:0;padding-right:0}
  .side-rail{display:flex;flex-direction:column;gap:12px;position:sticky;top:76px;max-height:calc(100vh - 92px);overflow-y:auto;padding-bottom:16px}
}
.rail-card{background:var(--surface-1);border:1px solid var(--border);border-radius:12px;padding:12px;box-shadow:var(--shadow-sm)}
.rail-title{font-size:12px;font-weight:700;color:var(--text-2);letter-spacing:.02em;margin-bottom:8px;display:flex;align-items:center;justify-content:space-between}
.rail-list{display:flex;flex-direction:column;gap:4px}
.rail-item{display:flex;align-items:center;gap:7px;padding:6px 8px;border-radius:8px;font-size:12px;color:var(--text-2);cursor:pointer;border:1px solid transparent;transition:background .12s}
.rail-item:hover{background:var(--surface-2);color:var(--text);border-color:var(--border)}
.rail-dot{width:7px;height:7px;border-radius:50%;flex-shrink:0}
.rail-dot.ok{background:#34d399}
.rail-dot.warn{background:#f59e0b}
.eco-card{background:var(--surface-2);border:1px solid var(--accent-line);border-radius:12px;padding:13px;position:relative}
.eco-badge{display:inline-block;font-size:11px;font-weight:700;padding:2px 6px;border-radius:8px;background:rgba(70,197,211,.18);color:var(--accent);margin-bottom:6px}
.ref-chip{position:relative}
.tail-rm{position:absolute;top:2px;right:2px;width:16px;height:16px;border-radius:50%;border:none;background:rgba(0,0,0,.78);color:#fca5a5;font-size:11px;line-height:16px;text-align:center;cursor:pointer;padding:0}


select{background-color:#16161a !important;color:#f4f4f5 !important}
select option{background-color:#16161a;color:#f4f4f5}
select optgroup{background-color:#111114;color:#a1a1aa;font-weight:600}


.llm-fab{position:fixed;right:22px;bottom:22px;z-index:920;display:inline-flex;align-items:center;gap:7px;padding:9px 15px;border-radius:999px;background:#161922;color:#e4e4e7;font-weight:600;font-size:13.5px;border:1px solid rgba(70,197,211,.36);cursor:pointer;box-shadow:var(--shadow-lg);transition:transform .16s ease,border-color .16s ease}
.llm-fab:hover{transform:translateY(-2px);border-color:#46c5d3;color:#ffffff}
.llm-drawer{position:fixed;right:22px;bottom:74px;z-index:925;width:min(420px,calc(100vw - 32px));max-height:min(76vh,640px);display:none;flex-direction:column;gap:10px;padding:14px;border-radius:12px;background:#16161b;border:1px solid var(--accent-line);box-shadow:var(--shadow-lg);overflow-y:auto}
.llm-drawer.open{display:flex}
.llm-chips{display:flex;flex-wrap:wrap;gap:6px}
.llm-chip{padding:4px 9px;border-radius:999px;font-size:12px;background:var(--surface-2);color:var(--text-2);border:1px solid var(--border);cursor:pointer}
.llm-chip:hover{border-color:var(--accent-line);color:var(--accent)}

.live-job-bar{display:none;align-items:center;justify-content:space-between;gap:12px;padding:9px 16px;margin-bottom:12px;border-radius:12px;background:rgba(70,197,211,.10);border:1px solid var(--accent-line);font-size:13.5px}
.live-job-bar.err{background:rgba(239,68,68,.12);border-color:rgba(239,68,68,.45)}
.onboard-card{display:none;flex-direction:column;gap:10px;padding:16px 18px;margin-bottom:16px;border-radius:12px;background:var(--surface-2);border:1px solid var(--accent-line)}
.ref-chip{position:relative}
.ref-chip.unchecked{opacity:.38;filter:grayscale(.85)}
.ref-slot-tag{position:absolute;left:4px;top:4px;padding:1px 5px;border-radius:8px;font-size:11px;font-weight:700;background:rgba(20,20,24,.86);color:var(--accent);border:1px solid var(--accent-line);pointer-events:none}
.ref-chk{position:absolute;right:4px;top:4px;width:15px;height:15px;accent-color:var(--accent);cursor:pointer;margin:0;z-index:2}
.rec-api-bar{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:8px 12px;border-radius:8px;background:rgba(255,255,255,.03);border:1px dashed var(--border);font-size:12px;color:var(--text-2)}
.rec-api-bar a{color:var(--accent);text-decoration:none;font-weight:600}
.rec-api-bar a:hover{text-decoration:underline}
.card-job-banner{padding:6px 9px;border-radius:8px;font-size:12px;line-height:1.4;margin-bottom:6px}
.card-job-banner.run{background:rgba(70,197,211,.12);color:var(--accent);border:1px solid var(--accent-line)}
.card-job-banner.fail{background:rgba(239,68,68,.12);color:#fca5a5;border:1px solid rgba(239,68,68,.4)}

/* ===== V9.3.2: 对标极简暗黑工作室 1:1 视觉对齐（纯黑底 + 极细灰线 + 清爽青色主按钮 + 两层顶栏） ===== */
:root{
  --bg:#060709;
  --surface-1:#0c0e12;
  --surface-2:#12151b;
  --surface-3:#191d26;
  --border:rgba(255,255,255,.075);
  --border-hi:rgba(255,255,255,.15);
  --bevel:none;
  --text:#f4f4f5;
  --text-2:#a1a1aa;
  --text-3:#6b7280;
  --accent:#46c5d3;
  --accent-soft:rgba(70,197,211,.12);
  --accent-line:rgba(70,197,211,.36);
}
body{background:#060709;color:var(--text)}
.btn.accent{background:var(--accent);color:#041317;border-color:transparent;font-weight:600;box-shadow:none}
.btn.accent:hover{background:#5ad2df;filter:none}
.btn.primary{background:#222630;color:#f4f4f5;border:1px solid rgba(255,255,255,.16);font-weight:550;box-shadow:none}
.btn.primary:hover{background:#2b303d;border-color:rgba(255,255,255,.28);color:#ffffff;filter:none}
.btn.ghost{background:#12151b;border:1px solid rgba(255,255,255,.09);color:#d4d4d8}
.btn.ghost:hover{background:#1a1e27;border-color:rgba(255,255,255,.18);color:#fff}
.card{background:#0c0e12;border:1px solid rgba(255,255,255,.075);border-radius:12px;box-shadow:none}
.pill.gold{background:rgba(161,161,170,.10);color:#a1a1aa;border-color:rgba(161,161,170,.22)}

/* 两层极简顶栏 */
header.studio-hdr{
  display:flex;flex-direction:column;padding:0;gap:0;
  background:rgba(6,7,9,.92);backdrop-filter:blur(18px);
  border-bottom:1px solid rgba(255,255,255,.075);
}
.hdr-row-1{
  display:flex;align-items:center;justify-content:space-between;gap:12px;
  height:48px;padding:0 22px;border-bottom:1px solid rgba(255,255,255,.06);
}
.hdr-row-2{
  display:flex;align-items:center;justify-content:space-between;gap:16px;
  min-height:54px;padding:6px 22px;flex-wrap:wrap;
}
.hdr-left{display:flex;align-items:center;gap:10px;min-width:0}
.hdr-right{display:flex;align-items:center;gap:7px;flex-wrap:wrap}
.brand-mark{width:28px;height:28px;border-radius:8px;background:#12151b;border:1px solid rgba(255,255,255,.1);box-shadow:none;color:var(--accent)}
.brand-title{font-size:13.5px;font-weight:600;color:#f4f4f5}
.brand-sub{font-size:12px;color:#6b7280;max-width:260px}
.save-inline{display:inline-flex;align-items:center;gap:5px;font-size:11px;color:#6ee7b7;opacity:.9}

/* 带横向连接线的 4 步进度条（1:1 对标参考图） */
.stepper-line{display:flex;align-items:center;gap:6px;flex-wrap:wrap;background:none;border:none;padding:0;box-shadow:none}
.step-conn{width:26px;height:1px;background:rgba(255,255,255,.12);flex-shrink:0}
.step-btn{
  display:flex;align-items:center;gap:8px;padding:5px 10px;border-radius:8px;
  background:transparent;border:1px solid transparent;color:#71717a;cursor:pointer;transition:all .14s;text-align:left;
}
.step-btn:hover{background:rgba(255,255,255,.04);color:#e4e4e7}
.step-btn .step-num{
  width:22px;height:22px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;
  font-size:12px;font-weight:700;background:#181b22;color:#71717a;border:1px solid rgba(255,255,255,.1);flex-shrink:0;
}
.step-btn .step-meta{display:flex;flex-direction:column;line-height:1.25;gap:1px}
.step-btn .step-lbl{font-size:13.5px;font-weight:600;color:#a1a1aa}
.step-btn .step-cnt{font-size:11px;color:#52525b;padding:0;background:none;border:none}
.step-btn.active{background:transparent;border-color:transparent;box-shadow:none}
.step-btn.active .step-num{background:#f4f4f5;color:#060709;border-color:#f4f4f5}
.step-btn.active .step-lbl{color:#ffffff}
.step-btn.active .step-cnt{color:#9ca3af}

/* 画风胶囊（参考图右上角虚线深灰胶囊风格） */
.style-pill-btn{
  display:inline-flex;align-items:center;gap:7px;padding:6px 12px;border-radius:8px;
  background:#0e1116;border:1px dashed rgba(255,255,255,.18);color:#d4d4d8;font-size:12px;cursor:pointer;transition:all .14s;
}
.style-pill-btn:hover{border-color:var(--accent-line);color:#fff;background:#131821}

/* 去掉多余左栏与顶部唠叨横幅，主画布清爽铺开 + 右侧可折叠星桥小助手（1180px 笔记本即可用） */
#leftRail, #coachBar, #ecoSlotRelay{display:none !important}
.studio-shell{
  display:grid;grid-template-columns:minmax(0,1fr);gap:16px;
  max-width:1720px;margin:0 auto;padding:16px 22px 48px;align-items:start;
}
.studio-shell>main{margin:0;max-width:none;padding:0}
#rightRail{display:none}
@media(min-width:1180px){
  .studio-shell:not(.copilot-closed){grid-template-columns:minmax(0,1fr) 316px}
  .studio-shell:not(.copilot-closed) #rightRail{
    display:flex;flex-direction:column;gap:12px;position:sticky;top:114px;
    max-height:calc(100vh - 130px);overflow-y:auto;padding-bottom:12px;
  }
}
.studio-shell.copilot-force-open #rightRail{display:flex;flex-direction:column;gap:12px}
.rail-card{background:#0c0e12;border:1px solid rgba(255,255,255,.08);border-radius:12px;padding:12px;box-shadow:none}
.onboard-card{background:#0c0e12;border:1px solid var(--accent-line);border-radius:12px;box-shadow:none}
.mega-drop{background:#0c0e12;border:1px dashed rgba(255,255,255,.14);border-radius:12px}
.mega-drop:hover,.mega-drop.over{border-color:var(--accent);background:rgba(70,197,211,.05)}


/* ===== V9.3.3: 像素级对齐参考工作室（纯黑底 + 双层极简顶栏 + 默认全宽无挤占 + 抽屉式精修小助手） ===== */
#onboardCard{display:none !important}
header.studio-hdr{background:#060709;border-bottom:1px solid rgba(255,255,255,.075)}
.hdr-row-1{height:50px;padding:0 24px;border-bottom:1px solid rgba(255,255,255,.06)}
.hdr-row-2{min-height:56px;padding:6px 24px}
.brand-stack{display:flex;flex-direction:column;gap:2px;line-height:1.15}
.brand-title{font-size:13.5px;font-weight:600;color:#f4f4f5;letter-spacing:.01em}
.save-inline{display:inline-flex;align-items:center;gap:5px;font-size:11px;color:#71717a}
.save-inline .dot{width:6px;height:6px;border-radius:50%;background:#34d399;display:inline-block}
.step-conn{width:34px;height:1px;background:rgba(255,255,255,.12)}
.step-btn{padding:4px 8px;gap:9px}
.step-btn .step-num{width:24px;height:24px;font-size:12px;background:#14171f;color:#71717a;border:1px solid rgba(255,255,255,.12)}
.step-btn.active .step-num{background:#f4f4f5;color:#060709;border-color:#f4f4f5}
.step-btn .step-lbl{font-size:13.5px;font-weight:600;color:#71717a}
.step-btn.active .step-lbl{color:#ffffff}
.step-btn .step-cnt{font-size:11px;color:#52525b}
.step-btn.active .step-cnt{color:#8b92a0}

/* 右上角虚线项目画风双行胶囊 + 右侧精修小助手按钮 */
.style-pill-btn{
  display:inline-flex;align-items:center;gap:9px;padding:5px 13px;border-radius:12px;
  background:#0a0c10;border:1px dashed rgba(255,255,255,.2);color:#d4d4d8;
  font-size:12px;cursor:pointer;transition:all .14s;text-align:left;line-height:1.2;
}
.style-pill-btn:hover{border-color:var(--accent-line);background:#10141c;color:#fff}
.copilot-top-btn{
  display:inline-flex;align-items:center;gap:6px;padding:7px 14px;border-radius:12px;
  background:#0c1318;border:1px solid rgba(70,197,211,.35);color:#7be3ee;
  font-size:13.5px;font-weight:500;cursor:pointer;transition:all .14s;
}
.copilot-top-btn:hover{background:#112029;border-color:rgba(70,197,211,.6);color:#ffffff}
.copilot-top-btn.is-open{background:var(--accent);color:#041317;border-color:transparent;font-weight:600}

/* 默认 100% 全宽清爽主画布，点击「精修小助手」在任意屏幕宽度均从右侧平滑滑出抽屉 */
.studio-shell{display:block !important;padding:18px 24px 48px;max-width:none}
.studio-shell.copilot-closed #rightRail{display:none !important}
.studio-shell:not(.copilot-closed) #rightRail{
  display:flex !important;flex-direction:column;gap:12px;
  position:fixed !important;top:106px;right:0;bottom:0;
  width:min(376px, 92vw);max-height:none !important;
  background:#0a0c10;border-left:1px solid rgba(70,197,211,.32);
  box-shadow:var(--shadow-sm);
  padding:14px 14px 24px;overflow-y:auto;z-index:95;
}
#copilotBackdrop{
  display:none;position:fixed;inset:106px 0 0 0;background:rgba(0,0,0,.46);
  backdrop-filter:blur(2px);z-index:90;
}
#copilotBackdrop.open{display:block}
.jump-flash{
  outline:2px solid var(--accent) !important;
  box-shadow:var(--shadow-sm);
  transition:box-shadow .25s ease, outline .25s ease;
}
.seg-mini-item{
  display:flex;align-items:flex-start;gap:8px;padding:7px 9px;border-radius:8px;
  background:#11141c;border:1px solid rgba(255,255,255,.07);cursor:pointer;
  transition:border-color .15s,background .15s;
}
.seg-mini-item:hover{border-color:var(--accent-line);background:#151a24}

/* 第一步「原文 + 核心情节 + 本剧出场」1:1 比例与细节对齐 */
.script-grid-v2{display:grid;grid-template-columns:minmax(0,2.15fr) minmax(300px,1fr);gap:16px;align-items:stretch}
.script-main-card{
  background:#0b0d11;border:1px solid rgba(255,255,255,.08);border-radius:12px;
  display:flex;flex-direction:column;min-height:calc(100vh - 154px);overflow:hidden;
}
.script-side-col{display:flex;flex-direction:column;gap:16px}
.script-plot-card{
  background:#0b0d11;border:1px solid rgba(255,255,255,.08);border-radius:12px;
  display:flex;flex-direction:column;flex:1;min-height:380px;overflow:hidden;
}
.script-ent-card{
  background:#0b0d11;border:1px solid rgba(255,255,255,.08);border-radius:12px;
  padding:16px;min-height:140px;
}
.link-cyan{background:none;border:none;color:var(--accent);font-size:13.5px;font-weight:500;cursor:pointer;padding:2px 4px}
.link-cyan:hover{color:#7ce7f3;text-decoration:underline}

/* 全面清除残留暖金/琥珀色高亮，统一克制青灰工作室风格 */
.btn.accent{background:#46c5d3;color:#041317;border-color:transparent}
.btn.accent:hover{background:#5ed4e1}
.tab-btn.active,.chip.active,.seg-chip.active{border-color:rgba(70,197,211,.45);background:rgba(70,197,211,.12);color:#7be3ee}
textarea:focus,input:focus,select:focus{border-color:rgba(70,197,211,.45) !important;box-shadow:0 0 0 2px var(--accent-line)}
@media(max-width:960px){
  .script-grid-v2{grid-template-columns:1fr}
  .studio-shell:not(.copilot-closed){grid-template-columns:1fr}
}


/* ===== V9.4.0: 1:1 参考工作室极简视觉系统（纯黑 Zinc #09090b + 纯白高亮胶囊 + 零杂乱色块） ===== */
:root{
  --bg:#09090b !important;
  --surface:#0f0f12 !important;
  --surface-2:#16161a !important;
  --surface-3:#1f1f24 !important;
  --border:#222227 !important;
  --border-2:#2e2e36 !important;
  --text:#f4f4f5 !important;
  --text-2:#a1a1aa !important;
  --text-3:#71717a !important;
  --accent:#46c5d3 !important;
  --accent-line:rgba(70,197,211,.32) !important;
}
html,body{
  background:#09090b !important;
  color:#f4f4f5 !important;
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Inter",sans-serif !important;
  -webkit-font-smoothing:antialiased;
}
header.studio-hdr{
  background:#09090b !important;
  border-bottom:1px solid #1c1c21 !important;
  backdrop-filter:none !important;
}
.hdr-row-1{
  height:50px !important;
  padding:0 20px !important;
  display:grid !important;
  grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);
  column-gap:10px;
  align-items:center;
  border-bottom:1px solid #16161a !important;
}
.hdr-row-1 .hdr-left{grid-column:1;justify-self:stretch;width:100%;max-width:100%;display:flex;align-items:center;gap:10px;min-width:0;overflow:hidden}
.hdr-row-1 .top-seg-nav{grid-column:2}
.hdr-row-1 .hdr-right{grid-column:3;justify-self:end;display:flex;align-items:center;flex-wrap:nowrap !important;flex-shrink:0;gap:6px}
.ref-logo{
  width:28px;height:28px;display:flex;align-items:center;justify-content:center;
  color:#fafafa;flex-shrink:0;
}
.brand-stack{min-width:0;flex:1 1 auto;overflow:hidden}
.brand-title{font-size:13.5px !important;font-weight:600 !important;color:#fafafa !important;letter-spacing:-0.01em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hdr-row-1 .ep-switch-wrap{flex-shrink:0}
.hdr-row-1 .ref-icon-btn,.hdr-row-1 .ref-api-pill{flex-shrink:0}
@media (max-width:1200px){.hdr-row-1 .brand-stack{display:none}}
@media (max-width:1380px){.hdr-row-1 .ref-api-pill .api-pill-txt{display:none}.hdr-row-1 .ref-api-pill{padding:0 9px}}
/* 1381~1740px：给承接定制胶囊让位，API 胶囊收起模型文字（模型信息仍保留在悬停提示里） */
@media (min-width:1381px) and (max-width:1740px){.hdr-row-1 .ref-api-pill .api-pill-txt{display:none}.hdr-row-1 .ref-api-pill{padding:0 9px}}
@media (max-width:1000px){.hdr-row-1 .top-seg-nav{display:none}}
.save-inline{font-size:11px !important;color:#71717a !important;display:inline-flex;align-items:center;gap:5px}
.save-inline .dot{width:6px;height:6px;border-radius:50%;background:#22c55e;display:inline-block}

/* 顶部居中纯白高亮分段导航（1:1 对齐参考图） */
.top-seg-nav{
  justify-self:center;
  display:inline-flex;align-items:center;gap:2px;
  background:#141417;border:1px solid #222227;
  border-radius:999px;padding:3px;
}
.top-seg-btn{
  border:none;background:transparent;color:#a1a1aa;
  font-size:13.5px;font-weight:500;padding:5px 15px;border-radius:999px;
  cursor:pointer;transition:all .16s ease;white-space:nowrap;
}
.top-seg-btn:hover{color:#f4f4f5}
.top-seg-btn.active{
  background:#ffffff !important;color:#09090b !important;font-weight:600 !important;
  box-shadow:var(--shadow-sm);
}

/* 右上单色图标按钮 + 极简星桥 API 胶囊 */
.ref-icon-btn{
  position:relative;width:32px;height:32px;border-radius:8px;
  background:#121215;border:1px solid #222227;color:#a1a1aa;
  display:inline-flex;align-items:center;justify-content:center;
  cursor:pointer;transition:all .15s ease;
}
.ref-icon-btn:hover{background:#1b1b20;color:#fafafa;border-color:#32323a}
.ref-badge-dot{
  position:absolute;top:-4px;right:-4px;min-width:15px;height:15px;padding:0 4px;
  border-radius:999px;background:#46c5d3;color:#09090b;font-size:11px;font-weight:700;
  display:inline-flex;align-items:center;justify-content:center;
}
.ref-api-pill{
  height:32px;padding:0 11px;border-radius:999px;
  background:#141417;border:1px solid #26262c;color:#e4e4e7;
  display:inline-flex;align-items:center;gap:5px;font-size:12px;font-weight:500;
  cursor:pointer;transition:all .15s ease;white-space:nowrap;
}
.ref-api-pill:hover{background:#1c1c21;border-color:#383842}
.ref-api-pill svg{color:#e4e4e7;flex-shrink:0}
.ref-api-pill .api-pill-txt{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:340px}

/* 顶栏右侧承接定制广告胶囊（填在「预剪辑」与右侧图标之间的空留） */
.hdr-ad-pill{
  height:32px;padding:0 12px;border-radius:999px;
  display:inline-flex;align-items:center;gap:6px;flex-shrink:0;white-space:nowrap;
  background:linear-gradient(135deg,rgba(70,197,211,.15),rgba(70,197,211,.04));
  border:1px dashed rgba(70,197,211,.5);color:#5fd6e4;
  font-size:12px;letter-spacing:.2px;cursor:default;user-select:none;
  transition:border-color .15s ease,background .15s ease;
}
.hdr-ad-pill:hover{border-color:rgba(70,197,211,.85);background:linear-gradient(135deg,rgba(70,197,211,.24),rgba(70,197,211,.07))}
.hdr-ad-pill svg{flex-shrink:0;color:#46c5d3}
.hdr-ad-pill .ad-k{color:#e4e4e7;font-weight:600}
.hdr-ad-pill .ad-v{color:#5fd6e4;font-weight:500}

/* 第二层：极简步骤条 + 右侧虚线项目画风盒 & 精修小助手 */
.hdr-row-2{
  min-height:56px !important;padding:6px 20px !important;
  display:flex !important;align-items:center;justify-content:space-between;gap:12px;
  background:#09090b !important;
}
.stepper-line{display:flex;align-items:center;gap:4px !important}
.step-btn{
  background:transparent !important;border:1px solid transparent !important;
  border-radius:12px !important;padding:5px 12px 5px 8px !important;
  display:inline-flex;align-items:center;gap:9px;cursor:pointer;transition:all .15s ease;
}
.step-btn:hover{background:#121216 !important}
.step-btn.active{
  background:#18181c !important;border-color:#27272e !important;
}
.step-num{
  width:22px !important;height:22px !important;border-radius:50% !important;
  display:inline-flex !important;align-items:center;justify-content:center;
  font-size:12px !important;font-weight:600 !important;
  background:transparent !important;border:1px solid #3f3f46 !important;color:#71717a !important;
}
.step-btn.active .step-num{
  background:#ffffff !important;border-color:#ffffff !important;color:#09090b !important;
}
.step-lbl{font-size:13.5px !important;font-weight:500 !important;color:#a1a1aa !important;line-height:1.2}
.step-btn.active .step-lbl{color:#fafafa !important;font-weight:600 !important}
.step-cnt{font-size:11px !important;color:#52525b !important;line-height:1.2}
.step-btn.active .step-cnt{color:#71717a !important}
.step-conn{width:24px !important;height:1px !important;background:#222227 !important;margin:0 2px !important}

/* 右侧虚线项目画风盒（1:1 复刻参考图） */
.ref-style-box{
  display:inline-flex;align-items:center;gap:9px;
  padding:5px 12px;border-radius:8px;
  background:transparent;border:1px dashed #2e2e36;color:#a1a1aa;
  cursor:pointer;transition:all .15s ease;text-align:left;
}
.ref-style-box:hover{background:#121216;border-color:#46c5d3;color:#f4f4f5}
.ref-style-meta{display:flex;flex-direction:column;gap:1px}
.ref-style-k{font-size:11px;color:#71717a;line-height:1.1}
.ref-style-v{font-size:12px;color:#e4e4e7;font-weight:500;line-height:1.2;max-width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}

/* 右侧精修小助手按钮（1:1 复刻参考图青灰微光按钮） */
.ref-copilot-btn{
  display:inline-flex;align-items:center;gap:6px;
  padding:8px 14px;border-radius:8px;
  background:rgba(70,197,211,.10);border:1px solid rgba(70,197,211,.24);
  color:#6ed7e3;font-size:13.5px;font-weight:500;
  cursor:pointer;transition:all .15s ease;white-space:nowrap;
}
.ref-copilot-btn:hover,.ref-copilot-btn.is-open{
  background:rgba(70,197,211,.18);border-color:rgba(70,197,211,.48);color:#b2eff6;
}

/* 卡片、按钮与表单全面统一为极简纯黑 Zinc 风格 */
.studio-shell{padding:16px 20px 44px !important}
.script-grid-v2{gap:14px !important}
.script-main-card,.script-plot-card,.script-ent-card,.card,.asset-card,.rail-card{
  background:#0f0f12 !important;
  border:1px solid #1e1e23 !important;
  border-radius:12px !important;
  box-shadow:var(--shadow-sm);
}
.btn{
  border-radius:8px !important;font-weight:500 !important;
  box-shadow:var(--shadow-sm);transition:all .15s ease !important;
}
.btn.accent{
  background:#46c5d3 !important;color:#09090b !important;border:1px solid #46c5d3 !important;
  font-weight:600 !important;
}
.btn.accent:hover{background:#5ed3e0 !important;border-color:#5ed3e0 !important}
.btn.primary{background:#222630 !important;color:#f4f4f5 !important;border:1px solid rgba(255,255,255,.16) !important;font-weight:550 !important;box-shadow:none !important}
.btn.primary:hover{background:#2b303d !important;border-color:rgba(255,255,255,.28) !important;color:#ffffff !important}
.btn.ghost{
  background:#18181b !important;color:#d4d4d8 !important;border:1px solid #27272a !important;
}
.btn.ghost:hover{background:#222228 !important;color:#fafafa !important;border-color:#34343c !important}
.pill{
  background:#18181b !important;border:1px solid #27272a !important;color:#a1a1aa !important;
  border-radius:8px !important;font-weight:500 !important;
}
.pill.ok{
  background:rgba(34,197,94,.10) !important;border-color:rgba(34,197,94,.28) !important;color:#4ade80 !important;
}
.pill.gold{
  background:rgba(70,197,211,.10) !important;border-color:rgba(70,197,211,.26) !important;color:#6ed7e3 !important;
}
textarea,input,select{
  background:#141418 !important;border-color:#26262d !important;color:#e4e4e7 !important;
  border-radius:8px !important;
}
#scriptEditor,#corePlotEditor{
  background:transparent !important;border:none !important;border-radius:0 !important;
  color:#e4e4e7 !important;
}
.seg-mini-item{
  background:#141418 !important;border:1px solid #222227 !important;
}
.seg-mini-item:hover{
  background:#19191f !important;border-color:rgba(70,197,211,.36) !important;
}
.link-cyan{color:#46c5d3 !important;font-weight:500 !important;font-size:13.5px !important}
.link-cyan:hover{color:#7be3ee !important}

/* 抽屉式精修小助手同步纯黑高质感 */
.studio-shell:not(.copilot-closed) #rightRail{
  background:#0c0c0f !important;
  border-left:1px solid #23232a !important;
  box-shadow:var(--shadow-lg);
}
@media(max-width:860px){
  .top-seg-nav{display:none}
  .script-grid-v2{grid-template-columns:1fr !important}
}


/* ===== V9.5.0: 极简顶栏选集胶囊与多集列表样式 ===== */
.ep-switch-wrap{
  display:inline-flex;align-items:center;gap:2px;margin-left:8px;
  background:#141417;border:1px solid #232329;border-radius:8px;padding:2px;
}
.ep-nav-arrow{
  width:24px;height:24px;border:none;background:transparent;color:#71717a;
  border-radius:8px;cursor:pointer;font-size:15px;line-height:1;
  display:inline-flex;align-items:center;justify-content:center;transition:all .15s;
}
.ep-nav-arrow:hover{background:#1f1f25;color:#fafafa}
.ep-switch-pill{
  height:24px;padding:0 8px;border:none;background:transparent;color:#e4e4e7;
  border-radius:8px;cursor:pointer;font-size:12px;font-weight:500;
  display:inline-flex;align-items:center;gap:6px;transition:all .15s;white-space:nowrap;
}
.ep-switch-pill:hover{background:#1f1f25;color:#ffffff}
.ep-cnt-meta{font-size:11px;color:#71717a;font-weight:400}
.ep-row-item{
  display:flex;align-items:center;justify-content:space-between;gap:10px;
  padding:9px 12px;border-radius:8px;background:#141418;border:1px solid #222227;
  cursor:pointer;transition:all .15s;
}
.ep-row-item:hover{border-color:#34343f;background:#18181e}
.ep-row-item.active{border-color:rgba(70,197,211,.45);background:rgba(70,197,211,.08)}


/* === V9.5.21 3D 白模预演台（分镜页内置 · 默认收起） === */
.pv3d-drawer{background:#0c0e12;border:1px solid #262b34;border-radius:12px;margin-bottom:14px;overflow:hidden;box-shadow:var(--shadow-lg)}
.pv3d-top{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:8px 12px;background:#111317;border-bottom:1px solid #232830;flex-wrap:wrap}
.pv3d-grp{display:flex;align-items:center;gap:6px;flex-wrap:wrap}
.pv3d-btn{background:#181c24;border:1px solid #282e38;color:#cbd5e1;padding:4px 10px;border-radius:8px;cursor:pointer;font-size:12px;line-height:1.25;white-space:nowrap}
.pv3d-btn:hover{background:#222834;color:#fff;border-color:#3a4352}
.pv3d-btn.active{background:rgba(70,197,211,.18);border-color:#46c5d3;color:#7ef3e5;font-weight:600}
.pv3d-btn.primary{background:#46c5d3;border-color:#46c5d3;color:#06211e;font-weight:600}
.pv3d-btn.rec{background:rgba(239,68,68,.16);border-color:rgba(239,68,68,.5);color:#fca5a5}
.pv3d-btn.rec.recording{background:#dc2626;border-color:#ef4444;color:#fff}
.pv3d-body{display:grid;grid-template-columns:minmax(0,1fr) 285px;min-height:370px}
@media(max-width:960px){.pv3d-body{grid-template-columns:1fr}}
.pv3d-stage-col{display:flex;flex-direction:column;min-width:0;background:#0a0c10}
.pv3d-stage{position:relative;height:320px;background:#0b0e13;overflow:hidden}
#pv3dCanvas{width:100%;height:100%;display:block;cursor:grab}
#pv3dCanvas:active{cursor:grabbing}
.pv3d-mask-l,.pv3d-mask-r{position:absolute;top:0;bottom:0;background:rgba(5,7,10,.76);pointer-events:none;display:none;z-index:4}
.pv3d-mask-l{left:0;border-right:1px dashed rgba(70,197,211,.65)}
.pv3d-mask-r{right:0;border-left:1px dashed rgba(70,197,211,.65)}
.pv3d-hud-tl,.pv3d-hud-tr{position:absolute;top:10px;z-index:6;background:rgba(12,15,20,.78);border:1px solid rgba(255,255,255,.12);padding:3px 9px;border-radius:8px;font-size:12px;pointer-events:none;color:#e2e8f0}
.pv3d-hud-tl{left:10px}.pv3d-hud-tr{right:10px;font-variant-numeric:tabular-nums}
.pv3d-rec-tag{position:absolute;top:40px;right:10px;z-index:7;background:#dc2626;color:#fff;padding:2px 8px;border-radius:8px;font-size:11px;font-weight:600;display:none}
.pv3d-cap{padding:5px 12px;font-size:12px;color:#f5b942;background:#101318;border-top:1px solid #232830;display:flex;justify-content:space-between;gap:8px;white-space:nowrap;overflow:hidden}
.pv3d-ctrl{display:flex;align-items:center;justify-content:space-between;gap:6px;padding:7px 12px;background:#111317;border-top:1px solid #232830;flex-wrap:wrap}
.pv3d-tl{padding:8px 12px;background:#0d1014;border-top:1px solid #232830;display:flex;flex-direction:column;gap:6px}
.pv3d-shots{display:flex;gap:5px;overflow-x:auto;padding-bottom:2px}
.pv3d-cell{min-width:44px;padding:4px 7px;border-radius:8px;background:#171c24;border:1px solid #232830;color:#cbd5e1;font-size:11px;cursor:pointer;text-align:center}
.pv3d-cell.seam{border-bottom:2px solid #eab308}
.pv3d-cell.active{background:#46c5d3;border-color:#46c5d3;color:#06211e;font-weight:700}
.pv3d-insp{background:#111317;border-left:1px solid #232830;padding:12px 12px 68px 12px;display:flex;flex-direction:column;gap:9px;font-size:12px;overflow-y:auto;max-height:470px}
.pv3d-lbl{font-size:11px;font-weight:600;color:#46c5d3;margin-bottom:2px}
.pv3d-box{background:#161920;border:1px solid #232830;border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.5;color:#cbd5e1}
.pv3d-row{display:flex;justify-content:space-between;font-size:11px;padding:3px 0;border-top:1px solid rgba(255,255,255,.06)}

</style></head><body>

<header class="studio-hdr">
  <!-- 第一层：1:1 对齐参考工作室（左极简标识+项目名 / 中纯白高亮胶囊导航 / 右单色图标工具栏） -->
  <div class="hdr-row-1">
    <div class="hdr-left">
      <div class="ref-logo" title="漫剧老李 · 迷你工作室">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M18.178 8c5.096 0 5.096 8 0 8-5.095 0-7.133-8-12.739-8-4.585 0-4.585 8 0 8 5.606 0 7.644-8 12.74-8z"/>
        </svg>
      </div>
      <div class="brand-stack">
        <div class="brand-title" id="projTitle">漫剧老李 · 迷你工作室</div>
        <span id="saveDot" class="save-inline" title="已自动保存至本地"><span class="dot"></span>已保存到本地</span>
      </div>
      <div class="ep-switch-wrap" title="切换分集或一键拆入 10~80 集整本剧本">
        <button type="button" class="ep-nav-arrow" onclick="stepEpisode(-1)" title="上一集">‹</button>
        <button type="button" id="epSwitchBtn" class="ep-switch-pill" onclick="openEpModal()">
          <span id="epSwitchLbl">第 01 集</span>
          <span id="epCountMeta" class="ep-cnt-meta">共 1 集</span>
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"/></svg>
        </button>
        <button type="button" class="ep-nav-arrow" onclick="stepEpisode(1)" title="下一集">›</button>
      </div>
    </div>

    <nav class="top-seg-nav" aria-label="主视图切换">
      <button class="top-seg-btn active" data-tab="script" onclick="jumpTab('script')">剧情</button>
      <button class="top-seg-btn" data-tab="assets" onclick="jumpTab('assets')">资产</button>
      <button class="top-seg-btn" data-tab="feed" onclick="jumpTab('feed')">分镜</button>
      <button class="top-seg-btn" data-tab="edit" onclick="jumpTab('edit')">预剪辑</button>
    </nav>

    <div class="hdr-right" style="gap:6px">
      <span id="adCustomPill" class="hdr-ad-pill" title="漫剧老李 · 承接漫剧 Skill 定制 &amp; 迷你工作台定制：功能改造 / 新增模块 / 流程适配 / 界面换皮，有需要来找我聊">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2l2.1 6.3L20.4 10l-6.3 1.7L12 18l-2.1-6.3L3.6 10l6.3-1.7z"/></svg>
        <span class="ad-k">承接定制</span><span class="ad-v">Skill / 工作台</span>
      </span>
      <button id="autoRunBtn" class="ref-icon-btn" onclick="openAutoRunModal()" title="一键全自动：补资产图 → 逐段生视频 → 粗剪">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
      </button>
      <button id="jobsBtn" class="ref-icon-btn" onclick="openJobsModal()" title="查看后台生成任务">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>
        <span id="jobsRunCnt" class="ref-badge-dot" style="display:none">0</span>
      </button>
      <button id="cfgToggleBtn" class="ref-icon-btn" data-tab="cfg" onclick="toggleCfgTab()" title="交付导出与工作台设置">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09a1.65 1.65 0 0 0 1.51-1 1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>
        <span id="cfgToggleLbl" style="display:none">交付与设置</span>
      </button>
      <button id="relayStatusPill" class="ref-api-pill" onclick="openApiModal()" title="配置星桥（sen.tk66.cn）单 Key 接口">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>
        <span>星桥 API</span>
      </button>
      <button class="ref-icon-btn" title="使用说明" onclick="document.getElementById('guideModal').style.display='flex'">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
      </button>
    </div>
  </div>

  <!-- 第二层：1:1 极简带连接线 4 步进度条 + 右侧虚线项目画风胶囊与精修小助手 -->
  <div class="hdr-row-2">
    <nav class="stepper-line">
      <button class="step-btn active" data-tab="script" onclick="switchTab('script',this)">
        <span class="step-num">1</span>
        <span class="step-meta"><span class="step-lbl">剧情</span><span class="step-cnt" id="cnt-script">已就绪</span></span>
      </button>
      <span class="step-conn"></span>
      <button class="step-btn" data-tab="assets" onclick="switchTab('assets',this)">
        <span class="step-num">2</span>
        <span class="step-meta"><span class="step-lbl">资产</span><span class="step-cnt mono" id="cnt-assets">0/0</span></span>
      </button>
      <span class="step-conn"></span>
      <button class="step-btn" data-tab="feed" onclick="switchTab('feed',this)">
        <span class="step-num">3</span>
        <span class="step-meta"><span class="step-lbl">分镜</span><span class="step-cnt mono" id="cnt-vid">0/0</span></span>
      </button>
      <span class="step-conn"></span>
      <button class="step-btn" data-tab="edit" onclick="switchTab('edit',this)">
        <span class="step-num">4</span>
        <span class="step-meta"><span class="step-lbl">预剪辑</span><span class="step-cnt">粗剪导出</span></span>
      </button>
    </nav>

    <div class="hdr-right" style="gap:10px">
      <button id="styleLockPill" class="ref-style-box" onclick="openStyleModal()" title="点击锁定或切换全局项目画风">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/></svg>
        <span class="ref-style-meta">
          <span class="ref-style-k">项目画风</span>
          <span class="ref-style-v" id="styleLockVal">未选定</span>
        </span>
      </button>
      <button id="copilotToggleBtn" class="ref-copilot-btn" onclick="toggleCopilotDrawer()" title="展开或收起右侧星桥精修小助手">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9L12 3z"/><path d="M19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8L19 16z"/></svg>
        <span>精修小助手</span>
      </button>
    </div>
  </div>
</header>

<div class="studio-shell copilot-closed">
<aside class="side-rail" id="leftRail">
  <div class="rail-card">
    <div class="rail-title"><span id="leftRailTitle">项目大纲导航</span><span id="leftRailBadge" class="pill mono">0</span></div>
    <div id="leftRailList" class="rail-list"></div>
  </div>
  <div class="rail-card">
    <div class="rail-title">本集制作仪表盘</div>
    <div id="leftRailStats" style="display:flex;flex-direction:column;gap:6px;font-size:12px;color:var(--text-2)"></div>
  </div>
</aside>

<main>
  <!-- 全屏通用实时任务进度横条（任意屏幕尺寸一眼可见运行中/失败状态） -->
  <div id="liveJobBar" class="live-job-bar">
    <div id="liveJobMsg" style="display:flex;align-items:center;gap:8px;min-width:0;overflow:hidden;text-overflow:ellipsis"></div>
    <div class="row" style="gap:6px;flex-shrink:0">
      <button class="btn sm ghost" onclick="openJobsModal()">查看任务详情</button>
    </div>
  </div>

  <!-- 首次使用 10 秒极速接入引导卡（填完 Key 保存后自动收起） -->
  <div id="onboardCard" class="onboard-card" style="display:none">
    <div class="head" style="margin:0">
      <div>
        <strong style="font-size:15px;color:var(--text)">首次使用 · 贴入 API Key 即可一键出图/生视频</strong>
        <div style="font-size:12px;color:var(--text-3);margin-top:2px">已默认选好推荐接口地址，无需配置复杂协议；保存后自动拉取最新实时模型列表。</div>
      </div>
      <button class="btn sm ghost" onclick="document.getElementById('onboardCard').style.display='none'">稍后再配</button>
    </div>
    <div class="row" style="gap:10px;flex-wrap:wrap">
      <label style="flex:1.5;min-width:280px;margin:0"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg> 星桥一站式 API Key（sen.tk66.cn · 一套密钥通吃生图 / 生视频 / 语言模型改剧本）
        <input id="obMediaKey" type="password" placeholder="粘贴星桥 sen.tk66.cn 的 sk-... 密钥（新开剧集自动记住，无需重填）">
      </label>
      <button class="btn accent" style="align-self:flex-end;height:38px" onclick="saveOnboardKeys()">保存并拉取模型</button>
    </div>
    <div class="rec-api-bar">
      <span>星桥一站式通道（生图 · 生视频 · 语言模型全通）：</span>
      <div class="row" style="gap:14px">
        <a href="https://sen.tk66.cn" target="_blank" rel="noopener">前往星桥获取 Key · sen.tk66.cn ↗</a>
        <a href="javascript:void(0)" onclick="openApiModal()" style="color:var(--text-3)">自定义接口地址</a>
      </div>
    </div>
  </div>

  <!-- 礼宾式下一步引导条 -->
  <div class="coach" id="coachBar">
    <div class="coach-l">
      <span class="pulse-dot"></span>
      <div>
        <div class="coach-title" id="coachMsg">正在读取项目进度…</div>
        <div class="coach-sub" id="coachHint"></div>
      </div>
    </div>
    <div id="coachAction"></div>
  </div>

  <!-- STEP 1: 剧本（左2/3原文编辑 + 右上核心情节 + 右下出场资产） -->
  <section id="pane-script" class="pane active">
    <div class="script-grid-v2">
      <!-- 左侧主区：原文编辑器 -->
      <div class="script-main-card">
        <div class="head" style="padding:14px 18px;border-bottom:1px solid rgba(255,255,255,.07);margin:0;flex-wrap:wrap;gap:8px">
          <div class="row" style="gap:8px">
            <strong style="font-size:15px;font-weight:600;color:#f4f4f5">原文</strong>
            <span id="scriptEpBadge" class="pill gold" style="font-size:11px;cursor:pointer" onclick="openEpModal()" title="点击切换或管理全剧分集">EP01 · 第1集</span>
            <span id="scriptWordCnt" class="pill mono" style="background:#14171f;color:#8b92a0;border-color:rgba(255,255,255,.08)">0 字</span>
          </div>
          <div class="row" style="gap:6px;flex-wrap:wrap">
            <button class="btn sm ghost" onclick="importScriptFile()">导入文件</button>
            <button class="btn sm ghost" id="scriptUndoBtn" style="display:none" onclick="undoScriptEdit()">撤销改写</button>
            <button class="btn sm ghost" style="border-color:var(--accent-line);color:#7be3ee" onclick="openScriptAiBar()"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><path d="M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6-5.6-1.9 5.6-1.9z"/></svg> AI 改剧本</button>
            <button class="btn sm accent" onclick="saveScriptAll()">保存</button>
          </div>
        </div>
        <div id="scriptAiBar" style="display:none;padding:10px 16px;background:var(--surface-2);border-bottom:1px solid var(--border);flex-direction:column;gap:8px">
          <div class="row" style="gap:6px;flex-wrap:wrap">
            <span style="font-size:12px;color:var(--text-3)">快捷改写指令：</span>
            <button class="btn sm ghost" onclick="runScriptAi('rewrite','把所有台词改成接地气真人大白话，去掉书面腔和翻译腔，保留原剧情与人物')">去机械化大白话</button>
            <button class="btn sm ghost" onclick="runScriptAi('rewrite','压缩前30秒铺垫，前3句直接抛强冲突和钩子，节奏加快一档')">压缩节奏强钩子</button>
            <button class="btn sm ghost" onclick="runScriptAi('rewrite','不改原台词和剧情，逐句补足人物微表情、眼神落点与△动作调度，方便直接转分镜')">补足神态与△动作</button>
            <button class="btn sm ghost" onclick="runScriptAi('generate','')"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><path d="M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6-5.6-1.9 5.6-1.9z"/></svg> 无剧本？按下方点子生成一集</button>
          </div>
          <div class="row" style="gap:8px">
            <input id="scriptAiInput" style="flex:1" placeholder="输入你的改剧本要求或故事梗概（调用星桥语言模型，单 Key 直连）…">
            <button class="btn sm accent" id="scriptAiGoBtn" onclick="runScriptAi('rewrite', document.getElementById('scriptAiInput').value)">执行改写</button>
            <button class="btn sm ghost" onclick="document.getElementById('scriptAiBar').style.display='none'">收起</button>
          </div>
        </div>
        <div id="scriptEmptyState" style="display:none;flex:1;flex-direction:column;align-items:center;justify-content:center;padding:48px 24px;text-align:center;gap:12px"
             ondragover="event.preventDefault();this.style.background='rgba(70,197,211,.05)'"
             ondragleave="this.style.background=''"
             ondrop="onDropScriptFile(event)">
          <div style="width:46px;height:46px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border);display:flex;align-items:center;justify-content:center;font-size:18px"><svg class="ic" style="width:18px;height:18px" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg></div>
          <div style="font-size:18px;font-weight:700;color:var(--text)">从一段故事开始</div>
          <div style="font-size:13.5px;color:var(--text-3);max-width:360px;line-height:1.6">粘贴小说或剧本原文，也可以把 .txt / .md 文件直接拖到这里；随后进入第二步定资产、第三步生成视频。</div>
          <div class="row" style="gap:10px;margin-top:6px">
            <button class="btn accent" onclick="focusScriptEditor()">输入或粘贴原文</button>
            <button class="btn ghost" onclick="importScriptFile()">导入文件</button>
            <button class="btn ghost" onclick="openScriptAiBar(true)"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><path d="M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6-5.6-1.9 5.6-1.9z"/></svg> 没有剧本？去生成</button>
          </div>
        </div>
        <textarea id="scriptEditor"
                  style="flex:1;min-height:490px;border:none;border-radius:0;background:transparent;padding:16px 18px;font-size:13.5px;line-height:1.85;resize:vertical"
                  placeholder="在这里粘贴或直接修改本集剧本原文…"
                  oninput="onScriptInput()"
                  ondragover="event.preventDefault()"
                  ondrop="onDropScriptFile(event)"></textarea>
      </div>

      <!-- 右侧栏：核心情节 + 本剧出场 -->
      <div class="script-side-col">
        <div class="script-plot-card">
          <div class="head" style="padding:14px 16px;border-bottom:1px solid rgba(255,255,255,.07);margin:0">
            <strong style="font-size:15px;font-weight:600;color:#f4f4f5">核心情节</strong>
            <button class="btn sm ghost" id="extractPlotBtn" onclick="runScriptAi('extract_plot','')">提取核心情节</button>
          </div>
          <textarea id="corePlotEditor"
                    style="flex:1;width:100%;min-height:175px;border:none;border-radius:0;background:transparent;padding:13px 16px;font-size:13.5px;line-height:1.75;color:#d4d4d8;resize:vertical"
                    placeholder="生成后的故事核心情节会显示在这里，可手动修改"
                    onchange="saveScriptAll(true)"></textarea>
        </div>

        <div class="script-ent-card">
          <div class="head" style="margin-bottom:8px">
            <strong style="font-size:15px;font-weight:600;color:#f4f4f5">本剧出场</strong>
            <button class="link-cyan" onclick="jumpTab('assets')">管理资产 →</button>
          </div>
          <div style="font-size:11px;color:#71717a;margin-bottom:8px">点击任意角色/场景/道具，直接跳到对应资产卡</div>
          <div id="scriptEntitiesBox" style="display:flex;flex-direction:column;gap:8px;font-size:13.5px;color:#6b7280">
            提取资产后，这里会汇总角色、场景和物品。
          </div>
        </div>

        <div class="script-ent-card">
          <div class="head" style="margin-bottom:8px">
            <strong style="font-size:15px;font-weight:600;color:#f4f4f5">分镜段落速览</strong>
            <button class="link-cyan" onclick="jumpTab('feed')">进入分镜 →</button>
          </div>
          <div id="scriptSegsBox" style="display:flex;flex-direction:column;gap:6px;font-size:12px;color:#8b92a0">
            暂无分镜段落
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- STEP 2: 定资产（含角色参考音色音频） -->
  <section id="pane-assets" class="pane">
    <div class="mega-drop" id="megaDrop"
         onclick="document.getElementById('batchInput').click()"
         ondragover="event.preventDefault();this.classList.add('over')"
         ondragleave="this.classList.remove('over')"
         ondrop="onMegaDrop(event)">
      <div class="mega-l">
        <div class="mega-icon">
          <svg class="ic ic-lg" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>
        </div>
        <div>
          <div class="mega-title">支持双通道入图：站内 API 一键生成，或复制提示词外部出图后整批拖入</div>
          <div class="mega-sub">整批拖入任意顺序图片会自动按「图1 / 图2 / 角色名」归位；也可直接点右侧一键按依赖链补齐全部缺图</div>
        </div>
      </div>
      <div class="row" onclick="event.stopPropagation()">
        <button class="btn accent" onclick="batchGenerateAPI()">一键生成全部缺图</button>
        <button class="btn primary" onclick="document.getElementById('batchInput').click()">批量导入本地图</button>
      </div>
      <input id="batchInput" type="file" multiple accept="image/*" style="display:none" onchange="batchUpload(this.files)">
    </div>

    <div id="unassignedBox" style="margin-bottom:18px;display:none;border-color:var(--accent-line)" class="card">
      <div class="head"><strong style="font-size:13.5px">待归位图片（文件名未标注图号，选择目标位置即可绑定）</strong></div>
      <div id="unassignedList" class="row"></div>
    </div>

    <div class="bar-between" style="flex-wrap:wrap;gap:10px">
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <div class="seg-ctrl" id="assetScopeTabs" title="主角定妆板与音色全剧共享，无需每集重传；切「仅看本集出场」可快速聚焦本集角色与场景">
          <button class="seg-opt active" onclick="setAssetScope('all',this)">全剧共享库</button>
          <button class="seg-opt" onclick="setAssetScope('ep',this)">仅看本集出场</button>
        </div>
        <div class="seg-ctrl" id="assetCatTabs">
          <button class="seg-opt active" onclick="setAssetCat('all',this)">全部分类</button>
          <button class="seg-opt" onclick="setAssetCat('char',this)">人物资产</button>
          <button class="seg-opt" onclick="setAssetCat('scene',this)">场景资产</button>
          <button class="seg-opt" onclick="setAssetCat('prop',this)">道具资产</button>
        </div>
        <div class="seg-ctrl">
          <button class="seg-opt active" onclick="setAssetFilter('all',this)">全部状态</button>
          <button class="seg-opt" onclick="setAssetFilter('missing',this)">仅看缺图</button>
          <button class="seg-opt" onclick="setAssetFilter('ready',this)">已放好</button>
        </div>
      </div>
      <div class="row" style="gap:8px;flex-wrap:wrap">
        <div class="row" style="gap:5px;padding:3px 8px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border)">
          <span style="font-size:12px;color:var(--text-3);white-space:nowrap">生图模型</span>
          <select id="inlineImgModel" style="width:auto;max-width:210px;padding:3px 6px;font-size:12px;border:none;background:#16161a;color:#f4f4f5" onchange="quickSwitchModel('image', this.value)"></select>
          <button class="btn sm ghost" style="padding:2px 6px;font-size:11px" title="从模型接口拉取最新模型列表" onclick="quickPullModels()">拉取</button>
        </div>
        <input id="assetSearch" class="search-in" placeholder="搜角色 / 场景 / 日夜 / 形态 / 图号…" oninput="renderAssets()">
        <span id="assetStats" class="pill gold mono">0 / 0</span>
      </div>
    </div>
    <div id="assetGrid"></div>
  </section>

  <!-- STEP 2: 打包跑视频 -->
  <section id="pane-feed" class="pane">
    <div class="bar-between" style="background:var(--surface-1);padding:14px 18px;border-radius:12px;border:1px solid var(--border);box-shadow:var(--bevel);margin-bottom:12px;flex-wrap:wrap;gap:10px">
      <div>
        <div style="font-weight:600;font-size:13.5px">视频提示词分级管理 & 批量投喂（每段 15s/30s 整段一次生成，段内 2–3s 切镜由模型自动完成）</div>
        <div style="color:var(--text-3);font-size:12px;margin-top:3px">
          常用视频模型通道：<span class="pill" style="margin-right:4px">火山 2.5 官方/通道</span><span class="pill" style="margin-right:4px">火山 2.0 通道</span><span class="pill" style="margin-right:4px">wan3.0 通道</span><span class="pill" style="margin-right:4px">mini H3</span><span class="pill">Muse 30s/60s</span>
        </div>
      </div>
      <div class="row">
        <button class="btn ghost sm" id="pv3dToggleBtn" type="button" onclick="togglePrevis3D()" title="展开轻量化 3D 白模预演台：检查 180° 轴线、跨段站位接点，并支持一键导出白模参考视频与关键帧">3D 白模预演</button>
        <a class="btn ghost sm" href="https://sen.tk66.cn" target="_blank" rel="noopener">前往 sen.tk66.cn 跑视频 ↗</a>
        <a class="btn primary" href="/api/download_all_seg_packs">
          <svg class="ic ic-sm" viewBox="0 0 24 24"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>打包全集投喂 ZIP
        </a>
      </div>
    </div>
    <div class="bar-between" style="margin-bottom:12px;flex-wrap:wrap;gap:8px">
      <div class="row" id="feedEpTabs" style="gap:6px;flex-wrap:wrap"></div>
      <div class="row" style="gap:6px;flex-wrap:wrap">
        <div class="row" style="gap:5px;padding:3px 8px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border)">
          <span style="font-size:12px;color:var(--text-3);white-space:nowrap">默认视频模型</span>
          <select id="inlineVidModel" style="width:auto;max-width:210px;padding:3px 6px;font-size:12px;border:none;background:#16161a;color:#f4f4f5" onchange="quickSwitchModel('video', this.value)"></select>
          <button class="btn sm ghost" style="padding:2px 6px;font-size:11px" title="从模型接口拉取最新模型列表" onclick="quickPullModels()">拉取</button>
        </div>
        <label style="display:inline-flex;align-items:center;gap:5px;font-size:12px;color:var(--text-2);margin:0;cursor:pointer;padding:3px 8px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border)" title="当你的模型接口暂未配置私有 media_id 上传接口时，勾选此项可先跳过参考图直接纯文生视频">
          <input id="vidTextOnly" type="checkbox" style="width:13px;height:13px;accent-color:var(--accent)"><span>暂不传图(纯文生)</span>
        </label>
        <input id="feedSearch" class="search-in" placeholder="搜段号 / 场景 / 人物 / 台词…" oninput="renderFeed()">
        <button class="btn sm ghost" onclick="toggleFeedTree(true)">全部展开</button>
        <button class="btn sm ghost" onclick="toggleFeedTree(false)">全部折叠</button>
      </div>
    </div>
    <!-- V9.5.21 轻量化 3D 白模预演台（默认收起 · 零打扰） -->
    <div id="previs3dDrawer" class="pv3d-drawer" style="display:none">
      <div class="pv3d-top">
        <div class="pv3d-grp">
          <button class="pv3d-btn active" id="pv3dModeDirector" type="button" onclick="pv3dSetMode('director')">导演机位</button>
          <button class="pv3d-btn" id="pv3dModeTop" type="button" onclick="pv3dSetMode('top')">俯视</button>
          <button class="pv3d-btn" id="pv3dModeOrbit" type="button" onclick="pv3dSetMode('orbit')">绕看</button>
          <button class="pv3d-btn" id="pv3dModeFocus" type="button" onclick="pv3dSetMode('focus')">关注点</button>
          <span style="width:1px;height:16px;background:#282e38;margin:0 2px"></span>
          <button class="pv3d-btn active" id="pv3dAsp169" type="button" onclick="pv3dSetAspect('16:9')">16:9</button>
          <button class="pv3d-btn" id="pv3dAsp219" type="button" onclick="pv3dSetAspect('21:9')">21:9</button>
          <button class="pv3d-btn" id="pv3dAsp916" type="button" onclick="pv3dSetAspect('9:16')">9:16</button>
          <button class="pv3d-btn active" id="pv3dAxisBtn" type="button" onclick="pv3dToggleAxis()">180°轴线</button>
          <button class="pv3d-btn active" id="pv3dSpaceLockBtn" type="button" onclick="pv3dToggleSpaceLock()" title="同场景（相同 SCN）跨段自动继承首段站位/布景锚/机位侧，避免换段人物跳位；关闭则各段按自身声明独立渲染（允许有意换景/换机位）">跨段锁空间</button>
          <button class="pv3d-btn active" id="pv3dLblBtn" type="button" onclick="pv3dToggleLabels()" title="开关白模人物/布景悬浮名牌（录制或截图输出给模型时自动隐藏，零文字污染）">标签</button>
          <label style="display:inline-flex;align-items:center;gap:4px;font-size:11px;color:#94a3b8;padding:0 4px;" title="调整3D白模悬浮名牌字号">
            <span>字号</span>
            <input id="pv3dLblScale" type="range" min="0.5" max="1.5" step="0.05" value="0.85" style="width:54px;accent-color:#46c5d3;cursor:pointer" oninput="pv3dSetLabelScale(this.value)">
          </label>
        </div>
        <div class="pv3d-grp">
          <button class="pv3d-btn" type="button" onclick="pv3dReloadFromSegments()" title="修改分镜文字后点此同步最新白模">刷新白模</button>
          <button class="pv3d-btn" type="button" onclick="pv3dSnapPng()">截关键帧 PNG</button>
          <button class="pv3d-btn rec" id="pv3dRecBtn" type="button" onclick="pv3dToggleRecord()">● 录制本段参考视频</button>
          <button class="pv3d-btn" type="button" onclick="togglePrevis3D()">收起</button>
        </div>
      </div>
      <div class="pv3d-body">
        <div class="pv3d-stage-col">
          <div class="pv3d-stage" id="pv3dStageBox">
            <canvas id="pv3dCanvas"></canvas>
            <div class="pv3d-mask-l" id="pv3dMaskL"></div>
            <div class="pv3d-mask-r" id="pv3dMaskR"></div>
            <div class="pv3d-hud-tl" id="pv3dHudTL">段1 · S01</div>
            <div class="pv3d-hud-tr" id="pv3dHudTR">00:00:00</div>
            <div class="pv3d-rec-tag" id="pv3dRecTag">REC 00:00</div>
          </div>
          <div class="pv3d-cap">
            <span id="pv3dCapAct" style="overflow:hidden;text-overflow:ellipsis">动作：等待解析当前集分镜…</span>
            <span id="pv3dCapSeam" style="color:#8b95a5;flex-shrink:0">轴线安全</span>
          </div>
          <div class="pv3d-ctrl">
            <div class="pv3d-grp">
              <button class="pv3d-btn primary" id="pv3dPlayBtn" type="button" onclick="pv3dTogglePlay()">▶ 播放</button>
              <button class="pv3d-btn" type="button" onclick="pv3dStepShot(-1)">上镜</button>
              <button class="pv3d-btn" type="button" onclick="pv3dStepFrame(-1)">-1 帧</button>
              <button class="pv3d-btn" type="button" onclick="pv3dStepFrame(1)">+1 帧</button>
              <button class="pv3d-btn" type="button" onclick="pv3dStepShot(1)">下镜</button>
              <button class="pv3d-btn" id="pv3dLoopBtn" type="button" onclick="pv3dToggleLoop()">循环本镜</button>
              <button class="pv3d-btn" id="pv3dSeamBtn" type="button" onclick="pv3dToggleSeam()">回看接点</button>
            </div>
            <div class="pv3d-grp">
              <select id="pv3dSpeed" style="background:#181c24;border:1px solid #282e38;color:#e2e8f0;border-radius:8px;padding:3px 6px;font-size:12px" onchange="pv3dSetSpeed(this.value)">
                <option value="0.5">0.5x</option><option value="1" selected>1x</option><option value="1.5">1.5x</option>
              </select>
            </div>
          </div>
          <div class="pv3d-tl">
            <div style="display:flex;align-items:center;gap:8px">
              <span id="pv3dCurT" style="font-size:11px;color:#8b95a5;width:38px">00:00</span>
              <input id="pv3dScrub" type="range" min="0" max="100" value="0" step="1" style="flex:1;accent-color:#46c5d3" oninput="pv3dSeek(this.value/10)">
              <span id="pv3dTotT" style="font-size:11px;color:#8b95a5;width:38px;text-align:right">00:10</span>
            </div>
            <div class="pv3d-shots" id="pv3dSegRow"></div>
            <div class="pv3d-shots" id="pv3dShotRow"></div>
          </div>
        </div>
        <aside class="pv3d-insp">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center">
              <span id="pv3dInspMeta" style="font-size:11px;color:#46c5d3;font-weight:600">段1 / S01</span>
              <span id="pv3dInspTag" style="font-size:11px;padding:1px 6px;border-radius:8px;background:rgba(34,197,94,.16);color:#4ade80">PASS</span>
            </div>
            <div id="pv3dInspSpec" style="font-size:13.5px;font-weight:600;color:#f8fafc;margin-top:4px">中景 · 35mm · 平视 · 缓推</div>
          </div>
          <div class="pv3d-box">
            <div class="pv3d-lbl">本镜画面与站位</div>
            <div id="pv3dInspDesc" style="max-height:66px;overflow-y:auto"></div>
          </div>
          <div class="pv3d-box" id="pv3dTuneBox" style="border-color:rgba(70,197,211,.28)">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <span class="pv3d-lbl" style="margin:0">本镜运镜调优（双向同步）</span>
              <span id="pv3dDirtyTag" style="display:none;font-size:11px;padding:1px 6px;border-radius:999px;background:rgba(250,204,21,.16);color:#facc15">已调待写回</span>
            </div>
            <div style="display:grid;grid-template-columns:1fr 1.35fr;gap:5px;margin-bottom:6px">
              <select id="pv3dEditSize" class="pv3d-btn" style="width:100%;padding:4px 5px;font-size:11px" onchange="pv3dLiveTuneShot('size')">
                <option value="大远景">大远景</option>
                <option value="远景">远景</option>
                <option value="大全景">大全景</option>
                <option value="全景">全景</option>
                <option value="中全景">中全景</option>
                <option value="中景">中景</option>
                <option value="中近景">中近景</option>
                <option value="近景">近景</option>
                <option value="特写">特写</option>
                <option value="大特写">大特写</option>
              </select>
              <select id="pv3dEditMove" class="pv3d-btn" style="width:100%;padding:4px 5px;font-size:11px" onchange="pv3dLiveTuneShot('move')">
                <option value="缓推">缓推</option>
                <option value="推近">推近</option>
                <option value="拉远">拉远</option>
                <option value="横摇">横摇</option>
                <option value="横移">横移</option>
                <option value="侧移">侧移</option>
                <option value="跟拍">跟拍</option>
                <option value="手持">手持</option>
                <option value="俯仰">俯仰</option>
                <option value="升降">升降</option>
                <option value="拉焦">拉焦</option>
                <option value="光学变焦">光学变焦</option>
                <option value="固定">固定</option>
                <option value="定格">定格</option>
                <option value="360度环绕">360度环绕</option>
                <option value="180度环绕">180度环绕</option>
                <option value="弧形环绕">弧形环绕</option>
                <option value="急速推进">急速推进</option>
                <option value="急速拉远">急速拉远</option>
                <option value="希区柯克变焦">希区柯克变焦</option>
                <option value="高空俯冲">高空俯冲</option>
                <option value="大摇臂拉升">大摇臂拉升</option>
                <option value="甩镜">甩镜</option>
              </select>
            </div>
            <div style="margin-bottom:6px">
              <select id="pv3dEditAngle" class="pv3d-btn" style="width:100%;padding:4px 6px;font-size:11px" onchange="pv3dLiveTuneShot('angle')">
                <option value="平视">机位：平视</option>
                <option value="侧45度">机位：侧45°（斜侧）</option>
                <option value="双人正面">机位：双人正面（Two-Shot）</option>
                <option value="过左肩">机位：过左肩（OTS-拍右侧）</option>
                <option value="过右肩">机位：过右肩（OTS-拍左侧）</option>
                <option value="反打">机位：正反打（180°同侧镜像）</option>
                <option value="左前45度">机位：左前45°</option>
                <option value="右前45度">机位：右前45°</option>
                <option value="正侧90度">机位：正侧90°</option>
                <option value="微俯">机位：微俯</option>
                <option value="俯拍">机位：俯拍</option>
                <option value="顶拍">机位：顶拍（上帝视角）</option>
                <option value="微仰">机位：微仰</option>
                <option value="仰拍">机位：仰拍</option>
                <option value="低机位贴地">机位：低机位贴地（仰压迫）</option>
                <option value="第一人称POV">机位：第一人称POV（主观）</option>
                <option value="背影视角">机位：背影视角（背后跟拍）</option>
              </select>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;font-size:11px;color:#cbd5e1;margin-bottom:7px">
              <label style="display:flex;align-items:center;gap:3px;cursor:pointer"><input type="checkbox" id="pv3dEditDutch" onchange="pv3dLiveTuneShot('mod')">荷兰角</label>
              <label style="display:flex;align-items:center;gap:3px;cursor:pointer"><input type="checkbox" id="pv3dEditRoll360" onchange="pv3dLiveTuneShot('mod')">360°滚转</label>
              <label style="display:flex;align-items:center;gap:3px;cursor:pointer"><input type="checkbox" id="pv3dEditShake" onchange="pv3dLiveTuneShot('mod')">重击震屏</label>
            </div>
            <button class="pv3d-btn primary" style="width:100%" type="button" onclick="pv3dWriteBackShotPrompt()">预览 Diff 并写回本镜</button>
            <div id="pv3dDiffBox" style="display:none;margin-top:7px;padding:8px;border-radius:8px;background:#0d1016;border:1px solid rgba(70,197,211,.35);font-size:11px;line-height:1.55">
              <div style="font-weight:600;color:#67dce8;margin-bottom:5px">写回前 Diff 预览（确认落盘，可一键撤销）</div>
              <div id="pv3dDiffOld" style="color:#fda4af;background:rgba(244,63,94,.12);padding:4px 6px;border-radius:8px;margin-bottom:4px;word-break:break-all"></div>
              <div id="pv3dDiffNew" style="color:#86efac;background:rgba(34,197,94,.12);padding:4px 6px;border-radius:8px;margin-bottom:6px;word-break:break-all"></div>
              <div style="display:flex;gap:6px">
                <button class="pv3d-btn primary" style="flex:1" type="button" onclick="pv3dCommitWriteBack()">✓ 确认写回</button>
                <button class="pv3d-btn" type="button" onclick="pv3dCancelDiff()">取消</button>
              </div>
            </div>
          </div>
          <div class="pv3d-box">
            <div class="pv3d-lbl">实时防穿帮检测</div>
            <div class="pv3d-row"><span>跨段空间</span><span id="pv3dChkSpace" style="color:#4ade80;font-weight:600">已锁定连续</span></div>
            <div id="pv3dSpaceNotice" style="display:none;margin:4px 0 6px;padding:6px 7px;border-radius:8px;background:rgba(250,204,21,.10);border:1px solid rgba(250,204,21,.35);font-size:11px;line-height:1.45;color:#fde68a"></div>
            <div class="pv3d-row"><span>180° 轴线</span><span id="pv3dChkAxis" style="color:#4ade80;font-weight:600">同侧安全</span></div>
            <div class="pv3d-row"><span>搭配合理性</span><span id="pv3dChkCombo" style="color:#4ade80;font-weight:600">物理合理</span></div>
            <div class="pv3d-row"><span>段缝口径（D 锁）</span><span id="pv3dChkDlock" style="color:#94a3b8;font-weight:600">—</span></div>
            <div id="pv3dComboFixBar" style="display:none;margin:5px 0 3px;padding:6px 7px;border-radius:8px;background:rgba(250,204,21,.10);border:1px solid rgba(250,204,21,.35);font-size:11px;line-height:1.45;color:#fde68a">
              <div id="pv3dComboFixMsg" style="margin-bottom:5px"></div>
              <button class="pv3d-btn" style="width:100%;border-color:rgba(250,204,21,.45);color:#fef08a" type="button" onclick="pv3dAutoFixCombo()">一键修正合理搭配</button>
            </div>
            <div class="pv3d-row"><span>站位角色数</span><span id="pv3dChkChars">2 人</span></div>
            <div class="pv3d-row"><span>导演机位 FOV</span><span id="pv3dChkFov">45.0°</span></div>
            <div class="pv3d-row"><span>模式提示</span><span id="pv3dChkMode" style="color:#94a3b8">3D 白模</span></div>
          </div>
          <div class="pv3d-box">
            <div class="pv3d-lbl">导出参考视频 → 写回本段隔离声明</div>
            <div style="font-size:11px;color:#94a3b8;margin-bottom:6px">仅参考机位轨迹与人物站位，严禁继承灰白几何体材质。</div>
            <button class="pv3d-btn primary" style="width:100%" type="button" onclick="pv3dInjectIsoLock()">一键写入 @视频1 隔离声明到本段</button>
          </div>
          <div style="font-size:11px;color:#64748b;line-height:1.45;margin-top:auto">
            3D 白模专用于「照妖镜查穿帮 + 导参考视频」。若发现越轴或站反，直接在下方分镜卡片修改文字后点「刷新白模」即可同步。
          </div>
        </aside>
      </div>
    </div>
    <div id="segList"></div>
  </section>

  <!-- STEP 4: 预剪辑与导出 -->
  <section id="pane-edit" class="pane">
    <!-- V9.3.0: 全集无缝连播粗剪预览（进剪映前先看一遍整集节奏与段缝） -->
    <div class="card" style="margin-bottom:16px;padding:14px 16px;border-color:var(--accent-line)">
      <div class="head" style="margin-bottom:10px;flex-wrap:wrap;gap:8px">
        <div class="row" style="gap:8px">
          <strong style="font-size:15px">▶ 全集无缝连播粗剪预览</strong>
          <span id="rcStatusPill" class="pill mono">就绪</span>
        </div>
        <div class="row" style="gap:6px">
          <button class="btn accent sm" id="rcPlayBtn" onclick="toggleRoughCutPlay()">▶ 从第 1 段连播全集</button>
          <button class="btn ghost sm" onclick="stopRoughCutPlay()">停止</button>
        </div>
      </div>
      <div style="display:grid;grid-template-columns:minmax(0,1.5fr) minmax(220px,1fr);gap:14px;align-items:center">
        <video id="rcPlayer" controls playsinline style="width:100%;max-height:300px;background:#000;border-radius:12px;border:1px solid var(--border)"></video>
        <div style="display:flex;flex-direction:column;gap:8px">
          <div style="font-size:12px;color:var(--text-3)">点击任意段落跳转预览，播放时将严格按下方入/出点自动衔接下一段：</div>
          <div id="rcSegPills" style="display:flex;flex-wrap:wrap;gap:6px"></div>
          <div id="rcNowInfo" class="mono" style="font-size:12px;color:var(--text-2)">尚未开始预览</div>
        </div>
      </div>
    </div>


    <div class="hero-pair">
      <div class="hero jy">
        <div class="head">
          <div class="hero-h">
            <svg class="ic ic-lg" style="color:var(--jy)" viewBox="0 0 24 24"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>
            导出到剪映专业版 <span class="pill jy">推荐</span>
          </div>
          <span id="jyDetectBadge" class="pill ok">检测中…</span>
        </div>
        <p class="hero-p">一键导出到本机剪映：草稿自带 视频轨 + 转场 + <b>独立字幕轨</b>（可编辑文本，打开剪映直接改字/改样式/改时间，无需手工再加字幕）。</p>
        <div class="row">
          <button class="btn jy lg" onclick="exportJianyingDirect()">一键导出到本机剪映</button>
          <button class="btn lg" onclick="downloadJianyingZip()">下载剪映草稿包 ZIP</button>
        </div>
        <details class="adv" id="jyPathDrawer">
          <summary><span>设置本机剪映草稿目录（首次配置一次即可）</span><span>▾</span></summary>
          <div class="row" style="margin-bottom:8px">
            <input id="jyRootInput" style="flex:2;min-width:220px" placeholder="例如 ~/Movies/JianyingPro/User Data/Projects/com.lveditor.draft">
            <input id="jyNameInput" style="flex:1;min-width:140px" placeholder="草稿名称">
          </div>
          <div class="row">
            <button class="btn sm ghost" onclick="fillJyPath('mac')">macOS 默认路径</button>
            <button class="btn sm ghost" onclick="fillJyPath('win')">Windows 默认路径</button>
            <button class="btn primary sm" onclick="saveJyCfg()">保存路径</button>
          </div>
        </details>
      </div>

      <div class="hero">
        <div class="head">
          <div class="hero-h">
            <svg class="ic ic-lg" style="color:var(--accent)" viewBox="0 0 24 24"><rect x="2" y="2" width="20" height="20" rx="2.5"/><path d="M7 2v20M17 2v20M2 12h20"/></svg>
            直接合成粗剪 MP4
          </div>
          <span id="ffmpegBadge" class="pill">检测中…</span>
        </div>
        <p class="hero-p">无需打开剪映，直接在本机把所有已导入片段合成为一条审片 MP4（<b>不带字幕</b>；字幕请在剪映草稿里编辑，导出剪映时自动带独立字幕轨）。</p>
        <div class="row">
          <button class="btn primary lg" onclick="renderVideo(false)">一键合成粗剪 MP4</button>
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom:18px;border-color:var(--accent-line)">
      <div class="head" style="flex-wrap:wrap;gap:8px">
        <div class="row" style="gap:8px">
          <strong style="font-size:15px">一键剪辑高光切片（30 秒 / 1 分钟 / 3 分钟三档）</strong>
          <span id="hlDurBadge" class="pill gold mono">未选镜</span>
        </div>
        <div class="row" style="gap:6px;flex-wrap:wrap">
          <div class="seg-ctrl" id="hlTierTabs">
            <button class="seg-opt active" onclick="pickHighlightTier(30,this)">30 秒引流版</button>
            <button class="seg-opt" onclick="pickHighlightTier(60,this)">1 分钟爽点版</button>
            <button class="seg-opt" onclick="pickHighlightTier(180,this)">3 分钟合集版</button>
          </div>
          <button class="btn sm primary" onclick="runAutoHighlight()">智能规则挑高光</button>
          <button id="hlAiBtn" class="btn sm accent" onclick="runAiHighlight()">AI 智能挑高光</button>
        </div>
      </div>
      <div id="hlTitleRow" style="display:none;font-size:13.5px;color:var(--accent);font-weight:600;margin:6px 0"></div>
      <div id="hlList" style="display:flex;flex-wrap:wrap;gap:6px;margin:8px 0;font-size:12px;color:var(--text-3)">点击「智能规则挑高光」（零费用秒出）或「AI 智能挑高光」（复用模型接口 Key），也可在第 2 步任意镜头上点 ★ 手动加精。</div>
      <div class="row" style="justify-content:space-between;flex-wrap:wrap;gap:8px">
        <div class="row" style="gap:6px">
          <button class="btn jy sm" onclick="exportHighlightJianying()">导出高光剪映草稿 ZIP</button>
          <button class="btn primary sm" onclick="exportHighlightMp4()">一键合成高光 MP4</button>
        </div>
        <span style="font-size:12px;color:var(--text-3)">高光切片会自动按剧情先后排序，支持导出独立剪映草稿或直接合成 MP4</span>
      </div>
      <div id="hlPreviewBox" style="display:none;margin-top:10px">
        <div class="head" style="margin-bottom:6px"><strong style="font-size:13.5px">高光切片成片预览</strong><a id="hlDlLink" class="btn primary sm" download>下载高光 MP4</a></div>
        <video id="hlVid" controls style="width:100%;max-height:360px;border-radius:12px;background:#000"></video>
      </div>
    </div>

    <div id="renderPreview" style="display:none;margin-bottom:18px" class="card">
      <div class="head"><strong style="font-size:13.5px">粗剪成片预览</strong><a id="renderDl" class="btn primary sm" download>下载成片 MP4</a></div>
      <video id="renderVid" controls style="width:100%;max-height:420px;border-radius:12px;background:#000"></video>
    </div>

    <div class="rhythm-bar">
      <div class="row" style="gap:12px">
        <span style="font-size:12px;color:var(--text-3);font-weight:600">全片去尾防定格</span>
        <div class="seg-ctrl">
          <button class="seg-opt" onclick="applyPresetTrim(0)">不裁剪</button>
          <button class="seg-opt" onclick="applyPresetTrim(0.5)">去尾 0.5s</button>
          <button class="seg-opt" onclick="applyPresetTrim(1.0)">去尾 1.0s</button>
        </div>
      </div>
      <div class="row" style="gap:12px">
        <span style="font-size:12px;color:var(--text-3);font-weight:600">默认段间转场</span>
        <div class="seg-ctrl">
          <button class="seg-opt" onclick="applyPresetTrans('cut')">干净硬切</button>
          <button class="seg-opt" onclick="applyPresetTrans('crossfade')">柔和叠化</button>
          <button class="seg-opt" onclick="applyPresetTrans('fadeblack')">闪黑转场</button>
        </div>
      </div>
      <span id="totalDurBadge" class="pill gold mono">0.0s</span>
    </div>

    <div class="nle-deck">
      <div class="head" style="margin-bottom:8px">
        <span style="font-size:12px;color:var(--text-3)">时间轴支持左右滚动与缩放（字幕自动防重叠分层排布，点击任意字幕块可直跳下方编辑）</span>
        <div class="row" style="gap:6px">
          <span style="font-size:12px;color:var(--text-3)">缩放</span>
          <input id="tlZoom" type="range" min="10" max="44" value="18" style="width:110px;accent-color:var(--accent)" oninput="renderEdit()">
          <span id="tlZoomLabel" class="mono" style="font-size:11px;color:var(--text-3)">18px/s</span>
        </div>
      </div>
      <div style="overflow-x:auto;padding-bottom:6px;border-radius:12px;background:rgba(0,0,0,.22);border:1px solid var(--border)">
        <div id="subTimelineInner" style="position:relative;min-width:100%">
          <div id="rulerBar" class="ruler mono" style="position:relative;height:22px;border-bottom:1px solid var(--border);margin-bottom:6px"></div>
          <div class="track-row" style="padding:0 8px 6px">
            <div class="track-id v1 mono" style="position:sticky;left:0;z-index:3">V1</div>
            <div id="videoTrack" class="track-lane" style="position:relative;min-height:82px;display:block"></div>
          </div>
          <div class="track-row" style="margin-bottom:0;padding:0 8px 6px">
            <div class="track-id t1 mono" style="position:sticky;left:0;z-index:3">T1</div>
            <div id="subTrackPreview" class="sub-lane" style="position:relative;min-height:36px;overflow:visible"></div>
          </div>
        </div>
      </div>
    </div>

    <div class="card">
      <details class="adv" open style="border-top:none;padding-top:0;margin-top:0">
        <summary>
          <span style="font-size:13.5px;font-weight:600;color:var(--text)">字幕台词核对与微调（修改后自动同步至剪映与成片）</span>
          <span class="row" onclick="event.stopPropagation()">
            <select id="editSegFilter" style="width:auto;padding:4px 8px;font-size:12px" onchange="renderEdit()"><option value="all">全部段落</option></select>
            <input id="subSearch" class="search-in" style="min-width:140px;padding:4px 8px" placeholder="搜说话人/台词…" oninput="renderEdit()">
            <button class="btn sm ghost" onclick="exportMarkdown()">导出 .md 文档</button>
            <button class="btn sm ghost" onclick="exportStaticBoard()">导出离线看板</button>
            <button class="btn sm ghost" onclick="downloadSRT()">导出 .srt</button>
            <button class="btn sm ghost" onclick="downloadTimelineCSV()">导出 .csv</button>
          </span>
        </summary>
        <table>
          <thead><tr><th style="width:68px">段落</th><th style="width:86px">起(秒)</th><th style="width:86px">止(秒)</th><th style="width:104px">说话人</th><th>台词内容</th></tr></thead>
          <tbody id="subBody"></tbody>
        </table>
      </details>
    </div>
  </section>

  <!-- STEP 4: 设置与离线交付 -->
  <section id="pane-cfg" class="pane">
    <div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(380px,1fr))">
      <div class="card">
        <div class="head"><strong style="font-size:15px">文档与离线看板导出</strong><span class="pill">单文件 · 不含密钥</span></div>
        <p style="color:var(--text-2);margin:0;font-size:13.5px">随时一键导出完整 Markdown 项目文档，或将已挂载图片与全部分镜打包为单个离线 HTML 看板发给甲方/团队审阅（自动剥离所有 API 密钥）。</p>
        <div class="row">
          <button class="btn primary" onclick="exportMarkdown()">导出完整 MD 文档 (.md)</button>
          <button class="btn" onclick="exportStaticBoard()">导出带图离线看板 (.html)</button>
          <a class="btn" href="/api/download_all_seg_packs">下载全集投喂包 ZIP</a>
        </div>
      </div>

      <div class="card">
        <div class="head"><strong style="font-size:15px">模型接口与密钥配置</strong><span class="pill gold">已收口至统一极简弹窗</span></div>
        <div style="font-size:13.5px;color:var(--text-2);line-height:1.6">
          全流程统一接入 <strong style="color:var(--accent)">星桥（sen.tk66.cn）</strong> 单通道：一套 API Key 通吃生图、生视频与语言模型（改剧本 / 提取情节 / 改分镜词 / AI 挑高光），保存后跨集自动记住。
        </div>
        <div class="row" style="gap:8px;flex-wrap:wrap">
          <button class="btn accent" onclick="openApiModal()">打开星桥接口与密钥配置</button>
          <button class="btn ghost" onclick="quickPullModels()">立即刷新实时模型</button>
        </div>
        <div class="rec-api-bar">
          <span>星桥一站式通道：</span>
          <div class="row" style="gap:14px">
            <a href="https://sen.tk66.cn" target="_blank" rel="noopener">前往星桥获取 Key · sen.tk66.cn ↗</a>
          </div>
        </div>
      </div>
    </div>
  </section>
</main>

<div id="copilotBackdrop" onclick="toggleCopilotDrawer(false)"></div>
<aside class="side-rail" id="rightRail">
  <!-- V9.3.6: 随页感知的星桥精修小助手（全屏宽自适应右侧抽屉） -->
  <div class="rail-card" id="copilotCard" style="border-color:var(--accent-line);display:flex;flex-direction:column;gap:8px">
    <div class="rail-title" style="margin:0;align-items:center">
      <span><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><path d="M12 3l1.9 5.6L19.5 10.5l-5.6 1.9L12 18l-1.9-5.6-5.6-1.9 5.6-1.9z"/></svg> 星桥精修小助手</span>
      <div class="row" style="gap:6px">
        <span id="copilotScopeBadge" class="pill gold" style="font-size:11px">① 剧本</span>
        <button type="button" class="btn sm ghost" style="padding:2px 8px;font-size:12px" onclick="toggleCopilotDrawer(false)" title="收起小助手">✕</button>
      </div>
    </div>
    <div style="display:flex;flex-direction:column;gap:5px">
      <select id="copilotTargetSel" style="font-size:12px;padding:5px 7px;width:100%" onchange="onCopilotTargetChange()"></select>
      <div id="copilotQuickChips" class="row" style="gap:4px;flex-wrap:wrap"></div>
    </div>
    <div id="copilotFeed" style="max-height:240px;overflow-y:auto;display:flex;flex-direction:column;gap:6px;padding:6px;border-radius:8px;background:rgba(0,0,0,.22);border:1px solid var(--border);font-size:12px;line-height:1.5">
      <div style="color:var(--text-3)">自动感知当前页面：直接说修改需求，我会带着当前内容局部精修，预览满意再一键应用。</div>
    </div>
    <textarea id="copilotInput" rows="2" style="width:100%;font-size:12px;padding:7px 9px;resize:vertical" placeholder="例如：把第2句台词改狠一点 / 换墨绿大衣 / 第12秒手穿模改特写…" onkeydown="if((event.metaKey||event.ctrlKey)&&event.key==='Enter')sendCopilot()"></textarea>
    <div class="row" style="gap:5px">
      <button id="copilotSendBtn" class="btn accent sm" style="flex:1" onclick="sendCopilot()">发送精修</button>
      <button class="btn ghost sm" onclick="copyCopilotHandoff()" title="大改大纲或重跑全套门禁时，一键复制完整上下文回主 Agent 聊天窗">📋 回主Agent</button>
    </div>
  </div>

  <div class="rail-card">
    <div class="rail-title"><span>后台任务实时进度</span><button class="btn sm ghost" style="padding:2px 6px;font-size:11px" onclick="openJobsModal()">详情</button></div>
    <div id="rightJobsMini" style="display:flex;flex-direction:column;gap:6px;font-size:12px;color:var(--text-3)">暂无运行中任务</div>
  </div>

  <div class="eco-card" id="ecoSlotRelay">
    <span class="eco-badge">星桥一站式 · 单 Key 全通</span>
    <div style="font-weight:700;font-size:13.5px;color:var(--text);margin-bottom:4px">星桥通道 · sen.tk66.cn</div>
    <div style="font-size:12px;color:var(--text-2);line-height:1.5;margin-bottom:8px">一套 API Key 同时驱动：大香蕉 Pro / Seedance 2.5 / 语言模型（改剧本 · 提核心情节 · 改分镜词）。</div>
    <div class="row" style="gap:6px">
      <button class="btn accent sm" style="flex:1" onclick="openApiModal();useOfficialRelay('modal')">一键接入星桥</button>
      <a class="btn ghost sm" href="https://sen.tk66.cn" target="_blank" rel="noopener">获取 Key ↗</a>
    </div>
  </div>

</aside>
</div>


<!-- 持久化后台任务队列抽屉 -->

<!-- 项目画风锁快捷弹窗 -->
<div id="styleModal" class="modal" onclick="if(event.target===this)this.style.display='none'"><div class="modal-box" style="width:min(520px,94vw)">
  <div class="head"><strong style="font-size:15px"><svg class="ic" style="width:14px;height:14px;vertical-align:-2px" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><circle cx="9" cy="10" r="1"/><circle cx="15" cy="10" r="1"/><circle cx="12" cy="15" r="1"/></svg> 项目画风锁</strong><button class="btn sm ghost" onclick="document.getElementById('styleModal').style.display='none'">关闭</button></div>
  <div style="font-size:12px;color:var(--text-3)">锁定本剧统一视觉基底，方便资产提示词与分镜保持同一套影调：</div>
  <div class="row" style="gap:6px;flex-wrap:wrap">
    <button class="btn sm ghost" onclick="pickStylePreset('韩系电影写实 · 胶片柔光')">韩系电影写实</button>
    <button class="btn sm ghost" onclick="pickStylePreset('国漫3D半写实 · 东方玄幻')">国漫3D半写实</button>
    <button class="btn sm ghost" onclick="pickStylePreset('现代都市写实 · 强情绪青橙调')">现代都市写实</button>
    <button class="btn sm ghost" onclick="pickStylePreset('2.5D唯美半厚涂 · 清透日光')">2.5D唯美厚涂</button>
    <button class="btn sm ghost" onclick="pickStylePreset('新中式暗调权谋 · 电影级布光')">新中式暗调权谋</button>
    <button class="btn sm ghost" onclick="pickStylePreset('美漫/赛博高对比 · 霓虹冷暗')">赛博冷暗高对比</button>
  </div>
  <input id="styleCustomInput" placeholder="或直接输入自定义画风描述…">
  <div class="row" style="justify-content:flex-end;gap:8px">
    <button class="btn ghost sm" onclick="document.getElementById('styleModal').style.display='none'">取消</button>
    <button class="btn accent sm" onclick="saveStyleModal()">保存画风锁</button>
  </div>
</div></div>

<div id="jobsModal" class="modal" onclick="if(event.target===this)closeJobsModal()"><div class="modal-box" style="width:min(680px,95vw)">
  <div class="head">
    <strong style="font-size:15px">后台任务中心（刷新页面不丢任务，完成后自动挂载）</strong>
    <div class="row">
      <button class="btn sm ghost" onclick="rescueVideoJobs()" title="远端可能早已出片、只是本地超时判失败的视频任务，重新接管并自动拉回">🔁 找回超时任务</button>
      <button class="btn sm ghost" onclick="clearFinishedJobs()">清理已完成</button>
      <button class="btn sm ghost" onclick="closeJobsModal()">关闭</button>
    </div>
  </div>
  <div id="jobsList" style="display:flex;flex-direction:column;gap:8px;max-height:60vh;overflow-y:auto"></div>
</div></div>

<!-- 新手 3 步指南弹窗 -->
<div id="guideModal" class="modal" onclick="if(event.target===this)this.style.display='none'"><div class="modal-box">
  <div class="head"><strong style="font-size:15px">3 步快速上手</strong><button class="btn sm ghost" onclick="document.getElementById('guideModal').style.display='none'">关闭</button></div>
  <div style="display:flex;flex-direction:column;gap:10px;font-size:13.5px;color:var(--text-2)">
    <div style="padding:12px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
      <div style="color:var(--text);font-weight:650;margin-bottom:3px">1. 放资产图</div>
      把生好的角色图、场景图整批拖进顶部大虚线框，系统自动按「图1 / 图2 / 角色名」对号入座；未命名的图片在上方选一下下拉框即可归位。
    </div>
    <div style="padding:12px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
      <div style="color:var(--text);font-weight:650;margin-bottom:3px">2. 打包跑视频</div>
      切到第 2 步下载本段或全集素材包丢进 Seedance；视频生成后把 MP4 拖回对应段落，点击左侧任意镜头即可直接跳转对应秒数复盘。
    </div>
    <div style="padding:12px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
      <div style="color:var(--text);font-weight:650;margin-bottom:3px">3. 导出剪映成片</div>
      切到第 3 步选好去尾与转场，点击「一键导出到本机剪映」即可在剪映草稿箱直接打开（草稿自动带可编辑字幕轨），或直接在本机合成粗剪 MP4 预览（不带字幕）。
    </div>
  </div>
</div></div>

<!-- 统一极简接口配置弹窗（优先默认双推荐通道 + 协议全自动适配） -->
<div id="apiModal" class="modal" onclick="if(event.target===this)closeApiModal()"><div class="modal-box" style="width:min(560px,95vw);max-height:90vh;overflow-y:auto;margin:auto">
  <div class="head">
    <div>
      <strong style="font-size:15px">配置 API 密钥与模型</strong>
      <div style="font-size:12px;color:var(--text-3);margin-top:2px">默认已优先锁定推荐接口，直接贴入 Key 保存即可自动拉取实时模型</div>
    </div>
    <button class="btn sm ghost" onclick="closeApiModal()">关闭</button>
  </div>

  <!-- V9.5.21 一键配置 API（粘贴星桥口令自动领取 Key + 性价比三模默选） -->
  <div style="padding:12px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--accent-line);display:flex;flex-direction:column;gap:8px;margin-bottom:10px">
    <div class="head" style="margin:0">
      <strong style="font-size:13.5px;color:var(--text)"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg> 一键配置 API（小白免手填）</strong>
      <span style="font-size:11px;color:var(--text-3)">自动默选：生图 GPT/2.6 · 视频 2.5 特价 · 文字 DeepSeek</span>
    </div>
    <div class="row" style="gap:8px">
      <input id="mAiConnectInp" style="flex:1;font-size:12px" placeholder="粘贴星桥「一键配置 API」整段口令 / curl 命令 / aic_ 码">
      <button id="mAiConnectBtn" class="btn accent sm" type="button" onclick="runAiConnect()">一键领取并选模</button>
    </div>
    <div id="mAiConnectMsg" style="font-size:11px;color:var(--text-3);display:none"></div>
  </div>

  <!-- 通道 1：图片 / 视频（默认推荐 sen.tk66.cn） -->
  <div style="padding:12px 14px;border-radius:12px;background:rgba(70,197,211,.07);border:1px solid var(--accent-line);display:flex;flex-direction:column;gap:8px">
    <div class="head" style="margin:0">
      <strong style="font-size:13.5px;color:var(--text)">1. 图片 & 视频模型（推荐：sen.tk66.cn）</strong>
      <div class="row" style="gap:6px">
        <a class="btn accent sm" href="https://sen.tk66.cn" target="_blank" rel="noopener">前往获取 Key ↗</a>
        <button class="btn ghost sm" onclick="fetchRelayModels('modal')">拉取模型</button>
      </div>
    </div>
    <label style="margin:0">图 / 视频 API Key（仅存本机，离线导出自动剔除）
      <input id="mApiKey" type="password" placeholder="粘贴 sk-... 密钥">
    </label>
    <div id="modalLiveModelsWrap" style="display:flex;flex-direction:column;gap:8px">
      <div class="row" style="gap:8px">
        <label style="flex:1;margin:0">① 生图模型（点选即填入下方「默认生图模型」）
          <select id="modalImgModels" onchange="pickTypedModel('img', this.value)"><option value="">-- 点右上「拉取模型」后，这里列出生图模型 --</option></select>
        </label>
        <label style="flex:1;margin:0">② 视频模型（点选即填入下方「默认视频模型」）
          <select id="modalVidModels" onchange="pickTypedModel('vid', this.value)"><option value="">-- 点右上「拉取模型」后，这里列出视频模型 --</option></select>
        </label>
      </div>
      <div style="font-size:11px;color:var(--text-3);line-height:1.5">两个下拉互不干扰：左边只填生图模型，右边只填视频模型。若某个模型没被自动分类，用最下面的「未分类模型」按你要用作图还是作视频点。</div>
    </div>
    <div class="row" style="gap:8px">
      <label style="flex:1;margin:0">默认生图模型<input id="mApiModel" placeholder="保存后自动拉取或直接选择"></label>
      <label style="flex:1;margin:0">默认视频模型<input id="mApiVideoModel" placeholder="如 Seedance-2.5-Flash"></label>
    </div>
    <div class="row" style="gap:8px;margin-top:6px">
      <label style="flex:1;margin:0">参考图模式
        <select id="mApiRefMode" style="width:100%">
          <option value="auto">默认（不干预，跟随模型）</option>
          <option value="reference">多图参考（锁脸，推荐）</option>
          <option value="first_last">首尾帧（仅 2 张，放弃锁脸）</option>
        </select>
      </label>
      <div style="flex:2;font-size:11px;color:var(--text-3);line-height:1.5;align-self:flex-end;padding-bottom:4px">
        多图参考＝把角色/场景/道具图一起喂进去锁形象；首尾帧＝只给首帧和末帧定起止画面，多数模型不支持，且会丢掉锁脸。
      </div>
    </div>
  </div>

  <!-- 语言模型选择（复用上方星桥同一个 API Key，无需单独配置第二个平台） -->
  <div style="padding:10px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border);display:flex;flex-direction:column;gap:8px">
    <div class="head" style="margin:0">
      <strong style="font-size:13.5px;color:var(--text)">③ 语言模型（复用上方星桥 Key · 用于改剧本 / 提核心情节 / 改分镜词）</strong>
    </div>
    <div class="row" style="gap:8px">
      <label style="flex:1;margin:0">从已拉取模型中点选
        <select id="modalLlmModels" onchange="if(this.value)document.getElementById('mApiLlmModel').value=this.value"><option value="">-- 点上方「拉取模型」后可在此选语言模型 --</option></select>
      </label>
      <label style="flex:1;margin:0">默认语言模型名称<input id="mApiLlmModel" placeholder="gemini-2.5-flash"></label>
    </div>
  </div>

  <!-- 高级选项折叠（小白无需触碰，自定义地址/协议/尺寸都在这里） -->
  <details style="padding:8px 12px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
    <summary style="cursor:pointer;font-size:12px;color:var(--text-3);user-select:none">高级选项：自定义其他接口地址 / 协议 / 尺寸（使用推荐接口无需修改）</summary>
    <div style="display:flex;flex-direction:column;gap:8px;margin-top:10px">
      <div class="row" style="gap:6px">
        <button class="btn ghost sm" onclick="useOfficialRelay('modal')">恢复默认星桥 sen.tk66.cn</button>
      </div>
      <label style="margin:0">统一接口地址（Base URL）<input id="mApiBase" placeholder="https://sen.tk66.cn/v1"></label>
      <div class="row" style="gap:8px">
        <label style="flex:1;margin:0">首选生图协议（失败自动回退另一协议）<select id="mApiProvider">
          <option value="relay_images">自动优先 · 标准生图（/images/generations）</option>
          <option value="relay_chat">自动优先 · 对话出图（/chat/completions）</option>
          <option value="gemini">Google Gemini 原生</option>
        </select></label>
        <label style="flex:0.7;margin:0">出图尺寸<input id="mApiSize" placeholder="auto"></label>
      </div>
    </div>
  </details>

  <!-- 底部推荐 API 网址直达栏 -->
  <div class="rec-api-bar">
    <span>星桥一站式接口（图 / 视 / 语言模型单 Key 全通）：</span>
    <div class="row" style="gap:14px">
      <a href="https://sen.tk66.cn" target="_blank" rel="noopener">前往星桥 · sen.tk66.cn ↗</a>
    </div>
  </div>

  <div class="row" style="justify-content:space-between">
    <button class="btn ghost sm" onclick="testApiCfg('modal')">测试连通</button>
    <div class="row">
      <button class="btn ghost" onclick="closeApiModal()">取消</button>
      <button class="btn primary" onclick="saveApiModal()">保存并自动拉取模型</button>
    </div>
  </div>
</div></div>

<!-- 精美暗色视频生成确认弹窗（替代浏览器原生 confirm()） -->
<!-- 一键全自动出片流水线弹窗 -->
<div id="autoRunModal" class="modal" onclick="if(event.target===this)closeAutoRunModal()"><div class="modal-box" style="width:min(600px,95vw)">
  <div class="head">
    <div>
      <strong style="font-size:15px"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg> 一键全自动出片（全链路流水线 · 智能失败复检重申）</strong>
      <div style="font-size:12px;color:var(--text-3);margin-top:2px">自动并发补图 → 可选人工看一眼确认 → 预检护航生视频 → 自动检测失败项重申 → 自动合成成品</div>
    </div>
    <button class="btn sm ghost" onclick="closeAutoRunModal()">关闭</button>
  </div>
  <div id="autoPlanSummary" style="display:flex;flex-direction:column;gap:8px;padding:12px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border);font-size:13.5px;color:var(--text-2)"></div>
  <div style="display:flex;flex-direction:column;gap:7px;font-size:13.5px;color:var(--text-2)">
    <label style="display:flex;align-items:center;gap:7px;margin:0;cursor:pointer"><input id="apOptAssets" type="checkbox" onchange="refreshAutoPlanCost()" checked style="width:14px;height:14px;accent-color:var(--accent)"><span>阶段 1：自动生成缺失资产图并挂载（已放图自动跳过）</span></label>
    <label style="display:flex;align-items:center;gap:7px;margin:0;cursor:pointer"><input id="apOptVideos" type="checkbox" onchange="refreshAutoPlanCost()" checked style="width:14px;height:14px;accent-color:var(--accent)"><span>阶段 2：自动带图逐段生视频并挂载（已导入 MP4 自动跳过）</span></label>
    <label style="display:flex;align-items:center;gap:7px;margin:0;cursor:pointer"><input id="apOptEdit" type="checkbox" onchange="refreshAutoPlanCost()" checked style="width:14px;height:14px;accent-color:var(--accent)"><span>阶段 3：自动打包剪映草稿 ZIP + 本机有 ffmpeg 时合成粗剪成片 MP4</span></label>
    <div style="display:flex;gap:12px;flex-wrap:wrap;padding-top:6px;border-top:1px dashed var(--border);font-size:12px;color:var(--text-3);align-items:center">
      <label style="display:inline-flex;align-items:center;gap:5px;margin:0;cursor:pointer"><input id="apAutoRetry" type="checkbox" checked style="width:13px;height:13px;accent-color:var(--accent)"><span>失败自动检测并重新申请 1 次</span></label>
      <label style="display:inline-flex;align-items:center;gap:5px;margin:0;cursor:pointer"><input id="apPauseAssets" type="checkbox" checked style="width:13px;height:13px;accent-color:var(--accent)"><span>生图完先暂停看一眼再跑视频</span></label>
      <label style="display:inline-flex;align-items:center;gap:5px;margin:0;cursor:pointer"><input id="apSnapDur" type="checkbox" onchange="refreshAutoPlanCost()" checked style="width:13px;height:13px;accent-color:var(--accent)"><span>整 5 秒对齐</span></label>
      <label style="display:inline-flex;align-items:center;gap:5px;margin:0;cursor:pointer"><input id="apSkipErr" type="checkbox" checked style="width:13px;height:13px;accent-color:var(--accent)"><span>单步失败跳过继续</span></label>
      <label style="display:inline-flex;align-items:center;gap:5px;margin:0"><span>并发</span><select id="apConcurrency" onchange="refreshAutoPlanCost()" style="width:auto;padding:2px 6px;font-size:12px;border-radius:8px" title="自动＝先探路 1 个，通了再按任务数全开，不设人为上限"><option value="0" selected>自动（按平台能力）</option><option value="1">1 路</option><option value="2">2 路</option><option value="3">3 路</option><option value="4">4 路</option><option value="6">6 路</option><option value="8">8 路</option><option value="12">12 路</option></select></label>
    </div>
  </div>
  <div id="autoProgWrap" style="display:none;flex-direction:column;gap:7px;padding:10px 12px;border-radius:12px;background:rgba(70,197,211,.08);border:1px solid var(--accent-line)">
    <div class="head" style="margin:0"><strong id="autoPhaseTxt" style="font-size:13.5px;color:var(--accent)">准备中…</strong><span id="autoPctTxt" class="mono" style="font-size:12px;color:var(--accent)">0%</span></div>
    <div style="height:6px;border-radius:999px;background:rgba(255,255,255,.08);overflow:hidden"><div id="autoPctBar" style="height:100%;width:0%;background:linear-gradient(90deg,#46c5d3,#f5c451);transition:width .25s ease"></div></div>
    <div id="autoCurTxt" style="font-size:12px;color:var(--text)"></div>
    <div id="autoFailedBox" style="display:none;flex-direction:column;gap:5px;padding:8px 10px;border-radius:8px;background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.35);font-size:12px;color:#fecaca"></div>
    <pre id="autoLogBox" style="margin:0;max-height:150px;overflow-y:auto;font-size:11px;line-height:1.5;color:var(--text-2);background:#0f0f13;padding:8px;border-radius:8px;white-space:pre-wrap"></pre>
    <div id="autoOutputs" class="row" style="gap:8px;display:none"></div>
  </div>
  <div class="row" style="justify-content:space-between;margin-top:4px;flex-wrap:wrap;gap:8px">
    <div class="row" style="gap:8px">
      <button id="autoStopBtn" class="btn ghost sm" style="display:none;color:#fca5a5;border-color:rgba(239,68,68,.4)" onclick="stopAutoRun()">安全中止</button>
      <button id="autoRetryBtn" class="btn sm" style="display:none;background:rgba(239,68,68,.18);color:#fecaca;border:1px solid rgba(239,68,68,.45)" onclick="retryFailedAutoRun()">🔁 重新申请失败项</button>
      <button id="autoResumeBtn" class="btn accent sm" style="display:none" onclick="resumeAutoRun()"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px;color:var(--ok)" viewBox="0 0 24 24"><polyline points="20 6 9 17 4 12"/></svg> 资产已确认，继续生视频 →</button>
    </div>
    <div class="row" style="margin-left:auto;gap:8px">
      <button class="btn ghost" onclick="closeAutoRunModal()">关闭</button>
      <button id="autoStartBtn" class="btn accent" onclick="startAutoRun()"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg> 确认开始全自动出片</button>
    </div>
  </div>
</div></div>

<div id="vidConfirmModal" class="modal" onclick="if(event.target===this)closeVidConfirm()"><div class="modal-box" style="width:min(520px,95vw)">
  <div class="head"><strong style="font-size:15px">确认提交生视频任务</strong><button class="btn sm ghost" onclick="closeVidConfirm()">关闭</button></div>
  <div id="vidConfirmBody" style="display:flex;flex-direction:column;gap:10px;font-size:13.5px;color:var(--text-2)"></div>
  <div class="row" style="justify-content:flex-end;gap:8px;margin-top:6px">
    <button class="btn ghost" onclick="closeVidConfirm()">再检查一下</button>
    <button id="vidConfirmOkBtn" class="btn accent" onclick="confirmSubmitVideo()">确认提交生成</button>
  </div>
</div></div>

<!-- 单卡一句话微调弹窗（自动垫当前图并追加进抽卡池） -->
<div id="tweakModal" class="modal" onclick="if(event.target===this)closeTweakModal()"><div class="modal-box">
  <div class="head"><strong style="font-size:15px">基于当前图微调（保留原图，新版本自动进入抽卡池）</strong><button class="btn sm ghost" onclick="closeTweakModal()">关闭</button></div>
  <input id="twCode" type="hidden">
  <div style="font-size:12px;color:var(--text-3)">系统会自动把 <span id="twCodeLabel" class="mono" style="color:var(--accent)"></span> 当前生效图作为参考垫图发给模型接口，按你的中文指令局部修改：</div>
  <label>微调指令<textarea id="twInstr" style="min-height:84px" placeholder="例如：保持建筑结构与机位 100% 不变，仅将灯光改为冷暗压迫态；或把蓝衣人偶移至书案右侧一步"></textarea></label>
  <div class="row" style="justify-content:flex-end">
    <button class="btn ghost" onclick="closeTweakModal()">取消</button>
    <button class="btn accent" onclick="runTweakAPI()">生成新版本并入抽卡池</button>
  </div>
</div></div>

<!-- 素描故事板提示词与一键生成弹窗 -->
<div id="sketchModal" class="modal" onclick="if(event.target===this)closeSketchModal()"><div class="modal-box" style="width:min(640px,95vw)">
  <div class="head"><strong style="font-size:15px">素描风故事板（复制去生图 / API 一键生成并自动切格）</strong><button class="btn sm ghost" onclick="closeSketchModal()">关闭</button></div>
  <input id="skSeg" type="hidden">
  <div class="row" style="gap:10px">
    <label style="flex:1">宫格版式（自动按本段镜数推荐）<select id="skGrid" onchange="rebuildSketchPrompt()">
      <option value="2x2">2 × 2 四宫格（4 格）</option>
      <option value="3x2">3 × 2 六宫格（6 格）</option>
      <option value="4x2">4 × 2 八宫格（8 格）</option>
      <option value="3x3">3 × 3 九宫格（9 格）</option>
      <option value="4x3">4 × 3 十二宫格（12 格）</option>
      <option value="3x4">3 × 4 十二宫格（12 格）</option>
    </select></label>
  </div>
  <label>影视黑白铅笔素描故事板提示词（可直接修改）<textarea id="skPrompt" style="min-height:175px;font-size:12px"></textarea></label>
  <div id="skStatusBox" style="display:none;padding:10px 12px;border-radius:12px;background:rgba(70,197,211,.09);border:1px solid var(--accent-line);font-size:12px;color:var(--text)">
    <div class="head" style="margin-bottom:6px">
      <strong id="skStatusTitle">正在提交素描故事板任务…</strong>
      <span id="skElapsed" class="pill gold mono">已等待 00:00</span>
    </div>
    <div id="skStatusHint" style="font-size:12px;color:var(--text-3);margin-bottom:6px">模型接口异步生图通常需等待 45–120 秒（2K 队列高峰期可能更久），生成后将自动切格填入预演墙，请勿关闭窗口。</div>
    <div style="height:5px;border-radius:999px;background:rgba(255,255,255,.08);overflow:hidden"><div id="skProgBar" style="height:100%;width:8%;background:var(--accent);transition:width .6s ease"></div></div>
  </div>
  <div class="row" style="justify-content:space-between">
    <button class="btn ghost sm" onclick="closeSketchModal();openSplitModal(parseInt(document.getElementById('skSeg').value||'1',10))">我已有素描图 → 直接切格</button>
    <div class="row">
      <button class="btn primary" onclick="copyText(document.getElementById('skPrompt').value)">复制提示词</button>
      <button id="skGenBtn" class="btn accent" onclick="genSketchAndSplit()">API 一键生成并自动切格</button>
    </div>
  </div>
</div></div>

<!-- 一键切多宫格故事板弹窗（纯前端 Canvas 毫秒切分） -->
<div id="splitModal" class="modal" onclick="if(event.target===this)closeSplitModal()"><div class="modal-box">
  <div class="head"><strong style="font-size:15px">多宫格故事板一键自动切格（自动按顺序分给各镜）</strong><button class="btn sm ghost" onclick="closeSplitModal()">关闭</button></div>
  <input id="spSeg" type="hidden">
  <div style="font-size:12px;color:var(--text-3)">导入你生成的四宫格 / 六宫格 / 九宫格故事板整图，浏览器会原地自动切分并挂载到本段「镜1 ~ 镜N」的故事板预演墙。</div>
  <label>宫格排列（列 × 行）<select id="spGrid">
    <option value="2x2">2 × 2 四宫格（切 4 镜）</option>
    <option value="3x2" selected>3 × 2 六宫格（切 6 镜）</option>
    <option value="4x2">4 × 2 八宫格（切 8 镜）</option>
    <option value="3x3">3 × 3 九宫格（切 9 镜）</option>
    <option value="4x3">4 × 3 十二宫格（横向 12 镜）</option>
    <option value="3x4">3 × 4 十二宫格（竖向 12 镜）</option>
  </select></label>
  <label>从第几镜开始填入<input id="spStartShot" type="number" min="1" value="1"></label>
  <div class="stage" onclick="document.getElementById('spFile').click()">
    <svg class="ic ic-lg" style="opacity:.5" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="12" y1="3" x2="12" y2="21"/></svg>
    <div>点击选择多宫格故事板整图，立即自动切分并入墙</div>
  </div>
  <input id="spFile" type="file" accept="image/*" style="display:none" onchange="runGridSplit(this.files[0]);this.value=''">
</div></div>

<!-- 动态故事板节奏预演监视器（Animatic） -->
<div id="animaticModal" class="modal" onclick="if(event.target===this)closeAnimatic()"><div class="animatic-box">
  <div class="head">
    <div class="row"><strong id="aniTitle" style="font-size:15px">故事板节奏预演</strong><span id="aniBadge" class="pill gold mono">00:00 / 00:00</span></div>
    <button class="btn sm ghost" onclick="closeAnimatic()">关闭</button>
  </div>
  <div class="animatic-screen">
    <img id="aniImg" style="display:none" src="">
    <div id="aniFallback" class="animatic-fallback"></div>
    <div id="aniSub" class="animatic-sub" style="display:none"></div>
  </div>
  <div class="animatic-prog"><div id="aniFill" class="animatic-prog-fill"></div></div>
  <div class="head">
    <div class="row">
      <button class="btn primary sm" id="aniPlayBtn" onclick="toggleAnimaticPlay()">暂停</button>
      <button class="btn sm ghost" onclick="restartAnimatic()">重播</button>
    </div>
    <span style="font-size:12px;color:var(--text-3)">按真实分镜秒数实时轮播，零算力成本提前验收节奏与台词密度</span>
  </div>
  <div id="aniPills" class="animatic-pills"></div>
</div></div>

<!-- 位移白模图2B 弹窗 -->
<div id="segEditModal" class="modal" onclick="if(event.target===this)closeSegEdit()"><div class="modal-box" style="width:min(1180px,96vw);max-height:92vh;display:flex;flex-direction:column">
  <div class="head"><strong style="font-size:15px" id="segEditTitle">编辑投喂原文</strong>
    <div class="row" style="gap:6px">
      <span id="segEditStat" style="color:var(--text-3);font-size:12px"></span>
      <button class="btn sm ghost" onclick="closeSegEdit()">关闭</button>
    </div>
  </div>
  <div style="color:var(--text-3);font-size:12px;margin:2px 0 8px">
    保存后只替换主档里「### 段N」下那个 text 围栏的内容，其他段落与章节一字不动。改完建议点顶部「刷新」让看板重算镜头卡。
  </div>
  <textarea id="segEditText" spellcheck="false" oninput="segEditDirty()"
    style="flex:1;min-height:52vh;width:100%;background:#0b0b0f;color:var(--text);border:1px solid var(--border-hi);border-radius:12px;padding:12px;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:13.5px;line-height:1.65;resize:vertical;outline:none"></textarea>
  <div class="row" style="justify-content:flex-end;gap:8px;margin-top:10px">
    <span id="segEditHint" style="color:var(--text-3);font-size:12px;margin-right:auto"></span>
    <button class="btn ghost" onclick="closeSegEdit()">取消</button>
    <button class="btn primary" onclick="saveSegEdit()">保存并写回主档</button>
  </div>
</div></div>
<div id="moveModal" class="modal" onclick="if(event.target===this)closeMoveModal()"><div class="modal-box">
  <div class="head"><strong style="font-size:15px">生成跨段位移白模提示词（图2 → 图2B）</strong><button class="btn sm ghost" onclick="closeMoveModal()">关闭</button></div>
  <input id="mvSrcCode" type="hidden">
  <label>要移动的角色棋子<input id="mvWho" placeholder="例如：纯钴蓝色站立人偶（陆沉）"></label>
  <label>移动后的目标位置<input id="mvWhere" placeholder="例如：位于「纯橙黄色跪立人偶」与「右侧雕花窗队列」之间、紧邻橙黄人偶右侧一步"></label>
  <div class="row"><button class="btn primary" onclick="buildMovePrompt()">生成标准提示词</button><button class="btn" onclick="copyText(document.getElementById('mvOut').value)">复制</button></div>
  <textarea id="mvOut" style="min-height:130px"></textarea>
</div></div>

<div id="lightbox" class="modal" onclick="this.style.display='none'"><img id="lightboxImg" class="lightbox-img" src=""></div>
<!-- 右下角 AI 改提示词悬浮助手（由文本大模型通道驱动） -->
<button id="llmFab" class="llm-fab" onclick="toggleLlmDrawer()" title="调用文本大模型快速改写资产或分镜提示词">✦ AI 改提示词</button>
<div id="llmDrawer" class="llm-drawer">
  <div class="head" style="margin:0">
    <div style="display:flex;align-items:center;gap:8px">
      <strong style="font-size:13.5px;color:var(--text)">✦ AI 改提示词助手</strong>
      <span id="llmModelBadge" class="pill mono" style="font-size:11px">LLM</span>
    </div>
    <div class="row" style="gap:4px">
      <button class="btn sm ghost" style="padding:2px 7px;font-size:11px" onclick="openApiModal()">配置文本模型</button>
      <button class="btn sm ghost" style="padding:2px 7px;font-size:11px" onclick="toggleLlmDrawer(false)">✕</button>
    </div>
  </div>
  <label style="margin:0">选择要修改的提示词（资产 / 分镜段落）
    <select id="llmTargetSel" onchange="onLlmTargetChange()"></select>
  </label>
  <div class="llm-chips">
    <button class="llm-chip" onclick="fillLlmChip('增强画面质感、光影层次与构图细节，保留原有角色与场景设定')">+ 补画面细节</button>
    <button class="llm-chip" onclick="fillLlmChip('柔和化可能触发风控的暴力/血腥/敏感措辞，保留戏剧张力与核心动作')">去敏感词防拒</button>
    <button class="llm-chip" onclick="fillLlmChip('精简冗余修饰词压短字数，但完整保留所有镜号、人物名、台词与时码')">压字数防超长</button>
    <button class="llm-chip" onclick="fillLlmChip('保持段内剧情节奏自然切分，微调末镜缓冲，使整段最终总时长严格收口在 5 的整数倍（15s / 20s / 25s / 30s），杜绝 26s 等零头秒数')">对齐整5秒档位</button>
  </div>
  <label style="margin:0">修改要求（直接说人话）
    <textarea id="llmInstr" rows="2" placeholder="例如：把女主服装改成黑色长风衣、雨夜冷光，第 3 镜改为推近特写…"></textarea>
  </label>
  <div class="row" style="justify-content:space-between">
    <span id="llmStatusTxt" style="font-size:12px;color:var(--text-3)">使用星桥语言模型（sen.tk66.cn 单 Key 直连）</span>
    <button id="llmRunBtn" class="btn primary sm" onclick="runLlmRewrite()">生成修改稿</button>
  </div>
  <div id="llmResultWrap" style="display:none;flex-direction:column;gap:8px;border-top:1px solid var(--border);padding-top:8px">
    <label style="margin:0">修改后提示词（可手工再微调）
      <textarea id="llmResultText" rows="6" style="font-size:12px;line-height:1.5"></textarea>
    </label>
    <div class="row" style="justify-content:flex-end;gap:6px">
      <button class="btn sm ghost" onclick="copyLlmResult()">复制</button>
      <button class="btn sm accent" onclick="applyLlmResult()">一键应用并保存</button>
    </div>
  </div>
</div>

<div id="toast" class="toast"></div>

<script>
// ★SEC-02 补漏：后端为本次会话注入一次性 CSRF Token（完全无感、无需密码），
//   全局拦截 fetch 自动给所有非 GET 请求附带 X-Studio-Token，封死本地跨站请求。
window.__STUDIO_CSRF__="__STUDIO_CSRF_TOKEN__";
(function(){const _f=window.fetch;window.fetch=function(input,init){init=init||{};
  const m=(init.method||(input&&input.method)||'GET').toUpperCase();
  if(m!=='GET'&&m!=='HEAD'&&window.__STUDIO_CSRF__){
    const h=new Headers(init.headers||(input&&input.headers)||{});
    h.set('X-Studio-Token',window.__STUDIO_CSRF__);init.headers=h;
  }
  return _f.call(this,input,init);};})();
let BOOT = null;
let ASSET_FILTER = 'all';
let ASSET_SCOPE = 'all';
let ASSET_CAT = 'all';
let SAVE_TIMER = null;
const esc = s => (s==null?'':String(s)).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function toast(msg){const t=document.getElementById('toast');t.textContent=msg;t.style.display='block';clearTimeout(t._tm);t._tm=setTimeout(()=>t.style.display='none',2800);}
function copyText(s){navigator.clipboard.writeText(s||'').then(()=>toast('已复制到剪贴板'));}
function copySegmentRaw(segNo){const seg=(BOOT?.data?.segments||[]).find(x=>x.no===segNo);if(seg)copyText(seg.raw);}
let SEG_EDIT_NO = 0, SEG_EDIT_ORIG = '';
function openSegEdit(segNo){
  const seg = (BOOT?.data?.segments||[]).find(x=>x.no===segNo);
  if(!seg){ return toast('找不到该段'); }
  SEG_EDIT_NO = segNo; SEG_EDIT_ORIG = seg.raw || '';
  document.getElementById('segEditTitle').textContent = '编辑投喂原文 · ' + (seg.name || ('段'+segNo));
  document.getElementById('segEditText').value = SEG_EDIT_ORIG;
  document.getElementById('segEditStat').textContent = SEG_EDIT_ORIG.length + ' 字';
  document.getElementById('segEditHint').textContent = '';
  document.getElementById('segEditModal').style.display = 'flex';
  setTimeout(()=>document.getElementById('segEditText').focus(), 60);
}
function closeSegEdit(){
  const cur = document.getElementById('segEditText').value;
  if(cur !== SEG_EDIT_ORIG && !confirm('有未保存的修改，确定关闭吗？')) return;
  document.getElementById('segEditModal').style.display = 'none';
}
function segEditDirty(){
  const v = document.getElementById('segEditText').value;
  document.getElementById('segEditStat').textContent = v.length + ' 字';
  const d = v !== SEG_EDIT_ORIG;
  document.getElementById('segEditHint').textContent = d ? '● 有未保存修改' : '';
  document.getElementById('segEditHint').style.color = d ? 'var(--accent)' : 'var(--text-3)';
}
const SEG_UNDO_STACK = {};
function getSegCurrentRaw(segNo){
  const segs = (BOOT && BOOT.data && BOOT.data.segments) || [];
  const seg = segs.find(x => Number(x.no ?? x.idx ?? 0) === Number(segNo)) || segs[Number(segNo) - 1];
  return seg ? String(seg.raw || seg.body || seg.text || '') : '';
}
function pushSegUndo(segNo, prevRaw, label){
  const key = String(segNo);
  const raw = String(prevRaw || '');
  if(!raw) return;
  SEG_UNDO_STACK[key] = SEG_UNDO_STACK[key] || [];
  const arr = SEG_UNDO_STACK[key];
  if(arr.length && arr[arr.length - 1].raw === raw) return;
  arr.push({ raw, label: label || '修改', ts: Date.now() });
  if(arr.length > 20) arr.shift();
}
function getSegUndoCount(segNo){
  return (SEG_UNDO_STACK[String(segNo)] || []).length;
}
async function undoSegEdit(segNo){
  const key = String(segNo);
  const arr = SEG_UNDO_STACK[key] || [];
  if(!arr.length){ toast('本段暂无可撤销的历史记录'); return; }
  const snap = arr.pop();
  try{
    await api('/api/save_segment', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ seg: Number(segNo), text: snap.raw })
    });
    await refresh();
    if(typeof PV3D !== 'undefined' && PV3D.open && typeof pv3dReloadFromSegments === 'function'){
      pv3dReloadFromSegments();
    }
    toast(`已撤销段${segNo}的「${snap.label}」（剩余可撤 ${arr.length} 步）`);
  }catch(e){
    arr.push(snap);
    toast('撤销失败：' + e.message);
  }
}
async function saveSegEdit(){
  const v = document.getElementById('segEditText').value.trim();
  if(!v){ return toast('内容为空，未保存'); }
  const _prevRaw = getSegCurrentRaw(SEG_EDIT_NO);
  try{
    const r = await api('/api/save_segment',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({seg:SEG_EDIT_NO, text:v})});
    if(r.changed && _prevRaw && _prevRaw !== v) pushSegUndo(SEG_EDIT_NO, _prevRaw, '手工编辑');
    document.getElementById('segEditModal').style.display = 'none';
    toast(r.changed ? ('已写回主档（' + r.chars + ' 字），已热更新分镜与预演') : '内容未变化');
    if(r.changed) await refresh();
  }catch(e){ toast('保存失败：'+e.message); }
}
function segDurCap(segNo){
  // [V9.5.21] 按本段视频模型取单段上限（2.6=45 / 2.5=30 / 2.0=15），与 Skill LIMITS 同源；
  // 段级下拉 segmdl_<段号> 已覆盖时以段级为准（旧版只看全局模型，段级换 2.5 仍能填 45）
  const st = (BOOT && BOOT.state) || {};
  let segVm = '';
  if(segNo !== undefined && segNo !== null){
    const el = document.getElementById('segmdl_' + segNo);
    if(el && el.value) segVm = String(el.value);
  }
  const vm = String(segVm || st.video_model || (st.api && st.api.video_model) || '');
  if(/2\.6/.test(vm)) return 45;
  if(/2\.5/.test(vm)) return 30;
  if(/2\.0/.test(vm)) return 15;
  return 45;
}
function syncSegDurCap(segNo){
  // 段级模型切换时实时收口本段时长输入（max 与 value 同步压到新上限的 5 秒整档）
  const cap = segDurCap(segNo);
  const inp = document.getElementById('segdur_' + segNo);
  if(!inp) return;
  inp.max = String(cap);
  let v = parseInt(inp.value, 10);
  if(isNaN(v) || v < 5) v = 5;
  if(v > cap){ v = cap; }
  inp.value = String(v);
  const tip = `5 秒整档；本段上限 ${cap}s（2.6=45s / 2.5=30s / 2.0=15s）`;
  inp.title = tip;
}
function snapDur5(sec, segNo){
  const v = Math.max(5, Math.min(segDurCap(segNo), Math.round((Number(sec)||15) / 5) * 5));
  return v;
}
function calcSegDur(s){
  if(!s) return 15;
  const shots = s.shots || [];
  const maxEnd = shots.reduce((mx, sh) => Math.max(mx, parseFloat(sh.end)||0), 0);
  if(maxEnd > 0) return Math.max(1, Math.round(maxEnd));
  const m = (s.raw||'').match(/(\d+)\s*[sS秒]/);
  return m ? Math.max(1, parseInt(m[1],10)) : 15;
}
const SEG_REF_DISABLED = {};
const SEG_USE_SBD = {};
function sbdOn(segNo){
  const k = String(segNo);
  if(typeof SEG_USE_SBD[k] === 'undefined'){
    const saved = (BOOT?.state?.seg_use_sbd || {})[k];
    SEG_USE_SBD[k] = (saved === true);
  }
  return SEG_USE_SBD[k] === true;
}
async function toggleSegSbd(segNo, checked){
  SEG_USE_SBD[String(segNo)] = !!checked;
  BOOT.state.seg_use_sbd = BOOT.state.seg_use_sbd || {};
  BOOT.state.seg_use_sbd[String(segNo)] = !!checked;
  renderFeed();
  try{ await api('/api/save_seg_use_sbd', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({seg:segNo, use_sbd:!!checked})}); }catch(e){}
}
let PENDING_VID_SUBMIT = null;
function getDisabledRefSet(segNo){
  const saved = (BOOT?.state?.seg_ref_disabled||{})[String(segNo)];
  if(!SEG_REF_DISABLED[segNo]) SEG_REF_DISABLED[segNo] = new Set(Array.isArray(saved) ? saved : []);
  return SEG_REF_DISABLED[segNo];
}
function getActiveSegRefs(seg){
  const dis = getDisabledRefSet(seg.no);
  return (resolveSegRefs(seg) || []).map(a => typeof a === 'string' ? a : (a && a.code)).filter(c => c && !dis.has(c));
}
async function toggleSegRef(segNo, code, checked){
  const dis = getDisabledRefSet(segNo);
  if(checked) dis.delete(code);
  else dis.add(code);
  const arr = Array.from(dis);
  BOOT.state.seg_ref_disabled = BOOT.state.seg_ref_disabled || {};
  BOOT.state.seg_ref_disabled[String(segNo)] = arr;
  renderFeed();
  try{ await api('/api/save_seg_ref_disabled', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({seg:segNo, disabled:arr})}); }catch(e){}
}
function applyPreflightDur(segNo, newDur){
  const inp = document.getElementById('segdur_' + segNo);
  if(inp) inp.value = newDur;
  genVideoSeg(segNo);
}
function closeVidConfirm(){
  PENDING_VID_SUBMIT = null;
  const m = document.getElementById('vidConfirmModal');
  if(m) m.style.display = 'none';
}
async function confirmSubmitVideo(){
  if(!PENDING_VID_SUBMIT) return;
  const p = PENDING_VID_SUBMIT;
  closeVidConfirm();
  try{
    await api('/api/jobs/submit_video', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify(p.payload)
    });
    toast(`已加入后台任务中心：『${p.segName}』→ ${p.payload.model}`);
    pollJobsNow();
  }catch(e){ toast('提交失败：' + e.message); }
}
async function genVideoSeg(segNo){
  const st = BOOT.state.api || {};
  const segVm = ((document.getElementById('segmdl_'+segNo)||{}).value || '').trim();
  const vm = segVm || (st.video_model || '').trim();
  if(!vm){ openApiModal(); return toast('请先配置图/视频 API Key 并选择一个视频模型'); }
  const seg = (BOOT?.data?.segments||[]).find(x=>x.no===segNo);
  if(!seg || !seg.raw){ return toast('该段投喂原文为空，无法生视频'); }
  const textOnly = !!(document.getElementById('vidTextOnly') && document.getElementById('vidTextOnly').checked);
  const disabledSet = getDisabledRefSet(segNo);
  let refs = [];
  if(!textOnly){
    try{ refs = (resolveSegRefs(seg) || []).map(a => typeof a === 'string' ? a : (a && a.code)).filter(c => c && !disabledSet.has(c)); }catch(e){ refs = []; }
  }
  const segDurInput = parseInt((document.getElementById('segdur_'+segNo)||{}).value || '0', 10) || 0;
  const autoSegDur = calcSegDur(seg);
  const globalForceDur = parseInt((st.video_duration||'0'), 10) || 0;
  const dur = segDurInput || globalForceDur || autoSegDur;
  const ratio = (BOOT?.data?.aspect) || '16:9';
  const afMap = BOOT?.state?.asset_files || {};
  const assetList = BOOT?.data?.merged_assets || [];
  const uploadedRefs = refs.filter(c => !!afMap[c]).slice(0, 30);
  const missingRefs = refs.filter(c => !afMap[c]);
  const refNameOf = c => {
    if(String(c).startsWith('TAIL-')) return '上段尾帧衔接';
    const hit = assetList.find(a => (a.code||'').toUpperCase() === String(c).toUpperCase());
    return hit ? (hit.name || c) : c;
  };
  let q = null, pf = null;
  try{ q = await api('/api/quote',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:vm, duration:dur, has_ref:uploadedRefs.length>0})}); }catch(e){ q = null; }
  try{ pf = await api('/api/preflight_video',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seg:segNo, model:vm, duration:dur, ratio:ratio, refs:uploadedRefs, use_storyboard:(!textOnly && sbdOn(segNo))})}); }catch(e){ pf = null; }
  const priceTxt = (q && q.price != null) ? (q.price + ' ' + (q.currency || 'credits')) : '按站点实时计费';
  const balTxt = (q && q.balance != null) ? (q.balance + ' credits') : '—';

  const sfMap = BOOT?.state?.shot_frames || {};
  const sbdShots = (!textOnly && sbdOn(segNo))
    ? (seg.shots || []).filter(sh => !!sfMap[`${segNo}_${sh.no}`]).slice(0, Math.max(0, ((pf && pf.max_refs) || 30) - uploadedRefs.length))
    : [];
  const useSbd = sbdShots.length > 0;
  const allChips = uploadedRefs.map((c,i) =>
    `<div style="display:flex;align-items:center;gap:6px;padding:4px 8px 4px 4px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border)">
      <img src="/files/assets/${encodeURIComponent(afMap[c].file)}" style="width:36px;height:36px;object-fit:cover;border-radius:8px">
      <div><div class="mono" style="font-size:11px;color:var(--accent);font-weight:700">@图片${i+1}</div><div style="font-size:12px;color:var(--text)">${esc(refNameOf(c))}</div></div>
    </div>`
  ).concat(sbdShots.map((sh, j) => {
    const slot = uploadedRefs.length + j + 1;
    const tc = (sh.end > sh.start) ? `${sh.start}-${sh.end}s` : `镜${sh.no}`;
    return `<div style="display:flex;align-items:center;gap:6px;padding:4px 8px 4px 4px;border-radius:8px;background:rgba(70,197,211,.08);border:1px solid var(--accent-line)">
      <img src="/files/frames/${encodeURIComponent(sfMap[`${segNo}_${sh.no}`])}" style="width:36px;height:36px;object-fit:cover;border-radius:8px">
      <div><div class="mono" style="font-size:11px;color:var(--accent);font-weight:700">@图片${slot}·参考</div><div style="font-size:12px;color:var(--text)">镜${sh.no} (${tc})</div></div>
    </div>`;
  }));
  const thumbsHtml = allChips.length
    ? `<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:6px">${allChips.join('')}</div>`
    : `<div style="font-size:12px;color:var(--text-3);margin-top:4px">${textOnly ? '已勾选仅文生视频（不传参考图）' : '本段当前未勾选任何已上传参考图，将按纯文生提交'}</div>`;

  const pfIssues = (pf && Array.isArray(pf.issues)) ? pf.issues : [];
  const durWarn = pfIssues.map(it => {
    const isErr = it.level === 'error';
    const chips = (it.choices && it.choices.length)
      ? `<div class="row" style="gap:5px;margin-top:6px;flex-wrap:wrap">` + it.choices.map(v => `<button class="btn sm accent" onclick="applyPreflightDur(${segNo},${v})">一键改为 ${v}s</button>`).join('') + `</div>`
      : '';
    return `<div style="padding:8px 10px;border-radius:8px;background:${isErr?'rgba(239,68,68,.12)':'rgba(70,197,211,.12)'};border:1px solid ${isErr?'rgba(239,68,68,.45)':'var(--accent-line)'};font-size:12px;color:${isErr?'#fca5a5':'var(--accent)'}">${isErr?'⛔ 预检拦截：':'💡 预检提醒：'}${esc(it.msg)}${chips}</div>`;
  }).join('');
  const missWarn = (!textOnly && missingRefs.length) ? `<div style="padding:7px 10px;border-radius:8px;background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.4);font-size:12px;color:#fca5a5">!️ 以下素材尚未上传：${esc(missingRefs.map(c=>refNameOf(c)+'('+c+')').join('、'))}，对应角色/场景将无法锁脸锁景。</div>` : '';

  document.getElementById('vidConfirmBody').innerHTML = `
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;padding:10px 12px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
      <div><span style="color:var(--text-3)">段落：</span><strong style="color:var(--text)">${esc(seg.name)}</strong></div>
      <div><span style="color:var(--text-3)">模型：</span><strong style="color:var(--accent)">${esc(vm)}</strong></div>
      <div><span style="color:var(--text-3)">画幅 / 时长：</span><strong class="mono">${esc(ratio)} · ${dur} 秒</strong></div>
      <div><span style="color:var(--text-3)">预估费用 / 余额：</span><strong class="mono">${esc(priceTxt)} / ${esc(balTxt)}</strong></div>
    </div>
    <div><div style="font-size:12px;color:var(--text-3)">本段严格绑定参考图（${uploadedRefs.length} 张资产${useSbd ? ` + ${sbdShots.length} 张逐镜故事板弱参考` : ``}）：</div>${thumbsHtml}</div>
    ${(() => {
      const vmap = BOOT?.state?.voice_files || {};
      const allSegRefs = [...new Set([...(uploadedRefs||[]), ...(missingRefs||[])])]; const vRefs = allSegRefs.filter(c => !!vmap[c]);
      if(!vRefs.length) return '';
      const chips = vRefs.map((c, idx) => `<span class="pill gold mono" style="font-size:11px">🎙️ @音频${idx+1} · ${esc(refNameOf(c))} (${esc(vmap[c].orig_name||vmap[c].file)})</span>`).join(' ');
      return `<div style="margin-top:6px"><div style="font-size:12px;color:var(--text-3);margin-bottom:4px">本段随附角色参考音色音频（${vRefs.length} 段，自动写入 @音频 绑定）：</div><div class="row" style="flex-wrap:wrap;gap:6px">${chips}</div></div>`;
    })()}
    ${durWarn}${missWarn}
  `;
  PENDING_VID_SUBMIT = { segName: seg.name, payload: {seg: segNo, prompt: seg.raw, model: vm, duration: dur, ratio: ratio, refs: uploadedRefs, use_storyboard: useSbd} };
  document.getElementById('vidConfirmModal').style.display = 'flex';
}
let CUR_TAB = 'script';
let LAST_MAIN_TAB = 'script';
function switchTab(id, el){
  if(id !== 'feed' && typeof PV3D !== 'undefined' && PV3D.open){
    if(PV3D.recording && PV3D.recorder && PV3D.recorder.state === 'recording'){
      try{ PV3D.recorder.stop(); }catch(e){}
    }
    PV3D.playing = false;
    const pb = document.getElementById('pv3dPlayBtn');
    if(pb) pb.textContent = '▶ 播放';
  }
  if(id !== 'cfg'){
    LAST_MAIN_TAB = id;
    try{ sessionStorage.setItem('studio_cur_tab', id); }catch(e){}
  }
  CUR_TAB = id;
  document.querySelectorAll('.top-seg-btn').forEach(b=>b.classList.toggle('active', b.dataset.tab===id));
  document.querySelectorAll('.pane').forEach(p=>p.classList.remove('active'));
  document.querySelectorAll('.step-btn').forEach(b=>b.classList.remove('active'));
  document.getElementById('pane-'+id).classList.add('active');
  if(el && el.classList.contains('step-btn')) el.classList.add('active');
  else{ const b=document.querySelector(`.step-btn[data-tab="${id}"]`); if(b) b.classList.add('active'); }
  renderSideRails();
  syncCopilotContext();
  if(id === 'feed' && typeof PV3D !== 'undefined' && !PV3D.open && !PV3D.userClosed && typeof togglePrevis3D === 'function'){
    setTimeout(()=>{ if(CUR_TAB==='feed' && !PV3D.open && !PV3D.userClosed) togglePrevis3D(true); }, 60);
  }
  const cfgBtn = document.getElementById('cfgToggleBtn');
  const cfgLbl = document.getElementById('cfgToggleLbl');
  if(cfgBtn && cfgLbl){
    if(id === 'cfg'){
      cfgBtn.style.borderColor = 'var(--accent-line)';
      cfgBtn.style.color = 'var(--accent)';
      cfgLbl.textContent = '关闭设置 ✕';
    } else {
      cfgBtn.style.borderColor = '';
      cfgBtn.style.color = '';
      cfgLbl.textContent = '设置与交付';
    }
  }
}
function toggleCfgTab(){
  if(CUR_TAB === 'cfg') switchTab(LAST_MAIN_TAB || 'assets');
  else switchTab('cfg');
}
document.addEventListener('click', e => {
  const inside = e.target && e.target.closest ? e.target.closest('details.seg-more') : null;
  document.querySelectorAll('details.seg-more[open]').forEach(d => {
    if(d !== inside) d.removeAttribute('open');
  });
});
document.addEventListener('keydown', e => {
  if(e.key !== 'Escape') return;
  const openModal = [...document.querySelectorAll('.modal')].find(m => m.style.display === 'flex');
  if(openModal){ openModal.style.display = 'none'; return; }
  if(CUR_TAB === 'cfg') toggleCfgTab();
});
function jumpTab(id){ switchTab(id, document.querySelector(`.step-btn[data-tab="${id}"]`)); }
function openLightbox(url){document.getElementById('lightboxImg').src=url;document.getElementById('lightbox').style.display='flex';}
function setAssetScope(sc, el){
  ASSET_SCOPE = sc;
  if(el && el.parentElement) el.parentElement.querySelectorAll('.seg-opt').forEach(b=>b.classList.remove('active'));
  if(el) el.classList.add('active');
  renderAssets();
}
function isAssetInCurrentEp(a){
  const curTxt = ((document.getElementById('scriptEditor')||{}).value || BOOT?.state?.script_text || '');
  if(!curTxt.trim()) return true;
  const nm = String(a.name || '').trim();
  const cd = String(a.code || '').trim();
  if(nm && nm.length >= 2 && curTxt.includes(nm)) return true;
  if(cd && curTxt.includes(cd)) return true;
  // Also match core surname/base token for props/scenes like 渔港码头 / 潜水包 / 徽章
  const toks = nm.split(/[\s·（）()]+/).filter(t => t.length >= 2);
  return toks.some(t => curTxt.includes(t));
}
function setAssetFilter(f, el){
  ASSET_FILTER = f;
  el.parentElement.querySelectorAll('.seg-opt').forEach(b=>b.classList.remove('active'));
  el.classList.add('active');
  renderAssets();
}

async function api(path, opts={}){
  const r = await fetch(path, opts);
  const data = await r.json();
  if(!r.ok || data.error) throw new Error(data.error || ('HTTP '+r.status));
  return data;
}

function scheduleAutoSave(){
  clearTimeout(SAVE_TIMER);
  SAVE_TIMER = setTimeout(async ()=>{
    try{
      await api('/api/save_timeline',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({clips:BOOT.state.clips,subtitles:BOOT.state.subtitles})});
      const dot=document.getElementById('saveDot'); dot.classList.add('show');
      clearTimeout(dot._tm); dot._tm=setTimeout(()=>dot.classList.remove('show'),1800);
    }catch(e){}
  }, 450);
}

function calcTotalDur(){
  const clips = BOOT?.state?.clips || [];
  let cur = 0;
  clips.forEach((c, idx)=>{
    const eff = Math.max(0.5, (c.duration||28) - (c.trim_start||0) - (c.trim_end||0));
    const tr = (idx>0 && (c.transition==='crossfade'||c.transition==='fadeblack')) ? 0.35 : 0;
    cur = Math.max(0, cur - tr) + eff;
  });
  return cur;
}

function renderCoach(){
  const list = BOOT.data.merged_assets || [];
  const af = BOOT.state.asset_files || {};
  const segs = BOOT.data.segments || [];
  const vf = BOOT.state.video_files || {};
  const readyA = list.filter(a=>af[a.code]).length;
  const missA = list.length - readyA;
  const readyVid = segs.filter(s=>vf[String(s.no)]).length;

  document.getElementById('cnt-assets').textContent = `${readyA}/${list.length}`;
  document.getElementById('cnt-vid').textContent = `${readyVid}/${segs.length}`;

  const msgEl = document.getElementById('coachMsg');
  const hintEl = document.getElementById('coachHint');
  const actEl = document.getElementById('coachAction');

  if(list.length > 0 && readyA === 0){
    msgEl.textContent = '第一步：将生成好的资产图整批拖入下方虚线区';
    hintEl.textContent = `本集共需 ${list.length} 张参考图，也可点单张卡片复制提示词逐张生成。`;
    actEl.innerHTML = `<button class="btn primary" onclick="jumpTab('assets');document.getElementById('batchInput').click()">批量导入图片</button>`;
  }else if(missA > 0){
    msgEl.textContent = `已就绪 ${readyA} 张参考图，还差 ${missA} 张即可全套打包`;
    hintEl.textContent = '可切换「仅看缺图」快速补齐剩余资产。';
    actEl.innerHTML = `<button class="btn primary" onclick="jumpTab('assets')">补齐剩余 ${missA} 张</button>`;
  }else if(readyVid < segs.length){
    msgEl.textContent = readyVid === 0 ? '参考图已全部齐套，前往第二步打包跑视频' : `已导入 ${readyVid} / ${segs.length} 段成片，继续拖入剩余 MP4`;
    hintEl.textContent = '视频导入后可点击左侧分镜直跳复盘，随后一键导出剪映草稿。';
    actEl.innerHTML = `<button class="btn primary" onclick="jumpTab('feed')">前往第二步</button>`;
  }else{
    msgEl.textContent = '全部视频片段已齐套，可直接导出剪映专业版草稿';
    hintEl.textContent = `预计总时长 ${calcTotalDur().toFixed(1)} 秒，字幕与转场已自动同步。`;
    actEl.innerHTML = `<button class="btn jy" onclick="jumpTab('edit')">一键导出剪映</button>`;
  }
}


let JOBS_TIMER = null;
let LAST_DONE_IDS = new Set();
let LAST_FAIL_IDS = new Set();

function isFixedTailMode(){
  // [V9.5.21] D 锁二选一：① 换机位硬切（首选）/ ② 尾帧定格承接
  const dl = String((BOOT?.data?.d_lock) || '');
  if(!dl) return false;
  const tail = /尾帧|定格|②/.test(dl);
  const hard = /硬切|①/.test(dl);
  return tail && !hard;
}
function pv3dDLockCheck(sh){
  // [V9.5.21] D 锁从「仅展示」变为「参与校验」：镜像 Skill C1b-HARDCUT-FREEZE / C11b
  const dl = String((BOOT?.data?.d_lock) || '');
  if(!dl) return { ok: true, text: '未声明（按需）', color: '#94a3b8', tip: '主档未声明 D 锁，按需处理' };
  const tail = isFixedTailMode();
  const label = tail ? '② 尾帧定格承接' : '① 换机位硬切';
  const arr = (typeof PV3D !== 'undefined' && PV3D && PV3D.shots) || [];
  let lastIdx = -1;
  arr.forEach((s, i) => { if (Number(s.segNo) === Number(sh.segNo)) lastIdx = i; });
  if (lastIdx < 0 || arr[lastIdx].key !== sh.key) {
    return { ok: true, text: label + '（仅约束段末镜）', color: '#94a3b8', tip: 'D 锁只约束段末镜，非段末镜不判' };
  }
  const txt = String(sh.desc || '');
  const hasFreeze = /稳停定格|画面定格|保持姿态与站位|动作完全静止|静止定格|定格/.test(txt);
  const hasMargin = /接口余量/.test(txt);
  if (tail) {
    const segs = (BOOT?.data?.segments) || [];
    const nextNo = Number(sh.segNo) + 1;
    const hasNext = segs.some(s => Number(s.no) === nextNo);
    const attached = !hasNext || !!(BOOT?.state?.seg_tail_frames && BOOT.state.seg_tail_frames[String(nextNo)]);
    if (!hasFreeze) return { ok: false, text: '② 尾帧定格：末镜缺稳停定格', color: '#facc15', tip: 'D 锁② 末 0.5s 必写「稳停定格」（Skill C11b）' };
    if (!attached) return { ok: false, text: '② 尾帧定格：下段未挂尾帧', color: '#facc15', tip: 'D 锁② 下段首镜需挂本段尾帧 TAIL-' + sh.segNo + '（段缝顶栏「截本段尾帧挂下段」）' };
    return { ok: true, text: label, color: '#4ade80', tip: '' };
  }
  if (hasFreeze || hasMargin) {
    return { ok: false, text: '① 硬切：末镜误写定格/接口余量', color: '#facc15', tip: 'D 锁① 禁写末 0.5s 定格或接口余量（Skill C1b-HARDCUT-FREEZE 会 FAIL）' };
  }
  return { ok: true, text: label, color: '#4ade80', tip: '' };
}
async function clearTailFrame(toSeg){
  await api('/api/clear_next_first_frame',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({to_seg:toSeg})});
  toast(`已取消第 ${toSeg} 段的上段尾帧挂载`);
  await refresh();
}
function jumpToAssetCard(code){
  if(CUR_TAB !== 'assets') switchTab('assets');
  const el = document.querySelector(`.card[data-code="${CSS.escape(code)}"]`);
  if(el){ el.scrollIntoView({behavior:'smooth',block:'center'}); el.style.borderColor='var(--accent)'; setTimeout(()=>el.style.borderColor='',1200); }
}
function jumpToSegCard(segNo){
  if(CUR_TAB !== 'feed') switchTab('feed');
  const el = document.querySelector(`details.tree-l3[data-seg="${segNo}"]`);
  if(el){
    let p = el.parentElement;
    while(p){ if(p.tagName==='DETAILS') p.open=true; p=p.parentElement; }
    el.open = true;
    el.scrollIntoView({behavior:'smooth',block:'start'});
  }
}
function renderSideRails(){
  const listEl = document.getElementById('leftRailList');
  const titleEl = document.getElementById('leftRailTitle');
  const badgeEl = document.getElementById('leftRailBadge');
  const statsEl = document.getElementById('leftRailStats');
  if(!listEl) return;
  const assets = BOOT?.data?.merged_assets || [];
  const af = BOOT?.state?.asset_files || {};
  const segs = BOOT?.data?.segments || [];
  const vf = BOOT?.state?.video_files || {};
  const readyA = assets.filter(a=>af[a.code]).length;
  const readyV = segs.filter(s=>vf[String(s.no)]).length;

  if(CUR_TAB === 'assets'){
    titleEl.textContent = '资产快跳目录';
    badgeEl.textContent = `${readyA}/${assets.length}`;
    listEl.innerHTML = assets.map(a =>
      `<div class="rail-item" onclick="jumpToAssetCard('${esc(a.code)}')"><span class="rail-dot ${af[a.code]?'ok':'warn'}"></span><span class="mono" style="font-size:11px;color:var(--text-3)">${esc(a.code)}</span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.name)}</span></div>`
    ).join('') || '<div style="font-size:12px;color:var(--text-3)">暂无资产</div>';
  } else {
    titleEl.textContent = '分镜段落快跳';
    badgeEl.textContent = `${readyV}/${segs.length}`;
    listEl.innerHTML = segs.map(s =>
      `<div class="rail-item" onclick="jumpToSegCard(${s.no})"><span class="rail-dot ${vf[String(s.no)]?'ok':'warn'}"></span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(s.name)}</span></div>`
    ).join('') || '<div style="font-size:12px;color:var(--text-3)">暂无段落</div>';
  }

  const dl = BOOT?.data?.d_lock || '未声明（按需）';
  statsEl.innerHTML = `
    <div class="head"><span>视觉资产</span><strong class="mono" style="color:${readyA===assets.length&&assets.length?'#34d399':'var(--accent)'}">${readyA} / ${assets.length}</strong></div>
    <div class="head"><span>视频成片</span><strong class="mono" style="color:${readyV===segs.length&&segs.length?'#34d399':'var(--accent)'}">${readyV} / ${segs.length}</strong></div>
    <div style="font-size:11px;color:var(--text-3);padding-top:4px;border-top:1px solid var(--border)">跨段衔接：${esc(dl)}（空镜/技巧转场按剧情）</div>
  `;
}

function openJobsModal(){ document.getElementById('jobsModal').style.display='flex'; pollJobsNow(); }
function closeJobsModal(){ document.getElementById('jobsModal').style.display='none'; }
async function clearFinishedJobs(){ await api('/api/jobs/clear',{method:'POST'}); pollJobsNow(); }
async function rescueVideoJobs(){
  try{
    const r = await api('/api/jobs/rescue',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    toast(r.count ? `已重新接管 ${r.count} 个视频任务，出片后会自动挂载` : '没有可找回的视频任务（缺少远端任务号或已成功）');
    pollJobsNow();
  }catch(e){ toast('找回失败：'+e.message); }
}
async function selectVideoVersion(segNo, file){
  await api('/api/select_video_version',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seg:segNo,file})});
  toast(`第 ${segNo} 段已切换定稿版本`); await refresh();
}
async function sendTailToNextSeg(fromSeg){
  const v = document.getElementById('vid_'+fromSeg);
  if(!v || !v.videoWidth){ return toast('请先播放加载该段视频再截取末帧'); }
  const c = document.createElement('canvas');
  c.width = v.videoWidth; c.height = v.videoHeight;
  c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
  const b64 = c.toDataURL('image/png').split(',')[1];
  const toSeg = fromSeg + 1;
  const r = await api('/api/set_next_first_frame',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({from_seg:fromSeg,to_seg:toSeg,b64})});
  toast(`已截取第 ${fromSeg} 段帧并自动挂载为第 ${toSeg} 段首帧参考图（${r.code}）`);
  await refresh();
}
function renderJobsUI(jobs){
  const running = jobs.filter(j=>j.status==='running');
  const badge = document.getElementById('jobsRunCnt');
  if(badge){
    badge.style.display = running.length ? 'inline-flex' : 'none';
    badge.textContent = String(running.length);
    badge.title = running.length + ' 个后台任务运行中，点击查看';
  }
  const mini = document.getElementById('rightJobsMini');
  if(mini){
    const nowM = Math.floor(Date.now()/1000);
    const show = jobs.slice(0, 4);
    mini.innerHTML = show.length ? show.map(j => {
      const d = Math.max(0, (j.finished_at||nowM)-(j.started_at||nowM));
      const t = `${String(Math.floor(d/60)).padStart(2,'0')}:${String(d%60).padStart(2,'0')}`;
      const col = j.status==='running'?'var(--accent)':(j.status==='done'?'#34d399':'#fca5a5');
      return `<div style="display:flex;justify-content:space-between;gap:6px"><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-2)">${esc(j.label)}</span><span class="mono" style="color:${col};flex-shrink:0">${j.status==='running'?t:(j.status==='done'?'完成':'失败')}</span></div>`;
    }).join('') : '暂无运行中任务';
  }
  const el = document.getElementById('jobsList');
  if(!el) return;
  if(!jobs.length){ el.innerHTML = '<div style="text-align:center;padding:24px;color:var(--text-3);font-size:13.5px">暂无后台任务</div>'; return; }
  const now = Math.floor(Date.now()/1000);
  el.innerHTML = jobs.map(j => {
    const dur = Math.max(0, (j.finished_at || now) - (j.started_at || now));
    const mm = String(Math.floor(dur/60)).padStart(2,'0'), ss = String(dur%60).padStart(2,'0');
    const stPill = j.status==='running' ? `<span class="pill gold mono">运行中 ${mm}:${ss}</span>`
      : (j.status==='done' ? `<span class="pill ok mono">已完成 ${mm}:${ss}</span>` : `<span class="pill warn mono">失败 ${mm}:${ss}</span>`);
    return `<div style="padding:10px 12px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
      <div class="head"><strong style="font-size:13.5px">${esc(j.label)}</strong>${stPill}</div>
      <div style="font-size:12px;color:var(--text-3);margin-top:4px">模型：${esc(j.model||'默认')}${j.result_file?' · 产物：'+esc(j.result_file):''}</div>
      ${j.phase ? `<div style="font-size:12px;color:var(--accent);margin-top:4px">${esc(j.phase)}</div>` : ''}
      ${j.error ? `<div style="font-size:12px;color:#fca5a5;margin-top:4px;word-break:break-all">${esc(j.error)}</div>` : ''}
    </div>`;
  }).join('');
}
async function pollJobsNow(){
  try{
    const r = await api('/api/jobs');
    const jobs = r.jobs || [];
    renderJobsUI(jobs);
    let newlyDone = false;
    let newlyFail = null;
    jobs.forEach(j => {
      if(j.status==='done' && !LAST_DONE_IDS.has(j.id)){ LAST_DONE_IDS.add(j.id); newlyDone = true; }
      if(j.status==='failed' && !LAST_FAIL_IDS.has(j.id)){ LAST_FAIL_IDS.add(j.id); newlyFail = j; }
    });
    if(newlyDone){ toast('后台任务已完成，已自动挂载最新产物'); await refresh(); }
    if(newlyFail){
      toast(`任务失败（${newlyFail.label}）：${newlyFail.error || '未知错误'}`);
      openJobsModal();
    }
    const hasRun = jobs.some(j=>j.status==='running');
    if(hasRun && !JOBS_TIMER) JOBS_TIMER = setInterval(pollJobsNow, 2500);
    if(!hasRun && JOBS_TIMER){ clearInterval(JOBS_TIMER); JOBS_TIMER = null; }
  }catch(e){}
}


let HL_TIER = 30;
let HL_ITEMS = [];
function pickHighlightTier(sec, btn){
  HL_TIER = sec;
  document.querySelectorAll('#hlTierTabs .seg-opt').forEach(b=>b.classList.remove('active'));
  if(btn) btn.classList.add('active');
  runAutoHighlight();
}

function onAssetRatioChange(code, newRatio){
  const ta = document.getElementById('pr_' + code);
  if(!ta) return;
  const style = (BOOT?.state?.project_style || '').trim();
  let v = (ta.value || '').trim();
  v = v.replace(/^(?:【比例[：:][^】]+】\s*)+(?:【画风[：:][^】]+】\s*)*\n?/, '').trim();
  const head = `【比例：${newRatio}】` + (style ? `【画风：${style}】` : '');
  ta.value = head + '\n' + v;
  const item = (BOOT?.data?.merged_assets || []).find(x => x.code === code);
  if(item) item.ratio = newRatio;
  saveAssetPrompt(code, ta.value);
  toast(`已将 ${code} 画幅设为 ${newRatio} 并同步至提示词开头`);
}

async function saveAssetPrompt(code, text){ (BOOT.state.asset_prompts_override = BOOT.state.asset_prompts_override || {})[code] = text; await api('/api/save_asset_prompt',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code, text})}); }
async function toggleHighlightStar(key){
  const r = await api('/api/toggle_highlight_star',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key})});
  BOOT.state.highlight_stars = r.stars || [];
  renderFeed();
  toast(BOOT.state.highlight_stars.includes(key) ? '已标为高光镜头 ★' : '已取消高光标星');
  if(HL_ITEMS && HL_ITEMS.length) runAutoHighlight();
}
function renderHighlightList(items, title){
  HL_ITEMS = items || [];
  const tot = HL_ITEMS.reduce((a,x)=>a+(x.dur||0), 0);
  const badge = document.getElementById('hlDurBadge');
  if(badge) badge.textContent = `${HL_ITEMS.length} 镜 · 约 ${tot.toFixed(1)}s（目标 ${HL_TIER}s 档）`;
  const trow = document.getElementById('hlTitleRow');
  if(trow){ if(title){ trow.style.display='block'; trow.textContent='建议引流标题：' + title; } else { trow.style.display='none'; } }
  const el = document.getElementById('hlList');
  if(!el) return;
  if(!HL_ITEMS.length){ el.innerHTML = '当前没有可选高光镜头（请先导入成片 MP4，或重新点「智能规则挑高光」）'; return; }
  el.innerHTML = HL_ITEMS.map((it, idx) =>
    `<div style="display:inline-flex;align-items:center;gap:6px;padding:5px 9px;border-radius:8px;background:var(--surface-2);border:1px solid ${it.has_vid?'rgba(52,211,153,.35)':'var(--border)'}">
      <span class="mono" style="color:var(--accent)">段${it.seg}镜${it.shot}</span>
      <span class="mono" style="color:var(--text-3)">${it.dur}s</span>
      <span style="max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-2)" title="${esc(it.text)}">${esc(it.reason)}</span>
      <button style="background:none;border:none;color:#fca5a5;cursor:pointer;font-size:11px;padding:0" title="移出高光" onclick="HL_ITEMS.splice(${idx},1);renderHighlightList(HL_ITEMS)">✕</button>
    </div>`
  ).join('');
}
async function runAutoHighlight(){
  try{
    const r = await api('/api/highlight_auto_pick',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target_sec:HL_TIER})});
    renderHighlightList(r.items || [], '');
    if(r.warning && !(r.items||[]).length){ toast(r.warning); return; }
    toast(`已按 ${HL_TIER}s 档挑出 ${r.items.length} 个镜头（约 ${r.total_dur}s，目标 ${HL_TIER}s）`);
  }catch(e){ toast('挑高光失败：'+e.message); }
}
async function runAiHighlight(){
  if(!((BOOT?.state?.api||{}).llm_api_key||'').trim() && !hasApiKey()){ openApiModal(); return toast('AI 挑高光需配置文本大模型 Key（sen.tk66.cn），请先配置或直接使用左侧「智能规则挑高光」'); }
  const btn = document.getElementById('hlAiBtn');
  if(btn){ btn.disabled=true; btn.textContent='AI 分析中…'; }
  try{
    const r = await api('/api/highlight_ai_pick',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({target_sec:HL_TIER})});
    renderHighlightList(r.items || [], r.title || '');
    if(r.warning && !(r.items||[]).length){ toast(r.warning); return; }
    toast(`AI 已选出 ${r.items.length} 个高光镜头（约 ${r.total_dur}s，目标 ${HL_TIER}s）`);
  }catch(e){ toast('AI 挑高光失败：'+e.message); }
  finally{ if(btn){ btn.disabled=false; btn.textContent='AI 智能挑高光'; } }
}
async function exportHighlightMp4(){
  if(!HL_ITEMS.length) await runAutoHighlight();
  if(!HL_ITEMS.length) return;
  toast('正在合成高光切片 MP4…');
  try{
    const r = await api('/api/highlight_export_mp4',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({items:HL_ITEMS,target_sec:HL_TIER})});
    document.getElementById('hlPreviewBox').style.display='block';
    document.getElementById('hlVid').src = r.url + '?t=' + Date.now();
    document.getElementById('hlDlLink').href = r.url;
    document.getElementById('hlDlLink').download = r.file;
    toast(`高光切片已合成：${r.clips||''} 个镜头 / 约 ${r.total_dur||''}s${r.skipped?'（已跳过 '+r.skipped+' 个无 MP4 镜头）':''}：${r.file}`);
  }catch(e){ toast('合成失败：'+e.message); }
}
async function exportHighlightJianying(){
  if(!HL_ITEMS.length) await runAutoHighlight();
  if(!HL_ITEMS.length) return;
  toast('正在打包高光剪映草稿 ZIP…');
  try{
    const resp = await fetch('/api/highlight_export_jianying',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({items:HL_ITEMS,target_sec:HL_TIER})});
    if(!resp.ok){ const j=await resp.json().catch(()=>({})); throw new Error(j.error||('HTTP '+resp.status)); }
    const blob = await resp.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `高光${HL_TIER}s_剪映草稿.zip`;
    a.click();
    toast('高光剪映草稿 ZIP 已开始下载（含独立字幕轨，可在剪映里直接改字/改样式）');
  }catch(e){ toast('导出失败：'+e.message); }
}


function buildLiveModelList(liveList, curVal){
  const seen = new Set();
  const ordered = [];
  const push = v => { const s=(v||'').trim(); if(s && !seen.has(s)){ seen.add(s); ordered.push(s); } };
  if(curVal) push(curVal);
  (liveList||[]).forEach(push);
  return ordered;
}
function buildVideoModelOptions(curVal){
  const live = (BOOT?.state?.cached_models?.video) || [];
  const list = buildLiveModelList(live, curVal);
  if(!list.length) return '<option value="">请先点顶部「拉取」执行模型拉取获取视频模型</option>';
  return list.map(m => `<option value="${esc(m)}" ${m===curVal?'selected':''}>${esc(m)}</option>`).join('');
}
function renderInlineModelPickers(){
  const a = BOOT?.state?.api || {};
  const cm = BOOT?.state?.cached_models || {};
  const imgSel = document.getElementById('inlineImgModel');
  if(imgSel){
    const curImg = (a.model || '').trim();
    const list = buildLiveModelList(cm.image, curImg);
    if(!list.length){
      imgSel.innerHTML = '<option value="">请先配置模型拉取并点「拉取」</option>';
    } else {
      imgSel.innerHTML = list.map(m => `<option value="${esc(m)}" ${m===curImg?'selected':''}>${esc(m)}</option>`).join('');
    }
  }
  const vidSel = document.getElementById('inlineVidModel');
  if(vidSel){
    const curVid = (a.video_model || '').trim();
    const list = buildLiveModelList(cm.video, curVid);
    if(!list.length){
      vidSel.innerHTML = '<option value="">请先点「拉取」执行模型拉取同步视频模型</option>';
    } else {
      vidSel.innerHTML = (curVid ? '' : '<option value="">选择已拉取的视频模型…</option>') +
        list.map(m => `<option value="${esc(m)}" ${m===curVid?'selected':''}>${esc(m)}</option>`).join('');
    }
  }
}
async function quickSwitchModel(kind, val){
  if(!val) return;
  const patch = {};
  if(kind === 'image'){
    patch.model = val;
    if(/banana|gemini/i.test(val)) patch.provider = 'relay_chat';
    else if(/tt-image|seedream|flux|jimeng|gpt-image/i.test(val)) patch.provider = 'relay_images';
  } else {
    patch.video_model = val;
  }
  BOOT.state.api = Object.assign({}, BOOT.state.api || {}, patch);
  await api('/api/save_api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(patch)});
  renderCoach();
  if(kind === 'video') renderFeed();
  toast(`已切换${kind==='image'?'生图':'默认视频'}模型为：${val}`);
}
async function quickPullModels(){
  const a = BOOT?.state?.api || {};
  if(!hasApiKey()){ openApiModal(); return toast('请先填入模型拉取地址与 API Key，再拉取实时模型'); }
  toast('正在从模型接口拉取最新模型列表…');
  try{
    const r = await api('/api/list_models',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider:a.provider||'relay_images', base_url:a.base_url||'', api_key:a.api_key||''})});
    const imgs = (r.image_models && r.image_models.length) ? r.image_models : (r.all_models || []);
    const vids = (r.video_models && r.video_models.length) ? r.video_models : (r.all_models || []);
    BOOT.state.cached_models = { image: imgs, video: vids, all: r.all_models || [] };
    const patch = {};
    if(!(BOOT.state.api?.model||'').trim() && imgs.length) patch.model = imgs[0];
    if(!(BOOT.state.api?.video_model||'').trim() && vids.length) patch.video_model = vids[0];
    if(Object.keys(patch).length){
      BOOT.state.api = Object.assign({}, BOOT.state.api || {}, patch);
      await api('/api/save_api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(patch)});
      renderCoach();
    }
    renderInlineModelPickers(); renderFeed();
    toast(`已同步 ${(r.all_models||[]).length} 个模型（生图 ${(r.image_models||[]).length} / 视频 ${(r.video_models||[]).length}）`);
  }catch(e){ toast('拉取失败：'+e.message); }
}


// ===== V9.3.0: ① 剧本工作区 + 项目画风锁 + ④ 预剪辑全集无缝连播 =====
let _SCRIPT_PREV_BACKUP = '';

function ensureEpisodes(){
  if(!BOOT || !BOOT.state) return [];
  if(!Array.isArray(BOOT.state.episodes) || !BOOT.state.episodes.length){
    BOOT.state.episodes = [{
      id: 'EP01',
      title: '第1集',
      script_text: BOOT.state.script_text || '',
      core_plot: BOOT.state.core_plot || '',
    }];
    BOOT.state.current_ep = 'EP01';
  }
  if(!BOOT.state.current_ep) BOOT.state.current_ep = BOOT.state.episodes[0].id;
  return BOOT.state.episodes;
}
function getActiveEpisode(){
  const eps = ensureEpisodes();
  return eps.find(e => e.id === BOOT.state.current_ep) || eps[0];
}
function syncCurrentEditorToEpisode(){
  const ep = getActiveEpisode();
  if(!ep) return;
  const ed = document.getElementById('scriptEditor');
  const pe = document.getElementById('corePlotEditor');
  if(ed) ep.script_text = ed.value;
  if(pe) ep.core_plot = pe.value;
  BOOT.state.script_text = ep.script_text;
  BOOT.state.core_plot = ep.core_plot;
}
function updateEpHeaderUI(){
  const eps = ensureEpisodes();
  const ep = getActiveEpisode();
  if(!ep) return;
  const lbl = document.getElementById('epSwitchLbl');
  const cnt = document.getElementById('epCountMeta');
  const badge = document.getElementById('scriptEpBadge');
  if(lbl) lbl.textContent = ep.title || ep.id;
  if(cnt) cnt.textContent = `共 ${eps.length} 集`;
  if(badge) badge.textContent = `${ep.id} · ${ep.title || ep.id}`;
}
async function persistEpisodes(silent=true){
  const eps = ensureEpisodes();
  try{
    await api('/api/save_episodes', {
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({episodes: eps, current_ep: BOOT.state.current_ep})
    });
  }catch(e){
    // Preview mode without live backend keeps full in-memory multi-episode switching
  }
  if(!silent) toast('分集进度已保存');
}
async function selectEpisode(epId, closeModal=true){
  syncCurrentEditorToEpisode();
  const eps = ensureEpisodes();
  const target = eps.find(e => e.id === epId);
  if(!target) return;
  BOOT.state.current_ep = target.id;
  BOOT.state.script_text = target.script_text || '';
  BOOT.state.core_plot = target.core_plot || localExtractCorePlot(target.script_text || '');
  target.core_plot = BOOT.state.core_plot;
  const ed = document.getElementById('scriptEditor');
  const pe = document.getElementById('corePlotEditor');
  if(ed) ed.value = BOOT.state.script_text;
  if(pe) pe.value = BOOT.state.core_plot;
  renderScriptWorkspace();
  if(ASSET_SCOPE === 'ep') renderAssets();
  try{
    const epNumM = String(target.id || '').match(/(\d+)/);
    if(epNumM){
      const epLabel = `第 ${String(epNumM[1]).padStart(2,'0')} 集`;
      const hasEpFeed = (BOOT.data.segments || []).some(s => parseSegHierarchy(s).ep === epLabel);
      if(hasEpFeed){ FEED_EP = epLabel; renderFeed(); }
    }
    if(typeof PV3D !== 'undefined' && PV3D.open){ pv3dReloadFromSegments(); }
  }catch(e){}
  try{ syncCopilotContext(); }catch(e){}
  await persistEpisodes(true);
  if(closeModal){
    const m = document.getElementById('epModal');
    if(m) m.style.display = 'none';
  }
  toast(`已切换至 ${target.id} · ${target.title}`);
}
function stepEpisode(delta){
  const eps = ensureEpisodes();
  if(eps.length <= 1){ openEpModal(); return; }
  const idx = Math.max(0, eps.findIndex(e => e.id === BOOT.state.current_ep));
  const nextIdx = (idx + delta + eps.length) % eps.length;
  selectEpisode(eps[nextIdx].id, false);
}
function openEpModal(){
  syncCurrentEditorToEpisode();
  renderEpModalList();
  const m = document.getElementById('epModal');
  if(m) m.style.display = 'flex';
}
function renderEpModalList(){
  const box = document.getElementById('epModalList');
  if(!box) return;
  const eps = ensureEpisodes();
  const q = ((document.getElementById('epSearchInp')||{}).value || '').trim().toLowerCase();
  const shown = eps.filter(e => !q || (e.id + ' ' + e.title + ' ' + (e.script_text||'')).toLowerCase().includes(q));
  if(!shown.length){
    box.innerHTML = '<div style="padding:24px;text-align:center;color:#71717a;font-size:13.5px">没有匹配的分集</div>';
    return;
  }
  box.innerHTML = shown.map(e => {
    const active = e.id === BOOT.state.current_ep;
    const wcnt = (e.script_text || '').replace(/\s+/g,'').length;
    const hasPlot = !!(e.core_plot || '').trim();
    const snip = (e.script_text || '').replace(/\s+/g,' ').slice(0, 46);
    return `<div class="ep-row-item ${active?'active':''}" onclick="selectEpisode('${esc(e.id)}',true)">
      <div style="min-width:0;flex:1">
        <div class="row" style="gap:7px;margin-bottom:3px">
          <span class="pill ${active?'gold':''}" style="font-size:11px">${esc(e.id)}</span>
          <strong style="font-size:13.5px;color:#f4f4f5">${esc(e.title||e.id)}</strong>
          <span class="pill mono" style="font-size:11px">${wcnt} 字</span>
          ${hasPlot ? '<span class="pill ok" style="font-size:11px">核心情节✓</span>' : ''}
        </div>
        <div style="font-size:12px;color:#71717a;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(snip || '（空白分集，点击进入编辑）')}</div>
      </div>
      <div class="row" style="gap:5px;flex-shrink:0" onclick="event.stopPropagation()">
        ${eps.length > 1 ? `<button class="btn sm ghost" style="padding:3px 7px;font-size:11px;color:#a1a1aa" onclick="deleteEpisode('${esc(e.id)}')" title="删除该集">删</button>` : ''}
      </div>
    </div>`;
  }).join('');
}
async function addNewEpisode(){
  syncCurrentEditorToEpisode();
  const eps = ensureEpisodes();
  const nextNum = eps.length + 1;
  const newId = 'EP' + String(nextNum).padStart(2, '0');
  eps.push({ id: newId, title: `第${nextNum}集`, script_text: '', core_plot: '' });
  await selectEpisode(newId, false);
  renderEpModalList();
}
async function deleteEpisode(epId){
  const eps = ensureEpisodes();
  if(eps.length <= 1) return;
  const idx = eps.findIndex(e => e.id === epId);
  if(idx < 0) return;
  eps.splice(idx, 1);
  if(BOOT.state.current_ep === epId){
    BOOT.state.current_ep = '';
    await selectEpisode(eps[Math.max(0, idx-1)].id, false);
  } else {
    await persistEpisodes(true);
  }
  updateEpHeaderUI();
  renderEpModalList();
}
function splitEpisodesClient(rawText){
  const raw = (rawText || '').trim();
  if(!raw) return [];
  const pat = /(?:^|\n)(?:#{1,4}\s*)?(?:第\s*[0-9一二三四五六七八九十百两]+\s*集|EP\s*\d{1,3}|Episode\s*\d{1,3})[^\n]*/gi;
  const matches = [];
  let m;
  while((m = pat.exec(raw)) !== null) matches.push(m);
  if(matches.length < 2) return [];
  return matches.map((mt, idx) => {
    const start = mt.index;
    const end = idx + 1 < matches.length ? matches[idx + 1].index : raw.length;
    const chunk = raw.slice(start, end).trim();
    const firstLn = (chunk.split(/\n/)[0] || '').replace(/^#+\s*/, '').trim();
    const epId = 'EP' + String(idx + 1).padStart(2, '0');
    return {
      id: epId,
      title: (firstLn || `第${idx+1}集`).slice(0, 28),
      script_text: chunk,
      core_plot: localExtractCorePlot(chunk),
    };
  });
}
function toggleBulkSplitBox(force){
  const box = document.getElementById('bulkSplitBox');
  if(!box) return;
  const show = typeof force === 'boolean' ? force : (box.style.display === 'none' || !box.style.display);
  box.style.display = show ? 'flex' : 'none';
  if(show) setTimeout(()=>document.getElementById('bulkSplitTa')?.focus(), 40);
}
function previewBulkSplit(){
  const raw = (document.getElementById('bulkSplitTa')||{}).value || '';
  const list = splitEpisodesClient(raw);
  const el = document.getElementById('bulkSplitPreview');
  if(!el) return;
  if(list.length >= 2) el.textContent = `已智能识别 ${list.length} 集，可一键拆入`;
  else if(raw.trim()) el.textContent = '未检测到多个「第X集 / EP0X」标题（将作为 1 集导入）';
  else el.textContent = '等待粘贴…';
}
async function applyBulkSplit(mode){
  const raw = ((document.getElementById('bulkSplitTa')||{}).value || '').trim();
  if(!raw) return toast('请先粘贴多集剧本内容');
  let parsed = splitEpisodesClient(raw);
  if(!parsed.length){
    parsed = [{ id: 'EP01', title: '第1集', script_text: raw, core_plot: localExtractCorePlot(raw) }];
  }
  const eps = ensureEpisodes();
  if(mode === 'replace'){
    BOOT.state.episodes = parsed;
    await selectEpisode(parsed[0].id, false);
  } else {
    const base = eps.length;
    parsed.forEach((p, i) => {
      const n = base + i + 1;
      eps.push({
        id: 'EP' + String(n).padStart(2, '0'),
        title: p.title || `第${n}集`,
        script_text: p.script_text,
        core_plot: p.core_plot,
      });
    });
    await selectEpisode(eps[base].id, false);
  }
  toggleBulkSplitBox(false);
  renderEpModalList();
  toast(`已成功拆入 ${parsed.length} 集，可在顶栏自由切换`);
}
function importMultiEpFile(){
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = '.txt,.md,.markdown,text/plain,text/markdown';
  inp.onchange = async () => {
    const f = inp.files && inp.files[0];
    if(!f) return;
    const content = await f.text();
    const parsed = splitEpisodesClient(content);
    if(parsed.length >= 2){
      BOOT.state.episodes = parsed;
      await selectEpisode(parsed[0].id, true);
      toast(`已从 ${f.name} 自动拆分为 ${parsed.length} 集！`);
    } else {
      const eps = ensureEpisodes();
      const n = eps.length + 1;
      const newId = 'EP' + String(n).padStart(2, '0');
      eps.push({ id: newId, title: f.name.replace(/\.(md|txt|markdown)$/i,'').slice(0,24) || `第${n}集`, script_text: content, core_plot: localExtractCorePlot(content) });
      await selectEpisode(newId, true);
      toast(`已追加为 ${newId}`);
    }
  };
  inp.click();
}

function renderScriptWorkspace(){
  updateEpHeaderUI();
  const ed = document.getElementById('scriptEditor');
  const emp = document.getElementById('scriptEmptyState');
  const plotEd = document.getElementById('corePlotEditor');
  const stTxt = BOOT?.state?.script_text || '';
  const plTxt = BOOT?.state?.core_plot || '';
  const pStyle = BOOT?.state?.project_style || '';
  if(ed && document.activeElement !== ed) ed.value = stTxt;
  if(plotEd && document.activeElement !== plotEd) plotEd.value = plTxt;
  const hasTxt = !!stTxt.trim();
  if(emp && ed){
    emp.style.display = hasTxt ? 'none' : 'flex';
    ed.style.display = hasTxt ? 'block' : 'none';
  }
  const cntEl = document.getElementById('scriptWordCnt');
  if(cntEl) cntEl.textContent = `${stTxt.replace(/\\s+/g,'').length} 字`;
  const tabCnt = document.getElementById('cnt-script');
  if(tabCnt) tabCnt.textContent = hasTxt ? '已就绪' : '未开始';
  const spv = document.getElementById('styleLockVal');
  const sp = document.getElementById('styleLockPill');
  if(spv){
    spv.textContent = pStyle ? pStyle : '未选定';
    spv.style.color = pStyle ? '#f4f4f5' : '#71717a';
  }
  if(sp){
    sp.style.borderColor = pStyle ? 'rgba(70,197,211,.35)' : '#2c2c34';
  }
  // 右下：本剧出场资产汇总
  const box = document.getElementById('scriptEntitiesBox');
  if(box){
    const list = BOOT?.data?.merged_assets || [];
    const af = BOOT?.state?.asset_files || {};
    const vmap = BOOT?.state?.voice_files || {};
    if(!list.length){
      box.innerHTML = '<div style="color:var(--text-3)">暂未提取资产，点击右上角「管理资产 →」或导入项目主档。</div>';
    } else {
      const groups = [
        {k:'char', label:'角色', items: list.filter(a=>String(a.code||'').toUpperCase().startsWith('CHR'))},
        {k:'scn', label:'场景', items: list.filter(a=>String(a.code||'').toUpperCase().startsWith('SCN'))},
        {k:'prp', label:'道具', items: list.filter(a=>!String(a.code||'').toUpperCase().startsWith('CHR') && !String(a.code||'').toUpperCase().startsWith('SCN'))},
      ];
      box.innerHTML = groups.filter(g=>g.items.length).map(g => {
        const chips = g.items.map(a => {
          const okImg = !!af[a.code];
          const okAud = !!vmap[a.code];
          return `<span class="pill ${okImg?'ok':''}" style="font-size:11px;cursor:pointer" onclick="jumpToAsset('${esc(a.code)}')" title="点击直达 ${esc(a.code)} 资产卡">${esc(a.name||a.code)}${okAud?' 🎙️':''}</span>`;
        }).join(' ');
        return `<div><div style="font-size:11px;color:var(--text-3);margin-bottom:5px">${g.label}（${g.items.length}）</div><div class="row" style="flex-wrap:wrap;gap:5px">${chips}</div></div>`;
      }).join('');
    }
  }
  // 右下二：分镜段落速览（可直接点击跳到对应分镜卡）
  const segBox = document.getElementById('scriptSegsBox');
  if(segBox){
    const segs = BOOT?.data?.segments || [];
    const vf = BOOT?.state?.video_files || {};
    if(!segs.length){
      segBox.innerHTML = '<div style="color:var(--text-3)">暂未解析到分镜段落</div>';
    } else {
      segBox.innerHTML = segs.map(s => {
        const no = (s.no !== undefined && s.no !== null) ? s.no : (s.idx !== undefined ? s.idx : '');
        const ok = !!vf[String(no)];
        const nm = String(s.name || ('段' + no)).replace(/\s+/g, ' ').trim();
        const brief = nm.replace(/^段\s*\d+\s*[（(]/, '').replace(/[）)]\s*$/, '').trim() || nm;
        const snip = brief.slice(0, 30) + (brief.length > 30 ? '…' : '');
        return `<div class="seg-mini-item" onclick="jumpToSegCard(${esc(String(no))})" title="点击直达 ${esc(nm)}">
          <span class="pill ${ok?'ok':''}" style="font-size:11px;flex-shrink:0">第${esc(String(no))}段</span>
          <span style="font-size:12px;color:#a1a1aa;line-height:1.45;overflow:hidden">${esc(snip)}</span>
        </div>`;
      }).join('');
    }
  }
}
function focusScriptEditor(){
  const emp = document.getElementById('scriptEmptyState');
  const ed = document.getElementById('scriptEditor');
  if(emp) emp.style.display = 'none';
  if(ed){ ed.style.display = 'block'; ed.focus(); }
}
function onScriptInput(){
  const ed = document.getElementById('scriptEditor');
  const cntEl = document.getElementById('scriptWordCnt');
  if(ed && cntEl) cntEl.textContent = `${ed.value.replace(/\\s+/g,'').length} 字`;
}
function importScriptFile(){
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = '.txt,.md,.markdown,text/plain,text/markdown';
  inp.onchange = async () => {
    const f = inp.files && inp.files[0];
    if(!f) return;
    const content = await f.text();
    const multi = splitEpisodesClient(content);
    if(multi.length >= 2){
      BOOT.state.episodes = multi;
      await selectEpisode(multi[0].id, true);
      toast(`检测到多集长剧本，已自动拆分为 ${multi.length} 集！`);
      return;
    }
    focusScriptEditor();
    document.getElementById('scriptEditor').value = content;
    onScriptInput();
    await saveScriptAll();
    toast(`已导入剧本：${f.name}`);
  };
  inp.click();
}
async function onDropScriptFile(e){
  e.preventDefault();
  const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if(!f) return;
  const content = await f.text();
  focusScriptEditor();
  document.getElementById('scriptEditor').value = content;
  onScriptInput();
  await saveScriptAll();
  toast(`已拖入剧本：${f.name}`);
}
async function saveScriptAll(silent=false){
  const script_text = (document.getElementById('scriptEditor')||{}).value || '';
  const core_plot = (document.getElementById('corePlotEditor')||{}).value || '';
  syncCurrentEditorToEpisode();
  try{
    await api('/api/save_script', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({script_text, core_plot})});
  }catch(e){}
  BOOT.state.script_text = script_text;
  BOOT.state.core_plot = core_plot;
  renderScriptWorkspace();
  if(!silent) toast('当前集剧本与核心情节已保存');
}
function openScriptAiBar(forGen=false){
  const bar = document.getElementById('scriptAiBar');
  if(bar) bar.style.display = 'flex';
  const inp = document.getElementById('scriptAiInput');
  if(inp){
    inp.placeholder = forGen ? '输入你想生成的短剧题材、主角与冲突点子，回车一键生成一集剧本…' : '输入改剧本要求（如：把反派台词改狠一点、压缩前半段铺垫）…';
    inp.focus();
  }
}
function localExtractCorePlot(src){
  src = (src || '').trim();
  if(!src) return '';
  const grab = (pat) => {
    const m = src.match(new RegExp('【(?:' + pat + ')】\\s*([^\\n｜|]+)'));
    return m ? m[1].trim() : '';
  };
  const hook = grab('黄金前3秒钩子|开场3秒钩子|开场钩子|前3秒钩子');
  const arc = grab('情绪流变|核心冲突|情绪推进|主线冲突');
  const payoff = grab('本集结算|本集断章|结尾留钩|断章卡点');
  const dur = grab('本集时长');
  const ctype = grab('冲突形态');
  const scenes = (src.match(/^\[场景\]\s*[^\n]+/gm) || []).map(x=>x.replace(/^\[场景\]\s*/,'').trim());
  const out = [];
  if(arc) out.push('【核心冲突】' + arc);
  if(hook) out.push('【开场3秒钩子】' + hook);
  if(payoff) out.push('【本集结算】' + payoff);
  const meta = [dur, ctype, scenes.slice(0,2).join(' / ')].filter(Boolean);
  if(meta.length) out.push('【时长与场次】' + meta.join(' · '));
  if(out.length) return out.join('\n');
  return src.split(/\n+/).map(x=>x.trim()).filter(x=>x && !x.startsWith('#')).slice(0,4).map(x=>x.slice(0,64)).join('\n');
}
async function runScriptAi(action, instruction){
  if(!hasApiKey()){
    if(action === 'extract_plot'){
      const localRes = localExtractCorePlot(document.getElementById('scriptEditor')?.value || '');
      if(localRes){
        BOOT.state.core_plot = localRes;
        const pe = document.getElementById('corePlotEditor');
        if(pe) pe.value = localRes;
        return toast('已从剧本正文自动提取核心情节（配置星桥 Key 后可 AI 深度改写）');
      }
    }
    openApiModal(); return toast('请先配置星桥（sen.tk66.cn）API Key，一套 Key 通吃生图、生视频与语言模型');
  }
  const ed = document.getElementById('scriptEditor');
  const script_text = (ed||{}).value || '';
  const ins = (instruction || (document.getElementById('scriptAiInput')||{}).value || '').trim();
  if(action === 'generate' && !ins){ openScriptAiBar(true); return toast('请先在输入框写一句故事点子再点生成'); }
  toast(action === 'extract_plot' ? '星桥语言模型正在提炼核心情节…' : '星桥语言模型正在改写剧本…');
  try{
    const r = await api('/api/llm_script_action', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action, script_text, instruction: ins})
    });
    if(action === 'extract_plot'){
      BOOT.state.core_plot = r.text;
      const pe = document.getElementById('corePlotEditor');
      if(pe) pe.value = r.text;
      toast(`已提取核心情节（${r.model}）`);
    } else {
      _SCRIPT_PREV_BACKUP = script_text;
      BOOT.state.script_text = r.text;
      // ★F23 补漏：同步前端 episodes 当前集，避免切集/保存时用旧文本覆盖刚改好的剧本
      (BOOT.state.episodes||[]).forEach(e => { if(e.id === BOOT.state.current_ep) e.script_text = r.text; });
      focusScriptEditor();
      if(ed) ed.value = r.text;
      const ub = document.getElementById('scriptUndoBtn');
      if(ub) ub.style.display = 'inline-flex';
      toast(`剧本已完成 AI 处理（${r.model}）`);
    }
    renderScriptWorkspace();
  }catch(e){
    if(action === 'extract_plot'){
      const localRes = localExtractCorePlot(document.getElementById('scriptEditor')?.value || '');
      if(localRes){
        BOOT.state.core_plot = localRes;
        const pe = document.getElementById('corePlotEditor');
        if(pe) pe.value = localRes;
        toast('已从剧本正文自动提取核心情节');
        return;
      }
    }
    toast('语言模型处理失败：' + e.message);
  }
}
async function undoScriptEdit(){
  if(!_SCRIPT_PREV_BACKUP) return;
  const ed = document.getElementById('scriptEditor');
  if(ed) ed.value = _SCRIPT_PREV_BACKUP;
  _SCRIPT_PREV_BACKUP = '';
  const ub = document.getElementById('scriptUndoBtn');
  if(ub) ub.style.display = 'none';
  await saveScriptAll();
  toast('已撤销至改写前版本');
}
function openStyleModal(){
  const inp = document.getElementById('styleCustomInput');
  if(inp) inp.value = BOOT?.state?.project_style || '';
  document.getElementById('styleModal').style.display = 'flex';
}
function pickStylePreset(v){
  const inp = document.getElementById('styleCustomInput');
  if(inp) inp.value = v;
}
async function saveStyleModal(){
  const v = ((document.getElementById('styleCustomInput')||{}).value || '').trim();
  await api('/api/save_script', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({project_style: v})});
  BOOT.state.project_style = v;
  document.getElementById('styleModal').style.display = 'none';
  renderScriptWorkspace();
  toast(v ? `已锁定项目画风：${v}` : '已清空项目画风');
}

// ===== ④ 预剪辑：全集无缝连播粗剪预览 =====
let RC_QUEUE = [];
let RC_IDX = -1;
let RC_PLAYING = false;
function renderRoughCutBar(){
  const clips = BOOT?.state?.clips || [];
  const vf = BOOT?.state?.video_files || {};
  RC_QUEUE = clips.filter(c => !!vf[String(c.seg)]).map(c => ({
    seg: c.seg, name: c.name || `第${c.seg}段`,
    url: `/files/videos/${encodeURIComponent(vf[String(c.seg)])}`,
    trimStart: Number(c.trim_start || 0),
    trimEnd: Number(c.trim_end || 0),
    dur: Number(c.duration || 28),
  }));
  const pills = document.getElementById('rcSegPills');
  const st = document.getElementById('rcStatusPill');
  if(st) st.textContent = RC_QUEUE.length ? `${RC_QUEUE.length} 段可连播` : '请先在第三步生成或导入视频';
  if(pills){
    pills.innerHTML = RC_QUEUE.length
      ? RC_QUEUE.map((it, idx) => `<button class="btn sm ${idx===RC_IDX?'accent':'ghost'}" onclick="playRoughCutAt(${idx})">${esc(it.name)}</button>`).join('')
      : '<span style="font-size:12px;color:var(--text-3)">暂无已导入视频段落</span>';
  }
}
function playRoughCutAt(idx){
  if(!RC_QUEUE.length) return toast('还没有已导入成片的段落，无法连播预览');
  if(idx < 0 || idx >= RC_QUEUE.length){ stopRoughCutPlay(); return toast('全集粗剪连播完毕'); }
  RC_IDX = idx;
  RC_PLAYING = true;
  const item = RC_QUEUE[idx];
  const vid = document.getElementById('rcPlayer');
  const info = document.getElementById('rcNowInfo');
  if(!vid) return;
  vid.src = item.url;
  vid.onloadedmetadata = () => {
    const startAt = Math.max(0, Math.min(item.trimStart, Math.max(0, (vid.duration||item.dur) - 0.5)));
    try{ vid.currentTime = startAt; }catch(e){}
    vid.play().catch(()=>{});
  };
  vid.ontimeupdate = () => {
    if(!RC_PLAYING) return;
    const endAt = Math.max(0.5, (vid.duration || item.dur) - item.trimEnd);
    if(info) info.textContent = `正在连播 [${idx+1}/${RC_QUEUE.length}] ${item.name} · ${vid.currentTime.toFixed(1)}s / ${endAt.toFixed(1)}s`;
    if(vid.currentTime >= endAt - 0.08){
      vid.ontimeupdate = null;
      playRoughCutAt(idx + 1);
    }
  };
  vid.onended = () => { if(RC_PLAYING) playRoughCutAt(idx + 1); };
  renderRoughCutBar();
}
function toggleRoughCutPlay(){
  if(RC_PLAYING){ stopRoughCutPlay(); return; }
  playRoughCutAt(0);
}
function stopRoughCutPlay(){
  RC_PLAYING = false;
  RC_IDX = -1;
  const vid = document.getElementById('rcPlayer');
  if(vid){ try{ vid.pause(); }catch(e){} vid.ontimeupdate = null; }
  const info = document.getElementById('rcNowInfo');
  if(info) info.textContent = '已停止预览';
  renderRoughCutBar();
}


// ===== V9.3.1: 随页感知的星桥精修小助手 =====
const COPILOT_HISTORY = [];
let COPILOT_LAST_SNAPSHOT = null;

function getCopilotScopeInfo(){
  const tab = (typeof CUR_TAB === 'string' ? CUR_TAB : 'assets');
  if(tab === 'script'){
    return {
      badge: '① 剧本',
      scope: 'script',
      targets: [
        {id: 'script', scope: 'script', label: '当前：剧本原文'},
        {id: 'core_plot', scope: 'core_plot', label: '当前：核心情节与大纲'},
      ],
      chips: [
        ['大白话去机械感', '把台词改成自然接地气的真人大白话，保留原剧情和人物性格'],
        ['反转提前强钩子', '压缩前面铺垫，把冲突和反转往前推，节奏更抓人'],
        ['补神态与△动作', '不改原台词，逐句补足微表情、眼神落点和△动作调度'],
      ]
    };
  }
  if(tab === 'assets'){
    const assets = BOOT?.data?.merged_assets || [];
    return {
      badge: '② 定资产',
      scope: 'asset',
      targets: assets.map(a => ({id: a.code, scope: 'asset', label: `${a.code} · ${a.name || a.code}`})),
      chips: [
        ['升级高格调配色', '去掉普通纯色描述，升级为低饱和莫兰迪高级配色与哑光/微光泽材质对撞'],
        ['强化主角骨相', '去掉粗糙显老词，强化一线电影质感的高智立体骨相、清透妆容与眼神光'],
        ['改中性影棚柔光', '把死白平光背景改为浅暖米灰无缝影棚底与三点电影柔光，保留原版式'],
      ]
    };
  }
  const segs = BOOT?.data?.segments || [];
  return {
    badge: tab === 'edit' ? '④ 预剪辑' : '③ 分镜生视频',
    scope: 'segment',
    targets: segs.map(s => ({id: String(s.no), scope: 'segment', label: `第${s.no}段 · ${s.name || ('段落'+s.no)}`})),
    chips: [
      ['转 AI 大白话', '把整段画面描述里所有抽象词（如各种XX感、威压、气息一滞、扭腰松垮、重心下沉、心头一紧等心理戏和黑话）全部改成摄影机直接能拍到的物理大白话与环境联动（如：开口时，一阵窗风从侧后方带起几缕黑发，发丝掠过脸颊），严格保留原有镜头数、时码、@引用和台词不变'],
      ['修穿帮保其余镜', '请把动作穿帮镜头改为克制特写或过肩衔接，保持其他镜头和时码不变'],
      ['强化情绪运镜', '把呆板固定镜升级为微推、缓横移或焦点转移，增强情绪张力'],
      ['精简台词防吞尾', '精简过长台词使其贴合当前镜长，留出自然气口不吞尾'],
    ]
  };
}

function getCopilotTargetContent(scope, targetId){
  if(scope === 'script') return (document.getElementById('scriptEditor')||{}).value || BOOT?.state?.script_text || '';
  if(scope === 'core_plot') return (document.getElementById('corePlotEditor')||{}).value || BOOT?.state?.core_plot || '';
  if(scope === 'asset'){
    const ov = (BOOT?.state?.asset_prompts_override || {})[targetId];
    if(ov !== undefined) return ov;
    const item = (BOOT?.data?.merged_assets || []).find(a => a.code === targetId);
    return item ? (item.prompt || '') : '';
  }
  if(scope === 'segment'){
    const seg = (BOOT?.data?.segments || []).find(s => String(s.no) === String(targetId));
    return seg ? (seg.raw || '') : '';
  }
  return '';
}

function syncCopilotContext(){
  const badge = document.getElementById('copilotScopeBadge');
  const sel = document.getElementById('copilotTargetSel');
  const chipsEl = document.getElementById('copilotQuickChips');
  if(!badge || !sel || !chipsEl) return;
  const info = getCopilotScopeInfo();
  badge.textContent = info.badge;
  const prevVal = sel.value;
  if(!info.targets.length){
    sel.innerHTML = '<option value="">（当前页暂无可修改项）</option>';
  } else {
    sel.innerHTML = info.targets.map(t => `<option value="${esc(t.scope)}::${esc(t.id)}">${esc(t.label)}</option>`).join('');
    if([...sel.options].some(o => o.value === prevVal)) sel.value = prevVal;
  }
  chipsEl.innerHTML = info.chips.map(([lbl, ins]) =>
    `<button class="btn sm ghost" style="padding:2px 6px;font-size:11px" onclick="quickCopilotChip('${esc(ins)}')">${esc(lbl)}</button>`
  ).join('');
}
function onCopilotTargetChange(){}

function toggleCopilotDrawer(forceOpen){
  const shell = document.querySelector('.studio-shell');
  const btn = document.getElementById('copilotToggleBtn');
  const bd = document.getElementById('copilotBackdrop');
  if(!shell) return;
  let shouldOpen;
  if(typeof forceOpen === 'boolean') shouldOpen = forceOpen;
  else shouldOpen = shell.classList.contains('copilot-closed');
  shell.classList.toggle('copilot-closed', !shouldOpen);
  if(btn) btn.classList.toggle('is-open', shouldOpen);
  if(bd) bd.classList.toggle('open', shouldOpen);
  if(shouldOpen){
    try{ syncCopilotContext(); }catch(e){}
    const inp = document.getElementById('copilotInput');
    if(inp) setTimeout(()=>inp.focus(), 60);
  }
}

function jumpToAsset(code){
  jumpTab('assets');
  setTimeout(()=>{
    const el = document.getElementById('pr_' + code);
    const card = el ? el.closest('.asset-card, .card') : null;
    const target = card || el;
    if(target){
      target.scrollIntoView({behavior:'smooth', block:'center'});
      target.classList.add('jump-flash');
      setTimeout(()=>target.classList.remove('jump-flash'), 1600);
    }
  }, 80);
}

function plainifySegmentPrompt(segNo){
  toggleCopilotDrawer(true);
  const sel = document.getElementById('copilotTargetSel');
  if(sel){
    const want = 'segment::' + String(segNo);
    if([...sel.options].some(o => o.value === want)) sel.value = want;
  }
  const inp = document.getElementById('copilotInput');
  if(inp){
    inp.value = '把本段所有抽象词（如XX感、威压、气息一滞、扭腰松垮、重心下沉、心头一紧等心理戏和黑话）全部改写成摄影机能直接拍到的物理大白话和环境联动（例如：开口时，一阵窗风从侧后方带起几缕黑发，发丝掠过脸颊），保持原镜头数、时码、@引用和台词不变';
  }
  if(typeof runCopilotAssist === 'function') runCopilotAssist();
}

function jumpToSegment(segId){
  jumpTab('feed');
  setTimeout(()=>{
    const el = document.getElementById('seg_card_' + segId) || document.getElementById('vp_' + segId);
    const target = el ? (el.closest('.card, .seg-card') || el) : null;
    if(target){
      target.scrollIntoView({behavior:'smooth', block:'center'});
      target.classList.add('jump-flash');
      setTimeout(()=>target.classList.remove('jump-flash'), 1600);
    }
  }, 80);
}

function quickCopilotChip(ins){
  const inp = document.getElementById('copilotInput');
  if(inp){ inp.value = ins; inp.focus(); }
}

function renderCopilotFeed(){
  const feed = document.getElementById('copilotFeed');
  if(!feed) return;
  if(!COPILOT_HISTORY.length){
    feed.innerHTML = '<div style="color:var(--text-3)">自动感知当前页面：直接说修改需求，我会带着当前内容局部精修，预览满意再一键应用。</div>';
    return;
  }
  feed.innerHTML = COPILOT_HISTORY.map((m, idx) => {
    const preview = (m.proposed || '').slice(0, 140) + ((m.proposed||'').length > 140 ? '…' : '');
    return `<div style="padding:7px 8px;border-radius:8px;background:var(--surface-2);border:1px solid var(--border);display:flex;flex-direction:column;gap:5px">
      <div style="font-size:11px;color:var(--accent);font-weight:600">你 → ${esc(m.targetLabel)}</div>
      <div style="color:var(--text-2)">${esc(m.instruction)}</div>
      <div style="padding:6px;border-radius:8px;background:rgba(0,0,0,.25);color:var(--text);white-space:pre-wrap;max-height:110px;overflow-y:auto;font-size:11px">${esc(preview)}</div>
      <div class="row" style="gap:5px;justify-content:space-between;flex-wrap:wrap">
        <span style="font-size:11px;color:var(--text-3)">${esc(m.model||'星桥')}</span>
        <div class="row" style="gap:4px">
          <button class="btn sm accent" style="padding:2px 7px;font-size:11px" onclick="applyCopilotItem(${idx})">${m.applied?'已应用 ✓':'一键应用'}</button>
          ${m.applied ? `<button class="btn sm ghost" style="padding:2px 7px;font-size:11px" onclick="undoCopilotItem(${idx})">↩️ 撤销</button>` : ''}
        </div>
      </div>
    </div>`;
  }).join('');
  feed.scrollTop = feed.scrollHeight;
}

async function sendCopilot(){
  if(!hasApiKey()){ openApiModal(); return toast('请先配置星桥（sen.tk66.cn）API Key'); }
  const sel = document.getElementById('copilotTargetSel');
  const inp = document.getElementById('copilotInput');
  const btn = document.getElementById('copilotSendBtn');
  const val = (sel && sel.value) || '';
  if(!val || !val.includes('::')) return toast('当前页暂无可修改目标');
  const [scope, targetId] = val.split('::');
  const targetLabel = sel.options[sel.selectedIndex]?.text || targetId;
  const instruction = ((inp||{}).value || '').trim();
  if(!instruction) return toast('请先输入你的修改要求，或点上方快捷标签');
  const currentText = getCopilotTargetContent(scope, targetId);
  if(btn){ btn.disabled = true; btn.textContent = '精修中…'; }
  try{
    const r = await api('/api/copilot_assist', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({scope, target_id: targetId, current_text: currentText, instruction})
    });
    COPILOT_HISTORY.push({
      scope, targetId, targetLabel, instruction,
      original: currentText, proposed: r.proposed, model: r.model, applied: false
    });
    if(inp) inp.value = '';
    renderCopilotFeed();
    toast('精修方案已生成，点击「一键应用」即可生效');
  }catch(e){
    toast('星桥小助手出错：' + e.message);
  }finally{
    if(btn){ btn.disabled = false; btn.textContent = '发送精修'; }
  }
}

async function _writeCopilotTarget(scope, targetId, newText){
  if(scope === 'script'){
    await api('/api/save_script', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({script_text: newText})});
    BOOT.state.script_text = newText;
  } else if(scope === 'core_plot'){
    await api('/api/save_script', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({core_plot: newText})});
    BOOT.state.core_plot = newText;
  } else if(scope === 'asset'){
    await api('/api/save_asset_prompt', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({code: targetId, text: newText, prompt: newText})});
  } else if(scope === 'segment'){
    const _prevRaw = getSegCurrentRaw(Number(targetId));
    await api('/api/save_segment', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({seg: Number(targetId), raw: newText})});
    if(_prevRaw && _prevRaw !== newText) pushSegUndo(Number(targetId), _prevRaw, 'AI 副驾改词');
  }
  await refresh();
}

async function applyCopilotItem(idx){
  const m = COPILOT_HISTORY[idx];
  if(!m) return;
  try{
    await _writeCopilotTarget(m.scope, m.targetId, m.proposed);
    m.applied = true;
    COPILOT_LAST_SNAPSHOT = m;
    renderCopilotFeed();
    toast(`已应用到 ${m.targetLabel}（随时可点撤销恢复）`);
  }catch(e){ toast('应用失败：' + e.message); }
}

async function undoCopilotItem(idx){
  const m = COPILOT_HISTORY[idx];
  if(!m) return;
  try{
    await _writeCopilotTarget(m.scope, m.targetId, m.original);
    m.applied = false;
    renderCopilotFeed();
    toast(`已撤销恢复 ${m.targetLabel}`);
  }catch(e){ toast('撤销失败：' + e.message); }
}

async function copyCopilotHandoff(){
  const sel = document.getElementById('copilotTargetSel');
  const inp = document.getElementById('copilotInput');
  const val = (sel && sel.value) || 'script::script';
  const [scope, targetId] = val.includes('::') ? val.split('::') : ['script', 'script'];
  const targetLabel = (sel && sel.options[sel.selectedIndex]?.text) || '当前项目';
  const req = ((inp||{}).value || '').trim() || '（请在此补充你的大改要求）';
  const content = getCopilotTargetContent(scope, targetId);
  const title = BOOT?.data?.title || '当前短剧项目';
  const style = BOOT?.state?.project_style || '按原项目画风';
  const packet = [
    `【从迷你工作室回传主 Agent 修改请求】`,
    `- 项目：${title}`,
    `- 锁定画风：${style}`,
    `- 修改位置：${targetLabel}`,
    `- 我的修改要求：${req}`,
    ``,
    `【当前内容原文】`,
    content || '（空）',
    ``,
    `请严格按 Skill 规则与门禁帮我重新修改，并输出可直接替换回项目主档的新版内容。`
  ].join('\n');
  try{
    await navigator.clipboard.writeText(packet);
    toast('已复制完整修改上下文，直接粘贴回主 Agent 聊天窗即可');
  }catch(e){
    prompt('请手动复制以下内容回主 Agent 聊天窗：', packet);
  }
}

async function refresh(){
  BOOT = await api('/api/state');
  document.getElementById('projTitle').textContent = (BOOT.data.title || '未命名项目') + ` · ${(BOOT.data.segments||[]).length} 个分镜段`;
  document.getElementById('ffmpegBadge').textContent = BOOT.has_ffmpeg ? 'ffmpeg 已就绪' : '未检测到 ffmpeg';
  document.getElementById('ffmpegBadge').className = 'pill ' + (BOOT.has_ffmpeg ? 'ok' : 'warn');
  const jy = BOOT.state.jianying || {};
  const jyRoot = jy.drafts_root || BOOT.detected_jianying_dir || '';
  document.getElementById('jyRootInput').value = jyRoot;
  document.getElementById('jyNameInput').value = jy.draft_name || '';
  document.getElementById('jyDetectBadge').textContent = jyRoot ? '草稿目录已就绪' : '首次需配置路径或下 ZIP';
  document.getElementById('jyDetectBadge').className = 'pill ' + (jyRoot ? 'ok' : 'gold');
  if(!jyRoot) document.getElementById('jyPathDrawer').open = true;
  const pill = document.getElementById('relayStatusPill');
  if(pill){
    const a = BOOT?.state?.api || {};
    const _pillIco = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>';
    pill.innerHTML = _pillIco + '<span class="api-pill-txt"></span>';
    const _pillTxt = pill.querySelector('.api-pill-txt');
    if(hasApiKey()){
      let host = '直连 Gemini';
      try{ if(a.base_url) host = new URL(a.base_url).host; }catch(e){ host = a.base_url || '模型接口'; }
      _pillTxt.textContent = `${host} · 图:${a.model||'未选'} · 视:${a.video_model||'未选'}`;
      pill.title = `星桥接口已配置：${_pillTxt.textContent}（点此修改）`;
      pill.style.borderColor = 'rgba(52,211,153,.45)';
      pill.style.color = '#6ee7b7';
    } else {
      _pillTxt.textContent = '未配置模型拉取（点此接入）';
      pill.style.borderColor = '';
      pill.style.color = '';
    }
  }

  renderCoach(); renderInlineModelPickers(); renderAssets(); renderScriptWorkspace(); renderFeed(); renderEdit(); renderRoughCutBar(); renderSideRails(); syncCopilotContext(); renderJobsUI(BOOT.state.jobs||[]);
  if(typeof PV3D !== 'undefined' && PV3D.open){ try{ pv3dReloadFromSegments(); pv3dResize(); }catch(e){} }
  if((BOOT.state.jobs||[]).some(j=>j.status==='running')) pollJobsNow();
}

function setAssetCat(cat, btn){
  ASSET_CAT = cat;
  document.querySelectorAll('#assetCatTabs .seg-opt').forEach(b=>b.classList.remove('active'));
  if(btn) btn.classList.add('active');
  renderAssets();
}

function classifyAssetItem(a){
  const kind = (a.kind || '') + ' ' + (a.name || '');
  const txt = kind + ' ' + (a.prompt || '');
  const code = (a.code || '').trim();
  let cat = 'other';
  if(/^CHR/i.test(code)) cat = 'char';
  else if(/^SCN/i.test(code)) cat = 'scene';
  else if(/^(PRP|ITM|PROP)/i.test(code)) cat = 'prop';
  else if(/道具|器物|兵器|武器|法宝|信物|药瓶|文件|遗嘱|怀表|手机|车|玉佩|令牌/.test(kind) || /道具设定图/.test(txt)) cat = 'prop';
  else if(/场景|空镜|母版|五宫格|九宫格|白模|轴测|融合图|房间|病房|大厅|宴会厅|台阶|街道|办公室|书房|客厅|走廊|天台|院子|宫殿|山洞|森林|教堂|酒店/.test(kind)) cat = 'scene';
  else if(/角色|人物|立绘|八格|四格|男主|女主|主角|反派|配角|管家|律师|医生|老板/.test(kind) || /五官\s*10|声纹|八格拼版/.test(txt)) cat = 'char';

  let variant = '';
  let varClass = '';
  const paren = (a.name || '').match(/[（(]([^）)]+)[）)]/);
  if(cat === 'scene'){
    if(/夜景|夜晚|深夜|黑夜|雨夜|夜间|晚间|夜/.test(txt)){ variant = /雨夜/.test(txt) ? '雨夜' : '夜景'; varClass = 'night'; }
    else if(/黄昏|傍晚|夕阳|日落/.test(txt)){ variant = '黄昏'; varClass = 'day'; }
    else if(/清晨|黎明|破晓/.test(txt)){ variant = '清晨'; varClass = 'day'; }
    else if(/日景|白天|正午|晴日|日光|日/.test(txt)){ variant = '日景'; varClass = 'day'; }
    if(/白模|轴测/.test(kind)) variant = variant ? variant + ' · 3D白模' : '3D白模';
    else if(/融合图/.test(kind)) variant = variant ? variant + ' · 融合图' : '融合图';
    else if(/五宫格/.test(kind)) variant = variant ? variant + ' · 五宫格' : '五宫格';
    else if(/战损|破损|废墟|灾后/.test(kind)) variant = variant ? variant + ' · 破损态' : '破损态';
  } else if(cat === 'char'){
    const m = (a.name || '').match(/(日常装|便装|正装|礼服|病服|战损态?|黑化态?|变身态?|觉醒态?|少年态?|老年态?|幼年态?|古装|现代装|铠甲|制服|睡衣|伤态|形态[一二三123A-Za-z]?)/);
    if(m) variant = m[1];
    else if(paren && !/图\d|四格|八格/.test(paren[1])) variant = paren[1];
  } else if(paren && !/图\d|四格/.test(paren[1])) {
    variant = paren[1];
  }

  let base = (a.name || a.code)
    .replace(/[（(][^）)]*[）)]/g, '')
    .replace(/[-_·\s]*(日景|白天|夜景|夜晚|黄昏|清晨|雨夜|五宫格|九宫格|白模|轴测站位图?|融合图|场景母版|正常单场景图|单场景图|日常装|便装|正装|礼服|病服|战损态?|黑化态?|变身态?|觉醒态?|少年态?|老年态?|道具设定图|四格纯图板|八格拼版)$/g, '')
    .trim() || (a.name || a.code);
  return { cat, base, variant, varClass };
}

function renderAssetCard(a, files, meta){
  const rec = files[a.code];
  const locked = rec && rec.status === 'locked';
  const isWhite = /白模|轴测|站位/.test(a.name + a.prompt);
  const imgUrl = rec ? `/files/assets/${encodeURIComponent(rec.file)}?t=${Date.now()}` : '';
  const depsNote = (a.deps && a.deps.length) ? `<span class="pill jy mono">垫图 ${esc(a.deps.join('+'))}</span>` : '';
  const varBadge = meta.variant ? `<span class="var-pill ${meta.varClass}">${esc(meta.variant)}</span>` : '';
  const cardJob = (BOOT?.state?.jobs||[]).find(j => j.kind==='image' && j.target===a.code);
  let jobBanner = '';
  if(cardJob && cardJob.status === 'running'){
    const elap = Math.max(1, Math.round(Date.now()/1000 - (cardJob.started_at||0)));
    jobBanner = `<div class="card-job-banner run">⏳ 正在生成中（${esc(cardJob.model||'生图')} · 已耗时 ${elap}s）…</div>`;
  } else if(cardJob && cardJob.status === 'failed' && !rec){
    jobBanner = `<div class="card-job-banner fail"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px;color:var(--warn)" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg> 上次生成失败：${esc((cardJob.error||'未知错误').slice(0,120))}</div>`;
  }
  return `<div class="card ${locked?'locked':''}" data-code="${esc(a.code)}">
    <div class="head">
      <div class="row" style="gap:6px;flex-wrap:wrap"><span class="code-tag mono">${esc(a.code)}</span><span class="card-name">${esc(a.name)}</span>${varBadge}</div>
      <span class="pill ${locked?'ok':(rec?'gold':'warn')}"><span class="dot"></span>${locked?'已锁定':(rec?'已放图':'待放图')}</span>
    </div>
    ${jobBanner}
    <div class="stage" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')"
         ondrop="onDropAsset(event,'${esc(a.code)}',this)" onclick="pickSingleAsset('${esc(a.code)}')"
         tabindex="0" onpaste="onPasteAsset(event,'${esc(a.code)}')">
      ${rec ? `<img src="${imgUrl}"><div class="stage-overlay"><button class="icon-chip" title="放大预览" onclick="event.stopPropagation();openLightbox('${imgUrl}')"><svg class="ic ic-sm" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg></button></div>`
            : `<svg class="ic ic-lg" style="opacity:.45" viewBox="0 0 24 24"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg><div>点击选图 · 拖入图片 · Ctrl+V 粘贴</div>`}
    </div>
    ${rec && (rec.history||[]).length > 1 ? `<div class="pool-strip">${rec.history.map((hf,hidx)=>`<div class="pool-thumb ${hf===rec.file?'active':''}" title="点击将 v${hidx+1} 设为定稿" onclick="selectAssetVersion('${esc(a.code)}','${esc(hf)}')"><img loading="lazy" decoding="async" src="/files/assets/${encodeURIComponent(hf)}"><span class="pool-ver mono">v${hidx+1}</span></div>`).join('')}</div>` : ''}
    ${meta.cat === 'char' ? (() => {
      const vmap = BOOT?.state?.voice_files || {};
      const vrec = vmap[a.code];
      const vUrl = vrec ? `/files/audio/${encodeURIComponent(vrec.file)}?t=${Date.now()}` : '';
      const vSize = vrec && vrec.size ? (vrec.size > 1024*1024 ? (vrec.size/1024/1024).toFixed(1)+'MB' : Math.max(1, Math.round(vrec.size/1024))+'KB') : '';
      return `<div style="padding:8px 10px;border-radius:8px;background:var(--surface-2);border:1px dashed ${vrec?'var(--accent-line)':'var(--border)'};display:flex;flex-direction:column;gap:6px"
                   ondragover="event.preventDefault();this.style.borderColor='var(--accent)'"
                   ondragleave="this.style.borderColor='${vrec?'var(--accent-line)':'var(--border)'}'"
                   ondrop="onDropVoice(event,'${esc(a.code)}',this)">
        <div class="row" style="justify-content:space-between;gap:6px;flex-wrap:wrap">
          <span style="font-size:12px;font-weight:600;color:${vrec?'var(--accent)':'var(--text-2)'}">🎙️ 人物参考音色音频${vrec ? ` · <span class="mono" style="font-weight:400;color:var(--text-3)">${esc(vrec.orig_name||vrec.file)} (${vSize})</span>` : ''}</span>
          <div class="row" style="gap:4px">
            <button class="btn sm ${vrec?'ghost':'accent'}" style="padding:2px 8px;font-size:11px" onclick="pickVoiceAudio('${esc(a.code)}')">${vrec?'替换音频':'上传音色 (.mp3/.wav)'}</button>
            ${vrec ? `<button class="btn sm ghost" style="padding:2px 7px;font-size:11px;color:#fca5a5" onclick="deleteVoiceAudio('${esc(a.code)}')">移除</button>` : ''}
          </div>
        </div>
        ${vrec ? `<audio controls preload="metadata" src="${vUrl}" style="width:100%;height:30px"></audio>`
               : `<div style="font-size:11px;color:var(--text-3)">点击上传或直接拖入 3–15 秒清晰人声干音（生视频与导出素材包自动随附 @音频 绑定）</div>`}
      </div>`;
    })() : ''}
    <div>
      <div class="head" style="margin-bottom:6px;gap:6px;flex-wrap:wrap">
        <div class="row" style="gap:6px;flex-wrap:wrap">
          <span style="font-size:11px;color:var(--text-3);font-weight:600">生图提示词</span>
          <select id="ratio_${esc(a.code)}" title="画幅比例（自动写入提示词开头并传给星桥生图 API）"
                  style="font-size:11px;padding:2px 6px;border-radius:8px;background:#14171f;border:1px solid var(--accent-line);color:#7be3ee"
                  onchange="onAssetRatioChange('${esc(a.code)}',this.value)">
            ${['16:9','21:9','9:16','3:2','4:3','3:4','1:1'].map(r=>`<option value="${r}" ${(a.ratio||'16:9')===r?'selected':''}>比例 ${r}</option>`).join('')}
          </select>
          <button type="button" class="pill" style="cursor:pointer;font-size:11px;background:#14171f;color:#a1a1aa;border-color:rgba(255,255,255,.12)" onclick="openStyleModal()" title="点击修改全局项目画风">画风：${esc((BOOT.state.project_style||'未设定').slice(0,12))}</button>
        </div>
        ${depsNote}
      </div>
      <textarea id="pr_${esc(a.code)}" style="min-height:74px;font-size:12px;line-height:1.45" onchange="saveAssetPrompt('${esc(a.code)}',this.value)">${esc((BOOT.state.asset_prompts_override||{})[a.code] ?? (a.prompt||''))}</textarea>
    </div>
    <div class="row" style="justify-content:space-between">
      <div class="row" style="gap:6px">
        <button class="btn accent sm" onclick="genSingleAPI('${esc(a.code)}', ${JSON.stringify(a.deps||[])})">一键生成参考图</button>
        <button class="btn sm ghost" onclick="openLlmFor('asset:${esc(a.code)}')" title="用文本大模型帮我修改这条提示词">✦ AI 改词</button>
        <button class="btn primary sm" onclick="copyText(document.getElementById('pr_${esc(a.code)}').value)">复制提示词</button>
        <button class="btn sm" onclick="pickSingleAsset('${esc(a.code)}')">${rec?'替换图':'导入图'}</button>
      </div>
      <div class="row" style="gap:5px">
        ${rec ? `<button class="btn sm ghost" onclick="openTweakModal('${esc(a.code)}')">微调</button><button class="btn sm ${locked?'ok':'ghost'}" onclick="toggleLock('${esc(a.code)}')">${locked?'已锁定':'锁定'}</button>` : ''}
        ${isWhite ? `<button class="btn sm ghost" onclick="openMoveModal('${esc(a.code)}')">位移版</button>` : ''}
      </div>
    </div>
  </div>`;
}

function renderAssets(){
  const list = BOOT.data.merged_assets || [];
  const files = BOOT.state.asset_files || {};
  const q = ((document.getElementById('assetSearch')||{}).value || '').trim().toLowerCase();
  const enriched = list.map(a => ({ a, meta: classifyAssetItem(a) }));
  const readyCount = list.filter(a=>files[a.code]).length;
  document.getElementById('assetStats').textContent = `${readyCount} / ${list.length} 已就绪`;

  const counts = { all: list.length, char: 0, scene: 0, prop: 0, other: 0 };
  enriched.forEach(x => { counts[x.meta.cat] = (counts[x.meta.cat]||0) + 1; });
  const tabs = document.querySelectorAll('#assetCatTabs .seg-opt');
  if(tabs.length >= 4){
    tabs[0].textContent = `全部分类 (${counts.all})`;
    tabs[1].textContent = `人物资产 (${counts.char})`;
    tabs[2].textContent = `场景资产 (${counts.scene})`;
    tabs[3].textContent = `道具资产 (${counts.prop})`;
  }

  const scopeTabs = document.querySelectorAll('#assetScopeTabs .seg-opt');
  if(scopeTabs.length >= 2){
    const epCnt = enriched.filter(({a}) => isAssetInCurrentEp(a)).length;
    scopeTabs[0].textContent = `全剧共享库 (${list.length})`;
    scopeTabs[1].textContent = `仅看本集出场 (${epCnt})`;
  }
  const shown = enriched.filter(({a, meta}) => {
    if(ASSET_SCOPE === 'ep' && !isAssetInCurrentEp(a)) return false;
    const has = !!files[a.code];
    if(ASSET_FILTER === 'missing' && has) return false;
    if(ASSET_FILTER === 'ready' && !has) return false;
    if(ASSET_CAT !== 'all' && meta.cat !== ASSET_CAT) return false;
    if(q && !(a.code + ' ' + a.name + ' ' + meta.base + ' ' + meta.variant + ' ' + (a.prompt||'')).toLowerCase().includes(q)) return false;
    return true;
  });

  const catDefs = [
    { key: 'char', title: '人物资产（含不同形态 / 服装态）' },
    { key: 'scene', title: '场景资产（含日景 / 夜景 / 白模与五宫格）' },
    { key: 'prop', title: '道具资产' },
    { key: 'other', title: '其他视觉资产' },
  ];

  const htmlParts = [];
  catDefs.forEach(cd => {
    const items = shown.filter(x => x.meta.cat === cd.key);
    if(!items.length) return;
    const byBase = new Map();
    items.forEach(x => {
      if(!byBase.has(x.meta.base)) byBase.set(x.meta.base, []);
      byBase.get(x.meta.base).push(x);
    });
    const rdy = items.filter(x => files[x.a.code]).length;
    let bodyHtml = '<div class="grid">';
    byBase.forEach((grp, baseName) => {
      if(grp.length > 1){
        const tags = grp.map(x => x.meta.variant || x.a.code).join(' / ');
        bodyHtml += `<div class="entity-subhead"><strong>${esc(baseName)}</strong><span class="pill gold">${grp.length} 个形态/版本</span><span style="color:var(--text-3)">${esc(tags)}</span></div>`;
      }
      grp.forEach(x => { bodyHtml += renderAssetCard(x.a, files, x.meta); });
    });
    bodyHtml += '</div>';
    htmlParts.push(`<details class="cat-group" open>
      <summary>
        <span><span class="caret">▶</span>${esc(cd.title)}</span>
        <span class="pill ${rdy===items.length?'ok':'gold'} mono">${rdy} / ${items.length} 已就绪</span>
      </summary>
      <div class="cat-group-body">${bodyHtml}</div>
    </details>`);
  });

  document.getElementById('assetGrid').innerHTML = htmlParts.length
    ? htmlParts.join('')
    : `<div class="card" style="text-align:center;padding:36px;color:var(--text-3)">当前筛选条件下暂无资产图</div>`;

  const un = BOOT.state.unassigned || [];
  document.getElementById('unassignedBox').style.display = un.length ? 'block' : 'none';
  const opts = list.map(a=>`<option value="${esc(a.code)}">${esc(a.code)} ${esc(a.name)}</option>`).join('');
  document.getElementById('unassignedList').innerHTML = un.map((f,idx) =>
    `<div style="width:168px;background:#0a0a0d;padding:7px;border-radius:12px;border:1px solid var(--border)">
      <img loading="lazy" decoding="async" src="/files/assets/${encodeURIComponent(f)}" style="width:100%;height:82px;object-fit:cover;border-radius:8px;cursor:pointer" onclick="openLightbox('/files/assets/${encodeURIComponent(f)}')">
      <div style="font-size:11px;margin:5px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text-3)">${esc(f)}</div>
      <div class="row" style="gap:4px"><select id="ua_${idx}" style="font-size:11px;padding:3px">${opts}</select>
      <button class="btn primary sm" onclick="assignUnassigned('${esc(f)}',document.getElementById('ua_${idx}').value)">归位</button></div>
    </div>`
  ).join('');
}

function pickVoiceAudio(code){
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = 'audio/*,.mp3,.wav,.m4a,.ogg,.flac,.aac,.webm';
  inp.onchange = () => { if(inp.files && inp.files[0]) uploadVoiceFile(code, inp.files[0]); };
  inp.click();
}
async function uploadVoiceFile(code, file){
  if(!file) return;
  if(file.size > 25*1024*1024) return toast('音频超过 25MB 上限，请裁剪至 3-15 秒人声干音');
  toast('正在上传参考音色…');
  try{
    const r = await fetch(`/api/upload_voice?code=${encodeURIComponent(code)}&filename=${encodeURIComponent(file.name)}`, {method:'POST', body:file});
    const j = await r.json();
    if(!r.ok || !j.ok) throw new Error(j.error || '上传失败');
    await refresh();
    toast(`已为 ${code} 绑定参考音色：${file.name}`);
  }catch(e){ toast('上传音色失败：' + e.message); }
}
function onDropVoice(e, code, el){
  e.preventDefault();
  if(el) el.style.borderColor = 'var(--border)';
  const f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
  if(f) uploadVoiceFile(code, f);
}
async function deleteVoiceAudio(code){
  if(!confirm(`确认移除 ${code} 的参考音色音频吗？`)) return;
  try{
    await api('/api/delete_voice', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({code})});
    await refresh();
    toast(`已移除 ${code} 的参考音色`);
  }catch(e){ toast('移除失败：' + e.message); }
}

async function uploadFileToAsset(code, file){
  const b64 = await new Promise((res,rej)=>{const fr=new FileReader();fr.onload=()=>res(fr.result.split(',')[1]);fr.onerror=rej;fr.readAsDataURL(file);});
  await api('/api/upload_asset', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code, filename:file.name||'paste.png', b64})});
  toast(`${code} 已就绪`); await refresh();
}
function pickSingleAsset(code){const i=document.createElement('input');i.type='file';i.accept='image/*';i.onchange=()=>{if(i.files[0])uploadFileToAsset(code,i.files[0]);};i.click();}
function onDropAsset(e,code,el){e.preventDefault();el.classList.remove('over');if(e.dataTransfer.files[0])uploadFileToAsset(code,e.dataTransfer.files[0]);}
function onPasteAsset(e,code){for(const it of (e.clipboardData?.items||[])){if(it.type.startsWith('image/')){uploadFileToAsset(code,it.getAsFile());break;}}}
function onMegaDrop(e){e.preventDefault();document.getElementById('megaDrop').classList.remove('over');if(e.dataTransfer.files.length)batchUpload(e.dataTransfer.files);}

async function batchUpload(fileList){
  if(!fileList || !fileList.length) return;
  let imgOk = 0, imgMatched = 0, audMatched = 0;
  for(const f of fileList){
    if(f.type.startsWith('audio/') || /\.(mp3|wav|m4a|ogg|flac|aac|webm)$/i.test(f.name)){
      try{
        const r = await fetch(`/api/upload_voice?filename=${encodeURIComponent(f.name)}`, {method:'POST', body:f});
        const j = await r.json();
        if(r.ok && j.ok) audMatched++;
      }catch(e){}
      continue;
    }
    if(!f.type.startsWith('image/') && !/\.(png|jpe?g|webp|gif)$/i.test(f.name)) continue;
    imgOk++;
    const b64 = await new Promise((res,rej)=>{const fr=new FileReader();fr.onload=()=>res(fr.result.split(',')[1]);fr.onerror=rej;fr.readAsDataURL(f);});
    const r = await api('/api/batch_upload_asset', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({filename:f.name, b64})});
    if(r.matched_code) imgMatched++;
  }
  const parts = [];
  if(imgOk) parts.push(`图片 ${imgOk} 张（自动归位 ${imgMatched} 张）`);
  if(audMatched) parts.push(`角色音色 ${audMatched} 条自动绑定`);
  toast(parts.length ? '已导入：' + parts.join('，') : '未识别到可导入的图片或音频文件');
  await refresh();
}

let PENDING_GEN_ACTION = null;
function hasApiKey(){
  const a = BOOT?.state?.api || {};
  const key = (a.api_key || '').trim();
  const prov = normProvider(a.provider);
  const base = (a.base_url || '').trim();
  return !!key && (prov === 'gemini' || !!base);
}
function normProvider(p){ return (!p || p==='openai_compat') ? 'relay_images' : p; }
function fillApiForm(){
  const a = BOOT?.state?.api || {};
  const set = (id, v) => { const el = document.getElementById('mApi'+id); if(el) el.value = v; };
  set('Provider', normProvider(a.provider));
  set('Base', a.base_url || 'https://sen.tk66.cn/v1');
  set('Model', a.model || 'nano-banana-pro');
  set('Key', a.api_key || '');
  set('Size', a.size || 'auto');
  set('VideoModel', a.video_model || '');
  set('RefMode', a.video_ref_mode || 'auto');
  set('LlmModel', a.llm_model || 'gemini-2.5-flash');
}
function collectApiForm(){
  const prev = BOOT?.state?.api || {};
  const get = (id, d='') => ((document.getElementById('mApi'+id)||{}).value || '').trim() || d;
  return Object.assign({}, prev, {
    provider: get('Provider', 'relay_images'),
    base_url: get('Base', 'https://sen.tk66.cn/v1'),
    model: get('Model'),
    api_key: get('Key'),
    size: get('Size', 'auto'),
    video_model: get('VideoModel'),
    video_ref_mode: get('RefMode', 'auto'),
    llm_model: get('LlmModel', 'gemini-2.5-flash'),
  });
}
function openApiModal(){
  fillApiForm();
  document.getElementById('apiModal').style.display = 'flex';
}
function closeApiModal(){ document.getElementById('apiModal').style.display = 'none'; }
function useOfficialRelay(scope){
  const p = 'mApi';
  document.getElementById(p+'Base').value = 'https://sen.tk66.cn/v1';
  if(!document.getElementById(p+'Model').value.trim()){
    document.getElementById(p+'Model').value = 'nano-banana-pro';
    document.getElementById(p+'Provider').value = 'relay_chat';
  }
  document.getElementById(p+'Key').focus();
  toast('已一键填入 sen.tk66.cn 地址，粘贴你的 API Key 保存即可');
}

function useCustomRelay(scope){
  const p = 'mApi';
  const el = document.getElementById(p+'Base');
  if(el.value.includes('sen.tk66.cn')) el.value = '';
  el.focus();
  toast('请填入你自己的模型接口 Base URL 与 API Key');
}
function pickRelayModel(scope, modelName, prov){
  const p = 'mApi';
  document.getElementById(p+'Model').value = modelName;
  document.getElementById(p+'Provider').value = prov;
  toast(`已选择模型 ${modelName}（接口地址保持不变）`);
}

async function runAiConnect(){
  const inp = document.getElementById('mAiConnectInp');
  const btn = document.getElementById('mAiConnectBtn');
  const msg = document.getElementById('mAiConnectMsg');
  const raw = (inp ? inp.value : '').trim();
  if(!raw){ toast('请先粘贴星桥一键配置口令或 aic_ 接入码'); return; }
  if(btn){ btn.disabled = true; btn.textContent = '领取并选模中…'; }
  if(msg){ msg.style.display = 'block'; msg.style.color = 'var(--text-2)'; msg.textContent = '正在领取密钥、拉取实时模型并按性价比择优…'; }
  try{
    const r = await api('/api/ai_connect', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ text: raw })
    });
    const sel = r.selected || {};
    const setV = (id, v) => { const el = document.getElementById(id); if(el && v) el.value = v; };
    setV('mApiBase', r.base_url);
    setV('mApiKey', r.api_key);
    setV('mApiModel', sel.image);
    setV('mApiVideoModel', sel.video);
    setV('mLlmModel', sel.llm);
    const imgs = r.image_models || [];
    const vids = r.video_models || [];
    const all = r.all_models || [];
    const rest = all.filter(m => !imgs.includes(m) && !vids.includes(m));
    const o = (arr, t) => arr.map(m=>`<option value="${esc(m)}" data-t="${t}">${esc(m)}</option>`).join('');
    const imgSel = document.getElementById('modalImgModels');
    const vidSel = document.getElementById('modalVidModels');
    const llmSel = document.getElementById('modalLlmModels');
    if(imgSel){
      imgSel.innerHTML = `<option value="">-- 选一个生图模型（已识别 ${imgs.length} 个）--</option>`
        + (imgs.length ? `<optgroup label="已识别为生图模型 (${imgs.length})">` + o(imgs,'img') + '</optgroup>' : '')
        + (rest.length ? `<optgroup label="未分类模型 · 点这里=当作生图 (${rest.length})">` + o(rest,'img') + '</optgroup>' : '');
      if(sel.image) imgSel.value = sel.image;
    }
    if(vidSel){
      vidSel.innerHTML = `<option value="">-- 选一个视频模型（已识别 ${vids.length} 个）--</option>`
        + (vids.length ? `<optgroup label="已识别为视频模型 (${vids.length})">` + o(vids,'vid') + '</optgroup>' : '')
        + (rest.length ? `<optgroup label="未分类模型 · 点这里=当作视频 (${rest.length})">` + o(rest,'vid') + '</optgroup>' : '');
      if(sel.video) vidSel.value = sel.video;
    }
    if(llmSel){
      const llmList = rest.length ? rest : all;
      llmSel.innerHTML = `<option value="">-- 选一个语言模型（已拉取 ${llmList.length} 个）--</option>` + llmList.map(m=>`<option value="${esc(m)}">${esc(m)}</option>`).join('');
      if(sel.llm) llmSel.value = sel.llm;
    }
    const wrap = document.getElementById('modalLiveModelsWrap');
    if(wrap) wrap.style.display = 'flex';
    if(inp) inp.value = '';
    const summary = `已一键配置并保存！生图：${sel.image||'未匹配'} ｜ 视频：${sel.video||'未匹配'} ｜ 文字：${sel.llm||'未匹配'}`;
    if(msg){ msg.style.color = 'var(--ok)'; msg.textContent = summary; }
    await refresh();
    toast(summary);
  }catch(e){
    if(msg){ msg.style.color = 'var(--warn)'; msg.textContent = '一键配置失败：' + e.message; }
    toast('一键配置失败：' + e.message);
  }finally{
    if(btn){ btn.disabled = false; btn.textContent = '一键领取并选模'; }
  }
}

async function fetchRelayModels(scope){
  const isM = true;
  const provider = document.getElementById(isM?'mApiProvider':'apiProvider').value;
  const base_url = document.getElementById(isM?'mApiBase':'apiBase').value.trim();
  const api_key = document.getElementById(isM?'mApiKey':'apiKey').value.trim();
  if(!api_key || (provider!=='gemini' && !base_url)){ toast('请先填入模型拉取地址和 API Key'); return; }
  toast('正在执行模型拉取…');
  try{
    const r = await api('/api/list_models',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({provider, base_url, api_key})});
    const wrap = document.getElementById('modalLiveModelsWrap');
    const imgs = r.image_models || [];
    const vids = r.video_models || [];
    const all = r.all_models || [];
    const rest = all.filter(m => !imgs.includes(m) && !vids.includes(m));
    const o = (arr, t) => arr.map(m=>`<option value="${esc(m)}" data-t="${t}">${esc(m)}</option>`).join('');
    const imgSel = document.getElementById('modalImgModels');
    const vidSel = document.getElementById('modalVidModels');
    imgSel.innerHTML = `<option value="">-- 选一个生图模型（已识别 ${imgs.length} 个）--</option>`
      + (imgs.length ? `<optgroup label="已识别为生图模型 (${imgs.length})">` + o(imgs,'img') + '</optgroup>' : '')
      + (rest.length ? `<optgroup label="未分类模型 · 点这里=当作生图 (${rest.length})">` + o(rest,'img') + '</optgroup>' : '');
    vidSel.innerHTML = `<option value="">-- 选一个视频模型（已识别 ${vids.length} 个）--</option>`
      + (vids.length ? `<optgroup label="已识别为视频模型 (${vids.length})">` + o(vids,'vid') + '</optgroup>' : '')
      + (rest.length ? `<optgroup label="未分类模型 · 点这里=当作视频 (${rest.length})">` + o(rest,'vid') + '</optgroup>' : '');
    const llmSel = document.getElementById('modalLlmModels');
    if(llmSel){
      const llmList = rest.length ? rest : all;
      llmSel.innerHTML = `<option value="">-- 选一个语言模型（已拉取 ${llmList.length} 个）--</option>` + llmList.map(m=>`<option value="${esc(m)}">${esc(m)}</option>`).join('');
    }
    wrap.style.display = 'flex';
    toast(`已从星桥拉取 ${all.length} 个模型（生图 ${imgs.length} · 视频 ${vids.length} · 语言 ${rest.length}）`);
  }catch(e){ toast('拉取失败：' + e.message); }
}

async function testApiCfg(scope){
  const p = 'mApi';
  toast('正在测试模型拉取连通性…');
  try{
    const r = await api('/api/test_api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
      provider:document.getElementById(p+'Provider').value,
      base_url:document.getElementById(p+'Base').value.trim(),
      api_key:document.getElementById(p+'Key').value.trim(),
    })});
    toast(r.message || '模型接口连通正常');
  }catch(e){ toast('连通测试失败：'+e.message); }
}
async function saveApiModal(){
  const payload = collectApiForm();
  if(!payload.api_key){ return toast('请先填入星桥（sen.tk66.cn）API Key'); }
  if(payload.api_key && payload.provider !== 'gemini' && !payload.base_url){ return toast('请先填入图/视频模型拉取地址（可点上方一键接入 sen.tk66.cn）'); }
  await api('/api/save_api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  BOOT.state.api = Object.assign({}, BOOT.state.api || {}, payload);
  closeApiModal();
  await refresh();
  if(hasApiKey() && !((BOOT.state.cached_models||{}).image||[]).length){
    quickPullModels();
  }
  if(PENDING_GEN_ACTION){
    const fn = PENDING_GEN_ACTION; PENDING_GEN_ACTION = null;
    toast('API 已保存，正在自动继续生图…');
    await fn();
  } else {
    toast('生图 API 已保存，现在可直接点「一键生成参考图」');
  }
}
async function genSingleAPI(code, deps){
  if(!hasApiKey()){ PENDING_GEN_ACTION = () => genSingleAPI(code, deps); openApiModal(); return toast('请先填入 API Key 并点保存，保存后将自动开始生图'); }
  const prompt = document.getElementById('pr_'+code).value;
  const st = BOOT.state.api || {};
  const m = (st.model || '').trim();
  let q = null;
  try{ q = await api('/api/quote',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:m})}); }catch(e){ q = null; }
  const priceTxt = (q && q.price != null) ? (q.price + ' ' + (q.currency || 'credits')) : '单价未知（站点未公开）';
  const balTxt = (q && q.balance != null) ? ('余额 ' + q.balance + ' credits') : '余额未知';
  if(!BATCH_CONFIRMED){
    if(!confirm(`即将生成参考图，会产生真实费用：\n\n资　产：${code}${deps&&deps.length?'\n垫　图：'+deps.join(' + '):''}\n模　型：${m}\n\n预估单价：${priceTxt}\n当前${balTxt}\n\n确认提交？`)) return;
  }
  toast(`正在调用 API 生成 ${code}${deps&&deps.length?'（自动垫图：'+deps.join('+')+'）':''}…`);
  try{
    await api('/api/jobs/submit_image', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code, prompt, deps})});
    toast(`已加入后台任务中心：${code}（完成后自动挂载，刷新不丢）`); pollJobsNow();
  }catch(e){ toast('生图失败：'+e.message); }
}
let BATCH_CONFIRMED = false;
async function batchGenerateAPI(){
  if(!hasApiKey()){ PENDING_GEN_ACTION = () => batchGenerateAPI(); openApiModal(); return toast('请先填入 API Key 并点保存，保存后将自动批量生图'); }
  const list = BOOT.data.merged_assets || [];
  const ordered = [...list.filter(a=>!(a.deps&&a.deps.length)), ...list.filter(a=>a.deps&&a.deps.length)];
  const todo = ordered.filter(a=>!BOOT.state.asset_files[a.code]);
  if(!todo.length) return toast('所有资产图均已齐套');
  const st = BOOT.state.api || {};
  const m = (st.model || '').trim();
  let q = null;
  try{ q = await api('/api/quote',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({model:m})}); }catch(e){ q = null; }
  const unit = (q && q.price != null) ? q.price : null;
  const totalTxt = unit != null ? (unit * todo.length).toFixed(2) + ' credits' : '未知';
  const balTxt = (q && q.balance != null) ? ('余额 ' + q.balance + ' credits') : '余额未知';
  if(!confirm(`即将批量生成 ${todo.length} 张参考图，会产生真实费用：\n\n${todo.map(a=>a.code).join('、')}\n\n模　型：${m}\n单　价：${unit != null ? unit + ' credits' : '未知'}\n合　计：约 ${totalTxt}\n当前${balTxt}\n\n确认提交？`)) return;
  BATCH_CONFIRMED = true;
  try{
    const readyNow = todo.filter(a => !(a.deps&&a.deps.length) || a.deps.every(d => !!BOOT.state.asset_files[d]));
  const deferred = todo.filter(a => !readyNow.includes(a));
  for(const a of readyNow){ await genSingleAPI(a.code, a.deps||[]); }
  if(deferred.length){
    toast(`已优先提交 ${readyNow.length} 张底图至后台任务；另有 ${deferred.length} 张垫图（${deferred.map(x=>x.code).join('/')}）待底图出完后再点一次即可自动垫图生成`);
  }
  } finally { BATCH_CONFIRMED = false; }
}
async function toggleLock(code){await api('/api/toggle_lock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});await refresh();}
async function assignUnassigned(file,code){await api('/api/assign_unassigned',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({file,code})});toast(`已归位至 ${code}`);await refresh();}

let SEG_VIEW = {};
async function selectAssetVersion(code, file){
  await api('/api/select_asset_version',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code,file})});
  toast(`${code} 已切换定稿版本`); await refresh();
}
function openTweakModal(code){
  document.getElementById('twCode').value = code;
  document.getElementById('twCodeLabel').textContent = code;
  document.getElementById('twInstr').value = '';
  document.getElementById('tweakModal').style.display = 'flex';
}
function closeTweakModal(){ document.getElementById('tweakModal').style.display = 'none'; }
async function runTweakAPI(){
  if(!hasApiKey()){ closeTweakModal(); openApiModal(); return toast('首次微调生图请先配置模型接口 API Key'); }
  const code = document.getElementById('twCode').value;
  const instr = document.getElementById('twInstr').value.trim();
  if(!instr) return toast('请输入一句话微调指令');
  closeTweakModal();
  const basePrompt = (document.getElementById('pr_'+code)?.value || '').trim();
  const fullPrompt = `严格基于参考图 @${code} 进行局部微调，保持未提及的构图、主体身份与材质一致，仅执行以下修改：${instr}` + (basePrompt ? `\n【原设定参考】：${basePrompt.slice(0, 300)}` : '');
  toast(`正在基于 ${code} 当前定稿图微调生成新版本…`);
  try{
    await api('/api/jobs/submit_image',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code, prompt: fullPrompt, deps: [code]})});
    toast(`${code} 新版本已生成并加入抽卡池，可随时切回旧版对比`); await refresh();
  }catch(e){ toast('微调失败：'+e.message); }
}

function setSegView(segNo, mode){ SEG_VIEW[segNo] = mode; renderFeed(); }
function pickShotFrame(segNo, shotNo){
  const i=document.createElement('input'); i.type='file'; i.accept='image/*';
  i.onchange=async()=>{
    if(!i.files[0]) return;
    const f=i.files[0];
    const b64 = await new Promise((res,rej)=>{const fr=new FileReader();fr.onload=()=>res(fr.result.split(',')[1]);fr.onerror=rej;fr.readAsDataURL(f);});
    await api('/api/upload_shot_frame',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seg:segNo,shot:shotNo,filename:f.name,b64})});
    toast(`第${segNo}段 镜${shotNo} 故事板已挂载`); await refresh();
  }; i.click();
}
function openSketchModal(segNo){
  const seg = (BOOT?.data?.segments||[]).find(s=>s.no===segNo);
  const n = (seg?.shots||[]).length || 4;
  let rec = '2x2';
  if(n > 9) rec = '4x3';
  else if(n > 8) rec = '3x3';
  else if(n > 6) rec = '4x2';
  else if(n > 4) rec = '3x2';
  document.getElementById('skSeg').value = segNo;
  document.getElementById('skGrid').value = rec;
  rebuildSketchPrompt();
  document.getElementById('sketchModal').style.display = 'flex';
}
function closeSketchModal(){ document.getElementById('sketchModal').style.display = 'none'; }
function rebuildSketchPrompt(){
  const segNo = parseInt(document.getElementById('skSeg').value||'1', 10);
  const grid = document.getElementById('skGrid').value || '3x2';
  const [cols, rows] = grid.split('x').map(Number);
  const total = cols * rows;
  const seg = (BOOT?.data?.segments||[]).find(s=>s.no===segNo);
  const raw = seg?.raw || '';
  const shots = (seg?.shots||[]).slice(0, total);
  // 提取本段场景/人物/站位声明，锁死故事板与分镜脚本 100% 空间与内容一致
  // 线稿静帧清洗：去掉「参考图N / 图N」编号（实际带几张由模型上限决定）、声线锁、
  // 跨段交接卡、时段光影（线稿无光影色彩）
  const cleanStill = (t) => (t || '')
      .replace(/[（(]\s*参考图\s*\d+[^）)]*[）)]/g, '')
      .replace(/[（(]\s*图\s*\d+[^）)]*[）)]/g, '')
      .replace(/声线锁[：:][^；;）)]*/g, '')
      .replace(/跨段空间交接卡[：:][^；;]*/g, '')
      .replace(/时段光影[：:][^。]*。?/g, '')
      .replace(/；\s*；/g, '；')
      .replace(/[，、；]\s*）/g, '）')
      .replace(/\s+/g, ' ')
      .replace(/[；;]\s*$/g, '')
      .trim();
  const ctxLines = raw.split('\n')
      .filter(l => /^【(?:场景资产|核心人物|站位声明)/.test(l.trim()))
      .slice(0, 3)
      .map(l => cleanStill(l.trim()))
      .join('\n');
  const panelLines = [];
  for(let i = 0; i < total; i++){
    const sh = shots[i];
    if(sh){
      const tc = (sh.end > sh.start) ? `${sh.start}s–${sh.end}s` : `镜${sh.no}`;
      const stillText = (sh.text || '')
          .replace(/声音：[^。]*。/g, '')
          .replace(/台词：[^。]*。?/g, '')
          .replace(/背景是虚化的[^。；]*[。；]?/g, '')
          .replace(/\s+/g, ' ')
          .trim();
      panelLines.push(`第 ${i+1} 格（严格对应镜${sh.no} · ${tc}，按从左到右、从上到下顺序）：${stillText}`);
    } else {
      panelLines.push(`第 ${i+1} 格（空余格）：保持纯白（#FFFFFF）留白，不画任何线条或内容，严禁自行脑补多余画面或重复前格。`);
    }
  }
  document.getElementById('skPrompt').value =
`生成一张 16:9 横版的纯白底纯黑线稿分镜故事板（pure crisp black ink lineart storyboard sheet on pure solid #FFFFFF white background, ZERO color, ZERO grey wash, ZERO shading, ZERO paper texture），整张图均匀划分为 ${total} 个等大面板（${cols}列 × ${rows}行，共 ${total} 格，不多不少），面板之间用清晰均匀的极细纯黑线分隔，无多余黑边、画面填满。

【参考图绑定】本次随请求带入本段资产参考图（张数受生图模型上限约束，按 角色 → 场景 → 道具 优先级选取）：只借用其中的人物五官比例、发型轮廓、服装外形、场景陈设与道具的**形状关系**，转译成纯白底纯黑线稿；严禁照搬参考图的照片质感、肤色、光影、颗粒与色彩。

【强一致铁律】本图为「${seg?.name || ('第'+segNo+'段')}」的纯黑白线稿分镜故事板，每一格的景别、机位角度、人物左右站位、动作姿势与道具位置必须 100% 严格忠实于下方对应分镜描述，严禁私自改戏、跳镜或串位：
${ctxLines ? ctxLines + '\n\n' : ''}${panelLines.join('\n')}

纯黑白线稿锁定：pure clean monochrome black ink line drawing on pure flat white #FFFFFF background only, minimalist clear silhouette and contour lines for camera framing and blocking reference（仅纯白底+极简干脆的纯黑单色轮廓线稿，绝对不含任何彩色、暖黄纸色、棕褐调、灰色阴影或素描涂抹，确保带入视频模型时零画风污染）。
禁止：任何彩色、全彩实拍质感、棕褐/发黄纸纹、灰色水彩晕染、铅笔阴影涂抹、照片反光；严禁画面内出现任何文字、字幕、对白气泡框、编号数字、箭头、水印或 Logo。`;
}
async function splitImageUrlToShots(imgUrl, segNo, cols, rows, startShot){
  await new Promise((resolve, reject)=>{
    const img = new Image();
    img.onload = async () => {
      try{
        const cw = Math.floor(img.width / cols), ch = Math.floor(img.height / rows);
        const canvas = document.createElement('canvas'); canvas.width = cw; canvas.height = ch;
        const ctx = canvas.getContext('2d');
        const segObj = (BOOT?.data?.segments||[]).find(s=>s.no===segNo);
        const maxShots = (segObj && segObj.shots && segObj.shots.length) ? segObj.shots.length : (cols * rows);
        let count = 0;
        for(let r=0; r<rows; r++){
          for(let c=0; c<cols; c++){
            if(startShot + count > maxShots) break;
            ctx.clearRect(0,0,cw,ch);
            ctx.drawImage(img, c*cw, r*ch, cw, ch, 0, 0, cw, ch);
            const b64 = canvas.toDataURL('image/png').split(',')[1];
            await api('/api/upload_shot_frame',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seg:segNo,shot:startShot+count,filename:`sketch_${startShot+count}.png`,b64})});
            count++;
          }
        }
        resolve(count);
      }catch(err){ reject(err); }
    };
    img.onerror = reject;
    img.src = imgUrl;
  });
}
async function genSketchAndSplit(){
  if(!hasApiKey()){ closeSketchModal(); openApiModal(); return toast('首次一键生成素描故事板请先配置模型接口 API Key'); }
  const btn = document.getElementById('skGenBtn');
  if(btn && btn.disabled) return;
  const segNo = parseInt(document.getElementById('skSeg').value||'1', 10);
  const [cols, rows] = (document.getElementById('skGrid').value||'3x2').split('x').map(Number);
  const prompt = document.getElementById('skPrompt').value.trim();
  const box = document.getElementById('skStatusBox');
  const titleEl = document.getElementById('skStatusTitle');
  const elapEl = document.getElementById('skElapsed');
  const hintEl = document.getElementById('skStatusHint');
  const barEl = document.getElementById('skProgBar');
  const modelName = (BOOT?.state?.api?.model || '默认生图模型');
  let sec = 0, timer = null;
  const fmt = s => `${String(Math.floor(s/60)).padStart(2,'0')}:${String(s%60).padStart(2,'0')}`;
  if(box){
    box.style.display = 'block';
    box.style.borderColor = 'var(--accent-line)';
    box.style.background = 'rgba(70,197,211,.09)';
    titleEl.textContent = `正在调用 ${modelName} 生成 ${cols}×${rows} 黑白素描故事板…`;
    elapEl.textContent = '已等待 00:00';
    hintEl.textContent = '模型接口异步出图通常需等待 45–120 秒（预计剩余 ~1–2 分钟），出图后将自动切格填入预演墙，请勿关闭窗口。';
    barEl.style.width = '8%';
  }
  if(btn){ btn.disabled = true; btn.textContent = '生成中 00:00…'; }
  timer = setInterval(()=>{
    sec++;
    if(elapEl) elapEl.textContent = `已等待 ${fmt(sec)}`;
    if(btn) btn.textContent = `生成中 ${fmt(sec)}…`;
    if(barEl) barEl.style.width = Math.min(92, 8 + Math.round((sec / 110) * 84)) + '%';
    if(hintEl){
      if(sec < 15) hintEl.textContent = '已提交至模型接口排队，正在分配算力节点（通常需 45–120 秒）…';
      else if(sec < 90) hintEl.textContent = `模型接口渲染中（预计还需约 ${Math.max(10, 95-sec)} 秒），完成后自动切分 ${cols*rows} 格…`;
      else hintEl.textContent = '模型接口队列较忙，仍在轮询结果中（最长等待 420 秒）…';
    }
  }, 1000);
  try{
    const skSegObj = (BOOT?.data?.segments||[]).find(s=>s.no===segNo);
    let skDeps = [];
    try{
      const skDis = (typeof getDisabledRefSet === 'function') ? getDisabledRefSet(segNo) : new Set();
      const skAf = BOOT?.state?.asset_files || {};
      skDeps = (resolveSegRefs(skSegObj)||[])
        .map(a=>typeof a==='string'?a:(a&&a.code))
        .filter(c=>c && !skDis.has(c) && !!skAf[c]);
    }catch(e){ skDeps = []; }
    const r = await api('/api/generate_storyboard_grid',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({prompt, deps: skDeps})});
    if(barEl) barEl.style.width = '100%';
    if(titleEl) titleEl.textContent = `出图完成！正在自动切分 ${cols*rows} 格…`;
    await splitImageUrlToShots('data:image/png;base64,'+r.b64, segNo, cols, rows, 1);
    if(box) box.style.display = 'none';
    closeSketchModal();
    SEG_VIEW[segNo] = 'board';
    toast(`黑白素描故事板已生成（耗时 ${fmt(sec)}）并自动切分 ${cols*rows} 格填入预演墙`);
    await refresh();
  }catch(e){
    if(box){
      box.style.borderColor = 'rgba(248,113,113,.5)';
      box.style.background = 'rgba(248,113,113,.1)';
      titleEl.textContent = '素描故事板生成失败';
      hintEl.textContent = e.message;
    }
    toast('生成失败：'+e.message);
  }finally{
    if(timer) clearInterval(timer);
    if(btn){ btn.disabled = false; btn.textContent = 'API 一键生成并自动切格'; }
  }
}
function openSplitModal(segNo){
  document.getElementById('spSeg').value = segNo;
  document.getElementById('spStartShot').value = 1;
  document.getElementById('splitModal').style.display = 'flex';
}
function closeSplitModal(){ document.getElementById('splitModal').style.display = 'none'; }
async function runGridSplit(file){
  if(!file) return;
  const segNo = parseInt(document.getElementById('spSeg').value||'1', 10);
  const [cols, rows] = (document.getElementById('spGrid').value||'3x2').split('x').map(Number);
  const startShot = parseInt(document.getElementById('spStartShot').value||'1', 10);
  const url = URL.createObjectURL(file);
  const img = new Image();
  img.onload = async () => {
    const cw = Math.floor(img.width / cols), ch = Math.floor(img.height / rows);
    const canvas = document.createElement('canvas'); canvas.width = cw; canvas.height = ch;
    const ctx = canvas.getContext('2d');
    let count = 0;
    toast(`正在自动切分 ${cols}×${rows} 宫格故事板…`);
    for(let r=0; r<rows; r++){
      for(let c=0; c<cols; c++){
        ctx.clearRect(0,0,cw,ch);
        ctx.drawImage(img, c*cw, r*ch, cw, ch, 0, 0, cw, ch);
        const b64 = canvas.toDataURL('image/png').split(',')[1];
        await api('/api/upload_shot_frame',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seg:segNo,shot:startShot+count,filename:`grid_${startShot+count}.png`,b64})});
        count++;
      }
    }
    URL.revokeObjectURL(url);
    closeSplitModal();
    SEG_VIEW[segNo] = 'board';
    toast(`已一键切分 ${count} 格并填入第 ${segNo} 段故事板预演墙`);
    await refresh();
  };
  img.src = url;
}

// 动态故事板节奏预演（Animatic）
let ANI = {seg:null, shots:[], idx:0, playing:false, elapsed:0, total:1, timer:null};
function _extractLine(txt){
  const m = (txt||'').match(/【[^】：“"]+(?:（[^）]*）)?[:：]\s*[“"]([^”"]+)[”"]】/);
  return m ? m[1] : '';
}
function openAnimatic(segNo){
  const seg = (BOOT?.data?.segments||[]).find(s=>s.no===segNo);
  if(!seg || !(seg.shots||[]).length) return toast('本段暂无可预演的分镜');
  ANI.seg = seg;
  ANI.shots = seg.shots.map(sh=>({
    no: sh.no, start: sh.start, end: sh.end,
    dur: Math.max(0.8, (sh.end - sh.start) || 2.0),
    text: sh.text, line: _extractLine(sh.text),
    frame: (BOOT.state.shot_frames||{})[`${segNo}_${sh.no}`] || ''
  }));
  ANI.total = ANI.shots.reduce((a,b)=>a+b.dur, 0);
  ANI.idx = 0; ANI.elapsed = 0; ANI.playing = true;
  document.getElementById('aniTitle').textContent = `${seg.name} · 故事板节奏预演（${ANI.shots.length} 镜）`;
  document.getElementById('aniPills').innerHTML = ANI.shots.map((sh,i)=>
    `<button class="btn sm ghost mono" id="aniP_${i}" onclick="jumpAnimatic(${i})">镜${sh.no} (${sh.dur.toFixed(1)}s)</button>`
  ).join('');
  document.getElementById('animaticModal').style.display = 'flex';
  renderAnimaticFrame();
  startAnimaticTick();
}
function closeAnimatic(){ clearInterval(ANI.timer); ANI.playing=false; document.getElementById('animaticModal').style.display='none'; }
function restartAnimatic(){ ANI.idx=0; ANI.elapsed=0; ANI.playing=true; renderAnimaticFrame(); startAnimaticTick(); }
function toggleAnimaticPlay(){
  ANI.playing = !ANI.playing;
  document.getElementById('aniPlayBtn').textContent = ANI.playing ? '暂停' : '继续播放';
  if(ANI.playing) startAnimaticTick(); else clearInterval(ANI.timer);
}
function jumpAnimatic(i){
  ANI.idx = i;
  ANI.elapsed = ANI.shots.slice(0, i).reduce((a,b)=>a+b.dur, 0);
  renderAnimaticFrame();
}
function renderAnimaticFrame(){
  const sh = ANI.shots[ANI.idx]; if(!sh) return;
  const imgEl = document.getElementById('aniImg');
  const fbEl = document.getElementById('aniFallback');
  const subEl = document.getElementById('aniSub');
  if(sh.frame){
    imgEl.src = `/files/frames/${encodeURIComponent(sh.frame)}`;
    imgEl.style.display = 'block'; fbEl.style.display = 'none';
  }else{
    imgEl.style.display = 'none'; fbEl.style.display = 'block';
    fbEl.innerHTML = `<div class="mono" style="color:var(--accent);margin-bottom:8px">[ 镜 ${sh.no} · ${sh.dur.toFixed(1)}s ]</div><div>${esc(sh.text)}</div>`;
  }
  if(sh.line){ subEl.textContent = sh.line; subEl.style.display = 'block'; } else { subEl.style.display = 'none'; }
  document.getElementById('aniBadge').textContent = `${ANI.elapsed.toFixed(1)}s / ${ANI.total.toFixed(1)}s`;
  document.getElementById('aniFill').style.width = `${Math.min(100, (ANI.elapsed/ANI.total)*100).toFixed(1)}%`;
  document.getElementById('aniPlayBtn').textContent = ANI.playing ? '暂停' : '继续播放';
  ANI.shots.forEach((_,i)=>{
    const b = document.getElementById('aniP_'+i);
    if(b) b.className = 'btn sm mono ' + (i===ANI.idx ? 'accent' : 'ghost');
  });
}
function startAnimaticTick(){
  clearInterval(ANI.timer);
  ANI.timer = setInterval(()=>{
    if(!ANI.playing) return;
    ANI.elapsed += 0.1;
    let acc = 0, nextIdx = ANI.shots.length - 1;
    for(let i=0; i<ANI.shots.length; i++){
      acc += ANI.shots[i].dur;
      if(ANI.elapsed < acc){ nextIdx = i; break; }
    }
    if(ANI.elapsed >= ANI.total){
      ANI.elapsed = ANI.total; ANI.playing = false; clearInterval(ANI.timer);
    }
    ANI.idx = nextIdx;
    renderAnimaticFrame();
  }, 100);
}

let FEED_EP = 'all';
function setFeedEp(ep, btn){ FEED_EP = ep; renderFeed(); if(typeof PV3D !== 'undefined' && PV3D.open){ try{ pv3dReloadFromSegments(); }catch(e){} } }
function toggleFeedTree(openState){
  document.querySelectorAll('#segList details').forEach(d => { d.open = openState; });
}
function parseSegHierarchy(s){
  const head = (s.name || '') + ' ' + (s.raw || '').slice(0, 260);
  const epM = head.match(/第\s*0?(\d+)\s*集|EP\s*0?(\d+)/i);
  const ep = epM ? `第 ${String(epM[1]||epM[2]).padStart(2,'0')} 集` : '第 01 集';
  let scn = '';
  const scM = (s.raw || '').match(/【场景资产】[：:]\s*([^\n（(；;，,]+)/);
  if(scM) scn = scM[1].replace(/^@\/\/scn\/\s*-\s*/, '').trim();
  if(!scn){
    const chM = (s.name || '').match(/[·｜|-]\s*([^·｜|-]{2,14})/);
    if(chM) scn = chM[1].trim();
  }
  return { ep, scene: scn || '主场景' };
}

function resolveSegRefs(s){
  const raw = s.raw || '';
  const assets = BOOT.data.merged_assets || [];
  const out = [];
  const tailCode = (BOOT?.state?.seg_tail_frames||{})[String(s.no)];
  if(tailCode) out.push(tailCode);
  const add = c => { if(c && !out.includes(c)) out.push(c); };
  // 1) CHR-001 / SCN-001 / PRP-001 / ITM-001
  (raw.match(/(?:CHR|SCN|PRP|GRP|ITM|PROP)-\d+[A-Za-z]?/gi)||[]).forEach(m => {
    const up = m.toUpperCase();
    const hit = assets.find(a => (a.code||'').toUpperCase() === up);
    add(hit ? hit.code : up);
  });
  // ★F09/N01 补漏：图1 / 图2 统一按后端下发的显式 fig_alias（与 _build_fig_alias_map 同源）映射到规范编码；
  //   匹配不到只保留图号本身，彻底移除按数组下标 assets[idx] 的兜底（另册/编号错位时曾导致前后端选图分叉）。
  (raw.match(/图\s*\d+[A-Za-z]?/g)||[]).forEach(m => {
    const fig = m.replace(/\s+/g,'').toUpperCase();
    const alias = (BOOT?.fig_alias||{})[fig];
    const want = (alias || fig).toUpperCase();
    const hit = assets.find(a => (a.code||'').toUpperCase() === want)
             || (!alias ? assets.find(a => (a.name||'').includes(fig) || (a.prompt||'').slice(0,120).includes(fig)) : null);
    add(hit ? hit.code : (alias || fig));
  });
  // 3) Asset refs array OR base name hit in segment raw text
  assets.forEach(a => {
    if(!a.code) return;
    if((a.refs||[]).includes(s.no)) { add(a.code); return; }
    const base = (a.name||'').replace(/[（(][^）)]*[）)]/g,'').split(/[·｜|/\s—-]+/)[0].trim();
    if(base.length >= 2 && raw.includes(base)) add(a.code);
  });
  return out;
}

function renderFeed(){
  const segs = BOOT.data.segments || [];
  const af = BOOT.state.asset_files || {};
  const vf = BOOT.state.video_files || {};
  const sf = BOOT.state.shot_frames || {};
  const q = ((document.getElementById('feedSearch')||{}).value || '').trim().toLowerCase();

  const epList = [];
  const epMap = new Map();
  segs.forEach(s => {
    const h = parseSegHierarchy(s);
    if(!epMap.has(h.ep)){ epMap.set(h.ep, []); epList.push(h.ep); }
    epMap.get(h.ep).push({ s, h });
  });

  const tabsEl = document.getElementById('feedEpTabs');
  if(tabsEl){
    tabsEl.innerHTML = `<button class="btn sm ${FEED_EP==='all'?'primary':'ghost'}" onclick="setFeedEp('all',this)">全部集数 (${segs.length}段)</button>` +
      epList.map(ep => `<button class="btn sm ${FEED_EP===ep?'primary':'ghost'}" onclick="setFeedEp('${esc(ep)}',this)">${esc(ep)} (${epMap.get(ep).length}段)</button>`).join('');
  }

  const autoOpenL3 = segs.length <= 4 || !!q;
  const html = [];
  epList.forEach((ep, epIdx) => {
    if(FEED_EP !== 'all' && FEED_EP !== ep) return;
    const epItems = epMap.get(ep).filter(({s, h}) => {
      if(!q) return true;
      return (s.name + ' ' + h.ep + ' ' + h.scene + ' ' + (s.raw||'')).toLowerCase().includes(q);
    });
    if(!epItems.length) return;
    const doneVid = epItems.filter(({s}) => !!vf[String(s.no)]).length;

    const scnMap = new Map();
    epItems.forEach(item => {
      const k = item.h.scene;
      if(!scnMap.has(k)) scnMap.set(k, []);
      scnMap.get(k).push(item);
    });

    const l2Html = [];
    let scnIdx = 0;
    scnMap.forEach((scnItems, scnName) => {
      scnIdx++;
      const l3Html = scnItems.map(({s}, sIdx) => {
        const refs = resolveSegRefs(s);
        const miss = refs.filter(c=>!af[c]);
        const vfile = vf[String(s.no)];
        const mode = SEG_VIEW[s.no] || 'review';
        const disabledSet = getDisabledRefSet(s.no);
        let slotNum = 0;
        const strip = refs.map(c => {
          if(!af[c]){
            return `<div class="ref-chip missing" title="点击直接补传" onclick="pickSingleAsset('${esc(c)}')"><div style="height:44px;display:flex;align-items:center;justify-content:center">补图</div><div class="mono">${esc(c)}</div></div>`;
          }
          const checked = !disabledSet.has(c);
          const mySlot = checked ? (++slotNum) : 0;
          return `<div class="ref-chip ${checked?'':'unchecked'}" title="${checked?`将作为 @图片${mySlot} 传给视频模型（取消勾选可临时不传）`:'已取消勾选（本次生视频不传此图）'}" onclick="openLightbox('/files/assets/${encodeURIComponent(af[c].file)}')">${mySlot?`<span class="ref-slot-tag mono">@图${mySlot}</span>`:''}<input type="checkbox" class="ref-chk" ${checked?'checked':''} onclick="event.stopPropagation();toggleSegRef(${s.no},'${esc(c)}',this.checked)"><img loading="lazy" decoding="async" src="/files/assets/${encodeURIComponent(af[c].file)}"><div class="mono">${esc(c)}</div>${c.startsWith('TAIL-')?`<button class="tail-rm" title="取消挂载此尾帧" onclick="event.stopPropagation();clearTailFrame(${s.no})">✕</button>`:''}</div>`;
        }).join('');

        const sbWall = `<div class="bar-between" style="margin-bottom:10px;padding:8px 12px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border)">
          <span style="font-size:12px;color:var(--text-3)">黑白素描故事板预演工具（按需使用）</span>
          <div class="row" style="gap:6px">
            <button class="btn sm primary" onclick="openSketchModal(${s.no})">生成素描故事板</button>
            <button class="btn sm ghost" onclick="openSplitModal(${s.no})">导入整图切宫格</button>
            <button class="btn sm accent" onclick="openAnimatic(${s.no})">▶ 节奏预演连播</button>
          </div>
        </div><div class="sb-wall">${(s.shots||[]).map(sh => {
          const f = sf[`${s.no}_${sh.no}`];
          const dur = Math.max(0.5, (sh.end - sh.start) || 2.0);
          return `<div class="sb-card">
            <div class="sb-frame" onclick="pickShotFrame(${s.no},${sh.no})" title="点击上传或替换本镜故事板图">
              ${f ? `<img src="/files/frames/${encodeURIComponent(f)}">` : `<div>+ 放镜${sh.no}故事板图</div>`}
              <span class="sb-tc mono">镜${sh.no} · ${sh.start.toFixed(0)}s</span>
              <span class="sb-dur mono">${dur.toFixed(1)}s</span>
            </div>
            <div class="sb-body"><div class="sb-txt" onclick="this.classList.toggle('open')" title="点击展开 / 收起完整镜头描述">${esc(sh.text)}</div>${(sh.text||'').length > 70 ? `<div class="sb-more" onclick="this.previousElementSibling.classList.toggle('open');this.textContent=this.previousElementSibling.classList.contains('open')?'收起 ▲':'展开全文 ▼'">展开全文 ▼</div>` : ''}</div>
          </div>`;
        }).join('')}</div>`;

        const hlStars = new Set(BOOT.state.highlight_stars || []);
        const shots = (s.shots||[]).map(sh => {
          const skey = `${s.no}_${sh.no}`;
          const starred = hlStars.has(skey);
          return `<div class="shot-item" data-seg="${s.no}" data-st="${sh.start}" data-en="${sh.end}" onclick="seekShot(${s.no},${sh.start})">
            <button class="btn sm ${starred?'accent':'ghost'}" style="padding:1px 6px;font-size:11px;margin-right:6px" title="标为高光镜头（优先进入30s/1min/3min高光切片）" onclick="event.stopPropagation();toggleHighlightStar('${skey}')">${starred?'★高光':'☆'}</button>
            <span class="shot-tc mono">${sh.start.toFixed(0)}s–${sh.end.toFixed(0)}s · 镜${sh.no}</span>${esc(sh.text)}
          </div>`;
        }).join('');

        const reviewGrid = `<div class="seg-grid">
          <div>
            <div class="head" style="margin-bottom:7px"><span style="font-size:12px;color:var(--text-3)">分镜脚本 · 点任意镜头可直跳对应秒数</span><div class="row" style="gap:5px"><button class="btn sm ghost" style="border-color:var(--accent-line);color:#6ed7e3" onclick="plainifySegmentPrompt(${s.no})" title="一键把本段抽象词/内心戏/发力黑话转译成 AI 秒懂的物理大白话">转 AI 大白话</button><button class="btn sm ghost" onclick="openLlmFor('seg:${s.no}')" title="用文本大模型改写本段分镜提示词">AI 改词</button><button class="btn sm ghost" onclick="openSegEdit(${s.no})">手工编辑</button></div></div>
            ${shots}
          </div>
          <div class="card" style="margin:0;background:var(--surface-2)">
            <div class="head"><strong style="font-size:13.5px">本段成片（MP4）</strong><button class="btn sm ghost" onclick="pickVideo(${s.no})">${vfile?'替换 MP4':'导入 MP4'}</button></div>
            ${vfile ? `<video id="vid_${s.no}" src="/files/videos/${encodeURIComponent(vfile)}?t=${Date.now()}" controls style="width:100%;border-radius:8px;background:#000" ontimeupdate="syncShotHighlight(${s.no},this.currentTime)"></video>
            <div class="row" style="gap:6px;flex-wrap:wrap">
              <button class="btn sm ghost" onclick="captureFrame(${s.no})">截取当前帧 PNG</button>
              <button class="btn sm ghost" onclick="sendTailToNextSeg(${s.no})">提取尾帧给下段</button>
            </div>
            ${((BOOT.state.video_history||{})[String(s.no)]||[]).length > 1 ? `<div class="row" style="gap:5px;margin-top:6px;flex-wrap:wrap"><span style="font-size:11px;color:var(--text-3)">抽卡版本池：</span>${((BOOT.state.video_history||{})[String(s.no)]||[]).map((vfName,vidx)=>`<button class="btn sm ${vfName===vfile?'primary':'ghost'}" onclick="selectVideoVersion(${s.no},'${esc(vfName)}')">v${vidx+1}${vfName===vfile?' ★定稿':''}</button>`).join('')}</div>` : ''}`
            : `<div class="stage" onclick="pickVideo(${s.no})" ondragover="event.preventDefault();this.classList.add('over')" ondragleave="this.classList.remove('over')" ondrop="onDropVideo(event,${s.no},this)">
                <svg class="ic ic-lg" style="opacity:.45" viewBox="0 0 24 24"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>
                <div>将第 ${s.no} 段 MP4 拖入此处，或点击选择</div>
              </div>`}
          </div>
        </div>`;

        const isOpenL3 = autoOpenL3 || (epIdx === 0 && scnIdx === 1 && sIdx === 0);
        return `<details class="tree-l3" data-seg="${s.no}" ${isOpenL3?'open':''}>
          <summary>
            <div class="row" style="gap:8px">
              <span class="caret">▶</span>
              <strong style="font-size:15px">${esc(s.name)}</strong>
              <span class="pill ${miss.length?'warn':'ok'}"><span class="dot"></span>${miss.length?'缺 '+miss.join('/'):'参考图全齐 ('+refs.length+'张)'}</span>
              <span class="pill ${vfile?'ok':'gold'}">${vfile?'已导入 MP4':'待导视频'}</span>
            </div>
            <div class="row" style="gap:6px" onclick="event.stopPropagation()">
              ${(() => {
                const uCnt = getSegUndoCount(s.no);
                return uCnt > 0 ? `<button class="btn sm ghost seg-undo-btn" onclick="undoSegEdit(${s.no})" title="撤销本段上一次提示词写回（可连撤 ${uCnt} 步）">↩ 撤销(${uCnt})</button>` : '';
              })()}
              <button class="btn accent sm" onclick="genVideoSeg(${s.no})">一键生视频</button>
              <details class="seg-more">
                <summary title="单段模型、时长、故事板参考、复制提示词与下载素材包">⋯ 更多</summary>
                <div class="seg-more-pop">
                  <div class="seg-more-row">
                    <span>视频模型</span>
                    <select id="segmdl_${s.no}" onchange="syncSegDurCap(${s.no})" style="width:146px;padding:3px 6px;font-size:11px" title="为本段单独选择视频模型（默认跟随顶部；切换后本段时长上限随之收口）">${buildVideoModelOptions((BOOT?.state?.api?.video_model||''))}</select>
                  </div>
                  <div class="seg-more-row">
                    <span>本段时长</span>
                    <label style="display:inline-flex;align-items:center;gap:4px;margin:0">
                      <input id="segdur_${s.no}" type="number" min="5" max="${segDurCap(s.no)}" step="5" value="${Math.min(segDurCap(s.no), Math.max(5, Math.round(calcSegDur(s)/5)*5))}" style="width:52px;padding:3px 5px;font-size:12px;text-align:center" class="mono" title="5 秒整档；上限随本段视频模型（2.6=45s / 2.5=30s / 2.0=15s）"><span>秒</span>
                    </label>
                  </div>
                  ${(() => {
                    const sbdCnt = (s.shots||[]).filter(sh => !!sf[`${s.no}_${sh.no}`]).length;
                    if(!sbdCnt) return '';
                    const chk = sbdOn(s.no);
                    return `<label style="display:flex;align-items:center;gap:6px;font-size:12px;color:${chk?'var(--accent)':'var(--text-2)'};margin:0;padding:4px 7px;border-radius:8px;background:rgba(70,197,211,${chk?'.12':'.04'});border:1px solid ${chk?'var(--accent-line)':'var(--border)'};cursor:pointer"><input type="checkbox" style="width:12px;height:12px;accent-color:var(--accent);margin:0" ${chk?'checked':''} onchange="toggleSegSbd(${s.no}, this.checked)"><span>挂载故事板弱参考 (${sbdCnt}镜)</span></label>`;
                  })()}
                  <div style="display:flex;gap:6px;padding-top:4px;border-top:1px solid rgba(255,255,255,.08)">
                    <button class="btn ghost sm" style="flex:1" onclick="copySegmentRaw(${s.no})">复制整段提示词</button>
                    <a class="btn ghost sm" style="flex:1;text-align:center" href="/api/download_seg_pack?seg=${s.no}">下载素材包</a>
                  </div>
                </div>
              </details>
            </div>
          </summary>
          <div class="tree-l3-body">
            <div class="head" style="margin-bottom:10px">
              <div class="ref-strip" style="margin:0">${strip}</div>
              <div class="seg-ctrl">
                <button class="seg-opt ${mode==='review'?'active':''}" onclick="setSegView(${s.no},'review')">脚本与成片复盘</button>
                <button class="seg-opt ${mode==='board'?'active':''}" onclick="setSegView(${s.no},'board')">故事板预演墙</button>
              </div>
            </div>
            ${mode === 'board' ? sbWall : reviewGrid}
          </div>
        </details>`;
      }).join('');

      l2Html.push(`<details class="tree-l2" open>
        <summary>
          <span><span class="caret">▶</span>二级场次 ${scnIdx} · ${esc(scnName)}</span>
          <span class="pill mono">${scnItems.length} 段</span>
        </summary>
        <div class="tree-l2-body">${l3Html}</div>
      </details>`);
    });

    html.push(`<details class="tree-l1" ${epIdx===0||FEED_EP!=='all'||q?'open':''}>
      <summary>
        <span><span class="caret">▶</span>一级 · ${esc(ep)}</span>
        <span class="row" style="gap:6px">
          <span class="pill mono">${epItems.length} 段提示词</span>
          <span class="pill ${doneVid===epItems.length?'ok':'gold'} mono">${doneVid}/${epItems.length} 成片就绪</span>
        </span>
      </summary>
      <div class="tree-l1-body">${l2Html.join('')}</div>
    </details>`);
  });

  document.getElementById('segList').innerHTML = html.length
    ? html.join('')
    : `<div class="card" style="text-align:center;padding:36px;color:var(--text-3)">未找到匹配的视频提示词段落</div>`;
}
function syncShotHighlight(segNo, cur){
  document.querySelectorAll(`.shot-item[data-seg="${segNo}"]`).forEach(el => {
    const st = parseFloat(el.dataset.st), en = parseFloat(el.dataset.en);
    el.classList.toggle('active', cur >= st && cur < en);
  });
}
function seekShot(segNo, sec){
  const v = document.getElementById('vid_'+segNo);
  if(!v) return toast('请先在右侧导入本段 MP4');
  v.currentTime = sec; v.play().catch(()=>{});
}
async function uploadVideoFile(segNo, f){
  toast('正在导入视频并读取真实时长…');
  const r = await fetch(`/api/upload_video?seg=${segNo}&filename=${encodeURIComponent(f.name)}`, {method:'POST', body:f});
  const d = await r.json(); if(d.error) return toast(d.error);
  toast(`第 ${segNo} 段视频已导入`); await refresh();
}
function pickVideo(segNo){const i=document.createElement('input');i.type='file';i.accept='video/*';i.onchange=()=>{if(i.files[0])uploadVideoFile(segNo,i.files[0]);};i.click();}
function onDropVideo(e,segNo,el){e.preventDefault();el.classList.remove('over');if(e.dataTransfer.files[0])uploadVideoFile(segNo,e.dataTransfer.files[0]);}
function captureFrame(segNo){
  const v=document.getElementById('vid_'+segNo); if(!v) return;
  const c=document.createElement('canvas'); c.width=v.videoWidth||1280; c.height=v.videoHeight||720;
  c.getContext('2d').drawImage(v,0,0,c.width,c.height);
  const a=document.createElement('a'); a.href=c.toDataURL('image/png'); a.download=`seg${segNo}_frame_${v.currentTime.toFixed(1)}s.png`; a.click();
  toast('已截取当前画面 PNG');
}

function renderEdit(){
  const clips = BOOT.state.clips || [];
  const vf = BOOT.state.video_files || {};
  const totDur = Math.max(1, calcTotalDur());
  document.getElementById('totalDurBadge').textContent = `总计 ${totDur.toFixed(1)}s`;

  const pxPerSec = parseFloat((document.getElementById('tlZoom')||{}).value || '18') || 18;
  const zl = document.getElementById('tlZoomLabel'); if(zl) zl.textContent = pxPerSec + 'px/s';
  const trackPx = Math.max(760, Math.ceil(totDur * pxPerSec) + 80);
  const innerEl = document.getElementById('subTimelineInner');
  if(innerEl) innerEl.style.width = trackPx + 'px';
  const stepSec = pxPerSec >= 26 ? 5 : 10;
  const rulerTicks = [];
  for(let s = 0; s <= totDur + 0.1; s += stepSec){
    const x = Math.round(s * pxPerSec) + 46;
    const lbl = `${String(Math.floor(s/60)).padStart(2,'0')}:${String(Math.floor(s%60)).padStart(2,'0')}`;
    rulerTicks.push(`<span style="position:absolute;left:${x}px;top:3px;font-size:11px;color:var(--text-3);border-left:1px solid rgba(255,255,255,.14);padding-left:4px">${lbl}</span>`);
  }
  document.getElementById('rulerBar').innerHTML = rulerTicks.join('');

  const segOffsets = {};
  let cur = 0;
  document.getElementById('videoTrack').style.width = (trackPx - 56) + 'px';
  document.getElementById('videoTrack').innerHTML = clips.map((c, idx) => {
    const hasV = !!vf[String(c.seg)];
    const eff = Math.max(0.5, (c.duration||28) - (c.trim_start||0) - (c.trim_end||0));
    const tr = (idx>0 && (c.transition==='crossfade'||c.transition==='fadeblack')) ? 0.35 : 0;
    const startAt = Math.max(0, cur - tr);
    segOffsets[c.seg] = {base: startAt, trimS: c.trim_start||0, maxD: eff};
    cur = startAt + eff;
    const trans = idx > 0 ? `<div class="trans-node"><select style="width:auto;padding:2px 4px;font-size:11px;border:none;background:#16161a;color:#f4f4f5;color:var(--accent)" onchange="BOOT.state.clips[${idx}].transition=this.value;renderEdit();scheduleAutoSave()">
      <option value="cut" ${c.transition==='cut'?'selected':''}>硬切</option>
      <option value="crossfade" ${c.transition==='crossfade'?'selected':''}>叠化</option>
      <option value="fadeblack" ${c.transition==='fadeblack'?'selected':''}>闪黑</option>
    </select></div>` : '';
    const cLeft = Math.round(startAt * pxPerSec);
    const cWidth = Math.max(138, Math.round(eff * pxPerSec) - 4);
    return `<div class="clip-box ${hasV?'has-vid':''}" style="position:absolute;left:${cLeft}px;top:0;width:${cWidth}px;min-width:0;box-sizing:border-box">
      <div class="head"><strong style="font-size:12px">第${c.seg}段</strong><span class="pill ${hasV?'ok':'warn'} mono">${eff.toFixed(1)}s</span></div>
      <div class="row" style="font-size:11px;color:var(--text-3);gap:4px">
        头<input type="number" step="0.1" min="0" value="${c.trim_start||0}" style="width:42px;padding:2px 4px" onchange="BOOT.state.clips[${idx}].trim_start=parseFloat(this.value)||0;renderEdit();scheduleAutoSave()">
        尾<input type="number" step="0.1" min="0" value="${c.trim_end||0}" style="width:42px;padding:2px 4px" onchange="BOOT.state.clips[${idx}].trim_end=parseFloat(this.value)||0;renderEdit();scheduleAutoSave()">
        ${idx>0?`<select style="width:auto;padding:1px 3px;font-size:11px" onchange="BOOT.state.clips[${idx}].transition=this.value;renderEdit();scheduleAutoSave()"><option value="cut" ${c.transition==='cut'?'selected':''}>硬切</option><option value="crossfade" ${c.transition==='crossfade'?'selected':''}>叠化</option><option value="fadeblack" ${c.transition==='fadeblack'?'selected':''}>闪黑</option></select>`:''}
      </div>
    </div>`;
  }).join('');

  const subs = BOOT.state.subtitles || [];
  // Multi-lane anti-overlap packing in real pixel space so subtitles NEVER mash together
  const laneEnds = [];
  const placed = [];
  subs.forEach((s, idx) => {
    const info = segOffsets[s.seg];
    let st = s.start||0, en = s.end||2;
    if(info){
      const rs = Math.max(0, (s.rel_start||0) - info.trimS);
      const re = Math.min(info.maxD, (s.rel_end||rs+2) - info.trimS);
      if(re <= rs + 0.1) return;
      st = info.base + rs; en = info.base + re;
    }
    const x1 = Math.round(st * pxPerSec);
    const w = Math.max(68, Math.round((en - st) * pxPerSec) - 3);
    const x2 = x1 + w;
    let lane = laneEnds.findIndex(endX => x1 >= endX + 4);
    if(lane === -1){ lane = laneEnds.length; laneEnds.push(x2); }
    else { laneEnds[lane] = x2; }
    placed.push({ s, idx, x1, w, lane, st, en });
  });
  const laneH = 28;
  const subEl = document.getElementById('subTrackPreview');
  subEl.style.height = Math.max(36, laneEnds.length * laneH + 8) + 'px';
  subEl.style.width = (trackPx - 56) + 'px';
  subEl.innerHTML = placed.map(p => {
    const top = p.lane * laneH + 4;
    return `<div class="sub-bar" style="position:absolute;left:${p.x1}px;top:${top}px;width:${p.w}px;height:22px;line-height:22px;cursor:pointer;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding:0 6px"
      onclick="focusSubRow(${p.idx})"
      title="第${p.s.seg}段 ${p.st.toFixed(1)}s–${p.en.toFixed(1)}s｜${esc(p.s.speaker)}：${esc(p.s.text)}">${esc(p.s.speaker ? p.s.speaker+'：' : '')}${esc(p.s.text)}</div>`;
  }).join('');

  const sfSel = document.getElementById('editSegFilter');
  const segSet = [...new Set(subs.map(s=>String(s.seg)))];
  if(sfSel){
    const curVal = sfSel.value || 'all';
    sfSel.innerHTML = '<option value="all">全部段落</option>' + segSet.map(sg=>`<option value="${sg}" ${curVal===sg?'selected':''}>第${sg}段</option>`).join('');
  }
  const fSeg = sfSel ? sfSel.value : 'all';
  const sq = ((document.getElementById('subSearch')||{}).value || '').trim().toLowerCase();
  document.getElementById('subBody').innerHTML = subs.map((s,i)=>{
    if(fSeg !== 'all' && String(s.seg) !== fSeg) return '';
    if(sq && !(String(s.speaker||'') + ' ' + String(s.text||'')).toLowerCase().includes(sq)) return '';
    return `<tr id="subRow_${i}">
    <td class="mono">第${s.seg}段</td>
    <td><input type="number" step="0.1" value="${s.rel_start}" onchange="BOOT.state.subtitles[${i}].rel_start=parseFloat(this.value)||0;renderEdit();scheduleAutoSave()"></td>
    <td><input type="number" step="0.1" value="${s.rel_end}" onchange="BOOT.state.subtitles[${i}].rel_end=parseFloat(this.value)||0;renderEdit();scheduleAutoSave()"></td>
    <td>${esc(s.speaker)}</td>
    <td><input value="${esc(s.text)}" onchange="BOOT.state.subtitles[${i}].text=this.value;renderEdit();scheduleAutoSave()"></td>
  </tr>`; }).join('');
}

function focusSubRow(idx){ const rows=document.querySelectorAll('#subBody tr'); const r=document.getElementById('subRow_'+idx); if(r){ r.scrollIntoView({behavior:'smooth',block:'center'}); r.style.background='rgba(70,197,211,.18)'; setTimeout(()=>r.style.background='',1200); } }
function moveClip(i,dir){const a=BOOT.state.clips;[a[i],a[i+dir]]=[a[i+dir],a[i]];renderEdit();scheduleAutoSave();}
function applyPresetTrim(sec){(BOOT.state.clips||[]).forEach(c=>c.trim_end=sec);renderEdit();scheduleAutoSave();toast(`已设置全片去尾 ${sec} 秒`);}
function applyPresetTrans(tr){(BOOT.state.clips||[]).forEach((c,i)=>{if(i>0)c.transition=tr;});renderEdit();scheduleAutoSave();toast('已应用全局转场');}
async function saveTimelineNow(){await api('/api/save_timeline',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({clips:BOOT.state.clips,subtitles:BOOT.state.subtitles})});}
async function downloadSRT(){await saveTimelineNow();window.location='/api/export_srt';}
async function downloadTimelineCSV(){await saveTimelineNow();window.location='/api/export_csv';}

function fillJyPath(osType){
  document.getElementById('jyRootInput').value = osType==='mac'
    ? '~/Movies/JianyingPro/User Data/Projects/com.lveditor.draft'
    : 'C:\\Users\\Administrator\\AppData\\Local\\JianyingPro\\User Data\\Projects\\com.lveditor.draft';
  toast('已填入默认路径模板（请核对系统用户名后保存）');
}
async function saveJyCfg(){
  await api('/api/save_jianying',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    drafts_root:document.getElementById('jyRootInput').value.trim(),
    draft_name:document.getElementById('jyNameInput').value.trim(),
  })});
  toast('剪映路径已保存'); await refresh();
}
async function exportJianyingDirect(){
  await saveTimelineNow();
  const root = document.getElementById('jyRootInput').value.trim();
  const name = document.getElementById('jyNameInput').value.trim();
  if(!root){
    document.getElementById('jyPathDrawer').open = true;
    return toast('请先填入本机剪映草稿目录，或直接下载剪映草稿包 ZIP');
  }
  await saveJyCfg();
  try{
    const r = await api('/api/export_jianying_direct',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({drafts_root:root, draft_name:name})});
    toast(`已写入剪映草稿「${r.draft_name}」，重启剪映即可打开`);
  }catch(e){ toast('导出失败：'+e.message); }
}
async function downloadJianyingZip(){await saveTimelineNow();window.location='/api/export_jianying_zip';}

async function renderVideo(burnSub=false){
  await saveTimelineNow(); toast('正在本机合成粗剪 MP4，请稍候…');
  try{
    const r = await api('/api/render_video',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({burn_sub:burnSub})});
    document.getElementById('renderPreview').style.display='block';
    const url = '/files/exports/' + encodeURIComponent(r.file) + '?t=' + Date.now();
    document.getElementById('renderVid').src = url;
    document.getElementById('renderDl').href = url;
    toast('粗剪成片已生成');
  }catch(e){ toast('合成失败：'+e.message); }
}

async function exportMarkdown(){window.location='/api/export_markdown';}
async function exportStaticBoard(){window.location='/api/export_static_html';}

function openMoveModal(code){document.getElementById('mvSrcCode').value=code;document.getElementById('moveModal').style.display='flex';}
function closeMoveModal(){document.getElementById('moveModal').style.display='none';}
function buildMovePrompt(){
  const src=document.getElementById('mvSrcCode').value||'图2';
  const who=document.getElementById('mvWho').value||'纯蓝色站立人偶';
  const where=document.getElementById('mvWhere').value||'目标位置';
  document.getElementById('mvOut').value =
`【参考底图锁定】：严格继承参考图 @${src} 的正交 45° 等轴测视角、严格 90° 四角矩形建筑、其余全部人物与道具，保持 100% 原位固定，仅对「${who}」做单一位置移动调整：

【移动后的新初始站位】
- ${who}：移至 ${where}，面朝场景主墙方向；原站位地面恢复空旷整洁。

【光影与材质】：延续 @${src} 柔和均匀棚拍漫反射白光与建筑缩尺白模及顺色彩棋质感。

【负向约束】：禁止改变正交等轴测视角与建筑结构、禁止移动其余角色与道具、禁止在原位置残留人偶重影、禁止画具体五官与服饰纹理、禁止文字标号与水印。`;
}
refresh().then(()=>{
  try{
    const savedTab = sessionStorage.getItem('studio_cur_tab');
    if(savedTab && ['script','assets','feed','edit'].includes(savedTab) && savedTab !== CUR_TAB){
      jumpTab(savedTab);
    }
  }catch(e){}
});

function populateLlmTargets(preferVal){
  const sel = document.getElementById('llmTargetSel');
  if(!sel || !BOOT?.data) return;
  const assets = BOOT.data.merged_assets || [];
  const segs = BOOT.data.segments || [];
  let html = '';
  if(assets.length){
    html += '<optgroup label="第 1 步 · 资产出图提示词">' +
      assets.map(a => `<option value="asset:${esc(a.code)}">[资产] ${esc(a.code)} · ${esc(a.name||'')}</option>`).join('') +
      '</optgroup>';
  }
  if(segs.length){
    html += '<optgroup label="第 2 步 · 分镜视频提示词">' +
      segs.map(s => `<option value="seg:${s.no}">[分镜] 第${s.no}段 · ${esc(s.name||'')}</option>`).join('') +
      '</optgroup>';
  }
  sel.innerHTML = html || '<option value="">暂无可修改的提示词</option>';
  if(preferVal && [...sel.options].some(o => o.value === preferVal)){
    sel.value = preferVal;
  } else if(CUR_TAB === 'feed' && segs.length){
    sel.value = 'seg:' + segs[0].no;
  } else if(assets.length){
    sel.value = 'asset:' + assets[0].code;
  }
  const badge = document.getElementById('llmModelBadge');
  if(badge) badge.textContent = (BOOT?.state?.api?.llm_model || 'deepseek-chat');
}
function toggleLlmDrawer(force){
  const el = document.getElementById('llmDrawer');
  if(!el) return;
  const open = (typeof force === 'boolean') ? force : !el.classList.contains('open');
  el.classList.toggle('open', open);
  if(open){
    populateLlmTargets(el.dataset.lastTarget || '');
    setTimeout(()=>document.getElementById('llmInstr')?.focus(), 50);
  }
}
function onLlmTargetChange(){
  const sel = document.getElementById('llmTargetSel');
  const dr = document.getElementById('llmDrawer');
  if(sel && dr) dr.dataset.lastTarget = sel.value;
}
function fillLlmChip(txt){
  const el = document.getElementById('llmInstr');
  if(!el) return;
  el.value = txt;
  el.focus();
}
function getLlmTargetPrompt(val){
  if(!val) return {kind:'', id:'', text:''};
  if(val.startsWith('asset:')){
    const code = val.slice(6);
    const ta = document.getElementById('pr_' + code);
    const a = (BOOT?.data?.merged_assets||[]).find(x => x.code === code);
    const ov = (BOOT?.state?.asset_prompts_override||{})[code];
    return {kind:'asset', id:code, text:(ta ? ta.value : (ov || (a && a.prompt) || ''))};
  }
  if(val.startsWith('seg:')){
    const no = parseInt(val.slice(4), 10);
    const seg = (BOOT?.data?.segments||[]).find(x => x.no === no);
    return {kind:'seg', id:String(no), text:(seg && seg.raw) || ''};
  }
  return {kind:'', id:'', text:''};
}
async function runLlmRewrite(){
  const a = BOOT?.state?.api || {};
  if(!hasApiKey()){
    openApiModal();
    return toast('请先配置星桥（sen.tk66.cn）的 API Key');
  }
  const val = (document.getElementById('llmTargetSel')||{}).value || '';
  const tgt = getLlmTargetPrompt(val);
  const instr = ((document.getElementById('llmInstr')||{}).value || '').trim();
  if(!tgt.text.trim()) return toast('所选目标提示词为空');
  if(!instr) return toast('请先输入修改要求，或点上方快捷标签');
  const btn = document.getElementById('llmRunBtn');
  const st = document.getElementById('llmStatusTxt');
  if(btn) btn.disabled = true;
  if(st) st.textContent = '正在调用文本大模型改写中…';
  try{
    const r = await api('/api/llm_rewrite_prompt', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        target_kind: tgt.kind,
        target_id: tgt.id,
        current_prompt: tgt.text,
        instruction: instr,
        llm_model: a.llm_model || 'deepseek-chat',
      })
    });
    const rw = document.getElementById('llmResultWrap');
    const rt = document.getElementById('llmResultText');
    if(rt) rt.value = r.rewritten || '';
    if(rw) rw.style.display = 'flex';
    if(st) st.textContent = `改写完成（${r.model || 'LLM'}，${(r.rewritten||'').length} 字）`;
  }catch(e){
    if(st) st.textContent = '改写失败：' + e.message;
    toast('改写失败：' + e.message);
  }finally{
    if(btn) btn.disabled = false;
  }
}
function copyLlmResult(){
  const v = (document.getElementById('llmResultText')||{}).value || '';
  if(!v) return;
  navigator.clipboard?.writeText(v).then(()=>toast('已复制修改后的提示词')).catch(()=>toast('请手动全选复制'));
}
async function applyLlmResult(){
  const val = (document.getElementById('llmTargetSel')||{}).value || '';
  const txt = ((document.getElementById('llmResultText')||{}).value || '').trim();
  if(!val || !txt) return toast('没有可应用的改写内容');
  try{
    if(val.startsWith('asset:')){
      const code = val.slice(6);
      const ta = document.getElementById('pr_' + code);
      if(ta) ta.value = txt;
      await api('/api/save_asset_prompt', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({code, text: txt})
      });
      BOOT.state.asset_prompts_override = BOOT.state.asset_prompts_override || {};
      BOOT.state.asset_prompts_override[code] = txt;
      toast(`已应用并保存资产 ${code} 的新提示词`);
    } else if(val.startsWith('seg:')){
      const no = parseInt(val.slice(4), 10);
      const _prevRaw = getSegCurrentRaw(no);
      await api('/api/save_segment', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({seg: no, text: txt})
      });
      if(_prevRaw && _prevRaw !== txt) pushSegUndo(no, _prevRaw, 'LLM 改词');
      toast(`已写回第 ${no} 段新提示词，已热更新`);
      await refresh();
    }
  }catch(e){ toast('应用失败：' + e.message); }
}
document.addEventListener('keydown', e => {
  if(e.key === 'Escape'){
    const dr = document.getElementById('llmDrawer');
    if(dr && dr.classList.contains('open')) toggleLlmDrawer(false);
  }
});

function openLlmFor(targetVal){
  const dr = document.getElementById('llmDrawer');
  if(!dr) return;
  dr.dataset.lastTarget = targetVal;
  dr.classList.add('open');
  populateLlmTargets(targetVal);
  setTimeout(()=>document.getElementById('llmInstr')?.focus(), 50);
}
function pickTypedModel(kind, v){
  if(!v) return;
  const el = document.getElementById(kind === 'vid' ? 'mApiVideoModel' : 'mApiModel');
  if(el){ el.value = v; toast(`已填入【${kind === 'vid' ? '默认视频模型' : '默认生图模型'}】：${v}`); }
}
function pickModalLiveModel(v, kind){
  // 兼容旧调用：有明确类型就按类型填，没有才退回名字猜
  if(kind === 'img' || kind === 'vid') return pickTypedModel(kind, v);
  if(!v) return;
  const isVideo = /(video|-i2v|i2v-|t2v|img2video|image2video|seedance|kling|veo\b|sora|minimax|hailuo|vidu|luma|pika|runway|magi|视频)/i.test(v);
  pickTypedModel(isVideo ? 'vid' : 'img', v);
}
async function saveOnboardKeys(){
  const mk = ((document.getElementById('obMediaKey')||{}).value || '').trim();
  if(!mk) return toast('请先粘贴星桥（sen.tk66.cn）API Key');
  const a = BOOT?.state?.api || {};
  const payload = Object.assign({}, a, {
    provider: a.provider || 'relay_images',
    base_url: a.base_url || 'https://sen.tk66.cn/v1',
    llm_model: a.llm_model || 'gemini-2.5-flash',
    api_key: mk,
  });
  await api('/api/save_api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  BOOT.state.api = payload;
  const ob = document.getElementById('onboardCard');
  if(ob) ob.style.display = 'none';
  await refresh();
  toast('密钥已保存，正在自动拉取实时模型列表…');
  if(mk) quickPullModels();
}
function updateLiveJobBarAndOnboard(){
  const ob = document.getElementById('onboardCard');
  if(ob){ ob.style.display = 'none'; }
  const bar = document.getElementById('liveJobBar');
  const msg = document.getElementById('liveJobMsg');
  if(!bar || !msg) return;
  const jobs = BOOT?.state?.jobs || [];
  const running = jobs.filter(j => j.status === 'running');
  const failed = jobs.filter(j => j.status === 'failed' && (Date.now()/1000 - (j.finished_at||0)) < 180);
  if(running.length){
    const j = running[0];
    const elap = Math.max(1, Math.round(Date.now()/1000 - (j.started_at||0)));
    bar.className = 'live-job-bar';
    bar.style.display = 'flex';
    msg.innerHTML = `<span class="pulse-dot"></span><strong>正在运行 ${running.length} 个后台任务：</strong><span>${esc(j.label)}（${esc(j.model||'')} · 已耗时 ${elap}s）</span>`;
  } else if(failed.length){
    const j = failed[0];
    bar.className = 'live-job-bar err';
    bar.style.display = 'flex';
    msg.innerHTML = `<strong style="color:#fca5a5"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px;color:var(--warn)" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg> 最近任务失败：${esc(j.label)}</strong><span style="color:#fecaca">${esc((j.error||'').slice(0,110))}</span>`;
  } else {
    bar.style.display = 'none';
  }
}

let AUTO_TIMER = null;
async function openAutoRunModal(){
  const assets = BOOT?.data?.merged_assets || [];
  const segs = BOOT?.data?.segments || [];
  const af = BOOT?.state?.asset_files || {};
  const vf = BOOT?.state?.video_files || {};
  const missA = assets.filter(a => !af[a.code]).length;
  const missSegList = segs.filter(s => !vf[String(s.no)]);
  const missV = missSegList.length;
  const totalSec = missSegList.reduce((acc, s) => {
    const mx = Math.max(0, ...((s.shots||[]).map(sh => Number(sh.end)||0)));
    const d = mx > 0 ? Math.max(5, Math.round(mx/5)*5) : 15;
    return acc + d;
  }, 0);
  const vm = (BOOT?.state?.api?.video_model || '').trim() || '未选择（请先选视频模型）';
  const im = (BOOT?.state?.api?.model || '').trim() || '未选择';
  const sum = document.getElementById('autoPlanSummary');
  if(sum){
    sum.innerHTML = `
      <div><strong>1. 资产出图：</strong>待补 <strong style="color:var(--accent)">${missA}</strong> 张（已就绪 ${assets.length - missA} 张自动跳过）· 生图模型 <span class="mono">${esc(im)}</span></div>
      <div><strong>2. 分段生视频：</strong>待生成 <strong style="color:var(--accent)">${missV}</strong> 段（预计共 <strong style="color:var(--accent)">${totalSec} 秒</strong>，已导入 ${segs.length - missV} 段跳过）· 模型 <span class="mono" style="color:var(--accent)">${esc(vm)}</span></div>
      <div><strong>3. 失败复检 & 剪辑：</strong>自动检测失败项重新申请 1 次，完成后打包剪映草稿 ZIP 并用 ffmpeg 合成粗剪成片 MP4</div>
    `;
    let costBox = document.getElementById('autoCostBox');
    if(!costBox){
      costBox = document.createElement('div');
      costBox.id = 'autoCostBox';
      costBox.style.cssText = 'padding-top:8px;border-top:1px dashed var(--border);line-height:1.7';
      sum.appendChild(costBox);
    }
  }
  document.getElementById('autoRunModal').style.display = 'flex';
  pollAutoRunNow();
  refreshAutoPlanCost();
}

// 一键全自动 · 成本护栏：算清这一键要花多少钱，余额不够就不让点
async function refreshAutoPlanCost(){
  const box = document.getElementById('autoCostBox');
  if(!box) return;
  box.innerHTML = '<div style="color:var(--text-3)">正在向模型接口核算预估费用…</div>';
  const st = BOOT?.state?.api || {};
  const chk = id => !!(document.getElementById(id) || {}).checked;
  let plan = null;
  try{
    plan = await api('/api/quote_plan', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({
      run_assets: chk('apOptAssets'), run_videos: chk('apOptVideos'), run_edit: chk('apOptEdit'),
      snap_dur: chk('apSnapDur'),
      image_model: (st.model || '').trim(), video_model: (st.video_model || '').trim(),
    })});
  }catch(e){ plan = null; }

  const btn = document.getElementById('autoStartBtn');
  const fmt = v => (v === null || v === undefined) ? '未知' : String(Math.round(Number(v) * 100) / 100);
  const resetBtn = () => {
    if(!btn) return;
    btn.disabled = false; btn.style.opacity = ''; btn.style.cursor = '';
    btn.style.background = ''; btn.style.color = ''; btn.style.borderColor = '';
    btn.textContent = '确认开始全自动出片';
  };

  if(!plan || plan.ok === false){
    box.innerHTML = '<div style="color:#fbbf24"><svg class="ic" style="width:13px;height:13px;vertical-align:-2px;color:#fbbf24" viewBox="0 0 24 24"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg> 费用核算失败（接口未连通或模型未选），提交时将不做余额拦截。</div>';
    resetBtn();
    return;
  }

  const im2 = plan.image || {}, vd = plan.video || {}, ed = plan.edit || {};
  const rows = [];
  if(im2.count > 0){
    rows.push(`资产出图：<strong>${im2.count}</strong> 张 × ${fmt(im2.unit)} = <strong>${fmt(im2.total)}</strong> credits`);
  }else{
    rows.push('资产出图：无需生成 · 0 credits');
  }
  if(vd.count > 0){
    const segTxt = (vd.items || []).map(i => `段${i.no} ${i.dur}s${i.dur !== i.raw_dur ? '（主档' + i.raw_dur + 's 已吸附）' : ''}`).join(' · ');
    rows.push(`分段生视频：<strong>${vd.count}</strong> 段 = <strong>${fmt(vd.total)}</strong> credits<div style="color:var(--text-3);font-size:12px">${segTxt}</div>`);
  }else{
    rows.push('分段生视频：无需生成 · 0 credits');
  }
  rows.push('自动剪辑：本地打包与 ffmpeg 合成 · <strong>0</strong> credits');
  const concVal = Number((document.getElementById('apConcurrency') || {}).value || 0);
  const concTxt = concVal <= 0
    ? '自动 —— 先单跑 1 个探路，通了按平台能力全开（不设人为上限），遇限流自动降为 2 路'
    : concVal + ' 路（你指定）';
  rows.push('并发：' + concTxt);

  const short = plan.enough === false;
  const totalTxt = fmt(plan.total), balTxt = fmt(plan.balance);
  rows.push(`<div style="margin-top:7px;padding-top:7px;border-top:1px dashed var(--border)">
    <strong style="color:${short ? '#f87171' : 'var(--accent)'};font-size:13.5px">合计 ${totalTxt} credits</strong>
    <span style="color:var(--text-3)">　当前余额 ${balTxt}</span>
    <span style="color:${short ? '#f87171' : '#4ade80'};font-weight:600">　${short ? '余额不足，无法开始' : '余额充足'}</span>
  </div>`);
  box.innerHTML = rows.join('<br>');

  if(short){
    if(btn){
      btn.disabled = true; btn.style.opacity = '.75'; btn.style.cursor = 'not-allowed';
      btn.style.background = 'rgba(239,68,68,.12)';
      btn.style.color = '#f87171';
      btn.style.borderColor = 'rgba(239,68,68,.45)';
      btn.textContent = '余额不足，请先充值';
    }
  }else{
    resetBtn();
  }
}
function closeAutoRunModal(){ document.getElementById('autoRunModal').style.display = 'none'; }
async function startAutoRun(){
  if(!hasApiKey()){ closeAutoRunModal(); openApiModal(); return toast('请先配置图/视频模型 API Key'); }
  const vm = (BOOT?.state?.api?.video_model || '').trim();
  const runVideos = !!(document.getElementById('apOptVideos') && document.getElementById('apOptVideos').checked);
  if(runVideos && !vm){ closeAutoRunModal(); openApiModal(); return toast('请先选择一个默认视频模型再开启全自动出片'); }
  try{
    await api('/api/autopilot/start', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        run_assets: !!(document.getElementById('apOptAssets')||{}).checked,
        run_videos: runVideos,
        run_edit: !!(document.getElementById('apOptEdit')||{}).checked,
        snap_dur: !!(document.getElementById('apSnapDur')||{}).checked,
        skip_on_err: !!(document.getElementById('apSkipErr')||{}).checked,
        burn_sub: false,
        auto_retry_failed: !!(document.getElementById('apAutoRetry')||{}).checked,
        pause_after_assets: !!(document.getElementById('apPauseAssets')||{}).checked,
        auto_tail_handoff: false,
        concurrency: Number((document.getElementById('apConcurrency')||{}).value || 0),
        video_model: vm,
      })
    });
    toast('已启动一键全自动出片流水线，可关闭窗口边看边等');
    pollAutoRunNow();
  }catch(e){ toast('启动失败：' + e.message); }
}
async function resumeAutoRun(){
  try{
    await api('/api/autopilot/resume', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    toast('资产已确认，继续自动生成全段视频');
    pollAutoRunNow();
  }catch(e){ toast('恢复失败：' + e.message); }
}
async function retryFailedAutoRun(){
  try{
    await api('/api/autopilot/retry_failed', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'});
    toast('🔁 已重新申请全部失败项');
    pollAutoRunNow();
  }catch(e){ toast('补跑失败：' + e.message); }
}
async function stopAutoRun(){
  try{ await api('/api/autopilot/stop', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'}); toast('已发送安全中止指令'); pollAutoRunNow(); }catch(e){}
}
async function pollAutoRunNow(){
  try{
    const r = await api('/api/autopilot/status');
    const ap = r.autopilot || {};
    const wrap = document.getElementById('autoProgWrap');
    const startBtn = document.getElementById('autoStartBtn');
    const stopBtn = document.getElementById('autoStopBtn');
    const retryBtn = document.getElementById('autoRetryBtn');
    const resumeBtn = document.getElementById('autoResumeBtn');
    const failBox = document.getElementById('autoFailedBox');
    const isRun = ap.status === 'running';
    const isPaused = ap.status === 'paused_assets';
    const fa = ap.failed_assets || [];
    const fs = ap.failed_segs || [];
    const failCount = fa.length + fs.length;
    if(wrap && ap.status && ap.status !== 'idle'){
      wrap.style.display = 'flex';
      document.getElementById('autoPhaseTxt').textContent = ap.phase || ap.status;
      document.getElementById('autoPctTxt').textContent = (ap.pct || 0) + '%';
      document.getElementById('autoPctBar').style.width = (ap.pct || 0) + '%';
      document.getElementById('autoCurTxt').textContent = ap.current || '';
      if(failBox){
        if(failCount > 0){
          const rows = [
            ...fa.map(x => `<div><svg class="ic" style="width:13px;height:13px;vertical-align:-2px;color:var(--warn)" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg> 资产 <strong>${esc(x.code)}</strong>：${esc(x.error||'生成失败')}</div>`),
            ...fs.map(x => `<div><svg class="ic" style="width:13px;height:13px;vertical-align:-2px;color:var(--warn)" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg> 视频 <strong>第 ${esc(String(x.seg_no))} 段</strong>：${esc(x.error||'生成失败')}</div>`)
          ];
          failBox.innerHTML = `<div style="font-weight:700">检测到 ${failCount} 项生成失败（可点击下方「重新申请失败项」单独补跑）：</div>` + rows.join('');
          failBox.style.display = 'flex';
        } else {
          failBox.style.display = 'none';
        }
      }
      const lb = document.getElementById('autoLogBox');
      if(lb){ lb.textContent = (ap.logs || []).join('\n'); lb.scrollTop = lb.scrollHeight; }
      const outEl = document.getElementById('autoOutputs');
      if(outEl){
        const links = [];
        if(ap.output_mp4) links.push(`<a class="btn accent sm" href="/files/exports/${encodeURIComponent(ap.output_mp4)}" download>⬇ 下载粗剪成片 MP4</a>`);
        if(ap.output_jianying) links.push(`<a class="btn primary sm" href="/api/export_jianying_zip">⬇ 下载剪映草稿 ZIP</a>`);
        outEl.innerHTML = links.join('');
        outEl.style.display = links.length ? 'flex' : 'none';
      }
    }
    if(startBtn) startBtn.disabled = isRun;
    if(stopBtn) stopBtn.style.display = isRun ? 'inline-flex' : 'none';
    if(resumeBtn) resumeBtn.style.display = isPaused ? 'inline-flex' : 'none';
    if(retryBtn){
      retryBtn.style.display = (!isRun && failCount > 0) ? 'inline-flex' : 'none';
      retryBtn.textContent = `🔁 重新申请失败项 (${failCount})`;
    }
    if(isRun){
      if(!AUTO_TIMER) AUTO_TIMER = setInterval(() => { pollAutoRunNow(); refresh(); }, 3500);
    } else if(AUTO_TIMER){
      clearInterval(AUTO_TIMER); AUTO_TIMER = null;
      await refresh();
    }
  }catch(e){}
}
// ==================== V9.5.21 3D 白模预演台引擎 ====================
const PV3D = {
  open: false, inited: false, threeReady: false, fallback2d: false,
  playing: false, time: 0, totalDur: 8, speed: 1, fps: 24,
  mode: 'director', aspect: '16:9', showAxis: true, loopShot: false, seamLoop: false, seamRange: null,
  orbitYaw: 0.4, orbitPitch: 0.36, orbitDist: 7.2,
  shots: [], segs: [], recording: false, recEnd: 0, recStartWall: 0, recorder: null,
  renderer: null, scene: null, camera: null, actors: [], axisLine: null, camGizmo: null, lastShotKey: '',
  sceneryBySeg: {}, propsBySeg: {}, charsBySeg: {}, scenerySegGroups: null, sceneryRoot: null, defaultDesk: null,
  spaceLock: true, spaceNotices: [], spaceBaseByScene: {}
};

function pv3dLoadThree(cb){
  if(window.THREE){ PV3D.threeReady = true; return cb(true); }
  const s = document.createElement('script');
  s.src = 'https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js';
  s.onload = ()=>{ PV3D.threeReady = !!window.THREE; cb(PV3D.threeReady); };
  s.onerror = ()=>{ PV3D.threeReady = false; PV3D.fallback2d = true; cb(false); };
  document.head.appendChild(s);
}

function togglePrevis3D(autoOpen){
  const dr = document.getElementById('previs3dDrawer');
  const btn = document.getElementById('pv3dToggleBtn');
  if(!dr) return;
  if(autoOpen === true){ PV3D.open = true; }
  else {
    PV3D.open = !PV3D.open;
    PV3D.userClosed = !PV3D.open;
  }
  dr.style.display = PV3D.open ? 'block' : 'none';
  if(btn) btn.classList.toggle('accent', PV3D.open);
  if(PV3D.open){
    const _mAsp = String(((BOOT && BOOT.data && BOOT.data.meta) || {}).aspect || ((BOOT && BOOT.data && BOOT.data.meta) || {})['画幅'] || '16:9');
    const metaAsp = /21\s*:\s*9/.test(_mAsp) ? '21:9' : (/9\s*:\s*16/.test(_mAsp) ? '9:16' : '16:9');
    PV3D.aspect = metaAsp;
    document.getElementById('pv3dAsp169').classList.toggle('active', metaAsp === '16:9');
    const bt219 = document.getElementById('pv3dAsp219'); if(bt219) bt219.classList.toggle('active', metaAsp === '21:9');
    document.getElementById('pv3dAsp916').classList.toggle('active', metaAsp === '9:16');
    pv3dLoadThree(()=>{
      if(!PV3D.inited) pv3dInitEngine();
      pv3dReloadFromSegments();
      pv3dResize();
    });
  } else {
    if(PV3D.recording && PV3D.recorder && PV3D.recorder.state === 'recording'){
      try{ PV3D.recorder.stop(); }catch(e){}
    }
    PV3D.playing = false;
    const pb = document.getElementById('pv3dPlayBtn');
    if(pb) pb.textContent = '▶ 播放';
  }
}

// ==== [V9.5.21] 运镜/机位词表唯一权威：与 Skill validate_prompt.py CAM_FAMILIES 同源导出 ====
// 旧版 movM/movRe 仅 39 词（Skill CAM_FAMILIES 有 130 个键）——横移/拉焦/微移 等标准词解析不出
// 会被静默回落成「缓推」，写回时还把镜行头拼坏。此表由 Skill 词表逐键同源生成，勿手改。
const PV3D_CAM_FAMILIES = {"固定": "固定", "推镜": "推", "缓推": "推", "慢推": "推", "快推": "推", "急推": "推", "推近": "推", "推入": "推", "拉镜": "拉", "拉远": "拉", "后拉": "拉", "缓拉": "拉", "慢拉": "拉", "快拉": "拉", "急拉": "拉", "极缓慢推": "推", "极缓慢拉": "拉", "横移": "横移", "平移": "横移", "竖移": "竖移", "平摇": "摇", "横摇": "摇", "急摇": "摇", "仰摇": "俯仰", "俯摇": "俯仰", "直摇": "摇", "摇摄": "摇", "纵摇": "俯仰", "跟摇": "跟", "短跟": "跟", "侧跟": "跟", "背跟": "跟", "退拍": "拉", "后撤": "拉", "焦点转移": "移焦", "拉焦": "移焦", "Rack Focus": "移焦", "长焦压缩": "固定", "前景掠过": "横移", "侧移": "横移", "斜移": "横移", "微移": "横移", "移焦": "移焦", "前移": "推", "后移": "拉", "推移": "推", "拉升": "拉", "跟随": "跟", "跟移": "跟", "跟拍": "跟", "摇镜": "摇", "俯仰": "俯仰", "上摇": "俯仰", "下摇": "俯仰", "升降": "升降", "环绕": "环绕", "弧形": "环绕", "轨道": "轨道", "摇臂": "摇臂", "变焦": "光学变焦", "光学变焦": "光学变焦", "变焦推拉": "光学变焦", "Zoom": "光学变焦", "滑动变焦": "滑动变焦", "Dolly": "滑动变焦", "Dolly Zoom": "滑动变焦", "急速变焦": "急推", "急推变焦": "急推", "Snap Zoom": "急推", "手持": "手持", "微漂": "漂移", "漂移": "漂移", "甩镜": "甩", "POV": "POV", "主观视角": "POV", "荷兰角": "荷兰角", "鱼眼": "鱼眼", "Snorricam": "Snorricam", "升格": "升格", "降格": "降格", "Snap": "急推", "Rack": "移焦", "命中瞬间定格": "定格", "命中定格": "定格", "定镜收束": "定格", "定格": "定格", "定镜": "定格", "凝固": "定格", "凝住": "定格", "定住": "定格", "顿帧": "定格", "微停顿": "定格", "Hit-Stop": "定格", "Hit Stop": "定格", "HitStop": "定格", "环移": "环绕", "甩摇": "甩", "Whip Pan": "甩", "WhipPan": "甩", "SPIN": "环绕", "Spin": "环绕", "陀螺旋转": "环绕", "TILT-up": "俯仰", "TILT-down": "俯仰", "Tilt-up": "俯仰", "Tilt-down": "俯仰", "轨迹跟焦": "跟", "焦点纵深拉移": "移焦", "弹性后弹": "拉", "轻推": "推", "微推": "推", "轻摇": "摇", "缓摇": "摇", "慢摇": "摇", "轻晃": "手持", "微晃": "手持", "轻移": "横移", "缓移": "横移", "上升": "升降", "下降": "升降", "升镜": "升降", "降镜": "升降", "升起": "升降", "降下": "升降", "升空": "升降", "沉下": "升降", "静止": "固定", "不动": "固定", "静态": "固定", "机位不动": "固定"};
const PV3D_FAM_CANON = {
  '固定':'固定','推':'推近','拉':'拉远','横移':'横移','竖移':'横移','摇':'横摇','俯仰':'俯仰','跟':'跟拍',
  '移焦':'拉焦','升降':'升降','环绕':'弧形环绕','轨道':'横移','摇臂':'大摇臂拉升','光学变焦':'光学变焦',
  '滑动变焦':'希区柯克变焦','急推':'急速推进','手持':'手持','漂移':'手持','甩':'甩镜','定格':'定格',
  'POV':'缓推','荷兰角':'缓推','鱼眼':'缓推','Snorricam':'缓推','升格':'缓推','降格':'缓推'
};
const PV3D_MOVE_CANON = ['360度环绕','180度环绕','弧形环绕','希区柯克变焦','急速推进','急速拉远','高空俯冲','大摇臂拉升','甩镜','缓推','推近','拉远','横摇','横移','侧移','跟拍','手持','俯仰','升降','拉焦','光学变焦','固定','定格'];
const PV3D_MOVE_SKIP = { '主观视角':1,'荷兰角':1,'鱼眼':1,'升格':1,'降格':1 };
const PV3D_MOVE_WORDS = (()=>{
  const set = new Set(Object.keys(PV3D_CAM_FAMILIES).filter(w => /[\u4e00-\u9fff]/.test(w) && !PV3D_MOVE_SKIP[w]));
  PV3D_MOVE_CANON.forEach(w => set.add(w));
  ['弧形半环绕','半环绕','360°环绕','180°环绕','缓推近','全景环绕','眩晕变焦','推拉变焦','暴冲推进','变速急推','冲镜','暴拉','急拉','高空俯冲','大摇臂','摇臂拉升','疾甩'].forEach(w => set.add(w));
  return [...set].sort((a,b) => b.length - a.length);
})();
const PV3D_MOVE_RE = new RegExp('(' + PV3D_MOVE_WORDS.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')');
const PV3D_ANGLE_WORDS = ['过左肩反打','过右肩反打','过左肩','过右肩','过肩反打','过肩正打','过肩镜头','过肩镜','过肩','OTS','正反打','反打','左前45度','左前45°','右前45度','右前45°','左斜侧','左侧45','左侧拍','右侧45','右侧拍','侧45度','侧45°','正侧90度','正侧90°','正侧','侧拍','斜侧','侧面','顶拍','上帝视角','垂直俯拍','微俯','俯拍','低机位贴地','低机位','贴地仰拍','蚂蚁视角','微仰','仰拍','第一人称POV','第一人称','主观视角','POV','背影视角','背后跟拍','背影','双人正面','正面居中','平视'];
const PV3D_ANGLE_RE = new RegExp('(' + PV3D_ANGLE_WORDS.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'i');
const PV3D_FOCAL_BY_SIZE = { '大远景':24, '远景':24, '大全景':24, '全景':24, '中全景':35, '中景':35, '中近景':50, '近景':85, '特写':85, '大特写':100 };
function pv3dDefaultFocal(size){
  const s = String(size || '');
  for(const k of ['大远景','远景','大全景','全景','中全景','中景','中近景','近景','大特写','特写']){
    if(s.indexOf(k) >= 0) return PV3D_FOCAL_BY_SIZE[k];
  }
  return 35;
}
function pv3dNormalizeSize(s){
  const v = String(s || '中景').trim();
  if(v === '远景') return '大远景';
  if(v === '大全景') return '全景';
  return v;
}

// ==== [V9.5.21] 白模布景 + 道具：从主档解析「固定可见锚」与 @PRP- 道具 ====
function pv3dCnCount(word, fallback){
  const t = String(word || '');
  const d = t.match(/(\d{1,2})/);
  if(d) return Math.max(1, Math.min(12, parseInt(d[1], 10)));
  const cn = { '一':1, '二':2, '两':2, '三':3, '四':4, '五':5, '六':6, '七':7, '八':8, '九':9, '十':10 };
  const m = t.match(/[一二两三四五六七八九十]/);
  return m ? (cn[m[0]] || fallback) : fallback;
}

// ==== [V9.5.21] 白模空间坐标协议：主档 固定可见锚 / @PRP 道具 可带 (方位·尺寸·挂点) ====
function pv3dPosHint(txt){
  const s = String(txt || '');
  if(!s) return null;
  if(/左右两侧|两侧|两边/.test(s) && !/画面\s*[左右](?![左右])/.test(s)) return { group: 'sym' };
  let x = null, z = null;
  const mx = s.match(/(?:^|[^a-zA-Z])x\s*[=＝:：]\s*(-?\d+(?:\.\d+)?)/);
  const mz = s.match(/(?:^|[^a-zA-Z])z\s*[=＝:：]\s*(-?\d+(?:\.\d+)?)/);
  if(mx) x = Math.max(-3.8, Math.min(3.8, parseFloat(mx[1])));
  if(mz) z = Math.max(-2.9, Math.min(2.9, parseFloat(mz[1])));
  const mm = s.match(/画面\s*(左|中|右)?\s*(?:[·.,，、\/\s-]\s*)?(前|中|后)?/);
  if(mm){
    if(x === null && mm[1]) x = (mm[1] === '左') ? -2.2 : (mm[1] === '右' ? 2.2 : 0);
    if(z === null && mm[2]) z = (mm[2] === '前') ? 1.6 : (mm[2] === '后' ? -2.0 : 0.35);
  }
  if(x === null){
    if(/左墙/.test(s)) x = -3.6;
    else if(/右墙/.test(s)) x = 3.6;
    else if(/左前|左后|左侧|左边|偏左/.test(s)) x = -2.3;
    else if(/右前|右后|右侧|右边|偏右/.test(s)) x = 2.3;
    else if(/后中|前中|正中|中央|居中|^中$|[,，\s(（]中[,，\s)）]/.test(s)) x = 0;
  }
  if(z === null){
    if(/后墙|背墙|背景墙/.test(s)) z = -2.86;
    else if(/前墙/.test(s)) z = 2.6;
    else if(/门口|门前/.test(s)) z = 2.2;
    else if(/门内/.test(s)) z = -0.6;
    else if(/案前|桌前/.test(s)) z = 0.95;
    else if(/案后|桌后/.test(s)) z = -0.55;
    else if(/案上|桌上/.test(s)) z = 0.35;
    else if(/后中|左后|右后|后侧|偏后/.test(s)) z = -1.35;
    else if(/前中|左前|右前|前侧|偏前/.test(s)) z = 1.45;
  }
  return (x === null && z === null) ? null : { x, z };
}

function pv3dSizeHint(txt){
  const s = String(txt || '');
  let w = null, d2 = null, h = null;
  const mw = s.match(/宽\s*([\d.]+)/); if(mw) w = parseFloat(mw[1]);
  const md = s.match(/深\s*([\d.]+)/); if(md) d2 = parseFloat(md[1]);
  const mh = s.match(/高\s*([\d.]+)/); if(mh) h = parseFloat(mh[1]);
  if(w === null && d2 === null && h === null){
    const m = s.match(/([\d.]+)\s*[×xX*]\s*([\d.]+)\s*[×xX*]\s*([\d.]+)/);
    if(m){ w = parseFloat(m[1]); d2 = parseFloat(m[2]); h = parseFloat(m[3]); }
  }
  return (w === null && d2 === null && h === null) ? null : { w, d: d2, h };
}

function pv3dSliceAnchor(txt){
  const s = String(txt || '');
  const re = /固定可见锚\s*[=＝:：]\s*/g;
  const chunks = [];
  let m;
  while((m = re.exec(s)) !== null){
    let i = m.index + m[0].length, depth = 0, out = '';
    for(; i < s.length; i++){
      const ch = s[i];
      if(ch === '【' || ch === '|' || ch === '｜' || ch === '\n' || ch === '。') break;
      if(ch === '（' || ch === '(') depth++;
      else if(ch === '）' || ch === ')'){ if(depth > 0) depth--; }
      else if((ch === '；' || ch === ';') && depth === 0) break;
      out += ch;
    }
    if(out.trim()) chunks.push(out.trim());
  }
  return chunks.join('；');
}

function pv3dSplitTop(txt, seps){
  const out = []; let cur = '', depth = 0;
  for(const ch of String(txt || '')){
    if(ch === '（' || ch === '(') depth++;
    else if(ch === '）' || ch === ')'){ if(depth > 0) depth--; }
    if(depth === 0 && seps.indexOf(ch) >= 0){ if(cur.trim()) out.push(cur.trim()); cur = ''; continue; }
    cur += ch;
  }
  if(cur.trim()) out.push(cur.trim());
  return out;
}

function pv3dParseScenery(raw){
  const out = [], seen = {};
  const push = (kind, label, count, pos, size, meta)=>{
    if(seen[kind]){
      const it = seen[kind];
      it.count = Math.min(12, it.count + (count || 1));
      if(!it.pos && pos) it.pos = pos;
      if(!it.size && size) it.size = size;
      if(meta && !it.meta) it.meta = meta;
      return;
    }
    const it = { kind, label, count: count || 1, meta: meta || '' };
    if(pos) it.pos = pos;
    if(size) it.size = size;
    seen[kind] = it; out.push(it);
  };
  const anchorTxt = pv3dSliceAnchor(raw);
  pv3dSplitTop(anchorTxt, '、，,/／|｜；;').forEach(tok=>{
    const metas = [];
    const name = (tok.replace(/[（(]([^（()）]*)[）)]/g, (s0, g1)=>{ metas.push(g1); return ''; }).trim()) || tok;
    const meta = metas.join(' ');
    const pos = pv3dPosHint(meta);
    const size = pv3dSizeHint(meta);
    if(/供案|长案|案桌|书案|公案|会议桌|长桌|餐桌|办公桌|书桌|茶几|桌|案/.test(name)) return push('desk', name, 1, pos, size);
    if(/廊柱|石柱|立柱|柱子|柱/.test(name)) return push('column', name, pv3dCnCount(name, 4), pos, size);
    if(/门槛/.test(name)) return push('threshold', name, 1, pos, size);
    if(/格扇|雕花门|木门|殿门|大门|卷帘门|铁门|玻璃门|房门|门/.test(name)) return push('door', name, pv3dCnCount(name, /卷帘|铁门|玻璃|房门/.test(name) ? 1 : 4), pos, size);
    if(/落地窗|玻璃幕墙|窗户|窗/.test(name)) return push('window', name, 1, pos, size);
    if(/沙发|长椅|卡座|软椅/.test(name)) return push('sofa', name, 1, pos, size);
    if(/纱幔|幔帐|帷幔|纱帘|窗帘|帘/.test(name)) return push('curtain', name, 2, pos, size);
    if(/屏风|投影屏|投影幕|大屏|白板|屏幕|黑板/.test(name)) return push('screen', name, 1, pos, size);
    if(/砖墙|石墙|墙面|围墙|红墙|水泥墙/.test(name)) return push('wall', name, pv3dCnCount(name, 2), pos, size);
    if(/烛台|烛火|蜡烛|烛/.test(name)) return push('candle', name, pv3dCnCount(name, 2), pos, size, meta);
    if(/路灯|街灯/.test(name)) return push('streetlamp', name, pv3dCnCount(name, 1), pos, size);
    if(/灯笼|宫灯|吊灯|台灯|灯/.test(name)) return push('lantern', name, pv3dCnCount(name, 1), pos, size);
    if(/马车|车驾|车厢|轿车|汽车/.test(name)) return push('carriage', name, 1, pos, size);
    push('anchor', name, 1, pos, size);
  });
  if(!out.length) out.push({ kind: 'desk', label: '供案', count: 1 });
  return out;
}

function pv3dParseProps(raw){
  const out = [], seen = {};
  const text = String(raw || '');
  const re = /@(PRP-[^\s（(）；;，,|｜）]+)/g;
  let m;
  while((m = re.exec(text)) !== null){
    const code = m[1];
    if(seen[code]) continue;
    seen[code] = 1;
    const nl = text.indexOf('\n', m.index);
    const rawTail = text.slice(m.index, (nl < 0 ? text.length : nl)).slice(0, 110);
    const stopIdx = rawTail.search(/[）)；;]/);
    const tail = stopIdx >= 0 ? rawTail.slice(0, stopIdx + 1) : rawTail;
    let hint = '';
    const gm = tail.match(/挂点\s*[：:=]\s*([^）)，,；;|｜\n]+)/);
    if(gm) hint = gm[1].trim();
    if(!hint){
      const gm2 = tail.match(/[（(]([^）)]*(?:桌面|案面|台面|地面|手持|墙上|悬挂)[^）)]*)[）)]/);
      if(gm2) hint = gm2[1].trim();
    }
    let spot = '', holder = '';
    const hm = hint.match(/手持\s*[-–—：:=]?\s*@?([\u4e00-\u9fa5A-Za-z0-9_]{1,12})/)
      || tail.match(/手持\s*[-–—：:=]\s*@?([\u4e00-\u9fa5A-Za-z0-9_]{1,12})/);
    if(hm) holder = String(hm[1]).replace(/^[@\-–—]+/, '').trim();
    if(/手持|手中|手里/.test(hint) || holder) spot = 'hand';
    else if(/案面|桌面|台面|案上|桌上|供案/.test(hint)) spot = 'desk';
    else if(/地面|地上|落地/.test(hint)) spot = 'floor';
    const pos = pv3dPosHint(hint);
    // Resolve human-readable prop name from BOOT assets or preceding text
    let propName = code.replace(/^PRP-/, '');
    const _aList = (typeof BOOT !== 'undefined' && BOOT && BOOT.data && (BOOT.data.merged_assets || BOOT.data.assets)) || [];
    const _aHit = _aList.find(a => String(a.code || '').toUpperCase() === code.toUpperCase());
    if(_aHit && _aHit.name) propName = String(_aHit.name).replace(/^@+/, '').trim();
    out.push({ code, name: propName, spot, holder, pos });
  }
  return out;
}

function pv3dSceneryPlan(items){
  const plan = [];
  const num = (v, d)=> (typeof v === 'number' && !isNaN(v)) ? v : d;
  const _deskIt = (items || []).find(it=>it.kind === 'desk');
  const _deskH = (_deskIt && _deskIt.size && _deskIt.size.h) ? _deskIt.size.h : 0.80;
  (items || []).forEach(it=>{
    const c = Math.max(1, Math.min(12, it.count || 1));
    const p = it.pos || {};
    const sz = it.size || {};
    if(it.kind === 'desk'){
      plan.push({ kind: 'desk', label: it.label, x: num(p.x, 0), z: num(p.z, 0.35), w: num(sz.w, 1.15), h: num(sz.h, 0.80), d: num(sz.d, 0.80), y0: 0 });
    } else if(it.kind === 'column'){
      const cx = num(p.x, 0), cz = num(p.z, 0);
      for(let i = 0; i < c; i++){
        const left = (i % 2 === 0);
        const row = Math.floor(i / 2);
        const dz = (c <= 2) ? 0 : (row % 2 === 0 ? 1.3 : -1.3);
        plan.push({ kind: 'column', label: i === 0 ? it.label : '', x: cx + (left ? -2.65 : 2.65), z: cz + dz, w: num(sz.w, 0.28), h: num(sz.h, 3.3), d: num(sz.d, 0.28), y0: 0 });
      }
    } else if(it.kind === 'door'){
      const cx = num(p.x, 0), z = num(p.z, -2.86);
      const span = num(sz.w, 4.8), step = span / c;
      for(let i = 0; i < c; i++){
        plan.push({ kind: 'door', label: i === 0 ? it.label : '', x: cx - span / 2 + step * (i + 0.5), z: z, w: step * 0.86, h: num(sz.h, 2.55), d: num(sz.d, 0.07), y0: 0 });
      }
    } else if(it.kind === 'curtain'){
      const cx = num(p.x, 0), z = num(p.z, -1.2);
      [-1, 1].forEach(sd=>{
        plan.push({ kind: 'curtain', label: sd < 0 ? it.label : '', x: cx + sd * 3.05, z: z, w: num(sz.w, 0.06), h: num(sz.h, 2.6), d: num(sz.d, 1.8), y0: 0 });
      });
    } else if(it.kind === 'window'){
      plan.push({ kind: 'window', label: it.label, x: num(p.x, 0), z: num(p.z, -2.86), w: num(sz.w, 3.6), h: num(sz.h, 1.9), d: num(sz.d, 0.08), y0: 0.75 });
    } else if(it.kind === 'sofa'){
      const sx = num(p.x, 3.1), sz2 = num(p.z, 0.2);
      const alongWall = Math.abs(sx) > 2.5;
      plan.push({ kind: 'sofa', label: it.label, x: sx, z: sz2, w: num(sz.w, alongWall ? 0.80 : 1.90), h: num(sz.h, 0.85), d: num(sz.d, alongWall ? 1.90 : 0.80), y0: 0 });
    } else if(it.kind === 'wall'){
      if(p.group === 'sym' || c >= 2){
        [-1, 1].forEach(sd=>{
          plan.push({ kind: 'wall', label: sd < 0 ? it.label : '', x: sd * 3.75, z: num(p.z, 0), w: num(sz.w, 0.20), h: num(sz.h, 3.2), d: num(sz.d, 5.6), y0: 0 });
        });
      } else {
        plan.push({ kind: 'wall', label: it.label, x: num(p.x, 0), z: num(p.z, -2.86), w: num(sz.w, 4.0), h: num(sz.h, 3.2), d: num(sz.d, 0.20), y0: 0 });
      }
    } else if(it.kind === 'streetlamp'){
      const n = Math.min(4, Math.max(1, c));
      const bx = num(p.x, -2.5), bz = num(p.z, 1.4);
      for(let i = 0; i < n; i++){
        plan.push({ kind: 'streetlamp', label: i === 0 ? it.label : '', x: bx + i * 1.4, z: bz, w: num(sz.w, 0.20), h: num(sz.h, 3.0), d: num(sz.d, 0.20), y0: 0 });
      }
    } else if(it.kind === 'screen'){
      plan.push({ kind: 'screen', label: it.label, x: num(p.x, 2.85), z: num(p.z, -0.35), w: num(sz.w, 0.12), h: num(sz.h, 1.95), d: num(sz.d, 1.85), y0: 0.45 });
    } else if(it.kind === 'candle'){
      const n = Math.min(4, Math.max(1, c));
      const _dPos = (_deskIt && _deskIt.pos) || {};
      const bx = num(p.x, num(_dPos.x, 0)), bz = num(p.z, num(_dPos.z, 0.35));
      // ==== [V9.5.21] 地面/案上由坐标声明决定，不再无条件吸到案高 ====
      const _isFloor = /地面|地上|落地|地板/.test(it.meta || '');
      const _cy0 = _isFloor ? 0 : _deskH;
      for(let i = 0; i < n; i++){
        const off = (n === 1) ? 0 : (i % 2 === 0 ? -1 : 1) * (0.44 + 0.16 * Math.floor(i / 2));
        plan.push({ kind: 'candle', label: i === 0 ? it.label : '', x: bx + off, z: bz, w: num(sz.w, 0.09), h: num(sz.h, 0.36), d: num(sz.d, 0.09), y0: _cy0 });
      }
    } else if(it.kind === 'lantern'){
      const n = Math.min(6, Math.max(1, c));
      const bx = num(p.x, 0), bz = num(p.z, 0.4);
      for(let i = 0; i < n; i++){
        plan.push({ kind: 'lantern', label: i === 0 ? it.label : '', x: bx + (i - (n - 1) / 2) * 0.9, z: bz, w: num(sz.w, 0.26), h: num(sz.h, 0.30), d: num(sz.d, 0.26), y0: 2.50 });
      }
    } else if(it.kind === 'threshold'){
      plan.push({ kind: 'threshold', label: it.label, x: num(p.x, 0), z: num(p.z, 1.62), w: num(sz.w, 2.4), h: num(sz.h, 0.14), d: num(sz.d, 0.18), y0: 0 });
    } else if(it.kind === 'carriage'){
      plan.push({ kind: 'carriage', label: it.label, x: num(p.x, 2.0), z: num(p.z, 2.7), w: num(sz.w, 1.5), h: num(sz.h, 1.35), d: num(sz.d, 1.0), y0: 0.25 });
    } else {
      plan.push({ kind: 'anchor', label: it.label, x: num(p.x, -1.0), z: num(p.z, -2.2), w: num(sz.w, 0.5), h: num(sz.h, 0.6), d: num(sz.d, 0.5), y0: 0 });
    }
  });
  return plan;
}

function pv3dPropsPlan(props, scItems, chars){
  const plan = [];
  const list = props || [];
  const sc = pv3dSceneryPlan(scItems || []);
  const desk = sc.find(f=>f.kind === 'desk') || ((scItems || []).length ? null : { x: 0, z: 0.35, h: 0.80, w: 1.15, d: 0.80 });
  const n = list.length;
  const charList = chars || [];
  list.forEach((p, i)=>{
    const nm = String(p.name || '');
    let shape = 'box', w = 0.16, h = 0.12, d = 0.16;
    if(/玉|佩|坠|珠/.test(nm)){ shape = 'jade'; w = 0.18; h = 0.08; d = 0.14; }
    else if(/信|纸|书|卷|帖|诏|令/.test(nm)){ shape = 'letter'; w = 0.20; h = 0.03; d = 0.28; }
    const pos = p.pos || {};
    let x, y0, z;
    if(p.spot === 'hand' && p.holder){
      const ch = charList.find(c=> c.name === p.holder || String(c.name || '').indexOf(p.holder) >= 0);
      if(ch){
        x = ch.x + Math.sin(ch.rotY || 0) * 0.30;
        z = ch.z + Math.cos(ch.rotY || 0) * 0.30;
        y0 = +(1.05 * (ch.pScale || 1)).toFixed(2);
      }
    }
    if(y0 === undefined && p.spot === 'floor'){
      x = (typeof pos.x === 'number') ? pos.x : (-1.6 + 0.5 * i);
      z = (typeof pos.z === 'number') ? pos.z : 1.2;
      y0 = 0.02;
    }
    if(y0 === undefined){
      if(desk){
        x = (typeof pos.x === 'number') ? pos.x : (desk.x - 0.18 * (n - 1) + 0.36 * i);
        const _lim = Math.max(0.08, desk.w / 2 - 0.12);
        x = desk.x + Math.max(-_lim, Math.min(_lim, x - desk.x));
        z = (typeof pos.z === 'number')
          ? Math.min(desk.z + desk.d / 2 - 0.12, Math.max(desk.z - desk.d / 2 + 0.12, pos.z))
          : (desk.z + 0.02);
        y0 = desk.h;
      } else {
        x = (typeof pos.x === 'number') ? pos.x : (-1.6 + 0.5 * i);
        z = (typeof pos.z === 'number') ? pos.z : 1.2;
        y0 = 0.02;
      }
    }
    if(plan.some(q=>q.kind === 'prop' && Math.hypot(q.x - x, q.z - z) < 0.12)) x += 0.20;
    plan.push({ kind: 'prop', shape, code: p.code, label: nm, spot: p.spot || (y0 <= 0.05 ? 'floor' : 'desk'), x, y0, z, w, h, d });
  });
  return plan;
}

function pv3dBuildSceneryGroup(T, scItems, props, chars){
  const g = new T.Group();
  const plan = pv3dSceneryPlan(scItems);
  const pplan = pv3dPropsPlan(props, scItems, chars);
  const mk = (geo, color, x, y, z, opt)=>{
    const mat = new T.MeshStandardMaterial(Object.assign({ color: color, roughness: 0.85 }, opt || {}));
    const mesh = new T.Mesh(geo, mat);
    mesh.position.set(x, y, z);
    g.add(mesh);
    return mesh;
  };
  plan.forEach(it=>{
    const yc = (it.y0 || 0) + it.h / 2;
    if(it.kind === 'desk'){
      mk(new T.BoxGeometry(it.w, 0.09, it.d), 0x8a6a52, it.x, (it.y0 || 0) + it.h - 0.045, it.z);
      const legH = Math.max(0.05, it.h - 0.09);
      [[-1,-1],[1,-1],[-1,1],[1,1]].forEach(pair=>{
        mk(new T.BoxGeometry(0.09, legH, 0.09), 0x6e523f, it.x + pair[0] * (it.w / 2 - 0.08), legH / 2, it.z + pair[1] * (it.d / 2 - 0.08));
      });
    } else if(it.kind === 'column'){
      mk(new T.CylinderGeometry(it.w / 2, it.w / 2, it.h, 14), 0x9a4f3f, it.x, yc, it.z);
    } else if(it.kind === 'door'){
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0xb8a58a, it.x, yc, it.z);
    } else if(it.kind === 'curtain'){
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0xe8eef4, it.x, yc, it.z, { transparent: true, opacity: 0.42, roughness: 0.9 });
    } else if(it.kind === 'screen'){
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0x8f7a60, it.x, yc, it.z);
    } else if(it.kind === 'candle'){
      mk(new T.CylinderGeometry(it.w * 0.35, it.w * 0.5, it.h, 10), 0xc8a25a, it.x, yc, it.z);
      mk(new T.SphereGeometry(0.045, 10, 8), 0xffe9a8, it.x, (it.y0 || 0) + it.h + 0.04, it.z, { emissive: 0xffcc66, emissiveIntensity: 0.7 });
    } else if(it.kind === 'lantern'){
      mk(new T.SphereGeometry(it.w / 2, 14, 10), 0xdcb46b, it.x, yc, it.z, { transparent: true, opacity: 0.9 });
      mk(new T.CylinderGeometry(0.012, 0.012, 0.5, 6), 0x555555, it.x, yc + it.h / 2 + 0.25, it.z);
    } else if(it.kind === 'threshold'){
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0x6b7280, it.x, yc, it.z);
    } else if(it.kind === 'carriage'){
      mk(new T.BoxGeometry(it.w, it.h * 0.66, it.d), 0x5a4a3a, it.x, (it.y0 || 0) + it.h * 0.62, it.z);
      [-1, 1].forEach(sd=>{
        const wh = mk(new T.CylinderGeometry(0.28, 0.28, 0.09, 16), 0x3a3230, it.x, 0.28, it.z + sd * it.d / 2 * 0.9);
        wh.rotation.x = Math.PI / 2;
      });
    } else if(it.kind === 'window'){
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0x38bdf8, it.x, yc, it.z, { transparent: true, opacity: 0.32, roughness: 0.2 });
    } else if(it.kind === 'sofa'){
      mk(new T.BoxGeometry(it.w, it.h * 0.48, it.d), 0x475569, it.x, (it.y0 || 0) + it.h * 0.24, it.z);
      mk(new T.BoxGeometry(it.w * 0.30, it.h, it.d), 0x334155, it.x + (it.x > 0 ? it.w * 0.35 : -it.w * 0.35), yc, it.z);
    } else if(it.kind === 'wall'){
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0x4b5563, it.x, yc, it.z, { roughness: 0.95 });
    } else if(it.kind === 'streetlamp'){
      mk(new T.CylinderGeometry(0.05, 0.07, it.h, 10), 0x334155, it.x, yc, it.z);
      mk(new T.SphereGeometry(0.14, 12, 10), 0xfde68a, it.x, (it.y0 || 0) + it.h, it.z, { emissive: 0xfbbf24, emissiveIntensity: 0.8 });
    } else {
      mk(new T.BoxGeometry(it.w, it.h, it.d), 0x94a3b8, it.x, yc, it.z);
    }
  });
  pplan.forEach(p=>{
    const yc = p.y0 + p.h / 2;
    if(p.shape === 'jade'){
      const m = mk(new T.SphereGeometry(p.w / 2, 16, 12), 0x9fd6cf, p.x, yc, p.z, { roughness: 0.35, metalness: 0.05 });
      m.scale.set(1, 0.42, 0.8);
    } else if(p.shape === 'letter'){
      mk(new T.BoxGeometry(p.w, p.h, p.d), 0xf4f1e6, p.x, yc, p.z);
      mk(new T.SphereGeometry(0.035, 10, 8), 0xc98fb4, p.x, yc + 0.02, p.z + p.d * 0.32);
    } else {
      mk(new T.BoxGeometry(p.w, p.h, p.d), 0xd7dce3, p.x, yc, p.z);
    }
  });
  return g;
}

function pv3dRebuildScenery(){
  if(!PV3D.scene || !window.THREE) return;
  const T = window.THREE;
  if(PV3D.sceneryRoot){ try{ PV3D.scene.remove(PV3D.sceneryRoot); }catch(e){} PV3D.sceneryRoot = null; }
  PV3D.scenerySegGroups = {};
  const scMap = PV3D.sceneryBySeg || {};
  const prMap = PV3D.propsBySeg || {};
  const segNos = Array.from(new Set(Object.keys(scMap).concat(Object.keys(prMap))));
  segNos.forEach(sn=>{
    const grp = pv3dBuildSceneryGroup(T, scMap[sn] || [], prMap[sn] || [], (PV3D.charsBySeg || {})[sn] || []);
    grp.visible = false;
    PV3D.scene.add(grp);
    PV3D.scenerySegGroups[sn] = grp;
  });
}

// ==== [V9.5.21-r3] 同场景跨段空间自动连续 ====
// 同一场景（相同 @SCN 资产码 / 相同【场景资产】描述）的后续段，自动继承该场景首段的
// 「固定可见锚 / 机位侧 / 【站位声明】」，从声明源头保证人物站位、布景、180°机位侧连续，
// 不再出现「换段人物跳位、整屋布景突变」；仅归一化空间三类声明，镜行/台词/景别/运镜仍各段独立。
// PV3D.spaceLock=false 时关闭（允许有意换景/换机位），并在右侧检查面板标黄提示对齐情况。
function pv3dSceneKey(raw){
  const s = String(raw || '');
  const scn = s.match(/@?(SCN[-_0-9A-Za-z]+)/i);
  if(scn) return 'SCN:' + scn[1].toUpperCase().replace(/_/g, '-');
  // 通过后端 fig_alias 将 @图N 解析为 SCN-XXX
  const aliasMap = (typeof BOOT !== 'undefined' && BOOT && BOOT.fig_alias) ? BOOT.fig_alias : {};
  const figs = s.match(/图\s*\d+[A-Za-z]?/g) || [];
  for(let i = 0; i < figs.length; i++){
    const f = figs[i].replace(/\s+/g, '').toUpperCase();
    const mapped = String(aliasMap[f] || '').toUpperCase();
    if(mapped.startsWith('SCN-')) return 'SCN:' + mapped;
  }
  const scAsset = s.match(/【(?:场景资产|场景|环境)】[：:]?\s*([^\n【]+)/);
  if(scAsset){
    const t = scAsset[1].replace(/@[A-Z]+[-_0-9A-Za-z]+/g, '').replace(/[\s（）()·,，。]/g, '');
    if(t) return 'NAME:' + t;
  }
  return '__UNSPECIFIED__';
}
function pv3dSpaceSig(raw){
  const s = String(raw || '');
  const anchor = (s.match(/固定可见锚\s*[=＝:：]\s*([^\n【|｜]*(?:[；;][^\n【|｜]*)*)/) || [,''])[1].replace(/\s+/g, '');
  const side = (s.match(/机位侧\s*[=＝:：]\s*([^\n|｜]+)/) || [,''])[1].trim();
  const zw = (s.match(/【站位(?:声明)?】[：:]?([^【]*?)(?=\n\s*\n|\n【|$)/) || [,''])[1]
    .split(/\r?\n/).map(x=>x.trim()).filter(Boolean).join('|');
  return { anchor, side, zw };
}
// 站位「位置语义指纹」：横向(左/中/右) × 纵深(前/中/后) × 姿态(站/坐/蹲/跪/躺)
// 与下方 pushChar 的坐标口径一致；用于判断某人物在跨段时是否「有意走动」。
function pv3dZwPosKey(info){
  // [V9.5.25-fix] 先剥离朝向词与「接上段」标记，避免「面向右」里的「右」被误判成横向站位而触发假走动
  const s = String(info || '')
    .replace(/(?:面向|朝|向|头朝|身朝|眼神朝|目光朝|直视)[左右前后中]|背对镜头|背身|面向镜头/g, '')
    .replace(/接上段|承接上段|延续上段|同上/g, '');
  const zw = s.match(/画面\s*(左|中|右)?\s*(前|中|后)?/);
  let h = (zw && zw[1]) || '';
  let d = (zw && zw[2]) || '';
  if(!h){
    if(/左/.test(s) && !/右/.test(s)) h = '左';
    else if(/右/.test(s) && !/左/.test(s)) h = '右';
    else if(/中央|正中|居中|后中|前中|堂中|巷中|场中|房中|室中/.test(s)) h = '中';
  }
  const depthWord = /前景|供案前|案前|桌前|画面前|左前|右前|前侧|前方|后景|背景|供案后|案后|桌后|后中|左后|右后|后侧|后方|廊柱下|屏风/.test(s);
  // 纯「接上段」且横向/纵深都无明确方位词 → 返回空串表示继承上段站位，不判为有意走动
  if(!h && !depthWord) return '';
  if(!d){
    if(/前景|供案前|案前|桌前|画面前|左前|右前|前侧|前方/.test(s)) d = '前';
    else if(/后景|背景|供案后|案后|桌后|后中|左后|右后|后侧|后方/.test(s)) d = '后';
    else d = '中';
  }
  let pose = '站';
  if(/坐姿|端坐|坐着|落座|坐在|坐于/.test(s)) pose = '坐';
  else if(/蹲姿|蹲着|蹲下|半蹲/.test(s)) pose = '蹲';
  else if(/跪姿|跪着|跪下|跪地/.test(s)) pose = '跪';
  else if(/躺姿|躺着|卧倒|平躺|伏地/.test(s)) pose = '躺';
  return h + '|' + d + '|' + pose;
}
// 从【站位声明】块拆出人物行 {name, line, posKey}（兼容单行多角；分隔与「人物站位：」前缀）
function pv3dParseZwEntries(raw){
  const m = String(raw || '').match(/【站位(?:声明)?】[：:]?([^【]*?)(?=\n\s*\n|\n【|$)/);
  if(!m) return [];
  const out = [];
  m[1].split(/\r?\n/).forEach(ln=>{
    let t = ln.trim();
    if(!t) return;
    // 剥离同行尾部的机位侧/固定可见锚，保留前半段人物站位
    t = t.replace(/[。.]?\s*(?:机位侧|固定可见锚|场景锚点|道具挂点|跨段空间交接卡)\s*[=＝:：][\s\S]*$/, '').trim();
    t = t.replace(/^[-*•]?\s*(?:人物站位|角色站位|站位)\s*[：:]/, '').trim();
    if(!t || /^(?:固定可见锚|场景锚点|道具挂点|跨段空间交接卡|布景|道具)/.test(t)) return;
    t.split(/[；;]+/).forEach(segPart=>{
      const p = segPart.trim();
      if(!p) return;
      let cm = p.match(/^[-*•]?\s*@?([^\s（(，,；;：:]{1,12})\s*[（(]([^）)]*)[）)]/);
      if(!cm) cm = p.match(/^[-*•]?\s*@?([^\s（(，,；;：:]{1,8}?)\s*(?:立于|站在|位于|坐于|坐在|处于|靠在|在)(.+)$/);
      if(!cm) return;
      const name = cm[1].replace(/^@/, '').trim();
      const info = cm[2] || '';
      const exit = /离场|退场|下场|离开|退下/.test(info);
      out.push({ name, line: p, posKey: pv3dZwPosKey(info), exit });
    });
  });
  return out;
}
// 站位增量合并：以「上一段」有效站位为底逐人累计（而非每段相对首段重算）
//  - 未提及的人物 → 继承上一段位置（走动后的位置得以跨段保持）
//  - 显式改位置 → 走动生效；新增人物 → 进场；显式（离场/退场） → 移除
function pv3dMergeZwDeclaration(prevEntries, curEntries, segRaw){
  if(!prevEntries.length) return { text: null, moved: [], joined: [], exited: [], entries: curEntries.filter(e=>!e.exit) };
  const byName = new Map();
  const order = [];
  prevEntries.forEach(e=>{ byName.set(e.name, e); order.push(e.name); });
  const moved = [], joined = [], exited = [];
  curEntries.forEach(e=>{
    if(e.exit){
      if(byName.has(e.name)){
        byName.delete(e.name);
        const oi = order.indexOf(e.name); if(oi >= 0) order.splice(oi, 1);
        exited.push(e.name);
      }
      return;
    }
    if(!byName.has(e.name)){
      byName.set(e.name, e);
      order.push(e.name);
      joined.push(e.name);
    } else {
      const b = byName.get(e.name);
      // [V9.5.25-fix] 纯「接上段」继承（posKey 为空）：位置继续沿用上段，仅把本段显式朝向词合并进继承行
      if(e.posKey === ''){
        const faceG = /(?:面向|朝|向|头朝|身朝|眼神朝|目光朝|直视)[左右前后中]|背对镜头|背身|面向镜头/g;
        const faceOne = /(?:面向|朝|向|头朝|身朝|眼神朝|目光朝|直视)[左右前后中]|背对镜头|背身|面向镜头/;
        const mFace = String(e.line || '').match(faceG);
        let keepLine = b.line;
        if(mFace && mFace.length){
          const newFace = mFace[mFace.length - 1];
          if(faceOne.test(keepLine)) keepLine = keepLine.replace(faceOne, newFace);
          else keepLine = keepLine.replace(/([）)])\s*$/, '，' + newFace + '$1');
        }
        byName.set(e.name, Object.assign({}, b, { line: keepLine }));
      } else if(e.posKey !== b.posKey){
        byName.set(e.name, e);
        moved.push({ name: e.name, from: b.posKey, to: e.posKey });
      }
    }
  });
  const entries = order.map(n => byName.get(n));
  const lines = entries.map(e => e.line);
  const headMatch = String(segRaw).match(/【站位(?:声明)?】[：:]?[^\n]*\n?/);
  const text = (headMatch ? headMatch[0] : '【站位声明】：\n') + lines.join('\n');
  return { text, moved, joined, exited, entries };
}
function pv3dNormalizeCrossSegSpace(targetSegs){
  const bases = {}, stateByScene = {}, notices = [];
  const out = targetSegs.map((seg, sIdx)=>{
    const segNo = (seg.no !== undefined && seg.no !== null) ? Number(seg.no) : (seg.idx || (sIdx + 1));
    const raw = seg.raw || seg.body || seg.text || '';
    const baseSk = pv3dSceneKey(raw);
    const epKey = (typeof parseSegHierarchy === 'function') ? String((parseSegHierarchy(seg) || {}).ep || '') : '';
    const hasContinue = /接上段|承接上段|延续上段/.test(raw);
    // 跨集或未标注场景（且非显式接上段）不跨段合并，防止把上一集/别场人物强行灌入当前段
    const sk = (baseSk === '__UNSPECIFIED__' && !hasContinue)
      ? ('__SEG_' + segNo + '__')
      : (epKey ? (epKey + '|' + baseSk) : baseSk);
    const sig = pv3dSpaceSig(raw);
    const curEntries = pv3dParseZwEntries(raw);
    if(!PV3D.spaceLock || !bases[sk]){
      bases[sk] = { segNo, raw, sig };
      stateByScene[sk] = curEntries.filter(e => !e.exit);
      return { seg, segNo, raw, inherited: false, diff: [], moved: [], joined: [], exited: [], baseSegNo: segNo, sceneKey: sk };
    }
    const base = bases[sk];
    const diff = [];
    if(sig.anchor !== base.sig.anchor) diff.push('布景锚点');
    if(sig.side !== base.sig.side) diff.push('机位侧');
    // ==== [V9.5.21-r6] 同集同场景站位增量合并（过滤本段完全未出场的上段离场人物）====
    const rawPrev = stateByScene[sk] || [];
    const hasCoreBlock = /【核心人物】/.test(raw);
    const prevEntries = rawPrev.filter(e => !hasCoreBlock || raw.includes(e.name));
    const merge = pv3dMergeZwDeclaration(prevEntries, curEntries, raw);
    const hasZwChange = merge.moved.length || merge.joined.length || merge.exited.length
      || (curEntries.length < prevEntries.length) || curEntries.some(e => e.exit);
    if(!diff.length && !hasZwChange){
      stateByScene[sk] = curEntries.length ? merge.entries : prevEntries;
      return { seg, segNo, raw, inherited: false, diff: [], moved: [], joined: [], exited: [], baseSegNo: base.segNo, sceneKey: sk };
    }
    let nr = String(raw);
    const repLine = (re, val)=>{
      if(!val) return;
      if(re.test(nr)) nr = nr.replace(re, val);
      else if(/【时间轴分镜】/.test(nr)) nr = nr.replace(/(【时间轴分镜】)/, val + '\n$1');
      else nr += '\n' + val;
    };
    const bAnchorM = String(base.raw).match(/(固定可见锚\s*[=＝:：][^\n|｜]*)/);
    const bSideM = String(base.raw).match(/(机位侧\s*[=＝:：][^\n|｜]*)/);
    const bAnchor = bAnchorM ? bAnchorM[1].trim() : null;
    const bSide = bSideM ? bSideM[1].trim() : null;
    if(bAnchor){
      if(/固定可见锚\s*[=＝:：][^\n|｜]*/.test(nr)) nr = nr.replace(/固定可见锚\s*[=＝:：][^\n|｜]*/, bAnchor);
      else repLine(/^__NEVER__$/, bAnchor);
    }
    if(bSide){
      if(/机位侧\s*[=＝:：][^\n|｜]*/.test(nr)) nr = nr.replace(/机位侧\s*[=＝:：][^\n|｜]*/, bSide);
      else repLine(/^__NEVER__$/, bSide);
    }
    if(merge.text){
      const zwRe = /【站位(?:声明)?】[：:]?[^【]*?(?=\n\s*\n|\n【|$)/;
      if(zwRe.test(nr)) nr = nr.replace(zwRe, merge.text);
      else if(/【时间轴分镜】/.test(nr)) nr = nr.replace(/(【时间轴分镜】)/, merge.text + '\n\n$1');
      else nr += '\n' + merge.text;
    }
    stateByScene[sk] = merge.entries;
    if(diff.length || merge.moved.length || merge.joined.length || merge.exited.length)
      notices.push({ segNo, baseSegNo: base.segNo, diff, moved: merge.moved, joined: merge.joined, exited: merge.exited, sceneKey: sk });
    return { seg, segNo, raw: nr, inherited: true, diff, moved: merge.moved, joined: merge.joined, exited: merge.exited, baseSegNo: base.segNo, sceneKey: sk };
  });
  PV3D.spaceNotices = notices;
  PV3D.spaceBaseByScene = Object.fromEntries(Object.entries(bases).map(([k, v])=>[k, v.segNo]));
  return out;
}


// ==== [V9.5.21] 多人动态走动 + 绕家具避障 + 逐镜姿态变化 + 跨段末态继承 ====
function pv3dEvalActorAt(c, p){
  if(!c) return { x: 0, z: 0, y: 0, rotY: 0, pScale: 1, moving: false };
  const t = Math.max(0, Math.min(1, p || 0));
  const st = t * t * (3 - 2 * t); // smoothstep
  let x = c.x, z = c.z, rotY = c.rotY || 0, pScale = c.pScale || 1, moving = false, yBob = 0;
  if(c.moveEnd){
    const ex = c.moveEnd.x, ez = c.moveEnd.z;
    const totalD = Math.hypot(ex - c.x, ez - c.z);
    if(totalD > 0.08){
      moving = true;
      let dx = ex - c.x, dz = ez - c.z;
      const wps = [{ x: c.x, z: c.z }];
      if(Array.isArray(c.movePath) && c.movePath.length) c.movePath.forEach(pt => wps.push(pt));
      else if(c.moveMid) wps.push(c.moveMid);
      wps.push({ x: ex, z: ez });
      const segLens = [];
      let sumL = 0;
      for(let wi = 0; wi < wps.length - 1; wi++){
        const l = Math.hypot(wps[wi+1].x - wps[wi].x, wps[wi+1].z - wps[wi].z);
        segLens.push(l); sumL += l;
      }
      let targetL = st * Math.max(0.001, sumL);
      for(let wi = 0; wi < segLens.length; wi++){
        if(targetL <= segLens[wi] || wi === segLens.length - 1){
          const u = segLens[wi] > 0.001 ? Math.max(0, Math.min(1, targetL / segLens[wi])) : 1;
          x = wps[wi].x + (wps[wi+1].x - wps[wi].x) * u;
          z = wps[wi].z + (wps[wi+1].z - wps[wi].z) * u;
          dx = wps[wi+1].x - wps[wi].x; dz = wps[wi+1].z - wps[wi].z;
          break;
        }
        targetL -= segLens[wi];
      }
      const moveAngle = Math.atan2(dx, dz);
      const endRot = (c.rotEnd !== undefined && c.rotEnd !== null) ? c.rotEnd : moveAngle;
      if(t < 0.82) rotY = moveAngle;
      else {
        let diff = endRot - moveAngle;
        while(diff > Math.PI) diff -= Math.PI * 2;
        while(diff < -Math.PI) diff += Math.PI * 2;
        rotY = moveAngle + diff * ((t - 0.82) / 0.18);
      }
      // Natural subtle walk bobbing (stops cleanly at endpoints)
      const steps = Math.max(2, Math.round(totalD * 2.2));
      const env = Math.sin(Math.PI * t);
      yBob = Math.abs(Math.sin(t * steps * Math.PI)) * 0.045 * env;
    }
  }
  if(!moving && c.rotEnd !== undefined && c.rotEnd !== null && Math.abs(c.rotEnd - rotY) > 0.01){
    let diff = c.rotEnd - rotY;
    while(diff > Math.PI) diff -= Math.PI * 2;
    while(diff < -Math.PI) diff += Math.PI * 2;
    rotY = rotY + diff * st;
  }
  if(c.pScaleEnd !== undefined && c.pScaleEnd !== null){
    pScale = (c.pScale || 1) + (c.pScaleEnd - (c.pScale || 1)) * st;
  }
  return { x, z, y: yBob, rotY, pScale, moving };
}

function pv3dResolveMotionTarget(clause, selfChar, allChars, solidBoxes){
  const clean = String(clause || '');
  const clampX = v => Math.max(-3.35, Math.min(3.35, v));
  const clampZ = v => Math.max(-2.35, Math.min(2.35, v));
  const desk = (solidBoxes || []).find(f => f.kind === 'desk');
  let tx = null, tz = null, targetChar = null;

  // 1) Approach another character: 逼近@某人 / 停在@某人面前 / 走向@某人 / 走到@某人身旁
  const appM = clean.match(/(?:逼近|停在|走向|走到|走至|扑向|冲向|来到)\s*@?([^\s（(，,；;。]{1,8})(?:面前|身前|身旁|身边|跟前)?/);
  if(appM){
    const tName = appM[1].replace(/^@/, '').trim();
    targetChar = allChars.find(o => o !== selfChar && (o.name === tName || (o.code && o.code === tName.toUpperCase())));
  }

  // 2) Explicit spatial phrase in motion target (after motion verb)
  const verbSplit = clean.split(/(?:大步走向|快步走向|缓缓走向|绕过[^，,；;]{1,8}走向|走向|走到|走至|迈向|移至|退至|退到|退回|退向|逼退至|退往|来到|回到|冲向|扑向)/);
  const tail = verbSplit.length > 1 ? verbSplit.slice(1).join(' ') : clean;

  if(verbSplit.length > 1){
    const hHalf = tail.match(/(?:画面\s*)?(中左|左中|中右|右中)/);
    const hDir = tail.match(/画面\s*(左|中|右)?\s*(前|中|后)?/);
    const hc = hHalf ? hHalf[1] : ((hDir && hDir[1]) || '');
    if(hc === '中左' || hc === '左中') tx = -0.68;
    else if(hc === '中右' || hc === '右中') tx = 0.68;
    else if(hc === '左' || /左前|左后|左侧|左边/.test(tail)) tx = -1.32;
    else if(hc === '右' || /右前|右后|右侧|右边/.test(tail)) tx = 1.32;
    else if(hc === '中' || /中前|中后|正中|中央|堂中/.test(tail)) tx = 0.0;

    let dKey = (hDir && hDir[2]) || '';
    if(!dKey){
      if(/左前|右前|中前|前景|桌前|案前|供案前/.test(tail)) dKey = '前';
      else if(/左后|右后|中后|后景|桌后|案后|窗边|门边|墙边/.test(tail)) dKey = '后';
      else if(/左中|右中|正中|中央/.test(tail)) dKey = '中';
    }
    if(dKey === '前') tz = 0.95;
    else if(dKey === '后') tz = -0.95;
    else if(dKey === '中') tz = 0.35;

    if(desk && /桌前|案前|供案前/.test(tail)){
      tz = clampZ(desk.z + (desk.d || 0.8) / 2 + 0.42);
      if(tx === null) tx = desk.x;
    } else if(desk && /桌后|案后|供案后/.test(tail)){
      tz = clampZ(desk.z - (desk.d || 0.8) / 2 - 0.42);
      if(tx === null) tx = desk.x;
    }
    // Directional step fallback (上前 / 退后 / 退步)
    if(tx === null && tz === null && !targetChar){
      if(/退后|后退|退步|退开/.test(clean)){
        tx = selfChar.x - Math.sin(selfChar.rotY || 0) * 0.85;
        tz = selfChar.z - Math.cos(selfChar.rotY || 0) * 0.85;
      } else if(/上前|迈步|走近|跨前|冲上前/.test(clean)){
        tx = selfChar.x + Math.sin(selfChar.rotY || 0) * 0.85;
        tz = selfChar.z + Math.cos(selfChar.rotY || 0) * 0.85;
      }
    }
  }

  if(targetChar && (tx === null || tz === null)){
    const vx = selfChar.x - targetChar.x, vz = selfChar.z - targetChar.z;
    const len = Math.hypot(vx, vz) || 1;
    tx = targetChar.x + (vx / len) * 0.88;
    tz = targetChar.z + (vz / len) * 0.88;
  }
  if(tx === null && tz === null) return null;
  if(tx === null) tx = selfChar.x;
  if(tz === null) tz = selfChar.z;
  tx = clampX(tx); tz = clampZ(tz);

  // Avoid landing inside solid furniture
  const hitSolid = (x, z) => (solidBoxes || []).find(tb => Math.abs(x - tb.x) < (tb.w || 1.15)/2 + 0.24 && Math.abs(z - tb.z) < (tb.d || 0.8)/2 + 0.24);
  const ht = hitSolid(tx, tz);
  if(ht){
    const zF = clampZ(ht.z + (ht.d || 0.8)/2 + 0.36);
    const zB = clampZ(ht.z - (ht.d || 0.8)/2 - 0.36);
    tz = Math.abs(tz - zF) <= Math.abs(tz - zB) ? zF : zB;
  }
  // Avoid overlapping other characters' current/end positions
  for(let tries = 0; tries < 6; tries++){
    const clash = allChars.find(o => o !== selfChar && Math.hypot((o.x - tx), (o.z - tz)) < 0.68);
    if(!clash) break;
    const ang = Math.atan2(tz - clash.z, tx - clash.x) || (tries * 1.1);
    tx = clampX(clash.x + Math.cos(ang) * 0.78);
    tz = clampZ(clash.z + Math.sin(ang) * 0.78);
    const ht2 = hitSolid(tx, tz);
    if(ht2) tz = clampZ(ht2.z + (tz >= ht2.z ? 1 : -1) * ((ht2.d || 0.8)/2 + 0.36));
  }

  // Compute obstacle-avoidance 2-corner perimeter path if straight segment crosses any solid furniture
  let movePath = [];
  for(const tb of (solidBoxes || [])){
    const hw = (tb.w || 1.15)/2 + 0.28, hd = (tb.d || 0.8)/2 + 0.28;
    let crosses = false;
    for(let k = 1; k <= 12; k++){
      const sx = selfChar.x + (tx - selfChar.x) * (k / 13);
      const sz = selfChar.z + (tz - selfChar.z) * (k / 13);
      if(Math.abs(sx - tb.x) < hw && Math.abs(sz - tb.z) < hd){ crosses = true; break; }
    }
    if(crosses){
      const leftX = clampX(tb.x - (tb.w || 1.15)/2 - 0.42);
      const rightX = clampX(tb.x + (tb.w || 1.15)/2 + 0.42);
      const backZ = clampZ(tb.z - (tb.d || 0.8)/2 - 0.36);
      const frontZ = clampZ(tb.z + (tb.d || 0.8)/2 + 0.36);
      const dL = Math.hypot(selfChar.x - leftX, selfChar.z - tb.z) + Math.hypot(tx - leftX, tz - tb.z);
      const dR = Math.hypot(selfChar.x - rightX, selfChar.z - tb.z) + Math.hypot(tx - rightX, tz - tb.z);
      const sideX = Math.round((dL <= dR ? leftX : rightX) * 100)/100;
      const z1 = Math.round((selfChar.z < tb.z ? backZ : frontZ) * 100)/100;
      const z2 = Math.round((tz < tb.z ? backZ : frontZ) * 100)/100;
      movePath.push({ x: sideX, z: z1 });
      if(Math.abs(z2 - z1) > 0.15) movePath.push({ x: sideX, z: z2 });
      break;
    }
  }
  return { x: Math.round(tx * 100)/100, z: Math.round(tz * 100)/100, movePath, moveMid: movePath[0] || null, targetChar };
}

function pv3dParseSegments(){
  const allSegs = (BOOT && BOOT.data && BOOT.data.segments) || [];
  const segs = (typeof FEED_EP !== 'undefined' && FEED_EP && FEED_EP !== 'all')
    ? allSegs.filter(s => { try { return parseSegHierarchy(s).ep === FEED_EP; } catch(e) { return true; } })
    : allSegs;
  const targetSegs = segs.length ? segs : allSegs;
  const effSegs = pv3dNormalizeCrossSegSpace(targetSegs);
  const shots = [];
  const segList = [];
  let cursor = 0;
  PV3D.sceneryBySeg = {}; PV3D.propsBySeg = {}; PV3D.charsBySeg = {}; PV3D.sideBySeg = {};
  let prevSegEndByKey = {};

  effSegs.forEach((eff, sIdx)=>{
    const seg = eff.seg;
    const segNo = eff.segNo;
    const raw = eff.raw;
    const segTitle = seg.name || seg.title || ('段' + segNo);
    // ==== [V9.5.21] 机位侧声明（D锁①换机位硬切的空间依据）====
    const _sideM = String(raw).match(/机位侧\s*[=＝:：]\s*([^|｜\n]+)/);
    PV3D.sideBySeg[segNo] = _sideM ? _sideM[1].trim() : '';
    segList.push({ segNo, title: '段' + segNo, start: cursor });

    // Parse scenery FIRST so layoutChars uses REAL desk/sofa coordinates & sizes
    const segScenery = pv3dParseScenery(raw);
    const segScPlan = pv3dSceneryPlan(segScenery);
    PV3D.sceneryBySeg[segNo] = segScenery;

    // Parse blocking declaration: supports both 【站位声明】 and 【站位】, stripping 场景锚点/道具挂点/固定可见锚 lines
    const zwMatch = raw.match(/【站位(?:声明)?】[：:]?([^【]*?)(?=\n\s*\n|\n【|$)/);
    const zwRaw = zwMatch ? zwMatch[1].trim() : '';
    const zwText = zwRaw
      .split(/\r?\n/)
      .filter(ln => !/^\s*(?:[-*•]\s*)?(?:场景锚点|道具挂点|固定可见锚|跨段空间交接卡|布景|道具)\s*[=＝:：]/.test(ln))
      .map(ln => ln.replace(/^\s*(?:[-*•]\s*)?(?:人物站位|角色站位|人员站位|站位)\s*[：:]\s*/, ''))
      .join('\n')
      .trim();
    const chars = [];
    const seenNames = new Set();
    // ==== [V9.5.21] 站位坐标：横向(画面左/中/右) × 纵深(前/中/后) —— 不再全挤 z=0.35 一条线 ====
    const ZW_DEPTH = { '前': 0.95, '中': 0.35, '后': -0.85 };
    // 主角名单：CHR 资产角色名 + 站位里带 @CHR-xx 标记（供机位构图取主角对，群演不抢极值）
    // ==== [V9.5.21-r2] 兼容 Skill 编译器 M1 产出：@名（参考图N）与接线单「角色·名」====
    const leadNames = new Set();
    ((BOOT && BOOT.data && (BOOT.data.merged_assets || BOOT.data.assets)) || []).forEach(a=>{
      const cd = String(a.code || '');
      const nm = String(a.name || '');
      if(/^CHR/i.test(cd) && nm) leadNames.add(nm.replace(/^@+/, '').trim());
      if(/^角色[·•\s]/.test(nm)) leadNames.add(nm.replace(/^角色[·•\s]+/, '').replace(/^@+/, '').trim());
    });
    // 从本段【核心人物】栏抽取带「参考图N」/资产码的角色名（与 Skill C17i 判据同一口径）
    const _coreM = String(raw).match(/【核心人物】[：:]?([^\n【]*)/);
    if(_coreM){
      _coreM[1].split(/[；;｜|]/).forEach(_ck=>{
        if(!/参考图\s*\d|@CHR|@GRP/.test(_ck)) return;
        const _nm = _ck.match(/@(?!CHR|SCN|PRP|GRP|ITM)([^\s@（(，,；;）]+)/);
        if(_nm) leadNames.add(_nm[1].trim());
      });
    }
    const pushChar = (name, info)=>{
      const cleanName = (name || '').replace(/^@/, '').replace(/^(?:人物站位|角色站位|站位)[：:]/, '').trim();
      const infoRaw = String(info || '');
      if(!cleanName || seenNames.has(cleanName)) return;
      // Reject scenery anchors, props, or stray 1-char posture verbs
      if(/固定可见锚|场景锚点|道具挂点|[=＝:：]/.test(cleanName)) return;
      if(/@PRP-|挂点\s*[：:=]/.test(infoRaw)) return;
      if(/^(?:站|端|坐|蹲|跪|躺|立|面向|背对)$/.test(cleanName)) return;
      seenNames.add(cleanName);
      // [V9.5.25-fix] 「从X入画/推门，最终停在Y」类动态站位：以最终落点 Y 为准，入场起点仅表动线不代表落位
      let posSrc = infoRaw;
      const _finalM = infoRaw.match(/(?:最终停在|最终落位|最终定格|停在|落于|落位|定格在)\s*(.+)$/);
      if(_finalM) posSrc = _finalM[1];
      // 归一化「画面中偏左/画面中偏右/画面偏左」等复合方位到 5 档口径
      posSrc = posSrc.replace(/画面\s*中\s*偏\s*左/g, '画面中左')
                     .replace(/画面\s*中\s*偏\s*右/g, '画面中右')
                     .replace(/画面\s*偏\s*左/g, '画面左')
                     .replace(/画面\s*偏\s*右/g, '画面右');
      const posInfo = posSrc.replace(/(?:面向|朝|向|头朝|身朝|眼神朝|目光朝)[左右前后中]|(?:左|右)(?:手|臂|肩|侧脸|眼)/g, '');
      // 1) 横向：「画面中左/画面中右/画面左/中/右」5档精确坐标（修复画面中右误判为正中）
      const zwHalf = posInfo.match(/画面\s*(中左|左中|中右|右中)/);
      const zwDir = posInfo.match(/画面\s*(左|中|右)?\s*(前|中|后)?/);
      let x = null;
      const hChar = zwHalf ? zwHalf[1] : ((zwDir && zwDir[1]) || '');
      if(hChar === '中左' || hChar === '左中') x = -0.68;
      else if(hChar === '中右' || hChar === '右中') x = 0.68;
      else if(hChar === '左') x = -1.32;
      else if(hChar === '右') x = 1.32;
      else if(hChar === '中') x = 0.0;
      if(x === null){
        if(/左侧|偏左|左前|左后|在左|居左|左位/.test(posInfo)) x = -1.25;
        else if(/右侧|偏右|右前|右后|在右|居右|右位/.test(posInfo)) x = 1.25;
        else if(/中央|正中|居中|后中|前中|堂中|巷中|场中|房中|室中/.test(posInfo)) x = 0.0;
        else if(/左/.test(posInfo) && !/右/.test(posInfo)) x = -1.25;
        else if(/右/.test(posInfo) && !/左/.test(posInfo)) x = 1.25;
        else x = (chars.length % 2 === 0) ? (-0.9 - Math.floor(chars.length / 2) * 0.65) : (0.9 + Math.floor(chars.length / 2) * 0.65);
      }
      // 2) 纵深：先取「画面X前/后」的尾字；否则只认明确方位词组（不用单字 前/后，防「上前/往后拖」误伤）
      let depth = (zwDir && zwDir[2]) || '';
      if(!depth){
        if(/前景|供案前|案前|桌前|画面前|左前|右前|前侧|堂中|前方/.test(posInfo)) depth = '前';
        else if(/后景|背景|供案后|案后|桌后|主位后|后中|左后|右后|后侧|后方|殿门内|门槛内|廊柱下|屏风/.test(posInfo)) depth = '后';
      }
      const _realDesk = (segScPlan || []).find(f => f.kind === 'desk');
      let z = (depth && ZW_DEPTH[depth] !== undefined) ? ZW_DEPTH[depth] : 0.35;
      if(_realDesk && /供案前|案前|桌前/.test(posInfo)){
        z = Math.min(2.45, _realDesk.z + (_realDesk.d || 0.8) / 2 + 0.38);
        if(!hChar && !/左|右/.test(posInfo)) x = _realDesk.x;
      } else if(_realDesk && /供案后|案后|桌后/.test(posInfo)){
        z = Math.max(-2.45, _realDesk.z - (_realDesk.d || 0.8) / 2 - 0.38);
        if(!hChar && !/左|右/.test(posInfo)) x = _realDesk.x;
      }
      // 3) 朝向（兼容左右前后 + 东西南北）
      let rotY = x < 0 ? 1.45 : (x > 0 ? -1.45 : 0);
      if(/面向右|朝右|向右|面向东|朝东/.test(infoRaw)) rotY = 1.45;
      else if(/面向左|朝左|向左|面向西|朝西/.test(infoRaw)) rotY = -1.45;
      else if(/朝中|向中|朝内/.test(infoRaw)) rotY = x < 0 ? 1.45 : (x > 0 ? -1.45 : 0);
      else if(/面向前|朝前|面向南|朝南|正对镜头|面向镜头/.test(infoRaw)) rotY = 0;
      else if(/背对镜头|背身|面向北|朝北|面向后|朝后/.test(infoRaw)) rotY = Math.PI;
      const isLead = leadNames.has(cleanName) || /@?CHR[-_ ]?\d+/i.test(infoRaw);
      // ==== [V9.5.21] 姿态 → Y 轴高度（坐/蹲/跪/躺 压矮人偶，粗模即可读）====
      let pScale = 1;
      if(/坐姿|端坐|坐着|落座|坐在|坐于/.test(infoRaw)) pScale = 0.74;
      else if(/蹲姿|蹲着|蹲下|半蹲/.test(infoRaw)) pScale = 0.64;
      else if(/跪姿|跪着|跪下|跪地/.test(infoRaw)) pScale = 0.56;
      else if(/躺姿|躺着|卧倒|平躺|伏地/.test(infoRaw)) pScale = 0.50;
      const _codeM = infoRaw.match(/@((?:CHR|GRP)[-_0-9A-Za-z]+)/i);
      chars.push({ name: cleanName, code: _codeM ? _codeM[1].toUpperCase() : '', x, z, rotY, lead: isLead, pScale, info: infoRaw.trim() });
    };
    const charRe = /(?:^|[；;。\n])\s*@?([^\s（(，,；;：:]{1,12})\s*[（(]([^）)]*)[）)]/g;
    let cm;
    while((cm = charRe.exec(zwText)) !== null){
      pushChar(cm[1], cm[2]);
    }
    // [V9.5.21-r5] 括号主格式与「立于/坐在…」变体混用时，对未收录行补充解析（seenNames 去重）
    if(zwText){
      zwText.split(/\r?\n/).forEach(ln=>{
        const t = ln.trim();
        if(!t || /固定可见锚|场景锚点|道具挂点|布景|道具|[=＝:：]/.test(t)) return;
        const mv = t.match(/^[-*•]?\s*@?([^\s（(，,；;：:]{1,8}?)\s*(?:立于|站在|位于|坐于|坐在|处于|靠在|在)(.+)$/);
        if(mv) pushChar(mv[1], mv[2]);
      });
    }
    if(!chars.length){
      const charReAt = /@([^\s（(，,；;：:]+)\s*[（(]([^）)]*)[）)]/g;
      while((cm = charReAt.exec(zwText)) !== null){
        pushChar(cm[1], cm[2]);
      }
    }
    if(!chars.length && zwText){
      const rawClauses = zwText.split(/[；;。\n]+/).map(s=>s.trim()).filter(Boolean);
      const parts = [];
      rawClauses.forEach(cl=>{
        const subs = cl.split(/[，,]+/).map(s=>s.trim()).filter(Boolean);
        let cur = '';
        subs.forEach(sb=>{
          const isNewChar = /^@?[^\s（(，,；;：:]{1,8}(?:[（(]|立于|站在|位于|坐于|坐在|处于|靠在|在(?:画面|左|右|中|前|后))/.test(sb);
          if(cur && isNewChar){ parts.push(cur); cur = sb; }
          else { cur = cur ? (cur + '，' + sb) : sb; }
        });
        if(cur) parts.push(cur);
      });
      parts.forEach(pt=>{
        const m1 = pt.match(/^@?([^\s（(，,；;：:]{1,12})\s*[（(]([^）)]+)[）)]/);
        if(m1){ pushChar(m1[1], m1[2]); return; }
        const m2 = pt.match(/^@?([^\s，,；;：:]{1,8}?)(?:立于|站在|位于|坐于|坐在|处于|靠在|在)(.+)$/);
        if(m2){ pushChar(m2[1], m2[2]); }
      });
    }
    if(!chars.length){
      chars.push({ name: 'CHR-01', x: -1.0, z: 0.35, rotY: 1.45, info: '默认左位' });
      chars.push({ name: 'CHR-02', x: 1.0, z: 0.35, rotY: -1.45, info: '默认右位' });
    }

    // ==== [V9.5.21] 跨段走动末态继承：下段写「接上段」且未重写全新坐标时沿用上段末态 ====
    chars.forEach(c => {
      const k = pv3dCharKey(c);
      const prev = prevSegEndByKey[k];
      if(prev && /接上段|延续上段|同上段/.test(c.info || '') && !/画面\s*(?:中左|左中|中右|右中|左|中|右)/.test(c.info || '')){
        c.x = prev.x; c.z = prev.z; c.rotY = prev.rotY; c.pScale = prev.pScale;
      }
    });
    // ==== [V9.5.21] 动态真实家具避让 + 欧氏防重叠 + 严格墙界约束 ====
    (function layoutChars(list, scPlan){
      const placed = [];
      const solidBoxes = (scPlan || []).filter(f => f.kind === 'desk' || f.kind === 'sofa' || f.kind === 'carriage');
      const clampX = v => Math.max(-3.45, Math.min(3.45, v));
      const clampZ = v => Math.max(-2.45, Math.min(2.45, v));
      const hitsSolid = (x, z)=>{
        for(const tb of solidBoxes){
          const hw = (tb.w || 1.15) / 2 + 0.24;
          const hd = (tb.d || 0.80) / 2 + 0.24;
          if(Math.abs(x - tb.x) < hw && Math.abs(z - tb.z) < hd) return tb;
        }
        return null;
      };
      const clash = (x, z)=>{
        if(Math.abs(x) > 3.45 || z < -2.45 || z > 2.45) return true;
        if(hitsSolid(x, z)) return true;
        for(const p of placed){ if(Math.hypot(p.x - x, p.z - z) < 0.72) return true; }
        return false;
      };
      list.forEach(c=>{
        let x = clampX(c.x), z = clampZ(c.z);
        // If actor hits a real desk/sofa, push to nearest clear edge (front/back or side)
        const hit = hitsSolid(x, z);
        if(hit){
          const zFront = clampZ(hit.z + (hit.d || 0.8) / 2 + 0.34);
          const zBack  = clampZ(hit.z - (hit.d || 0.8) / 2 - 0.34);
          const xLeft  = clampX(hit.x - (hit.w || 1.15) / 2 - 0.34);
          const xRight = clampX(hit.x + (hit.w || 1.15) / 2 + 0.34);
          const cands = [];
          if(/前|堂中/.test(c.info || '')) cands.push([x, zFront], [x, zBack]);
          else if(/后|主位/.test(c.info || '')) cands.push([x, zBack], [x, zFront]);
          else if(x < hit.x) cands.push([xLeft, z], [x, zFront], [x, zBack]);
          else if(x > hit.x) cands.push([xRight, z], [x, zFront], [x, zBack]);
          else cands.push([x, z >= hit.z ? zFront : zBack], [x, z < hit.z ? zFront : zBack]);
          for(const [cx, cz] of cands){
            if(!clash(cx, cz)){ x = cx; z = cz; break; }
          }
          if(hitsSolid(x, z)){ z = (z >= hit.z) ? zFront : zBack; }
        }
        let solved = !clash(x, z);
        const zRows = [z, clampZ(z + 0.78), clampZ(z - 0.78), clampZ(z + 1.50), clampZ(z - 1.50)];
        for(let ri = 0; !solved && ri < zRows.length; ri++){
          const rz = zRows[ri];
          for(let k = 0; k < 14; k++){
            const off = (k === 0) ? 0 : ((k % 2 === 1 ? 1 : -1) * (0.74 * Math.ceil(k / 2)));
            const nx = clampX(x + off);
            if(!clash(nx, rz)){ x = nx; z = rz; solved = true; break; }
          }
        }
        c.x = Math.round(clampX(x) * 100) / 100;
        c.z = Math.round(clampZ(z) * 100) / 100;
        placed.push({ x: c.x, z: c.z });
      });
    })(chars, segScPlan);
    PV3D.charsBySeg[segNo] = chars.map(c=>({...c}));

    // 道具（@PRP-）解析，供 3D/2D 白模渲染
    PV3D.propsBySeg[segNo] = pv3dParseProps(raw);

    // Parse shot lines: supports 00:00-00:05, 0:00-0:05, 0-5s, 0~5秒, 0.0-3.5s
    const lines = raw.split(/\r?\n/);
    let foundInSeg = 0;
    lines.forEach((ln, lineIdx)=>{
      let t0 = null, t1 = null;
      const tm1 = ln.match(/(\d{1,2}):(\d{2}(?:\.\d+)?)\s*[-–—~至到]\s*(\d{1,2}):(\d{2}(?:\.\d+)?)/);
      if(tm1){
        t0 = parseInt(tm1[1],10)*60 + parseFloat(tm1[2]);
        t1 = parseInt(tm1[3],10)*60 + parseFloat(tm1[4]);
      } else {
        const tm2 = ln.match(/(?:^|[\[【\s(（])(\d+(?:\.\d+)?)\s*(?:s|秒)?\s*[-–—~至到]\s*(\d+(?:\.\d+)?)\s*(?:s|秒)/i);
        if(tm2){
          t0 = parseFloat(tm2[1]);
          t1 = parseFloat(tm2[2]);
        }
      }
      if(t0 === null || t1 === null) return;
      const dur = Math.max(1.2, Math.min(15, (t1 - t0) || 3.5));
      const sizeM = ln.match(/(大远景|远景|大全景|中全景|全景|中近景|中景|近景|大特写|特写)/);
      const focM = ln.match(/(\d{2,3})\s*mm/i);
      const angM = ln.match(PV3D_ANGLE_RE);
      const movM = ln.match(PV3D_MOVE_RE);
      const size = sizeM ? sizeM[1] : '中景';
      const focal = focM ? parseInt(focM[1], 10) : pv3dDefaultFocal(size);
      const angle = angM ? angM[1] : '平视';
      const move = movM ? movM[1] : '缓推';
      const hasShake = /(震屏|重击|爆震|撞击震动|顿帧震动|受击震动)/.test(ln);
      const rollMode = /(失重旋转|360[度°]?滚转|滚转)/.test(ln) ? 'roll360' : (/(荷兰角|倾斜镜头|歪斜)/.test(ln) ? 'dutch' : '');

      // ==== [V9.5.21] 逐镜动态走动、姿态变化与过肩双人焦点解算 ====
      const picPart = ln.split('台词：')[0];
      const solidBoxes = (segScPlan || []).filter(f => f.kind === 'desk' || f.kind === 'sofa' || f.kind === 'carriage');
      const shotChars = chars.map(c => ({ ...c, moveEnd: null, moveMid: null, movePath: null, rotEnd: null, pScaleEnd: null }));

      // Split picPart into clauses to bind each character's motion & posture independently
      const clauses = picPart.split(/[，,；;。]+/).map(s => s.trim()).filter(Boolean);
      clauses.forEach(cl => {
        // Find subject character mentioned earliest in this clause
        let subjIdx = -1, subjPos = 1e9;
        shotChars.forEach((c, ci) => {
          const pCode = c.code ? cl.indexOf('@' + c.code) : -1;
          const pName = (c.name && c.name.length >= 2) ? cl.indexOf(c.name) : -1;
          const pos = (pCode >= 0 && pName >= 0) ? Math.min(pCode, pName) : Math.max(pCode, pName);
          if(pos >= 0 && pos < subjPos){ subjPos = pos; subjIdx = ci; }
        });
        if(subjIdx < 0) return;
        const sc = shotChars[subjIdx];
        // Motion target
        if(/(?:走向|走到|走至|迈向|逼近|退至|退到|退回|退向|逼退至|退往|移至|绕过|上前|后退|退步|冲向|扑向|走近|冲上前)/.test(cl)){
          const mt = pv3dResolveMotionTarget(cl, sc, shotChars, solidBoxes);
          if(mt){
            sc.moveEnd = { x: mt.x, z: mt.z };
            sc.moveMid = mt.moveMid || null; sc.movePath = (mt.movePath && mt.movePath.length) ? mt.movePath : null;
            if(mt.targetChar){
              sc.rotEnd = Math.atan2(mt.targetChar.x - mt.x, mt.targetChar.z - mt.z);
            }
          }
        }
        // Facing / turn-around
        const backM = cl.match(/背对\s*@?([^\s（(，,；;。]{1,8})/);
        if(backM){
          const bn = backM[1].replace(/^@/, '').trim();
          const other = shotChars.find(o => o !== sc && (o.name === bn || (o.code && o.code === bn.toUpperCase())));
          if(other){
            const ex = sc.moveEnd ? sc.moveEnd.x : sc.x, ez = sc.moveEnd ? sc.moveEnd.z : sc.z;
            sc.rotEnd = Math.atan2(ex - other.x, ez - other.z);
          }
        } else if(/转身|转过身/.test(cl) && !sc.moveEnd){
          sc.rotEnd = (sc.rotY || 0) + Math.PI;
        }
        // Posture transition
        if(/起身|站起|猛然起身|站起身|站直/.test(cl)) sc.pScaleEnd = 1.0;
        else if(/坐下|落座|瘫坐/.test(cl)) sc.pScaleEnd = 0.74;
        else if(/蹲下|半蹲/.test(cl)) sc.pScaleEnd = 0.64;
        else if(/跪下|跪地|膝盖一软|扑通跪/.test(cl)) sc.pScaleEnd = 0.56;
        else if(/倒地|卧倒|摔倒|趴下/.test(cl)) sc.pScaleEnd = 0.50;
      });

      // Focus selection: handle OTS "越过@A肩部拍向@B" -> focus = B, not foreground A!
      let focusIdx = -1, bestPos = 1e9, bestLead = -1;
      const otsPair = picPart.match(/(?:越过|过)\s*@?([^\s（(，,；;。]{1,8})(?:肩部|肩头|左肩|右肩|肩后|肩)[^，,；;。]{0,6}(?:拍向|拍摄|看向|对准|切向)\s*@?([^\s（(，,；;。]{1,8})/);
      if(otsPair){
        const tgt = otsPair[2].replace(/^@/, '').trim();
        const ti = shotChars.findIndex(c => c.name === tgt || (c.code && c.code === tgt.toUpperCase()));
        if(ti >= 0) focusIdx = ti;
      }
      if(focusIdx < 0){
        shotChars.forEach((c, ci)=>{
          let pos = -1;
          const code = c.code || '';
          const nm = String(c.name || '').trim();
          if(code){
            const p1 = picPart.indexOf('@' + code);
            const p2 = ln.indexOf('@' + code);
            if(p1 >= 0) pos = p1; else if(p2 >= 0) pos = p2;
          }
          if(nm.length >= 2){
            const p1 = picPart.indexOf(nm);
            const p2 = ln.indexOf('@' + nm);
            if(p1 >= 0 && (pos < 0 || p1 < pos)) pos = p1;
            if(p2 >= 0 && (pos < 0 || p2 < pos)) pos = p2;
          }
          if(pos < 0) return;
          if(c.lead){
            if(bestLead < 0 || pos < bestPos){ bestLead = ci; bestPos = pos; focusIdx = ci; }
          } else if(bestLead < 0 && pos < bestPos){ bestPos = pos; focusIdx = ci; }
        });
      }
      const srsParity = (foundInSeg % 2 === 0) ? 1 : -1;
      // Compute camera pose using mid-motion positions so framing tracks moving actors
      const midChars = shotChars.map(c => {
        const ev = pv3dEvalActorAt(c, 0.5);
        return { ...c, x: ev.x, z: ev.z, rotY: ev.rotY, pScale: ev.pScale };
      });
      const pose = pv3dComputeCameraPose(angle, size, move, rollMode, hasShake, midChars, focusIdx, srsParity, focal, PV3D.sideBySeg[segNo]);

      const isSeam = (foundInSeg === 0 && sIdx > 0);
      shots.push({
        key: `seg${segNo}_s${shots.length+1}`,
        idx: shots.length + 1, segNo, segTitle, isSeam, lineIdx, dirty: false, focusIdx, srsParity,
        start: cursor, end: cursor + dur, size, focal: pose.focal, angle, move,
        curve: pose.curve, curveTag: pose.curveTag, orbitR: pose.orbitR, hasShake, rollMode,
        desc: ln.replace(/^.*?(?:\[镜头\d+\]|镜头\d+|\d{1,2}:\d{2}[^\s\]】]*[\]】]?)\s*/, '').trim(),
        chars: shotChars,
        camStart: pose.camStart, camEnd: pose.camEnd, fov: pose.fov, look: pose.look,
        lookEnd: pose.lookEnd || pose.look, povObserverIdx: pose.povObserverIdx !== undefined ? pose.povObserverIdx : -1
      });
      // Advance persistent character state to end-of-shot pose for next shot in segment
      shotChars.forEach((sc, ci) => {
        const evEnd = pv3dEvalActorAt(sc, 1.0);
        chars[ci].x = Math.round(evEnd.x * 100) / 100;
        chars[ci].z = Math.round(evEnd.z * 100) / 100;
        chars[ci].rotY = evEnd.rotY;
        chars[ci].pScale = evEnd.pScale;
      });
      cursor += dur;
      foundInSeg++;
    });

    chars.forEach(c => {
      const k = pv3dCharKey(c);
      if(k) prevSegEndByKey[k] = { x: c.x, z: c.z, rotY: c.rotY, pScale: c.pScale };
    });
    if(!foundInSeg){
      shots.push({
        key: `seg${segNo}_s${shots.length+1}`,
        idx: shots.length + 1, segNo, segTitle, isSeam: sIdx > 0,
        start: cursor, end: cursor + 4.0, size: '中景', focal: 35, angle: '平视', move: '缓推',
        desc: (raw || '本段暂未解析到时间轴镜行，按站位声明生成默认预演机位').slice(0, 140),
        chars: chars.map(c=>({...c})),
        camStart: [0, 1.75, 4.0], camEnd: [0, 1.65, 3.2], fov: 46, look: [0, 1.2, 0.25]
      });
      cursor += 4.0;
    }
  });

  if(!shots.length){
    shots.push({
      key: 'demo_1', idx: 1, segNo: 1, segTitle: '段1', isSeam: false,
      start: 0, end: 4.0, size: '中景', focal: 35, angle: '平视', move: '缓推',
      desc: '当前暂无分镜段落，生成默认双人白模示范机位。',
      chars: [
        { name: 'CHR-01', x: -1.0, z: 0.35, rotY: 1.45, info: '默认左位' },
        { name: 'CHR-02', x: 1.0, z: 0.35, rotY: -1.45, info: '默认右位' }
      ],
      camStart: [0, 1.7, 4.0], camEnd: [0, 1.65, 3.2], fov: 46, look: [0, 1.2, 0.25]
    });
    segList.push({ segNo: 1, title: '段1', start: 0 });
    cursor = 4.0;
  }

  // ==== [V9.5.21] 角色身份稳定配色：主角饱和彩、群演中性灰白（按 CHR/GRP 码，不按站位序号）====
  (function buildRoleColors(){
    const map = {}, leadSet = new Set();
    Object.keys(PV3D.charsBySeg).sort((a,b)=>a-b).forEach(sn=>{
      (PV3D.charsBySeg[sn] || []).forEach(c=>{ const k = pv3dCharKey(c); if(k && c.lead) leadSet.add(k); });
    });
    let li = 0;
    leadSet.forEach(k=>{ map[k] = PV3D_LEAD_COLORS[li++ % PV3D_LEAD_COLORS.length]; });
    PV3D.roleColors = map;
  })();
  PV3D.shots = shots;
  PV3D.segs = segList;
  PV3D.totalDur = Math.max(2, cursor);
}

function pv3dInitEngine(){
  PV3D.inited = true;
  const cv = document.getElementById('pv3dCanvas');
  if(!PV3D.threeReady || !window.THREE){
    PV3D.fallback2d = true;
    document.getElementById('pv3dChkMode').textContent = '2D 离线俯视';
    return;
  }
  const T = window.THREE;
  const renderer = new T.WebGLRenderer({ canvas: cv, antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  const scene = new T.Scene();
  scene.background = new T.Color(0x8f9aa6);
  const camera = new T.PerspectiveCamera(45, 16/9, 0.1, 60);
  scene.add(new T.HemisphereLight(0xdce6f2, 0x4b5563, 0.95));
  const dl = new T.DirectionalLight(0xfff5e4, 0.8);
  dl.position.set(4, 8, 5);
  scene.add(dl);
  const fl = new T.Mesh(new T.PlaneGeometry(20, 20), new T.MeshStandardMaterial({ color: 0x7f8b98, roughness: 0.92 }));
  fl.rotation.x = -Math.PI / 2; scene.add(fl);
  scene.add(new T.GridHelper(14, 28, 0x5c6876, 0x6c7886));
  // Room backdrop & reference table
  const wMat = new T.MeshStandardMaterial({ color: 0x58606c, roughness: 0.88 });
  const tMat = new T.MeshStandardMaterial({ color: 0xd1d8e0, roughness: 0.7 });
  const bw = new T.Mesh(new T.BoxGeometry(8.8, 3.6, 0.2), wMat); bw.position.set(0, 1.8, -3.0); scene.add(bw);
  const lw = new T.Mesh(new T.BoxGeometry(0.2, 3.6, 6.0), wMat); lw.position.set(-4.3, 1.8, 0); scene.add(lw);
  const tbl = new T.Mesh(new T.BoxGeometry(1.1, 0.08, 0.8), tMat); tbl.position.set(0, 0.76, 0.35); scene.add(tbl);
  PV3D.defaultDesk = tbl;

  // Pool of 12 color-coded mannequins (V9.5.21: 4 -> 12)
  const paletteBase = [[0x3b6790,0x38bdf8],[0x2c363f,0xf59e0b],[0xb84a39,0xf87171],[0x4f6d52,0x4ade80]];
  const palette = []; for(let pi = 0; pi < 12; pi++) palette.push(paletteBase[pi % paletteBase.length]);
  PV3D.actorMats = [];
  PV3D.actors = palette.map(([bc, ac])=>{
    const g = new T.Group();
    const bm = new T.MeshStandardMaterial({ color: bc, roughness: 0.75 });
    const hm = new T.MeshStandardMaterial({ color: 0xe2e8f0, roughness: 0.65 });
    const am = new T.MeshStandardMaterial({ color: ac, roughness: 0.5 });
    const body = new T.Mesh(new T.CylinderGeometry(0.18, 0.22, 0.95, 12), bm); body.position.y = 0.95; g.add(body);
    const head = new T.Mesh(new T.SphereGeometry(0.16, 14, 12), hm); head.position.y = 1.62; g.add(head);
    const nose = new T.Mesh(new T.ConeGeometry(0.07, 0.18, 8), am); nose.rotation.x = Math.PI/2; nose.position.set(0, 1.60, 0.20); g.add(nose);
    const rm = new T.MeshBasicMaterial({ color: ac, side: T.DoubleSide });
    const ring = new T.Mesh(new T.RingGeometry(0.26, 0.32, 20), rm);
    ring.rotation.x = -Math.PI/2; ring.position.y = 0.02; g.add(ring);
    scene.add(g);
    PV3D.actorMats.push({ body: bm, ring: rm, nose: am });
    return g;
  });

  // 180-deg axis line & camera gizmo
  const ag = new T.BufferGeometry().setFromPoints([new T.Vector3(-1,0.05,0.35), new T.Vector3(1,0.05,0.35)]);
  PV3D.axisLine = new T.Line(ag, new T.LineDashedMaterial({ color: 0x46c5d3, dashSize: 0.18, gapSize: 0.12 }));
  PV3D.axisLine.computeLineDistances(); scene.add(PV3D.axisLine);

  const cg = new T.Group();
  cg.add(new T.Mesh(new T.BoxGeometry(0.24, 0.16, 0.34), new T.MeshStandardMaterial({ color: 0x46c5d3 })));
  const cone = new T.Mesh(new T.ConeGeometry(0.3, 0.65, 4, 1, true), new T.MeshBasicMaterial({ color: 0x46c5d3, wireframe: true }));
  cone.rotation.x = Math.PI/2; cone.rotation.z = Math.PI/4; cone.position.z = -0.5; cg.add(cone);
  scene.add(cg);

  PV3D.renderer = renderer; PV3D.scene = scene; PV3D.camera = camera; PV3D.camGizmo = cg;

  // Orbit drag & wheel
  let drag = false, lx = 0, ly = 0;
  cv.addEventListener('pointerdown', e=>{ drag = true; lx = e.clientX; ly = e.clientY; if(PV3D.mode === 'director') pv3dSetMode('orbit'); });
  window.addEventListener('pointermove', e=>{
    if(!drag) return;
    PV3D.orbitYaw -= (e.clientX - lx)*0.008;
    PV3D.orbitPitch = Math.max(0.08, Math.min(1.4, PV3D.orbitPitch + (e.clientY - ly)*0.008));
    lx = e.clientX; ly = e.clientY;
  });
  window.addEventListener('pointerup', ()=>{ drag = false; });
  cv.addEventListener('wheel', e=>{
    if(!PV3D.open) return;
    e.preventDefault();
    if(PV3D.mode === 'director') pv3dSetMode('orbit');
    PV3D.orbitDist = Math.max(2.6, Math.min(14, PV3D.orbitDist + e.deltaY*0.005));
  }, { passive: false });

  let lastTs = performance.now();
  function tick(now){
    requestAnimationFrame(tick);
    if(!PV3D.open) return;
    const dt = Math.min(0.1, (now - lastTs)/1000); lastTs = now;
    if(PV3D.playing){
      const cur = pv3dShotAt(PV3D.time);
      let nt = PV3D.time + dt * PV3D.speed;
      if(PV3D.recording){
        const el = (now - PV3D.recStartWall)/1000;
        document.getElementById('pv3dRecTag').textContent = 'REC ' + pv3dFmtMMSS(el);
        if(nt >= PV3D.recEnd){
          PV3D.time = PV3D.recEnd - 0.001;
          pv3dRenderFrame();
          if(PV3D.recorder && PV3D.recorder.state === 'recording') PV3D.recorder.stop();
          return;
        }
      } else if(PV3D.seamLoop && PV3D.seamRange){
        if(nt >= PV3D.seamRange[1]) nt = PV3D.seamRange[0];
      } else if(PV3D.loopShot && cur){
        if(nt >= cur.end) nt = cur.start;
      } else if(nt >= PV3D.totalDur){
        nt = 0;
      }
      PV3D.time = nt;
    }
    pv3dRenderFrame();
  }
  requestAnimationFrame(tick);
}

function pv3dFmtMMSS(s){
  const m = Math.floor(s/60), sc = Math.floor(s%60);
  return String(m).padStart(2,'0') + ':' + String(sc).padStart(2,'0');
}
function pv3dFmtTC(s){
  const m = Math.floor(s/60), sc = Math.floor(s%60), f = Math.floor((s - Math.floor(s))*PV3D.fps);
  return String(m).padStart(2,'0') + ':' + String(sc).padStart(2,'0') + ':' + String(f).padStart(2,'0');
}
function pv3dShotAt(t){
  for(const sh of PV3D.shots){ if(t >= sh.start && t < sh.end) return sh; }
  return PV3D.shots[PV3D.shots.length - 1];
}

function pv3dReloadFromSegments(){
  pv3dParseSegments();
  if(typeof pv3dRenderSpaceStatus === 'function') pv3dRenderSpaceStatus();
  if(PV3D.scene && window.THREE) pv3dRebuildScenery();
  PV3D.time = 0; PV3D.lastShotKey = '';
  const sr = document.getElementById('pv3dSegRow');
  const sh = document.getElementById('pv3dShotRow');
  sr.innerHTML = PV3D.segs.map(g=>`<button type="button" class="pv3d-cell" data-pvseg="${g.segNo}" onclick="pv3dJumpSeg(${g.segNo})">${g.title}</button>`).join('');
  sh.innerHTML = PV3D.shots.map((s,i)=>`<button type="button" class="pv3d-cell ${s.isSeam?'seam':''}" data-pvsh="${s.key}" onclick="pv3dSeek(${s.start})" title="段${s.segNo} · ${s.size} ${s.move}">${String(i+1).padStart(2,'0')}</button>`).join('');
  document.getElementById('pv3dScrub').max = String(Math.round(PV3D.totalDur * 10));
  document.getElementById('pv3dTotT').textContent = pv3dFmtMMSS(PV3D.totalDur);
  pv3dRenderFrame();
}

function pv3dResize(){
  const box = document.getElementById('pv3dStageBox');
  const cv = document.getElementById('pv3dCanvas');
  if(!box || !cv) return;
  const bw = box.clientWidth || 720, bh = box.clientHeight || 320;
  const _aspParts = String(PV3D.aspect || '16:9').split(':').map(Number);
  const _ar = (_aspParts[0] && _aspParts[1]) ? (_aspParts[0] / _aspParts[1]) : (16 / 9);
  let cw = Math.min(bw, Math.round(bh * _ar));
  let ch = Math.round(cw / _ar);
  if(ch > bh){ ch = bh; cw = Math.round(ch * _ar); }
  cw = Math.max(120, cw); ch = Math.max(80, ch);
  cv.style.width = cw + 'px';
  cv.style.height = ch + 'px';
  cv.style.margin = Math.max(0, (bh - ch) / 2) + 'px auto';
  cv.style.display = 'block';
  if(PV3D.renderer && PV3D.camera){
    PV3D.renderer.setSize(cw, ch, false);
    PV3D.camera.aspect = cw / ch;
    PV3D.camera.updateProjectionMatrix();
  } else if(cv.width !== cw || cv.height !== ch){
    cv.width = cw;
    cv.height = ch;
  }
  const ml = document.getElementById('pv3dMaskL'), mr = document.getElementById('pv3dMaskR');
  if(ml && mr){ ml.style.display = mr.style.display = 'none'; }
}
window.addEventListener('resize', ()=>{ if(PV3D.open) pv3dResize(); });

function pv3dEvalCamera(sh, p){
  const t = Math.max(0, Math.min(1, p));
  const easeIO = x => x < 0.5 ? 4*x*x*x : 1 - Math.pow(-2*x + 2, 3) / 2;
  const speedRamp = x => {
    if(x < 0.25) return 0.08 * (x / 0.25);
    if(x < 0.78) return 0.08 + 0.90 * Math.pow((x - 0.25) / 0.53, 2.8);
    const u = (x - 0.78) / 0.22;
    return 0.98 + 0.02 * (1 - Math.pow(1 - u, 3));
  };
  const lerpv = (a, b, u) => a + (b - a) * u;
  const lx0 = sh.look[0], ly0 = sh.look[1], lz0 = sh.look[2];
  const lkEnd = sh.lookEnd || sh.look;
  let pos = [lerpv(sh.camStart[0], sh.camEnd[0], t), lerpv(sh.camStart[1], sh.camEnd[1], t), lerpv(sh.camStart[2], sh.camEnd[2], t)];
  let look = [lerpv(lx0, lkEnd[0], t), lerpv(ly0, lkEnd[1], t), lerpv(lz0, lkEnd[2], t)];
  let fov = sh.fov || 42;
  let roll = 0;
  const curve = sh.curve || 'linear';

  if(curve === 'orbit360' || curve === 'orbit180' || curve === 'orbit90'){
    const e = easeIO(t);
    const R = sh.orbitR || 3.4;
    const baseAz = Math.atan2(sh.camStart[0] - lx0, sh.camStart[2] - lz0);
    let startA, sweepA;
    if(curve === 'orbit360'){ startA = baseAz; sweepA = Math.PI * 2; }
    else if(curve === 'orbit180'){ startA = -Math.PI * 0.46; sweepA = Math.PI * 0.92; }
    else {
      const clampedStart = Math.max(-Math.PI * 0.44, Math.min(Math.PI * 0.16, baseAz - Math.PI * 0.14));
      startA = clampedStart; sweepA = Math.PI * 0.28;
    }
    const ang = startA + e * sweepA;
    const cy = sh.camStart[1] + 0.18 * Math.sin(e * Math.PI);
    pos = [lx0 + R * Math.sin(ang), cy, lz0 + R * Math.cos(ang)];
    look = [lx0, ly0, lz0];
  } else if(curve === 'crash_push'){
    const e = speedRamp(t);
    pos = [lerpv(sh.camStart[0], sh.camEnd[0], e), lerpv(sh.camStart[1], sh.camEnd[1], e), lerpv(sh.camStart[2], sh.camEnd[2], e)];
    fov = lerpv(Math.min(54, fov + 8), Math.max(24, fov - 6), e);
    if(t > 0.76 && t < 0.94){
      const d = Math.exp(-16 * (t - 0.76));
      pos[0] += Math.sin(t * 140) * 0.045 * d;
      pos[1] += Math.cos(t * 115) * 0.035 * d;
    }
  } else if(curve === 'crash_pull'){
    const e = speedRamp(t);
    pos = [lerpv(sh.camStart[0], sh.camEnd[0], e), lerpv(sh.camStart[1], sh.camEnd[1], e), lerpv(sh.camStart[2], sh.camEnd[2], e)];
    fov = lerpv(Math.max(26, fov - 4), Math.min(58, fov + 8), e);
  } else if(curve === 'dolly_zoom'){
    const e = easeIO(t);
    let vx = sh.camStart[0] - lx0, vy = sh.camStart[1] - ly0, vz = sh.camStart[2] - lz0;
    const vm = Math.hypot(vx, vy, vz) || 1;
    vx /= vm; vy /= vm; vz /= vm;
    const d0 = Math.max(1.4, Math.min(2.4, vm * 0.72));
    const d1 = Math.max(d0 + 2.2, vm * 1.55);
    const dist = lerpv(d0, d1, e);
    pos = [lx0 + vx * dist, Math.max(0.35, ly0 + vy * dist), lz0 + vz * dist];
    fov = Math.max(18, Math.min(62, (2 * Math.atan(Math.tan((54 * Math.PI / 180) / 2) * (d0 / dist))) * 180 / Math.PI));
    look = [lx0, ly0, lz0];
  } else if(curve === 'dive_in'){
    // True cross-shot-size transition: High-altitude Wide (Y=6.2m, 56°) -> Medium landing (Y=1.55m, 34°)
    const e = speedRamp(t);
    const landX = lx0 + (sh.camEnd[0] - lx0) * 0.45;
    const landY = 1.55;
    const landZ = lz0 + Math.max(2.2, Math.min(3.1, Math.abs(sh.camEnd[2] - lz0)));
    const hiX = lx0 + (sh.camEnd[0] - lx0) * 1.2 + 0.65;
    const hiZ = lz0 + Math.max(6.4, Math.abs(sh.camStart[2] - lz0) * 1.35);
    pos = [lerpv(hiX, landX, e), lerpv(6.2, landY, Math.pow(e, 0.85)), lerpv(hiZ, landZ, e)];
    fov = lerpv(56, 34, e);
    look = [lx0, ly0, lz0];
  } else if(curve === 'crane_up'){
    // True cross-shot-size transition: Grounded Medium (Y=1.35m, 36°) -> High-altitude Wide (Y=5.4m, 54°)
    const e = easeIO(t);
    const stX = sh.camStart[0];
    const stZ = lz0 + Math.max(2.3, Math.min(3.6, Math.abs(sh.camStart[2] - lz0)));
    pos = [lerpv(stX, stX + 0.65, e), lerpv(1.35, 5.4, e), lerpv(stZ, Math.max(stZ + 2.8, 6.2), e)];
    fov = lerpv(36, 54, e);
    look = [lx0, ly0, lz0];
  } else if(curve === 'whip_pan'){
    const s = 1 / (1 + Math.exp(-14 * (t - 0.5)));
    let fx = lx0 - sh.camStart[0], fz = lz0 - sh.camStart[2];
    const fm = Math.hypot(fx, fz) || 1;
    fx /= fm; fz /= fm;
    const rx = -fz, rz = fx; // horizontal right perpendicular to optical axis
    const span = 2.4;
    pos = [sh.camStart[0], sh.camStart[1], sh.camStart[2]];
    look = [lx0 + rx * lerpv(-span, span, s), ly0, lz0 + rz * lerpv(-span, span, s)];
  }

  if(sh.rollMode === 'roll360') roll = easeIO(t) * Math.PI * 2;
  else if(sh.rollMode === 'dutch') roll = 0.24 * Math.sin(Math.min(1, t * 1.4) * Math.PI * 0.5);

  if(sh.hasShake){
    const amp = 0.09 * Math.exp(-9 * Math.abs(t - 0.52));
    pos[0] += Math.sin(t * 110) * amp;
    pos[1] += Math.cos(t * 95) * amp * 0.85;
  }
  return { pos, look, fov, roll };
}

function pv3dRenderFrame(){
  const sh = pv3dShotAt(PV3D.time);
  if(!sh) return;
  const p = Math.max(0, Math.min(1, (PV3D.time - sh.start) / Math.max(0.01, sh.end - sh.start)));
  const camEval = pv3dEvalCamera(sh, p);
  const dPos = camEval.pos;
  const dLook = camEval.look;

  // Update 3D actors & camera
  if(PV3D.threeReady && PV3D.renderer){
    const hideObsIdx = (PV3D.mode === 'director' && sh.povObserverIdx !== undefined && sh.povObserverIdx >= 0) ? sh.povObserverIdx : -1;
    PV3D.actorLabels = PV3D.actorLabels || [];
    const _lblOn = (PV3D.showLabels !== false) && !PV3D.recording && !PV3D._cleanSnap;
    const _lblMul = (PV3D.labelScale || 0.85) * (PV3D.mode === 'director' ? 0.62 : 1.0);
    const _wPos = new window.THREE.Vector3();
    PV3D.actors.forEach((act, idx)=>{
      const c = sh.chars[idx];
      if(c){
        const ev = pv3dEvalActorAt(c, p);
        act.visible = (idx !== hideObsIdx); act.position.set(ev.x, ev.y, ev.z); act.rotation.y = ev.rotY; act.scale.set(1, ev.pScale || 1, 1);
        // ==== [V9.5.21] 颜色按角色身份（CHR/GRP 码）稳定分配：主角彩、群演灰白 ====
        const _col = (PV3D.roleColors || {})[pv3dCharKey(c)] || PV3D_CROWD_COLOR;
        const _mats = PV3D.actorMats && PV3D.actorMats[idx];
        if(_mats){ _mats.body.color.setHex(_col[0]); _mats.ring.color.setHex(_col[1]); _mats.nose.color.setHex(_col[1]); }
        // ==== [V9.5.21] 地面走动路径虚线（录制/纯净截帧自动隐藏）====
        PV3D.motionLines = PV3D.motionLines || [];
        let _ml = PV3D.motionLines[idx];
        const _showPath = !!(c.moveEnd && Math.hypot(c.moveEnd.x - c.x, c.moveEnd.z - c.z) > 0.08 && !PV3D.recording && !PV3D._cleanSnap);
        if(_showPath){
          const pts = [new window.THREE.Vector3(c.x, 0.04, c.z)];
          if(Array.isArray(c.movePath) && c.movePath.length) c.movePath.forEach(pt => pts.push(new window.THREE.Vector3(pt.x, 0.04, pt.z)));
          else if(c.moveMid) pts.push(new window.THREE.Vector3(c.moveMid.x, 0.04, c.moveMid.z));
          pts.push(new window.THREE.Vector3(c.moveEnd.x, 0.04, c.moveEnd.z));
          if(!_ml){
            _ml = new window.THREE.Line(new window.THREE.BufferGeometry().setFromPoints(pts), new window.THREE.LineDashedMaterial({ color: _col[1], dashSize: 0.14, gapSize: 0.09 }));
            PV3D.scene.add(_ml); PV3D.motionLines[idx] = _ml;
          } else {
            _ml.geometry.setFromPoints(pts); _ml.material.color.setHex(_col[1]);
          }
          _ml.computeLineDistances(); _ml.visible = true;
        } else if(_ml){ _ml.visible = false; }
        // ==== [V9.5.21] 紧凑人物悬浮名牌（随人物走动与起跪高度实时跟随）====
        const _tag = String(c.name || '').slice(0, 8);
        let _sp = PV3D.actorLabels[idx];
        if(_tag && (!_sp || _sp.userData.labelText !== _tag)){
          if(_sp && _sp.parent) _sp.parent.remove(_sp);
          _sp = pv3dMakeLabelSprite(window.THREE, _tag, '#' + (_col[1] >>> 0).toString(16).padStart(6, '0'), 'char');
          PV3D.scene.add(_sp);
          PV3D.actorLabels[idx] = _sp;
        }
        if(_sp){
          _sp.visible = _lblOn && act.visible;
          if(_sp.visible){
            const _headTop = 1.62 * (ev.pScale || 1) + ev.y + 0.30;
            _sp.position.set(ev.x, _headTop, ev.z);
            _wPos.set(ev.x, _headTop, ev.z);
            const _dist = PV3D.camera ? PV3D.camera.position.distanceTo(_wPos) : 6.0;
            const _dg = Math.max(0.55, Math.min(1.22, _dist / 7.5));
            const _k = _lblMul * _dg;
            _sp.scale.set(_sp.userData.baseW * _k, _sp.userData.baseH * _k, 1);
          }
        }
      }
      else {
        act.visible = false;
        if(PV3D.actorLabels[idx]) PV3D.actorLabels[idx].visible = false;
        if(PV3D.motionLines && PV3D.motionLines[idx]) PV3D.motionLines[idx].visible = false;
      }
    });
    // ==== [V9.5.21] 布景/道具按段显隐；段内自带供案时隐藏默认硬编码桌 ====
    if(PV3D.scenerySegGroups){
      Object.keys(PV3D.scenerySegGroups).forEach(k=>{ PV3D.scenerySegGroups[k].visible = (String(k) === String(sh.segNo)); });
    }
    if(PV3D.defaultDesk){
      const _scCur = (PV3D.sceneryBySeg || {})[sh.segNo] || [];
      PV3D.defaultDesk.visible = !_scCur.some(it=>it.kind === 'desk');
    }
    PV3D.camGizmo.position.set(dPos[0], dPos[1], dPos[2]);
    PV3D.camGizmo.lookAt(dLook[0], dLook[1], dLook[2]);
    PV3D.camGizmo.visible = PV3D.mode !== 'director';
    if(sh.chars.length >= 2){
      // ==== [V9.5.21] 轴线取画面最左/最右两人（与 180° 越轴判定同一口径）====
      const _sc = [...sh.chars].sort((a,b)=>a.x - b.x);
      const c1 = _sc[0], c2 = _sc[_sc.length - 1];
      PV3D.axisLine.geometry.setFromPoints([new window.THREE.Vector3(c1.x - 2, 0.05, c1.z), new window.THREE.Vector3(c2.x + 2, 0.05, c2.z)]);
      PV3D.axisLine.computeLineDistances();
    }
    PV3D.axisLine.visible = PV3D.showAxis && PV3D.mode !== 'director';

    if(PV3D.mode === 'director'){
      PV3D.camera.fov = camEval.fov; PV3D.camera.position.set(dPos[0], dPos[1], dPos[2]); PV3D.camera.lookAt(dLook[0], dLook[1], dLook[2]);
      if(camEval.roll) PV3D.camera.rotateZ(camEval.roll);
    } else if(PV3D.mode === 'top'){
      PV3D.camera.fov = 44; PV3D.camera.position.set(0, 9.8, 0.5); PV3D.camera.lookAt(0, 0, -0.3);
    } else if(PV3D.mode === 'orbit'){
      PV3D.camera.fov = 45;
      const r = PV3D.orbitDist;
      PV3D.camera.position.set(r*Math.cos(PV3D.orbitPitch)*Math.sin(PV3D.orbitYaw), Math.max(0.6, 1.2 + r*Math.sin(PV3D.orbitPitch)), r*Math.cos(PV3D.orbitPitch)*Math.cos(PV3D.orbitYaw));
      PV3D.camera.lookAt(0, 1.1, 0);
    } else {
      PV3D.camera.fov = 38; PV3D.camera.position.set(1.6, 2.0, 3.0); PV3D.camera.lookAt(0, 1.15, 0.35);
    }
    PV3D.camera.updateProjectionMatrix();
    PV3D.renderer.render(PV3D.scene, PV3D.camera);
  } else {
    // Offline 2D Top-Down fallback
    const cv = document.getElementById('pv3dCanvas');
    const ctx = cv.getContext('2d');
    if(ctx){
      const tw = cv.clientWidth || (PV3D.aspect === '9:16' ? 180 : 720);
      const th = cv.clientHeight || 320;
      if(cv.width !== tw || cv.height !== th){ cv.width = tw; cv.height = th; }
      ctx.fillStyle = '#0f131a'; ctx.fillRect(0, 0, cv.width, cv.height);
      const cx = cv.width/2, cy = cv.height/2, sc = 50;
      // ==== [V9.5.21] 2D 俯视：布景 + 道具（与 3D 同源）====
      const _scItems2 = ((PV3D.sceneryBySeg || {})[sh.segNo]) || [];
      pv3dSceneryPlan(_scItems2).forEach(f=>{
        const fx = cx + f.x * sc, fz = cy + f.z * sc;
        const fw = Math.max(5, (f.w || 0.4) * sc), fd = Math.max(5, (f.d || 0.4) * sc);
        ctx.fillStyle = (f.kind === 'curtain') ? 'rgba(232,238,244,0.22)' : ((f.kind === 'column') ? 'rgba(154,79,63,0.75)' : 'rgba(148,163,184,0.30)');
        if(f.kind === 'column'){ ctx.beginPath(); ctx.arc(fx, fz, Math.max(4, fw / 2), 0, Math.PI * 2); ctx.fill(); }
        else { ctx.fillRect(fx - fw / 2, fz - fd / 2, fw, fd); }
      });
      pv3dPropsPlan((PV3D.propsBySeg || {})[sh.segNo] || [], _scItems2, sh.chars).forEach(p=>{
        const px = cx + p.x * sc, pz = cy + p.z * sc;
        ctx.fillStyle = p.shape === 'jade' ? '#9fd6cf' : (p.shape === 'letter' ? '#f4f1e6' : '#d7dce3');
        ctx.beginPath(); ctx.arc(px, pz, 5, 0, Math.PI * 2); ctx.fill();
      });

      ctx.strokeStyle = '#46c5d3'; ctx.setLineDash([5,4]); ctx.beginPath(); ctx.moveTo(cx-160, cy); ctx.lineTo(cx+160, cy); ctx.stroke(); ctx.setLineDash([]);
      sh.chars.forEach((c, i)=>{
        const ev = pv3dEvalActorAt(c, p);
        const _col = (PV3D.roleColors || {})[pv3dCharKey(c)] || PV3D_CROWD_COLOR;
        const hex = '#' + (_col[1] >>> 0).toString(16).padStart(6, '0');
        // Motion dashed path in 2D top-down
        if(c.moveEnd && Math.hypot(c.moveEnd.x - c.x, c.moveEnd.z - c.z) > 0.08){
          ctx.strokeStyle = hex; ctx.lineWidth = 1.6; ctx.setLineDash([4, 3]);
          ctx.beginPath(); ctx.moveTo(cx + c.x*sc, cy + c.z*sc);
          if(Array.isArray(c.movePath) && c.movePath.length) c.movePath.forEach(pt => ctx.lineTo(cx + pt.x*sc, cy + pt.z*sc));
          else if(c.moveMid) ctx.lineTo(cx + c.moveMid.x*sc, cy + c.moveMid.z*sc);
          ctx.lineTo(cx + c.moveEnd.x*sc, cy + c.moveEnd.z*sc);
          ctx.stroke(); ctx.setLineDash([]);
        }
        const px = cx + ev.x*sc, py = cy + ev.z*sc;
        ctx.fillStyle = hex;
        ctx.beginPath(); ctx.arc(px, py, 10 * (ev.pScale < 0.7 ? 0.85 : 1), 0, Math.PI*2); ctx.fill();
        const fx = Math.sin(ev.rotY || 0), fz = Math.cos(ev.rotY || 0);
        ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 2;
        ctx.beginPath(); ctx.moveTo(px, py); ctx.lineTo(px + fx*18, py + fz*18); ctx.stroke();
        if(PV3D.showLabels !== false && !PV3D.recording && !PV3D._cleanSnap){
          ctx.fillStyle = '#f8fafc'; ctx.font = 'bold 10px sans-serif'; ctx.textAlign = 'center';
          ctx.fillText(String(c.name || '').slice(0, 6), px, py - 14); ctx.textAlign = 'start';
        }
      });
      // Camera frustum wedge + sightline
      const camX = cx + dPos[0]*sc, camY2 = cy + dPos[2]*sc;
      const lkX = cx + dLook[0]*sc, lkY2 = cy + dLook[2]*sc;
      const aimA = Math.atan2(lkY2 - camY2, lkX - camX);
      const halfFov = ((camEval.fov || 45) * Math.PI / 180) * 0.5;
      const coneLen = 85;
      ctx.fillStyle = 'rgba(70,197,211,0.18)';
      ctx.beginPath(); ctx.moveTo(camX, camY2);
      ctx.lineTo(camX + Math.cos(aimA - halfFov)*coneLen, camY2 + Math.sin(aimA - halfFov)*coneLen);
      ctx.lineTo(camX + Math.cos(aimA + halfFov)*coneLen, camY2 + Math.sin(aimA + halfFov)*coneLen);
      ctx.closePath(); ctx.fill();
      ctx.strokeStyle = 'rgba(70,197,211,0.65)'; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(camX, camY2); ctx.lineTo(lkX, lkY2); ctx.stroke();
      ctx.fillStyle = '#46c5d3'; ctx.beginPath(); ctx.arc(camX, camY2, 6, 0, Math.PI*2); ctx.fill();
      ctx.fillStyle = '#cbd5e1'; ctx.font = '11px sans-serif';
      ctx.fillText(`${sh.angle || '平视'} · ${sh.size || '中景'} · Y=${dPos[1].toFixed(1)}m`, 12, cv.height - 12);
    }
  }

  document.getElementById('pv3dHudTR').textContent = pv3dFmtTC(PV3D.time);
  document.getElementById('pv3dCurT').textContent = pv3dFmtMMSS(PV3D.time);
  document.getElementById('pv3dScrub').value = String(Math.round(PV3D.time * 10));
  if(sh.curve === 'dolly_zoom' || sh.curve === 'crash_push' || sh.curve === 'dive_in'){
    document.getElementById('pv3dChkFov').textContent = `${Math.round(camEval.fov)}° (动态)`;
  }

  if(PV3D.lastShotKey !== sh.key){
    PV3D.lastShotKey = sh.key;
    let axisOk = true, axisLabel = '单人无轴线限制';
    if(sh.chars && sh.chars.length >= 2){
      const sortedC = [...sh.chars].sort((a,b)=>a.x - b.x);
      const c1 = sortedC[0], c2 = sortedC[sortedC.length - 1];
      const normA = pv3dNormalizeAngle(sh.angle);
      if(sh.curve === 'orbit360' || normA === '第一人称POV' || normA === '背影视角'){
        axisOk = true;
        axisLabel = normA === '第一人称POV' ? '主观POV视角' : (normA === '背影视角' ? '背后跟拍视角' : '360°环绕');
      } else {
        const eStart = pv3dEvalCamera(sh, 0).pos, eEnd = pv3dEvalCamera(sh, 1).pos;
        const cStart = (c2.x - c1.x)*(eStart[2] - c1.z) - (c2.z - c1.z)*(eStart[0] - c1.x);
        const cEnd = (c2.x - c1.x)*(eEnd[2] - c1.z) - (c2.z - c1.z)*(eEnd[0] - c1.x);
        axisOk = (cStart >= -0.05 && cEnd >= -0.05);
        axisLabel = axisOk ? '同侧安全' : '疑似越轴';
      }
    }
    document.getElementById('pv3dHudTL').textContent = `段${sh.segNo} · S${String(sh.idx).padStart(2,'0')} (${sh.size})`;
    document.getElementById('pv3dCapAct').textContent = '镜头：' + sh.desc.slice(0, 72);
    document.getElementById('pv3dCapSeam').textContent = (sh.isSeam ? '段缝接点 · ' : '') + (axisOk ? '180°轴线安全' : '注意越轴风险');
    document.getElementById('pv3dInspMeta').textContent = `段${sh.segNo} / S${String(sh.idx).padStart(2,'0')} · ${(sh.end-sh.start).toFixed(1)}s`;
    document.getElementById('pv3dInspSpec').textContent = `${sh.size} · ${sh.focal}mm · ${sh.angle} · ${sh.curveTag || sh.move}`;
    document.getElementById('pv3dInspDesc').textContent = sh.desc;
    const comboChk = (typeof pv3dCheckCombo === 'function') ? pv3dCheckCombo(sh.angle, sh.size, sh.move, undefined, sh.focal) : { ok: true, modeled: false, issues: [] };
    // ★V9.5.25 3D白模同步实拍防翻车红线（C20p 3人过肩 / C20q 复合绕行 / C20r 全景拍小道具）
    const _dTxt = String(sh.desc || '');
    if(/过肩|OTS/i.test(String(sh.angle||'') + ' ' + _dTxt)){
      const _segNames = (((typeof PV3D==='object' && PV3D.charsBySeg)||{})[sh.segNo]||[]).map(c=>c.name).filter(Boolean);
      let _otsNames = [];
      if(_segNames.length){
        _otsNames = Array.from(new Set(_segNames.filter(n=>_dTxt.includes(n))));
      } else {
        _otsNames = Array.from(new Set((_dTxt.match(/@[\u4e00-\u9fffA-Za-z0-9_]{2,8}/g)||[]).filter(x=>!/^@(?:图|图片|视频|音频|CHR|SCN|PRP|GRP)/i.test(x))));
      }
      if(_otsNames.length >= 3){ comboChk.ok = false; comboChk.issues.unshift('C20p 单镜3人过肩必越轴(' + _otsNames.join('·') + ')，请改室内同侧平拍或1v1双人过肩'); }
    }
    if(/大远景|远景|大全景|全景/.test(String(sh.size||'')) && /香囊|玉佩|鱼符|信笺|戒指|药瓶|发簪|令牌|花粉/.test(_dTxt) && /拍在|拍落|捏起|塞进|递出|显形|亮出/.test(_dTxt)){
      comboChk.ok = false; comboChk.issues.unshift('C20r 全景拍小道具必丢失，请拉近至中景/中近景');
    }
    if((sh.end - sh.start) <= 6.1 && /推门|破门|冲入|跨入/.test(_dTxt) && /绕过|绕行|绕至/.test(_dTxt)){
      comboChk.ok = false; comboChk.issues.unshift('C20q 单镜含「破门+绕桌」复合绕行，Seedance 2.0 易迷路，建议拆镜或改直线落位');
    }
    document.getElementById('pv3dChkAxis').textContent = axisLabel;
    document.getElementById('pv3dChkAxis').style.color = axisOk ? '#4ade80' : '#facc15';
    const cEl = document.getElementById('pv3dChkCombo');
    const fBar = document.getElementById('pv3dComboFixBar');
    const fMsg = document.getElementById('pv3dComboFixMsg');
    if(cEl){
      cEl.textContent = comboChk.ok ? (comboChk.modeled === false ? '未建模组合' : '物理合理') : '搭配冲突';
      cEl.style.color = comboChk.ok ? (comboChk.modeled === false ? '#a1a1aa' : '#4ade80') : '#facc15';
    }
    if(fBar && fMsg){
      if(comboChk.ok){ fBar.style.display = 'none'; }
      else { fMsg.textContent = '搭配冲突：' + comboChk.issues[0]; fBar.style.display = 'block'; }
    }
    const dlChk = (typeof pv3dDLockCheck === 'function') ? pv3dDLockCheck(sh) : { ok: true, text: '—', color: '#94a3b8', tip: '' };
    const dlEl = document.getElementById('pv3dChkDlock');
    if(dlEl){ dlEl.textContent = dlChk.text; dlEl.style.color = dlChk.color; dlEl.title = dlChk.tip || ''; }
    const allOk = axisOk && comboChk.ok && dlChk.ok;
    const tagEl = document.getElementById('pv3dInspTag');
    tagEl.textContent = allOk ? 'PASS' : 'WARN';
    tagEl.style.background = allOk ? 'rgba(34,197,94,.16)' : 'rgba(250,204,21,.18)';
    tagEl.style.color = allOk ? '#4ade80' : '#facc15';
    document.getElementById('pv3dChkChars').textContent = sh.chars.length + ' 人';
    document.getElementById('pv3dChkFov').textContent = `${sh.fov}° (${sh.focal}mm)`;
    document.querySelectorAll('[data-pvseg]').forEach(el=>el.classList.toggle('active', Number(el.dataset.pvseg) === sh.segNo));
    document.querySelectorAll('[data-pvsh]').forEach(el=>el.classList.toggle('active', el.dataset.pvsh === sh.key));
    if(typeof pv3dSyncTuneControls === 'function') pv3dSyncTuneControls(sh);
  }
}

function pv3dSetMode(m){
  PV3D.mode = m;
  ['Director','Top','Orbit','Focus'].forEach(k=>{
    const el = document.getElementById('pv3dMode'+k);
    if(el) el.classList.toggle('active', k.toLowerCase() === m);
  });
  pv3dRenderFrame();
}
function pv3dSetAspect(a){
  PV3D.aspect = a;
  document.getElementById('pv3dAsp169').classList.toggle('active', a === '16:9');
  const b219 = document.getElementById('pv3dAsp219'); if(b219) b219.classList.toggle('active', a === '21:9');
  document.getElementById('pv3dAsp916').classList.toggle('active', a === '9:16');
  pv3dResize();
  pv3dRenderFrame();
}
function pv3dToggleAxis(){
  PV3D.showAxis = !PV3D.showAxis;
  document.getElementById('pv3dAxisBtn').classList.toggle('active', PV3D.showAxis);
  pv3dRenderFrame();
}
function pv3dRenderSpaceStatus(){
  const el = document.getElementById('pv3dChkSpace');
  const nb = document.getElementById('pv3dSpaceNotice');
  const btn = document.getElementById('pv3dSpaceLockBtn');
  if(btn) btn.classList.toggle('active', !!PV3D.spaceLock);
  const notices = PV3D.spaceNotices || [];
  if(!PV3D.spaceLock){
    if(el){ el.textContent = '未锁定 · 各自声明'; el.style.color = '#94a3b8'; }
    if(nb){ nb.style.display = 'block'; nb.textContent = '已关闭跨段空间锁定：各段按自身布景锚/站位/机位侧独立渲染（适用于有意换景或换机位）。'; }
    return;
  }
  if(!notices.length){
    if(el){ el.textContent = '已锁定连续'; el.style.color = '#4ade80'; }
    if(nb) nb.style.display = 'none';
    return;
  }
  const moves = notices.reduce((a,n)=>a+(n.moved?n.moved.length:0),0);
  const joins = notices.reduce((a,n)=>a+(n.joined?n.joined.length:0),0);
  const exits = notices.reduce((a,n)=>a+(n.exited?n.exited.length:0),0);
  const lines = notices.slice(0, 4).map(n=>{
    const parts = [];
    if(n.diff && n.diff.length) parts.push(`${n.diff.join('/')}对齐段${n.baseSegNo}`);
    (n.moved||[]).forEach(m=>parts.push(`${m.name}走动`));
    (n.joined||[]).forEach(j=>parts.push(`${j}进场`));
    (n.exited||[]).forEach(x=>parts.push(`${x}离场`));
    return `段${n.segNo}：` + (parts.join('、') || `继承上段`);
  }).join('；');
  const more = notices.length > 4 ? ` 等共 ${notices.length} 段` : '';
  if(el){
    el.textContent = (moves || joins || exits) ? `场景锁定 · ${moves}走动/${joins}进/${exits}出` : `已对齐 ${notices.length} 段`;
    el.style.color = (moves || joins || exits) ? '#4ade80' : '#facc15';
  }
  if(nb){
    nb.style.display = 'block';
    nb.textContent = `同场景跨段空间自动连续（布景锚/机位侧锁定，站位逐段累计）：${lines}${more}。未提及人物继承上一段位置，显式改位=走动、新增=进场、（离场）=退场；如需有意换景/换机位，点顶部「跨段锁空间」解除。`;
  }
}
function pv3dToggleSpaceLock(){
  PV3D.spaceLock = !PV3D.spaceLock;
  pv3dReloadFromSegments();
  pv3dRenderSpaceStatus();
}
function pv3dToggleLabels(){
  PV3D.showLabels = (PV3D.showLabels === false);
  const b = document.getElementById('pv3dLblBtn');
  if(b) b.classList.toggle('active', PV3D.showLabels);
  pv3dRenderFrame();
}
function pv3dSetLabelScale(v){
  PV3D.labelScale = Math.max(0.4, Math.min(1.6, parseFloat(v) || 0.85));
  pv3dRenderFrame();
}
function pv3dMakeLabelSprite(T, text, borderHex, kind){
  const isChar = (kind !== 'scenery');
  const fontSize = isChar ? 22 : 18;
  const padX = isChar ? 20 : 16;
  const padY = isChar ? 10 : 8;
  const tmp = document.createElement('canvas').getContext('2d');
  tmp.font = `${isChar ? '600' : '500'} ${fontSize}px "PingFang SC","Microsoft YaHei",sans-serif`;
  const tw = Math.ceil(tmp.measureText(text).width);
  const cw = Math.max(76, tw + padX * 2);
  const ch = fontSize + padY * 2;
  const dpr = 2;
  const cv = document.createElement('canvas');
  cv.width = cw * dpr; cv.height = ch * dpr;
  const ctx = cv.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.fillStyle = isChar ? 'rgba(11,13,18,0.78)' : 'rgba(15,20,28,0.60)';
  ctx.strokeStyle = borderHex || '#46c5d3';
  ctx.lineWidth = isChar ? 2 : 1.4;
  ctx.beginPath();
  if(ctx.roundRect) ctx.roundRect(2, 2, cw - 4, ch - 4, 8);
  else ctx.rect(2, 2, cw - 4, ch - 4);
  ctx.fill(); ctx.stroke();
  ctx.fillStyle = isChar ? '#f8fafc' : '#cbd5e1';
  ctx.font = `${isChar ? '600' : '500'} ${fontSize}px "PingFang SC","Microsoft YaHei",sans-serif`;
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.fillText(text, cw / 2, ch / 2 + 0.5);
  const tex = new T.CanvasTexture(cv);
  tex.minFilter = T.LinearFilter;
  const mat = new T.SpriteMaterial({ map: tex, transparent: true, depthTest: false, opacity: isChar ? 0.92 : 0.72 });
  const sp = new T.Sprite(mat);
  const baseH = isChar ? 0.16 : 0.12;
  const baseW = baseH * (cw / ch);
  sp.scale.set(baseW, baseH, 1);
  sp.userData = { baseW, baseH, kind: isChar ? 'char' : 'scenery', labelText: text };
  return sp;
}
function pv3dTogglePlay(){
  PV3D.playing = !PV3D.playing;
  document.getElementById('pv3dPlayBtn').textContent = PV3D.playing ? '⏸ 暂停' : '▶ 播放';
}
function pv3dSeek(t){
  PV3D.time = Math.max(0, Math.min(PV3D.totalDur - 0.001, t));
  pv3dRenderFrame();
}
function pv3dJumpSeg(segNo){
  const g = PV3D.segs.find(x=>x.segNo === segNo);
  if(g){ PV3D.seamLoop = false; document.getElementById('pv3dSeamBtn').classList.remove('active'); pv3dSeek(g.start); }
}
function pv3dStepShot(d){
  const cur = pv3dShotAt(PV3D.time);
  const idx = PV3D.shots.indexOf(cur);
  const nxt = PV3D.shots[Math.max(0, Math.min(PV3D.shots.length - 1, idx + d))];
  if(nxt){ PV3D.seamLoop = false; document.getElementById('pv3dSeamBtn').classList.remove('active'); pv3dSeek(nxt.start); }
}
function pv3dStepFrame(d){
  PV3D.playing = false; document.getElementById('pv3dPlayBtn').textContent = '▶ 播放';
  pv3dSeek(PV3D.time + d / PV3D.fps);
}
function pv3dToggleLoop(){
  PV3D.loopShot = !PV3D.loopShot;
  if(PV3D.loopShot){ PV3D.seamLoop = false; document.getElementById('pv3dSeamBtn').classList.remove('active'); }
  document.getElementById('pv3dLoopBtn').classList.toggle('active', PV3D.loopShot);
}
function pv3dToggleSeam(){
  const cur = pv3dShotAt(PV3D.time);
  const idx = PV3D.shots.indexOf(cur);
  if(idx <= 0){ toast('请先切到第 2 镜或段缝镜再点「回看接点」'); return; }
  PV3D.seamLoop = !PV3D.seamLoop;
  document.getElementById('pv3dSeamBtn').classList.toggle('active', PV3D.seamLoop);
  if(PV3D.seamLoop){
    PV3D.loopShot = false; document.getElementById('pv3dLoopBtn').classList.remove('active');
    PV3D.seamRange = [Math.max(0, cur.start - 0.9), Math.min(PV3D.totalDur, cur.start + 1.1)];
    pv3dSeek(PV3D.seamRange[0]);
    PV3D.playing = true; document.getElementById('pv3dPlayBtn').textContent = '⏸ 暂停';
    toast(`正在循环回看 S${idx} → S${idx+1} 切点前后 2 秒`);
  }
}
function pv3dSetSpeed(v){ PV3D.speed = parseFloat(v) || 1; }

function pv3dSnapPng(){
  const cv = document.getElementById('pv3dCanvas');
  PV3D._cleanSnap = true;
  pv3dRenderFrame();
  const sh = pv3dShotAt(PV3D.time);
  const url = cv.toDataURL('image/png');
  PV3D._cleanSnap = false;
  pv3dRenderFrame();
  const a = document.createElement('a');
  a.href = url; a.download = `previs_seg${sh.segNo}_S${String(sh.idx).padStart(2,'0')}_${PV3D.aspect.replace(':','x')}.png`;
  a.click();
  toast(`已导出纯净关键帧白模参考图（段${sh.segNo} / ${PV3D.aspect} · 已自动隐藏标签）`);
}

function pv3dToggleRecord(){
  if(PV3D.recording){
    if(PV3D.recorder && PV3D.recorder.state === 'recording') PV3D.recorder.stop();
    return;
  }
  const cv = document.getElementById('pv3dCanvas');
  if(typeof MediaRecorder === 'undefined' || !cv.captureStream){
    toast('当前浏览器不支持画布录屏，建议使用 Chrome / Edge'); return;
  }
  const cur = pv3dShotAt(PV3D.time);
  const segShots = PV3D.shots.filter(s=>s.segNo === cur.segNo);
  const s0 = segShots[0].start, s1 = segShots[segShots.length - 1].end;
  pv3dSetMode('director');
  PV3D.seamLoop = false; PV3D.loopShot = false;
  pv3dSeek(s0);
  const chunks = [];
  const rec = new MediaRecorder(cv.captureStream(PV3D.fps));
  rec.ondataavailable = e=>{ if(e.data && e.data.size) chunks.push(e.data); };
  rec.onstop = ()=>{
    PV3D.recording = false; PV3D.playing = false;
    if(PV3D._prevSpeed){ PV3D.speed = PV3D._prevSpeed; PV3D._prevSpeed = null; }
    document.getElementById('pv3dPlayBtn').textContent = '▶ 播放';
    document.getElementById('pv3dRecBtn').classList.remove('recording');
    document.getElementById('pv3dRecBtn').textContent = '● 录制本段参考视频';
    document.getElementById('pv3dRecTag').style.display = 'none';
    if(chunks.length){
      const url = URL.createObjectURL(new Blob(chunks, { type: 'video/webm' }));
      const a = document.createElement('a');
      a.href = url; a.download = `previs_seg${cur.segNo}_director_ref_${PV3D.aspect.replace(':','x')}.webm`;
      a.click();
      setTimeout(()=>URL.revokeObjectURL(url), 4000);
      toast(`已导出段${cur.segNo}白模参考视频，可点右侧按钮写入 @视频1 隔离声明`);
    }
  };
  PV3D._prevSpeed = PV3D.speed; PV3D.speed = 1;
  PV3D.recorder = rec; PV3D.recording = true; PV3D.recEnd = s1; PV3D.recStartWall = performance.now();
  document.getElementById('pv3dRecBtn').classList.add('recording');
  document.getElementById('pv3dRecBtn').textContent = '■ 停止录制';
  document.getElementById('pv3dRecTag').style.display = 'block';
  rec.start();
  PV3D.playing = true; document.getElementById('pv3dPlayBtn').textContent = '⏸ 暂停';
}

async function pv3dInjectIsoLock(){
  const cur = pv3dShotAt(PV3D.time);
  const segs = (BOOT && BOOT.data && BOOT.data.segments) || [];
  const seg = segs.find(s=>Number(s.no ?? s.idx ?? 0) === Number(cur.segNo)) || segs[cur.segNo - 1];
  if(!seg){ toast('未找到对应分镜段落'); return; }
  const isoLine = `【参考视频职责锁】@视频1（段${cur.segNo} 白模预演 ${PV3D.aspect}）仅参考镜头景别、运镜轨迹与人物空间站位，严禁继承灰白几何体材质；人物外观以角色参考图为准，场景材质与光影以场景参考图为准。`;
  const raw = seg.raw || seg.body || seg.text || '';
  if(raw.includes('【参考视频职责锁】')){ toast('本段已包含 @视频1 材质隔离声明'); return; }
  const nextRaw = isoLine + '\n' + raw;
  try{
    pushSegUndo(cur.segNo, raw, '写入@视频1隔离声明');
    await api('/api/save_segment', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ seg: cur.segNo, text: nextRaw }) });
    toast(`已将 @视频1 职责隔离声明写入段${cur.segNo}提示词（可撤销）`);
    await refresh();
  }catch(e){
    toast('写入失败：' + e.message);
  }
}

function pv3dNormalizeAngle(a){
  const s = String(a || '平视').trim();
  if(/过左肩/.test(s)) return '过左肩';
  if(/过右肩/.test(s)) return '过右肩';
  if(/反打|过肩正打|过肩|OTS/i.test(s)) return '反打';
  if(/左斜侧|左侧45|左侧拍/.test(s)) return '左前45度';
  if(/左前45/.test(s)) return '左前45度';
  if(/右前45|右侧45|右侧拍|侧45|侧拍|斜侧/.test(s)) return '右前45度';
  if(/正侧|侧面/.test(s)) return '正侧90度';
  if(/顶拍|上帝视角|垂直俯拍/.test(s)) return '顶拍';
  if(/微俯/.test(s)) return '微俯';
  if(/俯拍/.test(s)) return '俯拍';
  if(/低机位|贴地仰拍|蚂蚁视角/.test(s)) return '低机位贴地';
  if(/微仰/.test(s)) return '微仰';
  if(/仰拍/.test(s)) return '仰拍';
  if(/POV|第一人称|主观视角/i.test(s)) return '第一人称POV';
  if(/背影|背后跟拍/.test(s)) return '背影视角';
  if(/双人正面|正面居中/.test(s)) return '双人正面';
  return '平视';
}

function pv3dComputeCameraPose(angleRaw, size, move, rollMode, hasShake, chars, focusIdx, srsParity, focalOverride, sideHint){
  const angle = pv3dNormalizeAngle(angleRaw);
  const distMap = { '大远景':4.35,'远景':4.25,'大全景':4.15,'全景':4.05,'中全景':3.75,'中景':3.35,'中近景':2.75,'近景':2.20,'特写':1.65,'大特写':1.25 };
  const baseZ = distMap[size] || 3.6;
  const sizeFactor = baseZ / 3.6;
  const focal = focalOverride || pv3dDefaultFocal(size);
  const fov = focal >= 85 ? 26 : focal >= 50 ? 38 : focal >= 35 ? 46 : 56;

  const list = (chars && chars.length) ? chars : [{name:'A',x:-1.0,z:0.35,rotY:1.45},{name:'B',x:1.0,z:0.35,rotY:-1.45}];
  // ==== [V9.5.21] 机位构图取「主角对」(带 CHR 资产)，群演不抢极值 ====
  const leads = list.filter(c => c && c.lead);
  const frameList = leads.length >= 2 ? leads : list;
  const sorted = [...frameList].sort((a,b)=>a.x - b.x);
  const charL = sorted[0];
  const charR = sorted[sorted.length - 1] || charL;
  const focus = (focusIdx >= 0 && list[focusIdx]) ? list[focusIdx] : null;
  const midX = (charL.x + charR.x) * 0.5;
  const midZ = (charL.z + charR.z) * 0.5;
  // ==== [V9.5.21] 全景/大远景居中取 lead 中点，不锁单个焦点人物 ====
  const _isWide = /大远景|远景|大全景|全景/.test(size);
  const _useFocus = focus && !_isWide;
  const fx = _useFocus ? focus.x : midX;
  const fz = _useFocus ? focus.z : midZ;

  // Ensure camera stays strictly on 180-deg +Z side of (charL -> charR) line when 2+ chars exist
  const clampAxisSafe = (px, pz) => {
    if(frameList.length < 2) return [px, pz];
    const dx = charR.x - charL.x, dz = charR.z - charL.z;
    if(Math.abs(dx) < 0.05) return [px, Math.max(pz, Math.max(charL.z, charR.z) + 0.6)];
    const lineZ = charL.z + (dz / dx) * (px - charL.x);
    return [px, Math.max(pz, lineZ + 0.55)];
  };

  let camY = 1.65;
  let sx = fx, sz = fz + baseZ;
  let look = [fx, 1.36, fz];
  let povObserverIdx = -1;

  if(angle === '双人正面'){
    camY = 1.60; sx = midX; sz = Math.max(2.9, midZ + baseZ);
    look = [midX, 1.35, midZ];
  } else if(angle === '过左肩' || angle === '过右肩' || angle === '反打'){
    const shootRight = (angle === '过左肩') ? true : ((angle === '过右肩') ? false : (focus ? (focus.x > midX) : ((srsParity || 1) > 0)));
    const fg = shootRight ? charL : charR;
    const tg = shootRight ? charR : charL;
    const _fgK = 0.25 + 0.75 * (fg.pScale || 1);
    const _tgK = 0.25 + 0.75 * (tg.pScale || 1);
    camY = Math.max(0.72, +(1.56 * _fgK).toFixed(2));
    look = [tg.x, +(1.42 * _tgK).toFixed(2), tg.z];
    if(frameList.length >= 2 && Math.hypot(tg.x - fg.x, tg.z - fg.z) > 0.25){
      const vx = fg.x - tg.x, vz = fg.z - tg.z;
      const vm = Math.hypot(vx, vz) || 1;
      const ux = vx / vm, uz = vz / vm; // from target toward foreground shoulder
      // Scale total distance with baseZ so 全景 vs 特写 changes framing clearly
      const otsDist = Math.max(1.45, Math.min(5.6, baseZ * 0.92));
      const sideOffset = Math.max(0.75, 0.95 * Math.sqrt(sizeFactor));
      // Normal pointing toward +Z side of axis
      let nx = -uz, nz = ux;
      if(nz < 0){ nx = -nx; nz = -nz; }
      const rawX = tg.x + ux * otsDist + nx * sideOffset;
      const rawZ = tg.z + uz * otsDist + nz * sideOffset;
      [sx, sz] = clampAxisSafe(rawX, rawZ);
    } else {
      sx = (shootRight ? -0.6 : 0.6) * sizeFactor + fx;
      sz = fz + Math.max(1.45, baseZ * 0.92);
    }
  } else if(angle === '左前45度'){
    camY = 1.62;
    [sx, sz] = clampAxisSafe(fx - baseZ * 0.68, fz + baseZ * 0.74);
    look = [fx, 1.38, fz];
  } else if(angle === '右前45度'){
    camY = 1.62;
    [sx, sz] = clampAxisSafe(fx + baseZ * 0.68, fz + baseZ * 0.74);
    look = [fx, 1.38, fz];
  } else if(angle === '正侧90度'){
    camY = 1.58;
    [sx, sz] = clampAxisSafe(midX + Math.max(1.8, baseZ * 0.92), midZ + 0.65);
    look = [midX, 1.35, midZ];
  } else if(angle === '顶拍'){
    camY = Math.max(4.4, baseZ * 1.18);
    [sx, sz] = clampAxisSafe(midX, midZ + 0.65);
    look = [midX, 0.85, midZ];
  } else if(angle === '微俯'){
    camY = 2.25;
    [sx, sz] = clampAxisSafe(fx + 0.45, fz + Math.max(1.6, baseZ * 0.92));
    look = [fx, 1.28, fz];
  } else if(angle === '俯拍'){
    camY = 2.95;
    [sx, sz] = clampAxisSafe(fx + 0.55, fz + Math.max(1.7, baseZ * 0.90));
    look = [fx, 1.18, fz];
  } else if(angle === '低机位贴地'){
    camY = 0.38;
    [sx, sz] = clampAxisSafe(fx + 0.35, fz + Math.max(1.6, baseZ * 0.85));
    look = [fx, 1.52, fz];
  } else if(angle === '微仰'){
    camY = 1.35;
    [sx, sz] = clampAxisSafe(fx - 0.35, fz + Math.max(1.6, baseZ * 0.92));
    look = [fx, 1.44, fz];
  } else if(angle === '仰拍'){
    camY = 0.92;
    [sx, sz] = clampAxisSafe(fx - 0.45, fz + Math.max(1.6, baseZ * 0.90));
    look = [fx, 1.50, fz];
  } else if(angle === '第一人称POV'){
    if(list.length === 1){
      const obs = list[0];
      povObserverIdx = 0;
      const _obsK = 0.25 + 0.75 * (obs.pScale || 1);
      camY = Math.max(0.65, +(1.62 * _obsK).toFixed(2));
      const ry = (typeof obs.rotY === 'number') ? obs.rotY : 0;
      sx = obs.x; sz = obs.z;
      look = [obs.x + Math.sin(ry) * 3.2, Math.max(0.60, +(1.54 * _obsK).toFixed(2)), obs.z + Math.cos(ry) * 3.2];
    } else {
      const observer = (focus && focus.x > midX) ? charL : charR;
      const target = (observer === charL) ? charR : charL;
      povObserverIdx = list.indexOf(observer);
      const _obsK = 0.25 + 0.75 * (observer.pScale || 1);
      const _tgK = 0.25 + 0.75 * (target.pScale || 1);
      camY = Math.max(0.65, +(1.62 * _obsK).toFixed(2));
      sx = observer.x; sz = observer.z;
      if(Math.hypot(target.x - observer.x, target.z - observer.z) > 0.3){
        look = [target.x, Math.max(0.60, +(1.54 * _tgK).toFixed(2)), target.z];
      } else {
        const ry = (typeof observer.rotY === 'number') ? observer.rotY : 0;
        look = [observer.x + Math.sin(ry) * 3.2, Math.max(0.60, +(1.54 * _obsK).toFixed(2)), observer.z + Math.cos(ry) * 3.2];
      }
    }
  } else if(angle === '背影视角'){
    const sub = focus || charL;
    const ry = (typeof sub.rotY === 'number') ? sub.rotY : 0;
    const fdx = Math.sin(ry), fdz = Math.cos(ry);
    const backD = Math.max(1.6, baseZ * 0.65);
    camY = 1.62;
    sx = sub.x - fdx * backD;
    sz = sub.z - fdz * backD;
    look = [sub.x + fdx * 2.2, 1.42, sub.z + fdz * 2.2];
  } else {
    // 平视
    [sx, sz] = clampAxisSafe(fx, fz + baseZ);
  }

  // ==== [V9.5.21] 机位侧：绕 lead 中点旋转机位，体现「南面主轴 / 东侧廊柱 / 门槛内侧」换机位硬切 ====
  const _sb = pv3dSideBias(sideHint);
  if(_sb.yaw || _sb.dist !== 1){
    const cx = midX, cz = midZ;
    const dx = (sx - cx) * _sb.dist, dz = (sz - cz) * _sb.dist;
    const cs = Math.cos(_sb.yaw), sn = Math.sin(_sb.yaw);
    [sx, sz] = clampAxisSafe(cx + dx * cs - dz * sn, cz + dx * sn + dz * cs);
  }
  // Compute 3D optical unit vector u = normalize(look - camStart) & horizontal right vector r
  let ex = sx, ey = camY, ez = sz;
  let lookEnd = [look[0], look[1], look[2]];
  const vx = look[0] - sx, vy = look[1] - camY, vz = look[2] - sz;
  const dist0 = Math.hypot(vx, vy, vz) || 1;
  const ux = vx / dist0, uy = vy / dist0, uz = vz / dist0;
  // Horizontal right vector = normalize(cross(u, [0,1,0])) = (-uz, 0, ux)
  const hm = Math.hypot(ux, uz);
  const rx = hm > 0.08 ? (-uz / hm) : 1;
  const rz = hm > 0.08 ? (ux / hm) : 0;

  const mv = String(move || '缓推');
  let curve = 'linear', curveTag = '', orbitR = Math.max(2.3, baseZ * 0.88);
  const minDist = (angle === '第一人称POV') ? 0.55 : 0.85;

  if(/360|全景环绕/.test(mv)){ curve = 'orbit360'; curveTag = '360°真圆弧环绕'; }
  else if(/180|半环绕|弧形环绕/.test(mv)){ curve = 'orbit180'; curveTag = '180°真圆弧环绕'; }
  else if(/环绕|绕拍/.test(mv)){ curve = 'orbit90'; curveTag = '90°弧形环绕'; }
  else if(/希区柯克|推拉变焦|滑动变焦|眩晕变焦/.test(mv)){ curve = 'dolly_zoom'; curveTag = '希区柯克变焦'; }
  else if(/急速推|暴冲|变速急推|急推|冲镜/.test(mv)){
    curve = 'crash_push'; curveTag = '变速急推+硬刹';
    const pullBack = (angle === '第一人称POV') ? 0.0 : Math.min(1.6, baseZ * 0.35);
    sx -= ux * pullBack; camY = Math.max(0.35, camY - uy * pullBack); sz -= uz * pullBack;
    const totalD = Math.hypot(look[0] - sx, look[1] - camY, look[2] - sz) || 1;
    const stepIn = Math.max(0.55, Math.min(totalD - minDist, totalD * 0.52));
    ex = sx + ux * stepIn; ey = Math.max(0.35, camY + uy * stepIn); ez = sz + uz * stepIn;
  }
  else if(/急速拉|暴拉|急拉/.test(mv)){
    curve = 'crash_pull'; curveTag = '变速急拉';
    const stepOut = Math.max(1.5, baseZ * 0.65);
    ex = sx - ux * stepOut; ey = Math.max(0.35, camY - uy * stepOut); ez = sz - uz * stepOut;
  }
  else if(/俯冲/.test(mv)){ curve = 'dive_in'; curveTag = '高空抛物线俯冲'; }
  else if(/摇臂|升降/.test(mv)){ curve = 'crane_up'; curveTag = '大摇臂拉升'; }
  else if(/甩镜|急摇|疾甩|甩摇/.test(mv)){ curve = 'whip_pan'; curveTag = '高加速甩镜'; }
  else if(/拉焦|移焦|焦点转移|焦点纵深拉移|轨迹跟焦|变焦/.test(mv)){
    // 焦点转移 / 光学变焦：机位不动，焦段变化（不拉机位移）
    curveTag = '焦点转移'; ex = sx; ey = camY; ez = sz;
  }
  else if(/定格|定镜|顿帧|微停顿|凝固|凝住/.test(mv)){
    curveTag = '定格'; ex = sx; ey = camY; ez = sz;
  }
  else if(/固定|静止|不动|静态/.test(mv)){
    // Exact static tripod lock: 0.00m drift
    ex = sx; ey = camY; ez = sz;
  }
  else if(/手持|微晃|轻晃|微漂|漂移/.test(mv)){
    curveTag = '手持微晃';
    ex = sx + rx * 0.08; ey = Math.max(0.35, camY + 0.05); ez = sz + rz * 0.08;
  }
  else if(/俯仰|上摇|下摇|仰摇|俯摇/.test(mv)){
    const tiltSpan = Math.min(0.9, Math.max(0.4, dist0 * 0.22));
    const up = /上摇|仰摇/.test(mv) ? 1 : -1;
    look = [look[0], look[1] - up * tiltSpan * 0.5, look[2]];
    lookEnd = [look[0], look[1] + up * tiltSpan, look[2]];
    ex = sx; ey = camY; ez = sz;
  }
  else if(mv.includes('缓推')){
    const step = Math.max(0.25, Math.min(0.65, Math.max(0, dist0 - minDist) * 0.45));
    ex = sx + ux * step; ey = Math.max(0.35, camY + uy * step); ez = sz + uz * step;
  }
  else if(mv.includes('推')){
    const step = Math.max(0.35, Math.min(1.15, Math.max(0, dist0 - minDist) * 0.62));
    ex = sx + ux * step; ey = Math.max(0.35, camY + uy * step); ez = sz + uz * step;
  }
  else if(mv.includes('拉')){
    const step = Math.max(0.75, Math.min(1.35, dist0 * 0.36));
    ex = sx - ux * step; ey = Math.max(0.35, camY - uy * step); ez = sz - uz * step;
  }
  else if(mv.includes('横摇')){
    // Pan: keep tripod anchored, sweep look target horizontally along camera-right vector
    const panSpan = Math.min(1.35, Math.max(0.65, dist0 * 0.32));
    look = [look[0] - rx * panSpan * 0.5, look[1], look[2] - rz * panSpan * 0.5];
    lookEnd = [look[0] + rx * panSpan, look[1], look[2] + rz * panSpan];
    ex = sx; ey = camY; ez = sz;
  }
  else if(/侧移|横移|平移|斜移|前移|后移|跟拍|跟移|跟随|跟摇|侧跟|短跟|背跟|前景掠过/.test(mv)){
    // Truck/Crab: translate camera + look laterally along camera-right vector
    const shift = 0.55;
    sx -= rx * shift; sz -= rz * shift;
    ex = sx + rx * (shift * 2); ez = sz + rz * (shift * 2);
    look = [look[0] - rx * shift * 0.5, look[1], look[2] - rz * shift * 0.5];
    lookEnd = [look[0] + rx * shift, look[1], look[2] + rz * shift];
  }

  // ==== [V9.5.21] 姿态压矮（坐/蹲/跪/躺）后，非 OTS/POV 镜头 look 高度随焦点下移，且平视类机位 camY 同步压低保持真平视 ====
  const _fScale = _useFocus ? (focus.pScale || 1) : 1;
  const _isOtsOrPov = (angle === '过左肩' || angle === '过右肩' || angle === '反打' || angle === '第一人称POV');
  if(!_isOtsOrPov && _fScale < 0.999){
    const _k = 0.25 + 0.75 * _fScale;
    look[1] = +(look[1] * _k).toFixed(2);
    if(lookEnd) lookEnd[1] = +(lookEnd[1] * _k).toFixed(2);
    if(angle === '平视' || angle === '左前45度' || angle === '右前45度' || angle === '正侧90度' || angle === '背影视角'){
      camY = Math.max(0.62, +(camY * _k).toFixed(2));
      ey = Math.max(0.62, +(ey * _k).toFixed(2));
    }
  }
  // ==== [V9.5.21] 运镜终点同受轴线安全约束：跟拍/横移等不得把 camEnd 推过 180° 轴线 ====
  if(angle !== '第一人称POV' && angle !== '背影视角' && angle !== '顶拍'
     && curve !== 'orbit360' && curve !== 'orbit180' && curve !== 'orbit90'){
    [ex, ez] = clampAxisSafe(ex, ez);
  }
  if(rollMode === 'roll360') curveTag = (curveTag ? curveTag + '+' : '') + '360°失重滚转';
  else if(rollMode === 'dutch') curveTag = (curveTag ? curveTag + '+' : '') + '荷兰角';
  if(hasShake) curveTag = (curveTag ? curveTag + '+' : '') + '重击震屏';

  // [V9.5.21] 室内机位防穿墙软限幅（保持所有广角/全景在房间安全半径内）
  sx = Math.round(Math.max(-4.15, Math.min(4.15, sx)) * 100) / 100;
  ex = Math.round(Math.max(-4.15, Math.min(4.15, ex)) * 100) / 100;
  sz = Math.round(Math.max(-3.65, Math.min(4.35, sz)) * 100) / 100;
  ez = Math.round(Math.max(-3.65, Math.min(4.35, ez)) * 100) / 100;
  return { focal, fov, curve, curveTag, orbitR, povObserverIdx, camStart: [sx, camY, sz], camEnd: [ex, ey, ez], look, lookEnd };
}

// ==== [V9.5.21] 身份稳定配色 + 机位侧偏移 ====
const PV3D_LEAD_COLORS = [
  [0x3b6790,0x38bdf8],[0x2c363f,0xf59e0b],[0xb84a39,0xf87171],[0x4f6d52,0x4ade80],
  [0x5b4a8a,0xa78bfa],[0x2f6f6b,0x2dd4bf],[0x8a5a2b,0xfbbf24],[0x8a3b6b,0xf472b6]
];
const PV3D_CROWD_COLOR = [0xcbd5e1, 0x94a3b8];
function pv3dCharKey(c){
  const m = String((c && c.info) || '').match(/@((?:CHR|GRP)[-_0-9A-Za-z]+)/i);
  return m ? m[1].toUpperCase() : String((c && c.name) || '');
}
function pv3dSideBias(sideHint){
  const t = String(sideHint || '');
  let yaw = 0, dist = 1;
  if(/东侧|东廊|东面|右廊|右侧/.test(t)) yaw = -0.60;
  else if(/西侧|西廊|西面|左廊|左侧/.test(t)) yaw = 0.60;
  else if(/门槛内|门槛侧|门内|阶内/.test(t)){ yaw = 0.30; dist = 0.82; }
  else if(/北面|后墙|背面/.test(t)) yaw = 0.45;
  return { yaw, dist };
}
const PV3D_COMPAT = {
  // [V9.5.21] 逐条对齐 Skill validate_prompt.py C20n（同源反向对齐：工作台不再比机检严）
  // 每条禁令都对应 C20n 的一句断言：高空俯冲/大摇臂/POV/双人正面/顶拍 的景别与机位冲突
  moves: {
    '高空俯冲': { sizes: ['大远景','全景','中全景'], defaultSize: '全景', banAngles: ['第一人称POV','低机位贴地','过左肩','过右肩','双人正面'], defaultAngle: '俯拍', reason: '高空俯冲须从大远景/全景/中全景起幅，且不与 POV/低机位贴地/过肩/双人正面同用（C20n）' },
    '大摇臂拉升': { sizes: ['大远景','全景','中全景','中景','中近景','近景'], defaultSize: '中景', banAngles: ['第一人称POV'], defaultAngle: '平视', reason: '大摇臂拉升不宜特写/大特写起幅，且不与 POV 同用（C20n）' },
    '360度环绕': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: ['第一人称POV'], defaultAngle: '平视', reason: 'POV 不可配环绕（C20n）' },
    '180度环绕': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: ['第一人称POV'], defaultAngle: '平视', reason: 'POV 不可配环绕（C20n）' },
    '弧形环绕': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: ['第一人称POV'], defaultAngle: '平视', reason: 'POV 不可配环绕（C20n）' },
    '希区柯克变焦': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banAngles: ['第一人称POV'], defaultAngle: '平视', reason: 'POV 不可配希区柯克变焦（C20n）' },
    '甩镜': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '通用运镜，全档位可用' },
    '缓推': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '缓推为通用微运镜，全档位可用' },
    '推近': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '推近为通用运镜，全档位可用' },
    '拉远': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '拉远为通用运镜，全档位可用' },
    '横摇': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '横摇为通用运镜，全档位可用' },
    '横移': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '横移为通用运镜，全档位可用' },
    '侧移': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '侧移为通用运镜，全档位可用' },
    '跟拍': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '跟拍为通用运镜，全档位可用' },
    '手持': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '手持为通用运镜，全档位可用' },
    '俯仰': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '俯仰（上摇/下摇）为通用运镜，全档位可用' },
    '升降': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '升降为通用运镜，全档位可用' },
    '拉焦': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '移焦（焦点转移）为通用运镜，全档位可用' },
    '光学变焦': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '光学变焦为通用运镜，全档位可用' },
    '固定': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '固定机位全档位可用' },
    '定格': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '定格（时间技法）全档位可用' },
    '急速推进': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '急速推进为通用运镜，全档位可用' },
    '急速拉远': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banAngles: [], defaultAngle: '平视', reason: '急速拉远为通用运镜，全档位可用' }
  },
  angles: {
    '第一人称POV': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '近景', banMoves: ['360度环绕','180度环绕','弧形环绕','高空俯冲','大摇臂拉升','希区柯克变焦'], defaultMove: '缓推', reason: 'POV 不可配脱离人眼的环绕/俯冲/摇臂/希区柯克（C20n）' },
    '双人正面': { sizes: ['大远景','全景','中全景','中景','中近景'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '双人正面同框需容纳两人肩距，近景/特写/大特写必然裁出画外（C20n）' },
    '过左肩': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banMoves: ['高空俯冲'], defaultMove: '缓推', reason: '过肩机位与高空俯冲物理冲突（C20n）' },
    '过右肩': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banMoves: ['高空俯冲'], defaultMove: '缓推', reason: '过肩机位与高空俯冲物理冲突（C20n）' },
    '低机位贴地': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中全景', banMoves: ['高空俯冲'], defaultMove: '缓推', reason: '低机位贴地与高空俯冲物理冲突（C20n）' },
    '顶拍': { sizes: ['大远景','全景','中全景','中景','中近景','近景'], defaultSize: '全景', banMoves: [], defaultMove: '缓推', reason: '顶拍（上帝视角）人物戏不宜特写/大特写（C20n）' },
    '平视': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '平视为通用机位，全档位可用' },
    '反打': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banMoves: [], defaultMove: '缓推', reason: '反打为通用机位，全档位可用' },
    '左前45度': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banMoves: [], defaultMove: '缓推', reason: '45°斜侧为通用机位，全档位可用' },
    '右前45度': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banMoves: [], defaultMove: '缓推', reason: '45°斜侧为通用机位，全档位可用' },
    '正侧90度': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中近景', banMoves: [], defaultMove: '缓推', reason: '正侧90°为通用机位，全档位可用' },
    '微俯': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '微俯为通用机位，全档位可用' },
    '俯拍': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '俯拍为通用机位，全档位可用' },
    '微仰': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '微仰为通用机位，全档位可用' },
    '仰拍': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '仰拍为通用机位，全档位可用' },
    '背影视角': { sizes: ['大远景','全景','中全景','中景','中近景','近景','特写','大特写'], defaultSize: '中景', banMoves: [], defaultMove: '缓推', reason: '背影视角为通用机位，全档位可用' }
  }
};

function pv3dNormalizeMove(m){
  const s = String(m || '').trim();
  if(!s) return '缓推';
  if(/360/.test(s)) return '360度环绕';
  if(/180|半环绕/.test(s)) return '180度环绕';
  // [V9.5.21] 先查与 Skill CAM_FAMILIES 同源的精确词 → 归到规范运镜
  const fam = PV3D_CAM_FAMILIES[s];
  if(fam){
    if(fam === '推') return /缓推|慢推|轻推|微推/.test(s) ? '缓推' : '推近';
    if(fam === '横移') return /侧移/.test(s) ? '侧移' : '横移';
    if(fam === '升降') return '升降';
    const c = PV3D_FAM_CANON[fam];
    if(c) return c;
  }
  // 兜底：老版未入族的写法
  if(/弧形环绕|环绕|绕拍|环移|陀螺/.test(s)) return '弧形环绕';
  if(/希区柯克|推拉变焦|滑动变焦|眩晕变焦/.test(s)) return '希区柯克变焦';
  if(/急速推|暴冲|变速急推|急推|冲镜/.test(s)) return '急速推进';
  if(/急速拉|暴拉|急拉/.test(s)) return '急速拉远';
  if(/俯冲/.test(s)) return '高空俯冲';
  if(/摇臂|升降/.test(s)) return '大摇臂拉升';
  if(/甩镜|甩摇|急摇|疾甩/.test(s)) return '甩镜';
  if(/拉焦|移焦|焦点/.test(s)) return '拉焦';
  if(/跟拍|跟移|跟随|跟摇/.test(s)) return '跟拍';
  if(/横摇|平摇|摇镜|摇摄/.test(s)) return '横摇';
  if(/侧移/.test(s)) return '侧移';
  if(/横移|平移|斜移|前移|后移|前景掠过/.test(s)) return '横移';
  if(/俯仰|上摇|下摇|仰摇|俯摇/.test(s)) return '俯仰';
  if(/固定|静止|不动|静态/.test(s)) return '固定';
  if(/手持|微晃|轻晃|漂移/.test(s)) return '手持';
  if(/定格|定镜|顿帧|微停顿|凝固|凝住/.test(s)) return '定格';
  if(/光学变焦|变焦/.test(s)) return '光学变焦';
  if(/推/.test(s)) return '推近';
  if(/拉/.test(s)) return '拉远';
  if(/横摇|摇/.test(s)) return '横摇';
  return '缓推';
}

function pv3dCheckCombo(angleRaw, sizeRaw, moveRaw, priority, focalRaw){
  const angle = pv3dNormalizeAngle(angleRaw);
  const size = pv3dNormalizeSize(sizeRaw);
  const move = pv3dNormalizeMove(moveRaw);
  const issues = [];
  let fixAngle = angle, fixSize = size, fixMove = move;
  let fixFocal = (focalRaw !== undefined && focalRaw !== null && focalRaw !== '') ? parseInt(focalRaw, 10) : undefined;
  if(isNaN(fixFocal)) fixFocal = undefined;
  const aRule = PV3D_COMPAT.angles[angle];
  const mRule = PV3D_COMPAT.moves[move];

  // [V9.5.21] 未建模组合如实标注，不再用「物理合理」冒充通过
  if(!aRule || !mRule){
    return { ok: true, modeled: false, issues: [], fix: { angle: fixAngle, size: fixSize, move: fixMove, focal: fixFocal }, allowedSizes: null };
  }

  // 1) Angle vs Move conflict
  const angleBansMove = aRule.banMoves && aRule.banMoves.includes(move);
  const moveBansAngle = mRule.banAngles && mRule.banAngles.includes(angle);
  if(angleBansMove || moveBansAngle){
    issues.push(priority === 'move' && mRule ? mRule.reason : (aRule ? aRule.reason : mRule.reason));
    if(priority === 'move' && mRule && mRule.defaultAngle){ fixAngle = mRule.defaultAngle; }
    else if(aRule && aRule.defaultMove){ fixMove = aRule.defaultMove; }
    else if(mRule && mRule.defaultAngle){ fixAngle = mRule.defaultAngle; }
  }

  // 2) Size compatibility with resolved (fixAngle, fixMove)
  const faRule = PV3D_COMPAT.angles[fixAngle];
  const fmRule = PV3D_COMPAT.moves[fixMove];
  const allowedByA = faRule ? faRule.sizes : null;
  const allowedByM = fmRule ? fmRule.sizes : null;
  let allowedSizes = null;
  if(allowedByA && allowedByM){
    allowedSizes = allowedByA.filter(x => allowedByM.includes(x));
  } else {
    allowedSizes = allowedByM || allowedByA;
  }
  if(allowedSizes && allowedSizes.length && !allowedSizes.includes(fixSize)){
    if(fmRule && allowedByM && !allowedByM.includes(fixSize)){
      issues.push(fmRule.reason);
      fixSize = allowedSizes.includes(fmRule.defaultSize) ? fmRule.defaultSize : allowedSizes[0];
    } else if(faRule && allowedByA && !allowedByA.includes(fixSize)){
      issues.push(faRule.reason);
      fixSize = allowedSizes.includes(faRule.defaultSize) ? faRule.defaultSize : allowedSizes[0];
    }
  }

  // 3) 焦段 × 景别（同源 Skill C20n：全景/远景不可配 85mm+，特写/大特写不可配 24mm-）
  if(fixFocal !== undefined){
    if((fixSize === '大远景' || fixSize === '全景') && fixFocal >= 85){
      issues.push(`「${fixSize}+${fixFocal}mm」全景/远景与长焦85mm以上矛盾`);
      fixFocal = pv3dDefaultFocal(fixSize);
    } else if(fixSize === '大特写' && fixFocal <= 24){
      issues.push(`「${fixSize}+${fixFocal}mm」大特写与超广角24mm矛盾（C20n）`);
      fixFocal = pv3dDefaultFocal(fixSize);
    }
  }

  const uniqIssues = [...new Set(issues)];
  return { ok: uniqIssues.length === 0, modeled: true, issues: uniqIssues, fix: { angle: fixAngle, size: fixSize, move: fixMove, focal: fixFocal }, allowedSizes };
}

function pv3dRefreshDropdownCompat(angleRaw, moveRaw){
  const selS = document.getElementById('pv3dEditSize');
  const selM = document.getElementById('pv3dEditMove');
  const selA = document.getElementById('pv3dEditAngle');
  if(!selS || !selM || !selA) return;
  const angle = pv3dNormalizeAngle(angleRaw);
  const move = pv3dNormalizeMove(moveRaw);
  const aRule = PV3D_COMPAT.angles[angle];
  const mRule = PV3D_COMPAT.moves[move];

  // Allowed sizes = intersection of active angle & move size ranges
  const allowedSizes = (aRule && mRule) ? aRule.sizes.filter(x => mRule.sizes.includes(x)) : (mRule ? mRule.sizes : (aRule ? aRule.sizes : null));
  [...selS.options].forEach(o=>{
    if(!o.dataset.baseLabel) o.dataset.baseLabel = o.textContent;
    const ok = !allowedSizes || allowedSizes.includes(o.value);
    o.disabled = !ok;
    const tag = (mRule && !mRule.sizes.includes(o.value)) ? move : angle;
    o.textContent = ok ? o.dataset.baseLabel : `${o.dataset.baseLabel}（${tag}不可用）`;
  });

  // Disable moves banned by current angle
  [...selM.options].forEach(o=>{
    if(!o.dataset.baseLabel) o.dataset.baseLabel = o.textContent;
    const ok = !(aRule && aRule.banMoves && aRule.banMoves.includes(o.value));
    o.disabled = !ok;
    o.textContent = ok ? o.dataset.baseLabel : `${o.dataset.baseLabel}（${angle}不可用）`;
  });

  // Disable angles banned by current move
  [...selA.options].forEach(o=>{
    if(!o.dataset.baseLabel) o.dataset.baseLabel = o.textContent;
    const ok = !(mRule && mRule.banAngles && mRule.banAngles.includes(o.value));
    o.disabled = !ok;
    o.textContent = ok ? o.dataset.baseLabel : `${o.dataset.baseLabel}（${move}不可用）`;
  });
}

function pv3dAutoFixCombo(){
  const sh = pv3dShotAt(PV3D.time);
  if(!sh) return;
  const chk = pv3dCheckCombo(sh.angle, sh.size, sh.move, 'move', sh.focal);
  if(chk.ok){ toast(chk.modeled === false ? '该组合未建模，暂无物理规则可校验' : '当前镜头搭配已符合摄影物理规范'); return; }
  const selS = document.getElementById('pv3dEditSize');
  const selM = document.getElementById('pv3dEditMove');
  const selA = document.getElementById('pv3dEditAngle');
  if(selS) selS.value = chk.fix.size;
  if(selM) selM.value = chk.fix.move;
  if(selA) selA.value = chk.fix.angle;
  pv3dLiveTuneShot('fix');
  pv3dWriteBackShotPrompt();
  toast(`已自动修正为合理搭配：${chk.fix.size} · ${(chk.fix.focal ? chk.fix.focal + 'mm · ' : '')}${chk.fix.angle} · ${chk.fix.move}（请确认下方 Diff 写回）`);
}

function pv3dSyncTuneControls(sh){
  if(typeof pv3dCancelDiff === 'function') pv3dCancelDiff();
  const selS = document.getElementById('pv3dEditSize');
  const selM = document.getElementById('pv3dEditMove');
  const selA = document.getElementById('pv3dEditAngle');
  const cbD = document.getElementById('pv3dEditDutch');
  const cbR = document.getElementById('pv3dEditRoll360');
  const cbK = document.getElementById('pv3dEditShake');
  const dt = document.getElementById('pv3dDirtyTag');
  if(!selS || !selM || !sh) return;
  const normSize = pv3dNormalizeSize(sh.size);
  if([...selS.options].some(o=>o.value === normSize)) selS.value = normSize;
  if([...selM.options].some(o=>o.value === sh.move)) selM.value = sh.move;
  else {
    const mapCurve = { orbit360:'360度环绕', orbit180:'180度环绕', orbit90:'弧形环绕', crash_push:'急速推进', crash_pull:'急速拉远', dolly_zoom:'希区柯克变焦', dive_in:'高空俯冲', crane_up:'大摇臂拉升', whip_pan:'甩镜' };
    const mvRaw = String(sh.move || '');
    const canonM = pv3dNormalizeMove(sh.move);
    selM.value = mapCurve[sh.curve] || ([...selM.options].some(o=>o.value === canonM) ? canonM : '缓推');
  }
  if(selA){
    const normA = pv3dNormalizeAngle(sh.angle);
    if([...selA.options].some(o=>o.value === normA)) selA.value = normA;
  }
  if(cbD) cbD.checked = sh.rollMode === 'dutch';
  if(cbR) cbR.checked = sh.rollMode === 'roll360';
  if(cbK) cbK.checked = !!sh.hasShake;
  if(dt) dt.style.display = sh.dirty ? 'inline-block' : 'none';
  pv3dRefreshDropdownCompat(selA ? selA.value : sh.angle, selM.value);
}

function pv3dApplyShotCamParams(sh, size, move, rollMode, hasShake, angle, focalOverride){
  const useAngle = angle || sh.angle || '平视';
  // [V9.5.21] 景别没变时保留原焦段（旧版不传 focalOverride，85mm 会被按景别重算回 35mm）
  const keepFocal = (focalOverride !== undefined && focalOverride) ? focalOverride : ((size === sh.size && sh.focal) ? sh.focal : undefined);
  const pose = pv3dComputeCameraPose(useAngle, size, move, rollMode, hasShake, sh.chars, sh.focusIdx, sh.srsParity, keepFocal, (PV3D.sideBySeg || {})[sh.segNo]);
  sh.size = size; sh.angle = useAngle; sh.focal = pose.focal; sh.fov = pose.fov; sh.move = move;
  sh.curve = pose.curve; sh.curveTag = pose.curveTag; sh.orbitR = pose.orbitR;
  sh.rollMode = rollMode; sh.hasShake = !!hasShake;
  sh.camStart = pose.camStart; sh.camEnd = pose.camEnd; sh.look = pose.look;
  sh.lookEnd = pose.lookEnd || pose.look; sh.povObserverIdx = pose.povObserverIdx !== undefined ? pose.povObserverIdx : -1;
  return sh;
}

function pv3dLiveTuneShot(changedField){
  const sh = pv3dShotAt(PV3D.time);
  if(!sh) return;
  const selS = document.getElementById('pv3dEditSize');
  const selM = document.getElementById('pv3dEditMove');
  const selA = document.getElementById('pv3dEditAngle');
  let size = selS.value;
  let move = selM.value;
  let angle = selA ? selA.value : (sh.angle || '平视');
  const cbD = document.getElementById('pv3dEditDutch');
  const cbR = document.getElementById('pv3dEditRoll360');
  const cbK = document.getElementById('pv3dEditShake');
  let rollMode = '';
  if(cbR && cbR.checked && sh.rollMode !== 'roll360'){ rollMode = 'roll360'; if(cbD) cbD.checked = false; }
  else if(cbD && cbD.checked){ rollMode = 'dutch'; if(cbR) cbR.checked = false; }
  else if(cbR && cbR.checked){ rollMode = 'roll360'; }
  const hasShake = !!(cbK && cbK.checked);

  // Cinematography physics coupling check & auto-alignment
  const priority = (changedField === 'move') ? 'move' : 'angle';
  const candFocal = (size === sh.size && sh.focal) ? sh.focal : pv3dDefaultFocal(size);
  const chk = pv3dCheckCombo(angle, size, move, priority, candFocal);
  let autoNote = '';
  let fixFocal = undefined;
  if(!chk.ok){
    const changes = [];
    if(chk.fix.angle !== angle){ changes.push(`机位→${chk.fix.angle}`); angle = chk.fix.angle; if(selA) selA.value = angle; }
    if(chk.fix.size !== size){ changes.push(`景别→${chk.fix.size}`); size = chk.fix.size; selS.value = size; }
    if(chk.fix.move !== move){ changes.push(`运镜→${chk.fix.move}`); move = chk.fix.move; selM.value = move; }
    if(chk.fix.focal && chk.fix.focal !== candFocal){ changes.push(`焦段→${chk.fix.focal}mm`); fixFocal = chk.fix.focal; }
    if(changes.length) autoNote = `（已联动纠偏：${changes.join('、')}）`;
  }
  pv3dRefreshDropdownCompat(angle, move);

  pv3dApplyShotCamParams(sh, size, move, rollMode, hasShake, angle, fixFocal);
  sh.dirty = true;
  if(PV3D.mode !== 'director') pv3dSetMode('director');
  PV3D.lastShotKey = '';
  pv3dSeek(sh.start);
  PV3D.playing = true;
  const pb = document.getElementById('pv3dPlayBtn');
  if(pb) pb.textContent = '⏸ 暂停';
  toast(`实时预览：${sh.size} · ${sh.angle} · ${sh.curveTag || sh.move}${autoNote || '（满意后点「预览 Diff 并写回本镜」）'}`);
}

function pv3dBuildUpdatedLine(oldLine, sh){
  const full = String(oldLine || '');
  const dlgIdx = full.search(/[“「"]/);
  const nonDlg = dlgIdx >= 0 ? full.slice(0, dlgIdx) : full;
  const tail = dlgIdx >= 0 ? full.slice(dlgIdx) : '';

  // Isolate the camera-spec header before the first narrative clause separator (comma/semicolon/period)
  // so words like "手持茶杯" / "背影冷峻" / "从侧面端起" inside action descriptions are NEVER corrupted.
  const sepIdx = nonDlg.search(/[，,。；;]/);
  let head = sepIdx >= 0 ? nonDlg.slice(0, sepIdx) : nonDlg;
  const body = sepIdx >= 0 ? nonDlg.slice(sepIdx) : '';

  // [V9.5.21] 头三正则与 Skill CAM_FAMILIES 同源（PV3D_MOVE_RE / PV3D_ANGLE_RE）
  const sizeRe = /(大远景|远景|大全景|中全景|全景|中近景|中景|近景|大特写|特写)/;
  const angRe = PV3D_ANGLE_RE;
  const movRe = PV3D_MOVE_RE;

  if(sizeRe.test(head)) head = head.replace(sizeRe, sh.size);
  else head = head.replace(/^(\s*(?:[\[\【]?[\d:.\-–—~至到s秒]+[\]\】]?\s*(?:[:：]\s*)?(?:[\[【]?镜头\d+[\]】]?)?\s*))/, `$1${sh.size} `);

  // 焦段：已有 mm 对齐；缺 mm 时按「景别 · 焦段 · 角度 · 运镜」四要素补在景别后（C33 要求每镜标焦段）
  if(sh.focal){
    if(/\d{2,3}\s*mm/i.test(head)) head = head.replace(/\d{2,3}\s*mm/i, `${sh.focal}mm`);
    else if(sizeRe.test(head)) head = head.replace(sizeRe, `$1 · ${sh.focal}mm`);
  }

  if(sh.angle){
    if(angRe.test(head)) head = head.replace(angRe, sh.angle);
    else if(sh.angle !== '平视') head = head.replace(sizeRe, `$1 ${sh.angle}`);
  }

  if(movRe.test(head)) head = head.replace(movRe, sh.move);
  else head = head.replace(/[\s·]+$/, '') + ' · ' + sh.move;

  head = head.replace(/[（(][^）)]*(?:荷兰角|360[度°]?滚转|失重旋转|重击震屏)[^）)]*[）)]/g, '').replace(/[，,、·\s]*(?:荷兰角|360[度°]?滚转|失重旋转|重击震屏)/g, '');
  const mods = [];
  if(sh.rollMode === 'dutch') mods.push('荷兰角');
  if(sh.rollMode === 'roll360') mods.push('360度滚转');
  if(sh.hasShake) mods.push('重击震屏');
  if(mods.length){
    const modStr = mods.join('、');
    if(movRe.test(head)) head = head.replace(movRe, `$1（${modStr}）`);
    else head = head + `（${modStr}）`;
  }
  return head + body + tail;
}

function pv3dCancelDiff(){
  PV3D.pendingWrite = null;
  const box = document.getElementById('pv3dDiffBox');
  if(box) box.style.display = 'none';
}

function pv3dWriteBackShotPrompt(){
  const sh = pv3dShotAt(PV3D.time);
  if(!sh){ toast('未找到当前镜头'); return; }
  const segs = (BOOT && BOOT.data && BOOT.data.segments) || [];
  const seg = segs.find(s=>Number(s.no ?? s.idx ?? 0) === Number(sh.segNo)) || segs[sh.segNo - 1];
  if(!seg){ toast('未找到对应分镜段落'); return; }
  const raw = seg.raw || seg.body || seg.text || '';
  const lines = raw.split(/\r?\n/);
  if(sh.lineIdx === undefined || sh.lineIdx < 0 || sh.lineIdx >= lines.length){
    toast('当前镜头为默认占位镜，请先在下方分镜里补齐时间轴镜行');
    return;
  }
  const oldLine = lines[sh.lineIdx];
  const newLine = pv3dBuildUpdatedLine(oldLine, sh);
  if(newLine === oldLine){
    sh.dirty = false;
    pv3dSyncTuneControls(sh);
    pv3dCancelDiff();
    toast('本镜提示词与当前白模运镜一致，无需重复写回');
    return;
  }
  const nextLines = lines.slice();
  nextLines[sh.lineIdx] = newLine;
  PV3D.pendingWrite = {
    segNo: sh.segNo,
    shotIdx: sh.idx,
    keepIdx: PV3D.shots.indexOf(sh),
    prevRaw: raw,
    nextRaw: nextLines.join('\n'),
    summary: `${sh.size} · ${sh.angle || '平视'} · ${sh.curveTag || sh.move}`
  };
  const box = document.getElementById('pv3dDiffBox');
  const oEl = document.getElementById('pv3dDiffOld');
  const nEl = document.getElementById('pv3dDiffNew');
  if(box && oEl && nEl){
    oEl.textContent = '− ' + oldLine;
    nEl.textContent = '+ ' + newLine;
    box.style.display = 'block';
  } else {
    pv3dCommitWriteBack();
  }
}

async function pv3dCommitWriteBack(){
  const pw = PV3D.pendingWrite;
  if(!pw){ toast('没有待确认的写回内容'); return; }
  try{
    pushSegUndo(pw.segNo, pw.prevRaw, `白模第${pw.shotIdx}镜调优`);
    await api('/api/save_segment', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({ seg: pw.segNo, text: pw.nextRaw })
    });
    pv3dCancelDiff();
    await refresh();
    if(pw.keepIdx >= 0 && PV3D.shots[pw.keepIdx]){
      pv3dSeek(PV3D.shots[pw.keepIdx].start);
    }
    toast(`已写回段${pw.segNo} 第${pw.shotIdx}镜（${pw.summary}），可随时点「↩ 撤销」恢复`);
  }catch(e){
    toast('写回失败：' + e.message);
  }
}

</script>
<!-- V9.5.0: 整剧多集管理与一键智能拆集弹层 -->
<div id="epModal" class="modal" style="display:none" onclick="if(event.target===this)this.style.display='none'">
  <div class="modal-card" style="width:min(760px,94vw);max-height:86vh;display:flex;flex-direction:column;gap:12px;background:#0f0f12;border:1px solid #26262e">
    <div class="head" style="margin:0;padding-bottom:10px;border-bottom:1px solid #1e1e24">
      <div>
        <strong style="font-size:15px;color:#fafafa">全剧分集管理（支持 10~80 集按集隔离加载）</strong>
        <div style="font-size:12px;color:#71717a;margin-top:2px">每次只加载当前这一集，零卡顿；角色定妆板与音色全剧自动共享，不用每集重传。</div>
      </div>
      <button class="btn sm ghost" onclick="document.getElementById('epModal').style.display='none'">✕</button>
    </div>

    <div class="row" style="gap:8px;flex-wrap:wrap;justify-content:space-between">
      <div class="row" style="gap:6px;flex-wrap:wrap">
        <button class="btn sm accent" onclick="addNewEpisode()">+ 新建下一集</button>
        <button class="btn sm ghost" onclick="importMultiEpFile()">导入多集长剧本（自动拆集）</button>
        <button class="btn sm ghost" onclick="toggleBulkSplitBox()">粘贴多集文本拆集</button>
      </div>
      <input id="epSearchInp" style="width:190px;padding:5px 9px;font-size:12px" placeholder="搜集号 / 标题 / 关键词…" oninput="renderEpModalList()">
    </div>

    <div id="bulkSplitBox" style="display:none;flex-direction:column;gap:8px;padding:12px;border-radius:12px;background:#141418;border:1px solid #26262e">
      <div class="head" style="margin:0">
        <span style="font-size:12px;color:#d4d4d8;font-weight:500">粘贴整本多集剧本（自动按「第1集 / 第2集 / EP01」智能拆分）</span>
        <span id="bulkSplitPreview" class="pill gold" style="font-size:11px">等待粘贴…</span>
      </div>
      <textarea id="bulkSplitTa" rows="6" style="width:100%;font-size:12px;line-height:1.65;padding:9px 11px"
                placeholder="直接把 10~30 集合在一起的长剧本粘贴到这里，系统会自动识别「第1集」「第2集」并拆成独立分集…"
                oninput="previewBulkSplit()"></textarea>
      <div class="row" style="justify-content:flex-end;gap:8px">
        <button class="btn sm ghost" onclick="toggleBulkSplitBox(false)">取消</button>
        <button class="btn sm ghost" onclick="applyBulkSplit('append')">追加到现有分集后</button>
        <button class="btn sm accent" onclick="applyBulkSplit('replace')">一键拆集并载入</button>
      </div>
    </div>

    <div id="epModalList" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:6px;padding-right:2px;min-height:180px"></div>
  </div>
</div>

</body></html>
"""

def make_handler(project: StudioProject):
    has_ffmpeg = shutil.which("ffmpeg") is not None
    detected_jy = detect_local_jianying_dir()
    # ★SEC-02 补漏：本次服务启动生成一次性会话 Token，随首页 HTML 无感注入页面
    _CSRF_TOKEN = secrets.token_hex(16)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, obj, code=200):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, fpath: Path, download_name: str = None):
            data = fpath.read_bytes()
            total = len(data)
            mt = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
            # 2026-12-22 修：支持 HTTP Range（206 分段）——「点分镜镜头直跳对应秒数」依赖视频可 seek。
            # 原实现一律 200 + 整包 Content-Length、无 Accept-Ranges：Chrome 对本地 MP4 判定
            # seekable=[0,0]，给 video.currentTime 赋值会弹回 0（只能从头播）→ 点击镜头像没反应。
            rng = self.headers.get("Range") if getattr(self, "headers", None) else None
            start, end = 0, total - 1
            partial = False
            if rng:
                mm = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
                if mm:
                    s1, s2 = mm.group(1), mm.group(2)
                    if s1 == "" and s2:
                        start = max(0, total - int(s2)); end = total - 1
                    else:
                        start = int(s1 or 0)
                        if s2:
                            end = min(int(s2), total - 1)
                    if start > end or start >= total:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.end_headers()
                        return
                    partial = True
            chunk = data[start:end + 1] if partial else data
            if partial:
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            else:
                self.send_response(200)
            self.send_header("Content-Type", mt)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(chunk)))
            if download_name:
                enc = urllib.parse.quote(download_name)
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{enc}")
            self.end_headers()
            self.wfile.write(chunk)

        def _check_local_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip()
            if not host:
                return True
            return bool(re.match(r"^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", host, re.I))

        def _check_origin(self) -> bool:
            """★SEC-02 补漏：仅放行当前服务端口的本机 Origin，封死跨端口/跨站请求。"""
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return True
            m = re.match(r"^https?://(127\.0\.0\.1|localhost):(\d+)$", origin, re.I)
            return bool(m) and int(m.group(2)) == self.server.server_address[1]

        def _check_csrf(self) -> bool:
            """★SEC-02 补漏：校验后端注入的一次性 Token（页面 fetch 自动附带，用户完全无感）。"""
            return (self.headers.get("X-Studio-Token") or "").strip() == _CSRF_TOKEN

        @staticmethod
        def _mask_state_for_client(st: dict) -> dict:
            out = dict(st)
            api = dict(st.get("api") or {})
            raw_k = str(api.get("api_key") or "")
            if len(raw_k) > 8:
                api["api_key"] = raw_k[:4] + "***" + raw_k[-4:]
                api["has_api_key"] = True
            elif raw_k:
                api["api_key"] = "***"
                api["has_api_key"] = True
            else:
                api["has_api_key"] = False
            out["api"] = api
            return out

        def do_GET(self):
            if not self._check_local_host():
                return self._send_json({"error": "Forbidden: invalid Host header"}, 403)
            if not self._check_origin():
                return self._send_json({"error": "Forbidden: cross-port Origin rejected"}, 403)
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            try:
                if u.path == "/":
                    b = STUDIO_HTML.replace("__STUDIO_CSRF_TOKEN__", _CSRF_TOKEN).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    self.wfile.write(b)
                elif u.path == "/api/jobs":
                    self._send_json({"jobs": project.state.get("jobs", [])})
                elif u.path == "/api/state":
                    self._send_json({
                        "data": project.data,
                        "state": self._mask_state_for_client(project.state),
                        # ★F09/N01 补漏：把后端显式图号映射下发给前端，保证前后端选图同一事实源
                        "fig_alias": project._build_fig_alias_map()[0],
                        "has_ffmpeg": has_ffmpeg,
                        "detected_jianying_dir": detected_jy,
                    })
                elif u.path.startswith("/files/"):
                    parts = u.path.split("/", 3)
                    if len(parts) < 4:
                        return self._send_json({"error": "invalid path"}, 400)
                    folder_map = {"assets": project.assets_dir, "videos": project.videos_dir, "exports": project.exports_dir, "frames": project.frames_dir, "audio": project.audio_dir}
                    base = folder_map.get(parts[2])
                    if not base:
                        return self._send_json({"error": "unknown folder"}, 404)
                    fname = urllib.parse.unquote(parts[3])
                    fpath = _ensure_under(base, base / fname)
                    if not fpath.exists():
                        return self._send_json({"error": "not found"}, 404)
                    self._send_file(fpath)
                elif u.path == "/api/download_seg_pack":
                    seg = int((qs.get("seg") or ["1"])[0])
                    zp = project.build_segment_pack_zip(seg)
                    self._send_file(zp, download_name=zp.name)
                elif u.path == "/api/download_all_seg_packs":
                    zp = project.build_all_segments_pack_zip()
                    self._send_file(zp, download_name=zp.name)
                elif u.path == "/api/export_jianying_zip":
                    res = project.export_jianying_draft(target_root=None)
                    self._send_file(res["zip_path"], download_name=res["zip_name"])
                elif u.path == "/api/export_srt":
                    srt_txt = build_srt(project.state.get("subtitles", []), project.state.get("clips", []))
                    sp = _ensure_under(project.exports_dir, project.exports_dir / f"{project.md_path.stem}_字幕.srt")
                    sp.write_text(srt_txt, encoding="utf-8")
                    self._send_file(sp, download_name=sp.name)
                elif u.path == "/api/export_csv":
                    cp = _ensure_under(project.exports_dir, project.exports_dir / f"{project.md_path.stem}_剪辑时间轴.csv")
                    with cp.open("w", encoding="utf-8-sig", newline="") as f:
                        w = csv.writer(f)
                        w.writerow(["段落", "名称", "原时长(s)", "裁头(s)", "裁尾(s)", "入场转场", "已挂视频文件"])
                        for c in project.state.get("clips", []):
                            w.writerow([c["seg"], c["name"], c["duration"], c.get("trim_start", 0), c.get("trim_end", 0),
                                        c.get("transition", "cut"), project.state["video_files"].get(str(c["seg"]), "")])
                    self._send_file(cp, download_name=cp.name)
                elif u.path == "/api/export_markdown":
                    mp = project.export_markdown()
                    self._send_file(mp, download_name=mp.name)
                elif u.path == "/api/autopilot/status":
                    self._send_json({"ok": True, "autopilot": project.get_autopilot_status()})
                elif u.path == "/api/export_static_html":
                    hp = project.export_static_html()
                    self._send_file(hp, download_name=hp.name)
                else:
                    self._send_json({"error": "not found"}, 404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 400)

        def do_POST(self):
            if not self._check_local_host():
                return self._send_json({"error": "Forbidden: invalid Host header"}, 403)
            if not self._check_origin():
                return self._send_json({"error": f"Forbidden: cross-port Origin rejected ({(self.headers.get('Origin') or '').strip()})"}, 403)
            if not self._check_csrf():
                return self._send_json({"error": "Forbidden: missing or invalid CSRF token"}, 403)
            u = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(u.query)
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b""
            try:
                if u.path == "/api/upload_video":
                    seg = int((qs.get("seg") or ["1"])[0])
                    fname = urllib.parse.unquote((qs.get("filename") or ["seg.mp4"])[0])
                    saved = project.save_video_bytes(seg, fname, raw_body)
                    return self._send_json({"ok": True, "file": saved})
                if u.path == "/api/upload_voice":
                    code = urllib.parse.unquote((qs.get("code") or [""])[0]).strip()
                    fname = urllib.parse.unquote((qs.get("filename") or ["voice.mp3"])[0])
                    if not code:
                        code = project.match_voice_code(fname)
                        if not code:
                            return self._send_json({"ok": False, "error": f"未能按文件名自动识别角色：{fname}（请包含角色编号如 CHR-001 或角色姓名）"}, 400)
                    rec = project.save_voice_bytes(code, fname, raw_body)
                    return self._send_json({"ok": True, "code": code, "voice": rec})

                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
                if u.path == "/api/upload_asset":
                    saved = project.save_asset_bytes(body["code"], body.get("filename", "img.png"), base64.b64decode(body["b64"]))
                    self._send_json({"ok": True, "file": saved})
                elif u.path == "/api/delete_voice":
                    ok_del = project.delete_voice(body["code"])
                    self._send_json({"ok": True, "deleted": ok_del})
                elif u.path == "/api/batch_upload_asset":
                    fn = body.get("filename", "img.png")
                    code = match_filename_to_code(fn, project.data.get("merged_assets", []))
                    saved = project.save_asset_bytes(code, fn, base64.b64decode(body["b64"]))
                    self._send_json({"ok": True, "matched_code": code, "file": saved})
                elif u.path == "/api/assign_unassigned":
                    fname = _safe_filename(body["file"])
                    code = body["code"]
                    _ensure_under(project.assets_dir, project.assets_dir / fname)
                    project.state["asset_files"][code] = {"file": fname, "status": "generated"}
                    if fname in project.state.get("unassigned", []):
                        project.state["unassigned"].remove(fname)
                    project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/select_asset_version":
                    saved = project.select_asset_version(body["code"], body["file"])
                    self._send_json({"ok": True, "file": saved})
                elif u.path == "/api/generate_storyboard_grid":
                    raw = project.generate_raw_image_bytes(body.get("prompt", ""), body.get("deps") or [])
                    self._send_json({"ok": True, "b64": base64.b64encode(raw).decode("ascii")})
                elif u.path == "/api/upload_shot_frame":
                    saved = project.save_shot_frame_bytes(
                        int(body["seg"]), int(body["shot"]),
                        body.get("filename", "frame.png"),
                        base64.b64decode(body["b64"]),
                    )
                    self._send_json({"ok": True, "file": saved})
                elif u.path == "/api/toggle_lock":
                    c = body["code"]
                    if c in project.state["asset_files"]:
                        cur = project.state["asset_files"][c].get("status", "generated")
                        project.state["asset_files"][c]["status"] = "generated" if cur == "locked" else "locked"
                        project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/quote":
                    _m = urllib.parse.unquote((body.get("model") or "").strip())
                    if not _m:
                        raise ValueError("缺少 model")
                    self._send_json({"ok": True, **project.quote_price(
                        _m,
                        duration=int(body.get("duration") or 0),
                        has_ref=bool(body.get("has_ref")),
                        resolution=str(body.get("resolution") or "720p"),
                    )})
                elif u.path == "/api/save_segment":
                    _seg = int(body.get("seg") or 0)
                    if _seg <= 0:
                        raise ValueError("缺少段号 seg")
                    _res = project.save_segment_raw(_seg, body.get("text") or body.get("raw") or "")
                    self._send_json({"ok": True, **_res})
                elif u.path == "/api/jobs/submit_image":
                    code = body["code"]
                    pr = body.get("prompt", "")
                    deps = body.get("deps", [])
                    model = (project.state.get("api") or {}).get("model", "")
                    job = project.submit_background_job(
                        "image", code, f"生图 · {code}", model,
                        lambda: project.call_image_api(code, pr, deps),
                    )
                    self._send_json({"ok": True, "job": job})
                elif u.path == "/api/jobs/submit_video":
                    seg_no = int(body["seg"])
                    pr = body.get("prompt", "")
                    mdl = body.get("model", "")
                    dur = int(body.get("duration") or 0)
                    rat = body.get("ratio", "")
                    refs = body.get("refs") or []
                    use_sbd = bool(body.get("use_storyboard", False))
                    def _vid_worker(jref):
                        return project.call_video_api(seg_no, pr, model=mdl, duration=dur, ratio=rat, ref_codes=refs, use_storyboard=use_sbd, job_ref=jref)
                    _vid_worker._wants_job = True
                    job = project.submit_background_job(
                        "video", f"seg{seg_no}", f"视频 · 第{seg_no}段", mdl or (project.state.get("api") or {}).get("video_model", ""),
                        _vid_worker,
                    )
                    self._send_json({"ok": True, "job": job})
                elif u.path == "/api/jobs/rescue":
                    # 找回「远端还在生成、本地却已判失败/超时」的视频任务：重新挂后台看护
                    n = 0
                    for j in list(project.state.get("jobs") or []):
                        if j.get("kind") != "video" or not j.get("remote_status_url"):
                            continue
                        if j.get("status") == "done":
                            continue
                        sn = int(j.get("seg_no") or 0)
                        if sn <= 0:
                            continue
                        with project._state_lock:
                            j["status"] = "running"
                            j["phase"] = "重新接管中"
                            j["error"] = ""
                            project.save_state()
                        project._spawn_video_watcher(sn, str(j["remote_status_url"]),
                                                     str(j.get("remote_task_id") or ""), j)
                        n += 1
                    self._send_json({"ok": True, "count": n})
                elif u.path == "/api/jobs/clear":
                    project.state["jobs"] = [j for j in project.state.get("jobs", []) if j.get("status") == "running"]
                    project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/select_video_version":
                    saved = project.select_video_version(int(body["seg"]), body["file"])
                    self._send_json({"ok": True, "file": saved})
                elif u.path == "/api/set_next_first_frame":
                    res = project.set_next_first_frame(int(body["from_seg"]), int(body["to_seg"]), base64.b64decode(body["b64"]))
                    self._send_json({"ok": True, **res})
                elif u.path == "/api/save_asset_prompt":
                    code = str(body.get("code") or "")
                    if "text" in body:
                        txt = str(body.get("text") or "")
                    elif "prompt" in body:
                        txt = str(body.get("prompt") or "")
                    else:
                        return self._send_json({"ok": False, "error": "缺少 text/prompt 字段"}, 400)
                    if code:
                        project.state.setdefault("asset_prompts_override", {})[code] = txt
                        project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/toggle_highlight_star":
                    key = str(body["key"])
                    stars = project.state.setdefault("highlight_stars", [])
                    if key in stars:
                        stars.remove(key)
                    else:
                        stars.append(key)
                    project.save_state()
                    self._send_json({"ok": True, "stars": stars})
                elif u.path == "/api/highlight_auto_pick":
                    res = project.auto_pick_highlights(int(body.get("target_sec") or 30))
                    self._send_json(res)
                elif u.path == "/api/highlight_ai_pick":
                    res = project.ai_pick_highlights(int(body.get("target_sec") or 30), body.get("llm_model", ""))
                    self._send_json(res)
                elif u.path == "/api/llm_rewrite_prompt":
                    res = project.llm_rewrite_prompt(
                        str(body.get("target_kind") or "seg"),
                        str(body.get("target_id") or ""),
                        str(body.get("current_prompt") or ""),
                        str(body.get("instruction") or ""),
                        str(body.get("llm_model") or ""),
                    )
                    self._send_json(res)
                elif u.path == "/api/highlight_export_mp4":
                    res = project.export_highlight_cut(body.get("items") or [], int(body.get("target_sec") or 30), mode="mp4")
                    self._send_json(res)
                elif u.path == "/api/highlight_export_jianying":
                    res = project.export_highlight_cut(body.get("items") or [], int(body.get("target_sec") or 30), mode="jianying")
                    self._send_file(res["zip_path"], download_name=res["zip_name"])
                elif u.path == "/api/clear_next_first_frame":
                    project.clear_next_first_frame(int(body["to_seg"]))
                    self._send_json({"ok": True})
                elif u.path == "/api/quote_plan":
                    self._send_json(project.quote_plan(body))
                elif u.path == "/api/autopilot/start":
                    self._send_json(project.start_autopilot(body))
                elif u.path == "/api/autopilot/stop":
                    self._send_json(project.stop_autopilot())
                elif u.path == "/api/autopilot/resume":
                    self._send_json(project.resume_autopilot())
                elif u.path == "/api/autopilot/retry_failed":
                    self._send_json(project.retry_failed_autopilot())
                elif u.path == "/api/preflight_video":
                    res = project.preflight_video(
                        int(body.get("seg") or 0),
                        str(body.get("model") or ""),
                        int(body.get("duration") or 0),
                        str(body.get("ratio") or ""),
                        ref_codes=body.get("refs") or [],
                        use_storyboard=bool(body.get("use_storyboard", False)),
                        ref_mode=str(body.get("ref_mode") or ""),
                    )
                    self._send_json(res)
                elif u.path == "/api/save_seg_ref_disabled":
                    seg_k = str(int(body.get("seg") or 0))
                    dis = [str(x) for x in (body.get("disabled") or [])]
                    with project._state_lock:
                        project.state.setdefault("seg_ref_disabled", {})[seg_k] = dis
                        project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/save_seg_use_sbd":
                    seg_k = str(int(body.get("seg") or 0))
                    on = bool(body.get("use_sbd", False))
                    with project._state_lock:
                        project.state.setdefault("seg_use_sbd", {})[seg_k] = on
                        project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/save_api":
                    body.pop("llm_base_url", None)
                    body.pop("llm_api_key", None)
                    body.pop("has_api_key", None)
                    if "***" in str(body.get("api_key") or ""):
                        body.pop("api_key", None)
                    project.state["api"].update(body)
                    project.save_state()
                    project._save_global_prefs()
                    self._send_json({"ok": True})
                elif u.path == "/api/ai_connect":
                    res = redeem_ai_connect(body.get("text") or body.get("code") or "", project=project)
                    self._send_json(res)
                elif u.path == "/api/save_script":
                    res = project.save_script_workspace(
                        script_text=body.get("script_text"),
                        core_plot=body.get("core_plot"),
                        project_style=body.get("project_style"),
                    )
                    self._send_json(res)
                elif u.path == "/api/save_episodes":
                    res = project.save_episodes_state(
                        episodes=body.get("episodes", []),
                        current_ep=body.get("current_ep", ""),
                    )
                    self._send_json(res)
                elif u.path == "/api/llm_script_action":
                    res = project.llm_script_action(
                        action=body.get("action", "rewrite"),
                        script_text=body.get("script_text", ""),
                        instruction=body.get("instruction", ""),
                        llm_model=body.get("llm_model", ""),
                    )
                    self._send_json(res)
                elif u.path == "/api/copilot_assist":
                    res = project.copilot_assist(
                        scope=body.get("scope", "script"),
                        target_id=body.get("target_id", ""),
                        current_text=body.get("current_text", ""),
                        instruction=body.get("instruction", ""),
                        llm_model=body.get("llm_model", ""),
                    )
                    self._send_json(res)
                elif u.path == "/api/list_models":
                    res = project.list_relay_models(
                        body.get("base_url", ""),
                        body.get("api_key", ""),
                        body.get("provider", "relay_images"),
                    )
                    cm = project.state.setdefault("cached_models", {"image": [], "video": [], "llm": []})
                    if body.get("target") == "llm":
                        cm["llm"] = res.get("all_models") or []
                    else:
                        cm["image"] = res.get("image_models") or res.get("all_models") or []
                        cm["video"] = res.get("video_models") or res.get("all_models") or []
                        cm["all"] = res.get("all_models") or []
                    project.save_state()
                    self._send_json(res)
                elif u.path == "/api/test_api":
                    res = project.test_image_api(body if body.get("base_url") else None)
                    self._send_json(res)
                elif u.path == "/api/save_jianying":
                    project.state.setdefault("jianying", {}).update({
                        k: v for k, v in body.items() if k in ("drafts_root", "draft_name", "fps")
                    })
                    project.save_state()
                    project._save_global_prefs()
                    self._send_json({"ok": True})
                elif u.path == "/api/export_jianying_direct":
                    root_str = (body.get("drafts_root") or project.state.get("jianying", {}).get("drafts_root") or "").strip()
                    if not root_str:
                        raise ValueError("未指定本机剪映草稿根目录")
                    res = project.export_jianying_draft(target_root=Path(root_str), draft_name=body.get("draft_name"))
                    self._send_json(res)
                elif u.path == "/api/save_timeline":
                    project.state["clips"] = body.get("clips", project.state["clips"])
                    project.state["subtitles"] = body.get("subtitles", project.state["subtitles"])
                    project.save_state()
                    self._send_json({"ok": True})
                elif u.path == "/api/render_video":
                    if not has_ffmpeg:
                        raise ValueError("本机未检测到 ffmpeg，请改用「剪映专业版草稿直连导出」")
                    clips_info = project._active_clips_with_paths()
                    if not clips_info:
                        raise ValueError("请先在「分镜投喂与复盘」中至少导入 1 段成片 MP4")
                    srt_path = _ensure_under(project.exports_dir, project.exports_dir / "_render.srt")
                    srt_path.write_text(build_srt(project.state.get("subtitles", []), clips_info), encoding="utf-8")
                    out_mp4 = _ensure_under(project.exports_dir, project.exports_dir / f"{project.md_path.stem}_粗剪成片.mp4")
                    cmd = build_ffmpeg_render_cmd(clips_info, out_mp4, srt_path, burn_sub=bool(body.get("burn_sub")))
                    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
                    if proc.returncode != 0:
                        raise ValueError(f"ffmpeg 合成失败：{proc.stderr[-300:]}")
                    self._send_json({"ok": True, "file": out_mp4.name})
                else:
                    self._send_json({"error": "not found"}, 404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 400)

    return Handler


def self_test() -> int:
    # 1. 智能文件名匹配测试
    assets = [
        {"code": "图1", "name": "青锋宗议事大殿五视图"},
        {"code": "图2", "name": "青锋宗议事大殿白模"},
        {"code": "图2B", "name": "段二移动白模"},
        {"code": "图3", "name": "沈苍山（宗主）"},
        {"code": "图9", "name": "半截断剑"},
    ]
    assert match_filename_to_code("图1_大殿.jpg", assets) == "图1"
    assert match_filename_to_code("02B_shift.png", assets) == "图2B"
    assert match_filename_to_code("沈苍山定妆.png", assets) == "图3"
    assert match_filename_to_code("半截断剑.jpg", assets) == "图9"
    assert match_filename_to_code("random_unmatched.png", assets) == ""

    # 2. 依赖链提取测试
    deps = extract_asset_deps("严格基于 @图1 与 @图9 生成 @图2 白模", "图2", ["图1", "图2", "图9"])
    assert deps == ["图1", "图9"], f"Unexpected deps: {deps}"

    # 3. SRT 字幕时间轴裁剪偏移测试
    subs = [
        {"seg": 1, "rel_start": 0.0, "rel_end": 4.0, "speaker": "沈苍山", "text": "第一句台词"},
        {"seg": 2, "rel_start": 1.0, "rel_end": 4.0, "speaker": "陆沉", "text": "慢着！"},
    ]
    clips = [
        {"seg": 1, "duration": 28.0, "trim_start": 0.0, "trim_end": 1.0, "transition": "cut"},
        {"seg": 2, "duration": 28.0, "trim_start": 0.5, "trim_end": 1.0, "transition": "crossfade"},
    ]
    srt = build_srt(subs, clips)
    assert "00:00:00,000 --> 00:00:04,000" in srt
    assert "00:00:27,150 --> 00:00:30,150" in srt, f"SRT offset wrong:\n{srt}"

    # 4. 投喂包、剪映草稿工程（直写 + ZIP）与路径越界测试
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ep01.md"
        p.write_text(
            "# 测试剧\n## 【投喂单元 1/2】\n```text\n【画幅风格】16:9\n【场景资产】@图1\n00:00-00:04 [镜头1] 测试。台词：【沈苍山（沉厚）：“够了！”】\n```\n"
            "## 【投喂单元 2/2】\n```text\n【画幅风格】16:9\n【场景资产】@图1\n00:00-00:03 [镜头1] 测试二。台词：【陆沉（冷喝）：“慢着！”】\n```\n",
            encoding="utf-8",
        )
        proj = StudioProject(p)
        f1 = proj.save_asset_bytes("图1", "a.png", b"\x89PNG\r\n\x1a\n")
        f2 = proj.save_asset_bytes("图1", "b.png", b"\x89PNG\r\n\x1a\n")
        assert len(proj.state["asset_files"]["图1"]["history"]) == 2
        proj.select_asset_version("图1", f1)
        assert proj.state["asset_files"]["图1"]["file"] == f1
        sf1 = proj.save_shot_frame_bytes(1, 1, "sh1.png", b"\x89PNG\r\n\x1a\n")
        assert proj.state["shot_frames"]["1_1"] == sf1
        proj.save_video_bytes(1, "s1.mp4", b"\x00\x00\x00\x18ftypmp42")
        proj.save_video_bytes(2, "s2.mp4", b"\x00\x00\x00\x18ftypmp42")
        proj.state["clips"][1]["transition"] = "crossfade"

        zp = proj.build_segment_pack_zip(1)
        assert zp.exists()
        all_zp = proj.build_all_segments_pack_zip()
        assert all_zp.exists()

        # 剪映草稿直写测试
        fake_jy_root = Path(td) / "JianyingProDrafts"
        fake_jy_root.mkdir()
        res_direct = proj.export_jianying_draft(target_root=fake_jy_root, draft_name="测试剪映草稿")
        assert res_direct["video_count"] == 2
        assert res_direct["subtitle_count"] == 2
        d_dir = Path(res_direct["draft_dir"])
        dc = json.loads((d_dir / "draft_content.json").read_text(encoding="utf-8"))
        dm = json.loads((d_dir / "draft_meta_info.json").read_text(encoding="utf-8"))
        assert len(dc["tracks"]) == 2
        assert dc["tracks"][0]["type"] == "video" and len(dc["tracks"][0]["segments"]) == 2
        assert dc["tracks"][1]["type"] == "text" and dc["tracks"][1]["segments"][0]["render_index"] == 15000
        assert len(dc["materials"]["transitions"]) == 1
        t0 = json.loads(dc["materials"]["texts"][0]["content"])
        assert t0["styles"][0]["range"] == [0, _utf16_len(t0["text"])]
        assert dm["draft_name"] == "测试剪映草稿"
        assert (d_dir / "draft_info.json").exists()
        assert (d_dir / "Resources" / "01_seg1.mp4").exists()

        # 剪映草稿 ZIP 测试
        res_zip = proj.export_jianying_draft(target_root=None)
        out_md = proj.export_markdown()
        assert out_md.exists() and "api_key" not in out_md.read_text(encoding="utf-8")
        out_html = proj.export_static_html()
        assert out_html.exists() and "api_key" not in out_html.read_text(encoding="utf-8")
        out_bundle = proj.export_runnable_bundle()
        assert out_bundle.exists() and out_bundle.stat().st_size > 1000
        assert res_zip["zip_path"].exists()
        with zipfile.ZipFile(res_zip["zip_path"]) as zf:
            znames = zf.namelist()
            assert any(n.endswith("draft_content.json") for n in znames)
            assert any(n.endswith("draft_meta_info.json") for n in znames)
            assert any(n.endswith("relocate_jianying_paths.py") for n in znames)

        # 越界阻断测试
        try:
            _ensure_under(proj.assets_dir, proj.assets_dir / "../secret.md")
            raise AssertionError("Path traversal not blocked!")
        except ValueError:
            pass

        # V9.3.0 self-test: video version pool + tail-frame handoff
        v1 = proj.save_video_bytes(1, "v1.mp4", b"fake-mp4-v1")
        v2 = proj.save_video_bytes(1, "v2.mp4", b"fake-mp4-v2")
        assert len(proj.state.get("video_history", {}).get("1", [])) >= 2
        proj.select_video_version(1, v1)
        assert proj.state["video_files"]["1"] == v1
        hf = proj.set_next_first_frame(1, 2, b"\x89PNG\r\n\x1a\nfakepng")
        assert proj.state["seg_tail_frames"]["2"] == hf["code"]
        _mp_b, _mp_ct = StudioProject._build_video_multipart({"model": "Seedance-2.5-Flash", "prompt": "test", "duration_seconds": "10", "aspect_ratio": "16:9"}, [proj.md_path])
        assert "multipart/form-data" in _mp_ct and b'name="input_image_files[]"' in _mp_b
        # V9.3.0 self-test: strict 1-to-1 character image binding & index-shift remap
        _assets = proj.data.get("merged_assets", [])
        if len(_assets) >= 2:
            _c1, _c2 = _assets[0]["code"], _assets[1]["code"]
            _bp = proj._bind_ref_images_to_prompt("镜头1：@图1推开门走入@图2。", [(hf["code"], proj.md_path), (_c1, proj.md_path)])
            assert "【参考图严格绑定" in _bp and "@图片1（第1张参考图）= 上段尾帧画面" in _bp
            assert f"@图片2（第2张参考图）=" in _bp and _c1 in _bp
            assert "@图片2推开门" in _bp and "@图1" not in _bp and "@图2" not in _bp
        for tsec in (30, 60, 180):
            hl = proj.auto_pick_highlights(tsec)
            assert hl["ok"] and len(hl["items"]) >= 1
        # V9.3.0 self-test: concurrent atomic save_state() + mtime md cache + dead-code removal
        _md_a = proj._read_md_cached()
        _md_b = proj._read_md_cached()
        assert _md_a == _md_b and len(_md_a) > 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as _ex:
            list(_ex.map(lambda _: proj.save_state(), range(16)))
        # V9.3.0: 统一星桥单通道校验（零 dogcoding.cn 残留 + 全局凭据共用 + 剧本/核心情节/画风/音色匹配）
        _bu, _ak, _lm = proj._get_llm_creds()
        assert "sen.tk66.cn" in _bu and "dogcoding" not in _bu
        _sr = proj.save_script_workspace(script_text="第一场 雨夜当铺\n男主：这把剑，我不卖。", core_plot="【核心冲突】典当传家剑", project_style="韩系电影写实")
        assert _sr["ok"] and proj.state["project_style"] == "韩系电影写实"
        assert hasattr(proj, "copilot_assist") and callable(proj.copilot_assist)
        assert not hasattr(proj, "upload_media_for_video")
        # V9.3.0 self-test: storyboard shot-frame strong control binding & inline timeline injection
        _bp_sbd = proj._bind_ref_images_to_prompt(
            "0-3s 镜头1：沈知微推门。\n3-6s 镜头2：沈知微拍桌。",
            [("SBD-1_1", proj.md_path), ("SBD-1_2", proj.md_path)],
            sbd_meta={"SBD-1_1": {"shot": 1, "tc": "0-3s"}, "SBD-1_2": {"shot": 2, "tc": "3-6s"}},
        )
        assert "镜1站位与构图参考（0-3s）" in _bp_sbd and "构图方位仅作参考 @图片1" in _bp_sbd and "构图方位仅作参考 @图片2" in _bp_sbd
        # V9.3.0 self-test: P0-1 preflight_video catches non-5s duration without paid call
        _pf = proj.preflight_video(1, "Seedance-2.5-Test", 26, "16:9", [])
        assert any(i.get("field") == "duration" for i in _pf.get("issues", []))

        # V9.3.0 人物参考音色音频全链路自测（上传 -> 绑定 @音频1 -> multipart input_audio_files[] -> 分段/全集ZIP含voices/ -> 删除）
        _vcode = (proj.data.get("merged_assets") or [{"code": "CHR-001"}])[0]["code"]
        _vrec = proj.save_voice_bytes(_vcode, "hero_voice.wav", b"RIFF" + b"\x00" * 128)
        assert _vrec["file"].endswith(".wav") and proj.state["voice_files"][_vcode]["file"] == _vrec["file"]
        _vfps = proj._collect_seg_voices([_vcode])
        assert len(_vfps) == 1
        _bp_v = proj._bind_ref_images_to_prompt("镜头1：开场台词。", [], audio_fps=_vfps)
        assert "@音频1" in _bp_v and "参考音色音频严格绑定" in _bp_v
        _mp_v, _ct_v = proj._build_video_multipart({"model": "seedance-2.5"}, [], audio_files=[fp for _, fp in _vfps])
        assert b'name="input_audio_files[]"' in _mp_v and b"voice_1.wav" in _mp_v
        if proj.data.get("segments"):
            _seg1_no = proj.data["segments"][0].get("no", 1)
            _zp = proj.build_segment_pack_zip(_seg1_no)
            assert _zp.exists()
            _zall = proj.build_all_segments_pack_zip()
            assert _zall.exists()
        assert proj.delete_voice(_vcode) is True and _vcode not in proj.state["voice_files"]

        # 5. V9.5.22 回归：图号别名严禁跨分句/括号误绑到下个角色
    with tempfile.TemporaryDirectory() as td2:
        p2 = Path(td2) / "fig_alias_reg.md"
        p2.write_text(
            "# 图号回归测试\n## P2 · 资产清单\n"
            "| 编码 | 名字 | 视图 | @图片N |\n|---|---|---|---|\n"
            "| CHR-001 | 沈知微 | 四格板 | @图1 |\n"
            "| CHR-002 | 萧景珩 | 四格板 | @图2 |\n"
            "| CHR-003 | 柳如烟 | 四格板 | @图3 |\n"
            "## P4 · 投喂提示词\n### 段1\n```text\n"
            "【核心人物】@沈知微（@CHR-001，参考图1）；@萧景珩（@CHR-002，参考图2）；@柳如烟（@CHR-003，参考图3）。\n"
            "00:00-00:05 [全景] 平视 固定：测试。\n```\n",
            encoding="utf-8",
        )
        proj2 = StudioProject(p2, readonly=True)
        fa, _ = proj2._build_fig_alias_map()
        assert fa.get("图1") == "CHR-001", f"图1 misbound: {fa}"
        assert fa.get("图2") == "CHR-002", f"图2 misbound: {fa}"
        assert fa.get("图3") == "CHR-003", f"图3 misbound: {fa}"

        # 6. V9.5.24 回归：星桥/OpenAI 标准生图尺寸白名单（禁 1344x768）
    assert set(_RATIO_TO_STD_SIZE.values()).issubset({"1536x1024", "1024x1536", "1024x1024"}), _RATIO_TO_STD_SIZE
    assert _RATIO_TO_STD_SIZE["16:9"] == "1536x1024" and _RATIO_TO_STD_SIZE["9:16"] == "1024x1536"

    print("[+] board_studio.py self-test PASSED")
    return 0



# ==============================================================================
# V9.5.21 一键配置 API（/api/ai-connect 领取 + 性价比三模自动择优 + 全局落盘）
# ==============================================================================
def parse_ai_connect_input(raw_text: str) -> tuple:
    """从整段中文提示、curl 命令或裸 aic_ 码中提取 (code, connect_url)。"""
    txt = (raw_text or "").strip()
    if not txt:
        raise ValueError("请先粘贴星桥「一键配置 API」口令、curl 命令或 aic_ 接入码")
    m_code = re.search(r"code\s*=\s*['\"]?([a-zA-Z0-9_\-]{8,128})", txt)
    if not m_code:
        m_code = re.search(r"\b(aic_[a-zA-Z0-9_\-]{8,128})\b", txt)
    if not m_code:
        raise ValueError("未在粘贴内容中识别到接入码（形如 code=aic_... 或 aic_...）")
    code = m_code.group(1).strip()

    m_url = re.search(r"(https?://[^\s'\"<>]+/api/ai-connect[^\s'\"<>]*)", txt, flags=re.I)
    if m_url:
        connect_url = m_url.group(1).rstrip("'\").,;，。")
    else:
        m_host = re.search(r"(https?://[^\s'\"<>]+)", txt, flags=re.I)
        if m_host and "ai-connect" in m_host.group(1).lower():
            connect_url = m_host.group(1).rstrip("'\").,;，。")
        else:
            connect_url = "https://sen.tk66.cn/api/ai-connect"
    return code, connect_url


def _classify_models_standalone(all_models: list) -> tuple:
    """独立模式（无 StudioProject 实例时）对模型名进行生图 / 视频 / 文字粗分。"""
    img_kw = ("image", "img", "flux", "seedream", "banana", "midjourney", "mj", "dall", "ideogram", "recraft", "jimeng-img", "kolors", "imagen", "cogview", "wanx-img")
    vid_kw = ("video", "seedance", "sora", "kling", "veo", "runway", "luma", "pika", "minimax", "hailuo", "vidu", "wan-", "wan2", "jimeng-video", "t2v", "i2v")
    imgs, vids = [], []
    for m in all_models:
        ml = m.lower()
        if any(k in ml for k in vid_kw):
            vids.append(m)
        elif any(k in ml for k in img_kw):
            imgs.append(m)
    return imgs, vids


def pick_value_models(all_models: list, image_models: list = None, video_models: list = None) -> dict:
    """按性价比优先级自动择优三套默认模型：
    1) 生图：优先 GPT/2.6 档（gpt + 2.6 / gpt-image / 2.6 图模）-> 次选 seedream / nano-banana -> 兜底首项
    2) 视频：优先 2.5 特价/按条/flash/fast/lite 档 -> 次选 2.5 标准档 -> 再顺延 2.0 -> 兜底首项
    3) 文字：优先 DeepSeek（deepseek-chat / deepseek-v3 / 常规 deepseek）-> 次选 gpt-4o-mini / gemini-flash -> 兜底首项
    """
    all_m = [str(x).strip() for x in (all_models or []) if str(x).strip()]
    imgs = [str(x).strip() for x in (image_models or []) if str(x).strip()]
    vids = [str(x).strip() for x in (video_models or []) if str(x).strip()]
    if not imgs and not vids and all_m:
        imgs, vids = _classify_models_standalone(all_m)

    # 非图非视频候选池（用于语言模型）
    img_set, vid_set = set(imgs), set(vids)
    llms = [m for m in all_m if m not in img_set and m not in vid_set]
    if not llms:
        llms = list(all_m)

    def _first_match(pool, preds):
        for pred in preds:
            for m in pool:
                if pred(m, m.lower()):
                    return m
        return pool[0] if pool else ""

    # 1. 图片模型：优先 GPT 2.6 / 2.6 图模 / gpt-image
    img_pool = imgs or [m for m in all_m if any(k in m.lower() for k in ("image", "img", "2.6", "seedream", "banana", "flux"))]
    chosen_img = _first_match(img_pool, [
        lambda m, ml: ("gpt" in ml and "2.6" in ml),
        lambda m, ml: ("2.6" in ml and not any(v in ml for v in ("seedance", "video", "sora", "veo", "kling"))),
        lambda m, ml: ("gpt" in ml and ("image" in ml or "img" in ml)),
        lambda m, ml: ("gpt-image" in ml),
        lambda m, ml: ("seedream" in ml or "nano-banana" in ml or "banana" in ml),
        lambda m, ml: ("flux" in ml or "imagen" in ml),
    ])

    # 2. 视频模型：优先 2.5 特价版 / 按条 / flash / fast / lite
    cheap_vid_kw = ("特价", "按条", "按次", "优惠", "cheap", "per", "flash", "fast", "lite", "mini", "budget", "discount", "eco")
    vid_pool = vids or [m for m in all_m if any(k in m.lower() for k in ("seedance", "video", "2.5", "2.0", "sora", "kling", "veo"))]
    chosen_vid = _first_match(vid_pool, [
        lambda m, ml: ("2.5" in ml and any(k in ml or k in m for k in cheap_vid_kw)),
        lambda m, ml: ("2.5" in ml and "seedance" in ml),
        lambda m, ml: ("2.5" in ml),
        lambda m, ml: ("2.0" in ml and any(k in ml or k in m for k in cheap_vid_kw)),
        lambda m, ml: ("2.0" in ml),
        lambda m, ml: any(k in ml or k in m for k in cheap_vid_kw),
    ])

    # 3. 文字模型：优先 DeepSeek（优先 chat / v3，避开慢且贵的 r1/reasoner）
    chosen_llm = _first_match(llms, [
        lambda m, ml: ("deepseek" in ml and ("chat" in ml or "v3" in ml) and "r1" not in ml and "reasoner" not in ml),
        lambda m, ml: ("deepseek" in ml and "r1" not in ml and "reasoner" not in ml),
        lambda m, ml: ("deepseek" in ml),
        lambda m, ml: ("gpt-4o-mini" in ml or "4o-mini" in ml),
        lambda m, ml: ("gemini" in ml and "flash" in ml),
        lambda m, ml: ("qwen" in ml),
    ])

    return {
        "image": chosen_img,
        "video": chosen_vid,
        "llm": chosen_llm,
    }


def _extract_ai_connect_fields(payload, raw_text: str, connect_url: str) -> dict:
    """宽容解析 /api/ai-connect 返回的 JSON 或文本（兼容扁平/嵌套 data/token/key/base_url/models）。"""
    api_key, base_url, models = "", "", []
    if isinstance(payload, dict):
        # 检查是否报错
        if payload.get("ok") is False or payload.get("success") is False:
            err = payload.get("error") or payload.get("message") or payload.get("msg") or "接入码领取失败"
            raise RuntimeError(str(err))
        if isinstance(payload.get("error"), dict):
            raise RuntimeError(str(payload["error"].get("message") or payload["error"]))
        scopes = [payload]
        for subk in ("data", "result", "config", "api"):
            if isinstance(payload.get(subk), dict):
                scopes.append(payload[subk])
        for sc in scopes:
            for k in ("api_key", "apiKey", "key", "token", "secret", "sk"):
                v = sc.get(k)
                if isinstance(v, str) and v.strip() and not api_key:
                    api_key = v.strip()
            for k in ("base_url", "baseUrl", "api_base", "apiBase", "endpoint", "url", "host"):
                v = sc.get(k)
                if isinstance(v, str) and v.strip().startswith(("http://", "https://")) and not base_url:
                    base_url = v.strip()
            mlist = sc.get("models") or sc.get("model_list")
            if isinstance(mlist, list) and not models:
                for it in mlist:
                    if isinstance(it, str) and it.strip():
                        models.append(it.strip())
                    elif isinstance(it, dict):
                        mid = it.get("id") or it.get("name") or it.get("model")
                        if isinstance(mid, str) and mid.strip():
                            models.append(mid.strip())
    if not api_key:
        m_sk = re.search(r"\b(sk-[a-zA-Z0-9_\-]{12,})\b", raw_text or "")
        if m_sk:
            api_key = m_sk.group(1)
    if not api_key:
        raise RuntimeError(f"一键配置接口未返回有效 API Key（原始响应前 160 字：{(raw_text or '')[:160]}）")

    # 推导默认 /v1 接口地址
    if not base_url:
        p = urllib.parse.urlparse(connect_url)
        base_url = f"{p.scheme}://{p.netloc}/v1"
    else:
        base_url = base_url.rstrip("/")
        if base_url.endswith("/api/ai-connect"):
            p = urllib.parse.urlparse(base_url)
            base_url = f"{p.scheme}://{p.netloc}/v1"
        elif not base_url.endswith("/v1") and "/v1/" not in base_url:
            base_url = base_url + "/v1"
    return {"api_key": api_key, "base_url": base_url, "models": models}


def _mask_secret(sk: str) -> str:
    s = (sk or "").strip()
    if len(s) <= 10:
        return "***"
    return s[:6] + "..." + s[-4:]


def redeem_ai_connect(raw_text: str, project=None) -> dict:
    """执行一键配置 API 领取 -> 拉取模型列表 -> 性价比三模自动择优 -> 全局与项目落盘。"""
    code, connect_url = parse_ai_connect_input(raw_text)
    form_body = urllib.parse.urlencode({"code": code}).encode("utf-8")
    headers = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    }
    req = urllib.request.Request(connect_url, data=form_body, headers=headers, method="POST")
    try:
        ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=25, context=ctx) as resp:
            resp_raw = resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as he:
        err_body = ""
        try:
            err_body = he.read().decode("utf-8", errors="replace").strip()[:200]
        except Exception:
            pass
        raise RuntimeError(f"一键配置接口返回 HTTP {he.code}：{err_body or he.reason}")
    except Exception as exc:
        raise RuntimeError(f"连接一键配置接口失败：{exc}")

    payload = None
    try:
        payload = json.loads(resp_raw)
    except Exception:
        payload = None

    info = _extract_ai_connect_fields(payload, resp_raw, connect_url)
    api_key = info["api_key"]
    base_url = info["base_url"]

    # 拉取实时模型列表
    all_models, image_models, video_models = [], [], []
    pull_warn = ""
    if project is not None:
        try:
            mr = project.list_relay_models(base_url, api_key, "relay_images")
            all_models = mr.get("all_models") or []
            image_models = mr.get("image_models") or []
            video_models = mr.get("video_models") or []
        except Exception as exc:
            pull_warn = str(exc)
    else:
        try:
            m_url = base_url.rstrip("/") + "/models"
            m_req = urllib.request.Request(
                m_url,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Accept": "application/json",
                    "User-Agent": headers["User-Agent"],
                },
                method="GET",
            )
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(m_req, timeout=20, context=ctx) as m_resp:
                m_json = json.loads(m_resp.read().decode("utf-8", errors="replace"))
            items = m_json.get("data") if isinstance(m_json, dict) else (m_json if isinstance(m_json, list) else [])
            for it in (items or []):
                mid = it if isinstance(it, str) else (it.get("id") if isinstance(it, dict) else "")
                if isinstance(mid, str) and mid.strip():
                    all_models.append(mid.strip())
            image_models, video_models = _classify_models_standalone(all_models)
        except Exception as exc:
            pull_warn = str(exc)

    if not all_models and info.get("models"):
        all_models = list(info["models"])
        image_models, video_models = _classify_models_standalone(all_models)

    selected = pick_value_models(all_models, image_models, video_models)

    # 写入本机全局配置 ~/.manju_laoli_studio_config.json（保留已有剪映目录）
    gcfg_p = Path.home() / ".manju_laoli_studio_config.json"
    gcfg = {}
    if gcfg_p.exists():
        try:
            gcfg = json.loads(gcfg_p.read_text(encoding="utf-8"))
        except Exception:
            gcfg = {}
    gapi = gcfg.get("api") if isinstance(gcfg.get("api"), dict) else {}
    gapi.update({
        "provider": "relay_images",
        "base_url": base_url,
        "api_key": api_key,
        "model": selected["image"] or gapi.get("model") or "",
        "video_model": selected["video"] or gapi.get("video_model") or "",
        "llm_model": selected["llm"] or gapi.get("llm_model") or "",
    })
    gcfg["api"] = gapi
    gcfg_p.write_text(json.dumps(gcfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 同步更新当前打开的工作台项目状态
    if project is not None:
        with project._state_lock:
            project.state.setdefault("api", {}).update({
                "provider": "relay_images",
                "base_url": base_url,
                "api_key": api_key,
                "model": selected["image"] or project.state["api"].get("model") or "",
                "video_model": selected["video"] or project.state["api"].get("video_model") or "",
                "llm_model": selected["llm"] or project.state["api"].get("llm_model") or "",
            })
            cm = project.state.setdefault("cached_models", {"image": [], "video": [], "llm": []})
            cm["image"] = image_models or all_models
            cm["video"] = video_models or all_models
            cm["llm"] = all_models
            cm["all"] = all_models
            project.save_state()

    return {
        "ok": True,
        "connect_url": connect_url,
        "base_url": base_url,
        "api_key_masked": _mask_secret(api_key),
        "api_key": api_key,
        "selected": selected,
        "counts": {
            "all": len(all_models),
            "image": len(image_models),
            "video": len(video_models),
            "llm": max(0, len(all_models) - len(image_models) - len(video_models)),
        },
        "all_models": all_models,
        "image_models": image_models,
        "video_models": video_models,
        "pull_warn": pull_warn,
        "global_config_path": str(gcfg_p),
    }


def main():
    ap = argparse.ArgumentParser(description="漫剧老李 · 迷你工作台（本地可视化资产画板与剪映直连）")
    ap.add_argument("src", nargs="?", help="剧集 Markdown 主档路径")
    ap.add_argument("--port", type=int, default=8765, help="本地端口（默认 8765）")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    ap.add_argument("--check", action="store_true", help="仅校验主档能否被迷你工作台正确解析（不启动服务）")
    ap.add_argument("--export-bundle", action="store_true", help="一键生成可双击启动的《项目_本地迷你工作台.zip》交付包（不启动服务）")
    ap.add_argument("--ai-connect", default="", help="一键领取星桥/中转站 ai-connect 口令并自动择优写入全局三模配置")
    ap.add_argument("--self-test", action="store_true", help="运行内置自检")
    args = ap.parse_args()
    if args.self_test:
        sys.exit(self_test())
    if args.ai_connect:
        try:
            _ac = redeem_ai_connect(args.ai_connect)
            _out = {k: v for k, v in _ac.items() if k != "api_key"}
            print(json.dumps(_out, ensure_ascii=False, indent=2))
            sys.exit(0)
        except Exception as exc:
            print(f"[X] 一键配置 API 失败：{exc}", file=sys.stderr)
            sys.exit(1)
    if not args.src:
        # Auto-discover project .md in parent folder (for zero-arg pure-ASCII .bat/.command launchers)
        parent_dir = Path(__file__).resolve().parent.parent
        skip = {"README.md", "SKILL.md", "CHANGELOG.md", "WIKI_INDEX.md"}
        cands = [p for p in sorted(parent_dir.glob("*.md")) if p.name not in skip]
        if len(cands) > 1:
            non_side = [p for p in cands if "资产另册" not in p.name and "资产提示词" not in p.name]
            if non_side:
                cands = non_side
        if cands:
            src = cands[0]
            print(f"[i] 自动识别同目录项目主档：{src.name}")
        else:
            ap.print_help()
            sys.exit(2)
    else:
        src = Path(args.src)
    if not src.exists():
        print(f"[X] 文件不存在：{src}")
        sys.exit(1)

    proj = StudioProject(src, readonly=bool(args.check and not args.export_bundle))
    if args.check or args.export_bundle:
        n_a = len(proj.data.get("merged_assets", []))
        n_s = len(proj.data.get("segments", []))
        # ★F06/N02 补漏：--export-bundle 与 --check 同样必须拦截 0 资产 0 段落空稿/垃圾稿，
        #   否则空稿仍能打印「解析通过」并打包出空工作台 ZIP。
        if (args.check or args.export_bundle) and n_a == 0 and n_s == 0:
            print(f"[X] 迷你工作台解析失败：{src.name} 未识别到任何资产或分镜段落（资产 0 项 · 分镜段落 0 段）", file=sys.stderr)
            sys.exit(1)
        print(f"[+] 迷你工作台解析通过：{src.name}（资产 {n_a} 项 · 分镜段落 {n_s} 段）")
        if args.export_bundle:
            zp = proj.export_runnable_bundle()
            print(f"[+] 本地可运行迷你工作台包已生成：{zp}（解压后双击「一键启动工作台.bat / .command」直开本项目）")
        sys.exit(0)
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(proj))
    url = f"http://127.0.0.1:{args.port}/"
    print(f"[+] 漫剧老李迷你工作台已启动：{url}")
    print(f"[i] 项目目录：{proj.studio_dir}")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n[i] 工作台已关闭。")


if __name__ == "__main__":
    main()
