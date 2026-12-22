@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "TARGET=%~1"
if "%TARGET%"=="" (
  for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "Add-Type -AssemblyName System.Windows.Forms; $f=New-Object System.Windows.Forms.OpenFileDialog; $f.Title='选择剧集 Markdown 主档（.md）'; $f.Filter='Markdown 文件 (*.md)|*.md|所有文件 (*.*)|*.*'; if($f.ShowDialog() -eq 'OK'){Write-Output $f.FileName}"`) do set "TARGET=%%I"
)
if "%TARGET%"=="" (
  echo [提示] 未选择文件，已取消启动。
  pause
  exit /b 0
)
echo [+] 正在启动漫剧老李 · 迷你工作台...
python "short-drama-director\scripts\board_studio.py" "%TARGET%"
if errorlevel 1 (
  echo [X] 启动失败，请确认本机已安装 Python 3（https://www.python.org/）。
  pause
)
