@echo off
cd /d "%~dp0"
Python\python.exe -c "import urllib.request,json; d=json.load(urllib.request.urlopen('http://127.0.0.1:5000/api/status',timeout=2)); assert 'watering' in d" >nul 2>&1
if not errorlevel 1 (
 start "" http://localhost:5000
 exit /b 0
)
start "" http://localhost:5000
Python\python.exe -B server.py --wifi
pause
