@echo off
cd /d "%~dp0"
title RyujinBot (PRIMARY - this machine owns the bot token)

echo ===============================================================
echo  RyujinBot - PRIMARY copy
echo.
echo  This copy will NOT step aside if another one is polling.
echo  Only use it when the deployed copy is stopped, or the two
echo  will fight over the token and commands will lag.
echo ===============================================================
echo.

set BOT_PRIMARY=1
call venv\Scripts\activate.bat
python bot.py
pause
