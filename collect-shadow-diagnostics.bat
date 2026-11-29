@echo off
setlocal
cd /d "%~dp0"
echo Close the macro before collecting logs.
set "PY=python"
if exist ".shadowbuildenv\Scripts\python.exe" set "PY=.shadowbuildenv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
%PY% --version >nul 2>nul
if errorlevel 1 set "PY=py -3"
choice /C YN /N /M "Include local AI review crops in ZIP? [Y/N] "
if errorlevel 2 goto :logs
%PY% developer\export_shadow_bundle.py --include-crops
if errorlevel 1 goto :fail
goto :done
:logs
%PY% developer\export_shadow_bundle.py
if errorlevel 1 goto :fail
:done
echo ZIP saved in this source folder. Review before sharing.
pause
exit /b 0
:fail
echo Export failed. Use Open diagnostic logs and inspect the folder manually.
pause
exit /b 1
