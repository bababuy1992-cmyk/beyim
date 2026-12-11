@echo off
chcp 65001 > nul
title AI Browser Agent
where py >nul 2>nul
if %errorlevel% equ 0 (
    py -3 main.py
) else (
    python main.py
)
pause
