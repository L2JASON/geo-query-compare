@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo GEO search comparator: http://localhost:8766/
python geo_server.py
if errorlevel 1 py geo_server.py
pause
