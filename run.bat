@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

where py >nul 2>&1
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    where python >nul 2>&1
    if %errorlevel%==0 (
        set "PY_CMD=python"
    ) else (
        echo Khong tim thay Python. Vui long cai dat Python 3.10 tro len.
        pause
        exit /b 1
    )
)

if /i "%~1"=="browser" (
    echo Dang khoi dong giao dien Web tai http://127.0.0.1:8765 ...
    start "" "http://127.0.0.1:8765"
    %PY_CMD% app.py --port 8765
) else (
    echo Dang khoi dong ung dung desktop...
    %PY_CMD% -m pip install pywebview
    %PY_CMD% desktop_web.py
)

if errorlevel 1 (
    echo.
    echo Chuong trinh dung voi ma loi %errorlevel%.
    pause
    exit /b %errorlevel%
)
