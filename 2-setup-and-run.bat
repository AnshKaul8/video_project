cd /d "%~dp0"
python -m pip install --user -r backend\requirements.txt
call npm install --no-audit --no-fund
call npm start
pause
