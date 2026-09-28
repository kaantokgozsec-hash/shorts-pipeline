@echo off
title Autonomous Shorts Studio
cd /d "C:\Users\Kaan\Desktop\shorts_pipeline"

echo ======================================================================
echo   Launching Autonomous Shorts Studio...
echo ======================================================================

set "PATH=C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin;%PATH%"

REM --- Free port 8555 from any leftover dashboard process -----------------
REM A previous run that is still alive would otherwise cause "WinError 10048:
REM only one usage of each socket address". This kills ONLY the process
REM listening on 127.0.0.1:8555.
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:"127.0.0.1:8555 .*LISTENING"') do (
    echo   Stopping previous dashboard process (PID %%p)...
    taskkill /F /PID %%p >nul 2>&1
)

call .venv\Scripts\activate.bat
python run_dashboard.py

pause
