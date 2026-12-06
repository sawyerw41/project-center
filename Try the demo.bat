@echo off
rem Project Center. Copyright (c) 2026 Sawyer Wright. MIT License.
cd /d "%~dp0"
python -m projectcenter --demo
if errorlevel 1 pause
