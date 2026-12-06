@echo off
setlocal
cd /d "%~dp0"
set "UA_FREE_OPENROUTER_WARP=1"
start "" "%~dp0UA_FREE_Content_Tool.exe"
endlocal
