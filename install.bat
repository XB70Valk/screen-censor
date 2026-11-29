@echo off
rem screen-censor: double-click to install (or repair / finish an install). See install.ps1.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
