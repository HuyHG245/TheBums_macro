@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup-shadow-pilot.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -c "import onnxruntime as ort; from aotr_shadow_pilot.heading_locator import HeadingModels; assert 'CPUExecutionProvider' in ort.get_available_providers(); m=HeadingModels(threads=1); m.load('terminal'); m._references()"
if errorlevel 1 (
    echo Shadow pilot preflight failed. Run setup-shadow-pilot.bat or use normal run.bat.
    pause
    exit /b 1
)
set "THEBUMS_SHADOW_PILOT=1"
start "" ".venv\Scripts\pythonw.exe" main.py
