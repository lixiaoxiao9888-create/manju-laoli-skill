#!/bin/bash
cd "$(dirname "$0")"
TARGET="$1"
if [ -z "$TARGET" ]; then
  TARGET=$(osascript -e 'POSIX path of (choose file with prompt "请选择剧集 Markdown 主档（.md）" of type {"md", "public.plain-text"})' 2>/dev/null)
fi
if [ -z "$TARGET" ]; then
  echo "[提示] 未选择文件，已取消启动。"
  exit 0
fi
echo "[+] 正在启动漫剧老李 · 迷你工作台..."
python3 "short-drama-director/scripts/board_studio.py" "$TARGET"
