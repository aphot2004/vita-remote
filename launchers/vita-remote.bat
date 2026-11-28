@echo off
cd /d "%~dp0.."
where py >nul 2>nul && (py -3 client\vr_launch.py --open %* & goto :done)
where python >nul 2>nul && (python client\vr_launch.py --open %* & goto :done)
echo Python 3 not found. Install from python.org.
:done
if errorlevel 1 pause
