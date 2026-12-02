@echo off
setlocal
cd /d "%~dp0"
title SITELIKE // LINK HUNTER
mode con: cols=120 lines=45 >nul 2>nul

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    set "PY=python"
)

%PY% -c "import playwright.sync_api, rich" >nul 2>nul
if errorlevel 1 (
    echo Dependencias nao encontradas. Execute instalar_e_executar.bat uma vez.
    pause
    exit /b 1
)

%PY% main.py
if errorlevel 1 pause
endlocal
