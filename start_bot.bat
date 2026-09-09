@echo off
cd /d "%~dp0"
title RyujinBot (LOCAL COPY - close this if the bot is deployed)

echo ===============================================================
echo  RyujinBot - LOCAL copy
echo.
echo  Only ONE copy may run per bot token. If the bot is already
echo  deployed (Railway), this window will shut itself down after a
echo  few seconds - that is expected, just close it.
echo.
echo  To make THIS machine the one that runs, stop the deployed
echo  copy first, then start this with:  run_primary.bat
echo ===============================================================
echo.

call venv\Scripts\activate.bat
python bot.py
pause
