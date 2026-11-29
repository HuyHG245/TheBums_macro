@echo off
setlocal
cd /d "%~dp0"
echo === Local Mission Terminal Shadow Pilot - research only ===
set "PYTHON=python"
%PYTHON% --version >nul 2>nul
if errorlevel 1 set "PYTHON=py -3"
%PYTHON% --version >nul 2>nul
if errorlevel 1 goto :fail
if not exist ".venv\Scripts\python.exe" (
    %PYTHON% -m venv .venv
    if errorlevel 1 goto :fail
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt -r requirements-shadow-pilot.txt
if errorlevel 1 goto :fail
".venv\Scripts\python.exe" -c "import onnxruntime as ort; from aotr_shadow_pilot.heading_locator import HeadingModels; assert 'CPUExecutionProvider' in ort.get_available_providers(); m=HeadingModels(threads=1); [m.load(t) for t in ('terminal','retry','loot')]; m._references(); import numpy as np; m.template(np.zeros((48,48,3),np.uint8)); from aotr_shadow_pilot.audit import retry_reference; retry_reference(); print('Three research models CPU load: PASS')"
if errorlevel 1 goto :fail
echo Ready. Use run-shadow-pilot.bat only for a local playtest.
pause
exit /b 0
:fail
echo Setup or model preflight failed. Standard Mode remains available with the normal setup.
pause
exit /b 1
