@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

set "REPO_URL=https://github.com/phuongthon/Tool-tai-sub.git"
set "ZIP_URL=https://github.com/phuongthon/Tool-tai-sub/archive/refs/heads/main.zip"
set "BRANCH=main"

echo ==================================================
echo   Cap nhat Tool tai sub tu GitHub (%BRANCH%)
echo ==================================================
echo.

if exist ".git" (
    where git >nul 2>&1
    if %errorlevel%==0 goto :git_update
)

goto :zip_update

:git_update
git remote get-url origin >nul 2>&1
if errorlevel 1 git remote add origin "%REPO_URL%"

echo Dang kiem tra ban cap nhat tu GitHub...
git fetch origin %BRANCH%
if errorlevel 1 (
    echo.
    echo [LOI] Khong ket noi duoc toi GitHub. Kiem tra lai mang hoac git.
    pause
    exit /b 1
)

set "DIRTY=0"
git diff --quiet || set "DIRTY=1"
git diff --cached --quiet || set "DIRTY=1"

set "BEHIND="
for /f %%i in ('git rev-list --count HEAD..origin/%BRANCH% 2^>nul') do set "BEHIND=%%i"
if not defined BEHIND set "BEHIND=1"

if "%BEHIND%"=="0" if "%DIRTY%"=="0" (
    echo.
    echo Ban dang su dung phien ban moi nhat roi.
    pause
    exit /b 0
)

if not "%BEHIND%"=="0" (
    echo.
    echo Phat hien %BEHIND% ban cap nhat moi:
    git log HEAD..origin/%BRANCH% --oneline
    echo.
)

if "%DIRTY%"=="1" (
    echo [CANH BAO] Co thay doi cuc bo trong code:
    git status --short --untracked-files=no
    echo.
    choice /c YN /m "Ghi de code cuc bo bang ban moi nhat (config.json van duoc giu)?"
    if errorlevel 2 (
        echo Da huy cap nhat.
        pause
        exit /b 0
    )
    (git reset --hard origin/%BRANCH% && (echo. & echo Da cap nhat thanh cong!) || (echo. & echo [LOI] Khong the reset ve ban moi nhat.) & pause & exit /b)
)

(git pull --ff-only origin %BRANCH% && (echo. & echo Da cap nhat thanh cong!) || (echo. & echo [LOI] Khong the fast-forward. Thu kiem tra lai git.) & pause & exit /b)

:zip_update
echo Khong tim thay .git hoac git CLI. Dang tai ban moi nhat dang ZIP...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $tmp=Join-Path $env:TEMP ('tool_tai_sub_' + [guid]::NewGuid().ToString('N')); New-Item -ItemType Directory -Path $tmp | Out-Null; try { $zip=Join-Path $tmp 'repo.zip'; Invoke-WebRequest -Uri '%ZIP_URL%' -OutFile $zip -UseBasicParsing; Expand-Archive -Path $zip -DestinationPath $tmp -Force; $src=Get-ChildItem -Path $tmp -Directory | Select-Object -First 1; if (-not $src) { throw 'Khong tim thay thu muc giai nen.' }; Get-ChildItem -Path $src.FullName -Force | Where-Object { $_.Name -ne 'config.json' } | ForEach-Object { Copy-Item -Path $_.FullName -Destination (Get-Location).Path -Recurse -Force }; Write-Host 'Cap nhat thanh cong tu GitHub ZIP (da giu nguyen config.json).' } finally { Remove-Item -Path $tmp -Recurse -Force -ErrorAction SilentlyContinue }" & pause & exit /b
