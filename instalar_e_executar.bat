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

echo [1/2] Verificando dependencias Python...
%PY% -c "import playwright.sync_api, rich" >nul 2>nul
if errorlevel 1 (
    echo Instalando dependencias Python...
    %PY% -m pip install -r requirements.txt
    if errorlevel 1 goto :error
) else (
    echo Dependencias ja instaladas; pulando.
)

echo [2/2] Verificando Chromium do Playwright...
%PY% -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); b.close(); p.stop()" >nul 2>nul
if errorlevel 1 (
    echo Instalando Chromium do Playwright...
    %PY% -m playwright install chromium
    if errorlevel 1 goto :error
) else (
    echo Chromium ja instalado; pulando.
)

echo Iniciando dashboard...
%PY% main.py
goto :end

:error
echo.
echo Falha na instalacao ou inicializacao. Confira se Python esta instalado e no PATH.
pause
exit /b 1

:end
pause
endlocal
