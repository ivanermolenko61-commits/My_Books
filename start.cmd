@echo off
setlocal
title Book Queue Bot
chcp 65001 >nul
cd /d "%~dp0"
set "BOOK_BOT_TOKEN="
set "PYTHONUTF8=1"
set "BOOKPY=C:\Program Files\WindowsApps\OpenAI.CodexPrimaryRuntime.v26-1123-915-0_26.1123.915.0_x64__3k8sg7r9htsxt\dependencies\python\python.exe"
if exist "%BOOKPY%" (
    "%BOOKPY%" -u bot.py
) else (
    py -3 -u bot.py
)
pause
