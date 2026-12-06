@echo off
rem Project Center. Copyright (c) 2026 Sawyer Wright. MIT License.
rem Saves your GitHub OAuth app Client ID so "Sign in with GitHub" works. See README.md.
cd /d "%~dp0"
echo Make the OAuth app here (tick "Enable Device Flow"): https://github.com/settings/applications/new
echo.
python tools\set_client_id.py
echo.
pause
