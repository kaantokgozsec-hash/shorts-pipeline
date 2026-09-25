@echo off
title Autonomous Shorts Studio (MediaPipe + DeepSeek 4.1)
cd /d "C:\Users\Kaan\Desktop\shorts_pipeline"

echo ======================================================================
echo   Launching Autonomous Shorts Studio on NVIDIA RTX 4050 GPU...
echo ======================================================================

set "PATH=C:\Users\Kaan\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-9.0.2-full_build\bin;%PATH%"

call .venv\Scripts\activate.bat
python run_dashboard.py

pause
