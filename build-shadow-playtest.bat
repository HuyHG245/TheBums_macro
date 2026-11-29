@echo off
setlocal
cd /d "%~dp0"
if errorlevel 1 goto :fail
set "ROOT=%CD%"
title The Bums Macro - local shadow playtest build
rem Separate onedir EXE; no production build, manifest, or one-file auto-update.
set "PYTHON=python"
%PYTHON% --version >nul 2>nul
if errorlevel 1 set "PYTHON=py -3"
if not exist ".shadowbuildenv\Scripts\python.exe" (
    %PYTHON% -m venv .shadowbuildenv
    if errorlevel 1 goto :fail
)
set "PY=%ROOT%\.shadowbuildenv\Scripts\python.exe"
"%PY%" -m pip install pyinstaller -r requirements.txt -r requirements-shadow-pilot.txt
if errorlevel 1 goto :fail
"%PY%" -c "from aotr_shadow_pilot.heading_locator import HeadingModels; m=HeadingModels(threads=1); [m.load(t) for t in ('terminal','retry','loot')]; m._references(); import numpy as np; m.template(np.zeros((48,48,3),np.uint8)); from aotr_shadow_pilot.audit import retry_reference; retry_reference(); print('CPU model preflight PASS')"
if errorlevel 1 goto :fail
echo unpublished-shadow-playtest>.shadowbuildenv\build_revision.txt
"%PY%" -m PyInstaller --noconfirm --clean --onedir --windowed --noupx --uac-admin ^
    --distpath "%ROOT%\shadow-dist" --workpath "%ROOT%\shadow-build" --specpath "%ROOT%\shadow-build" ^
    --name TheBumsShadowPlaytest --icon "%ROOT%\image\thebums.ico" ^
    --version-file "%ROOT%\version_info.txt" ^
    --collect-all onnxruntime ^
    --add-data "%ROOT%\aotr_shadow_pilot\heading_refs;aotr_shadow_pilot\heading_refs" ^
    --add-data "%ROOT%\aotr_shadow_pilot\onnx_research;aotr_shadow_pilot\onnx_research" ^
    --add-data "%ROOT%\aotr_shadow_pilot\runtime;aotr_shadow_pilot\runtime" ^
    --add-data "%ROOT%\image;image" --add-data "%ROOT%\guides;guides" ^
    --add-data "%ROOT%\.shadowbuildenv\build_revision.txt;." --add-data "%ROOT%\updater.ps1;." "%ROOT%\main.py"
if errorlevel 1 goto :fail
if not exist "%ROOT%\shadow-dist\TheBumsShadowPlaytest\TheBumsShadowPlaytest.exe" goto :fail
echo Done. Run shadow-dist\TheBumsShadowPlaytest\TheBumsShadowPlaytest.exe.
echo Keep the entire folder. Enable Shadow Mode under Settings - Detection.
pause
exit /b 0
:fail
echo Shadow playtest build failed. Standard source launch remains available.
pause
exit /b 1
