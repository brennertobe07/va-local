@echo off
REM VA Local daily run: collect -> fetch_docs -> ocr -> analyze -> appointments -> issues -> topics -> render -> push index.html + issues.json to GitHub Pages.
REM Scheduled task "VA Local Daily": 6:45 AM full run, 3:00 PM news fetch only (any start after noon, or "run_daily.bat news",
REM only fetches news feeds into meet.NewsItem: no API calls, no publish). Log: logs\run_YYYY-MM-DD.log (gitignored).
REM Publishes only if collect and render succeed and the page changed. render writes issues.json (Issues view data) beside index.html.
setlocal
cd /d C:\repos\intel\va-local
set PYTHONIOENCODING=utf-8
set PY="C:\Users\brenner_tobe\AppData\Local\Programs\Python\Python312\python.exe"
if not exist logs mkdir logs
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set TODAY=%%d
set LOG=logs\run_%TODAY%.log

echo ===== %DATE% %TIME% start >> %LOG%

for /f %%h in ('powershell -NoProfile -Command "(Get-Date).Hour"') do set HOUR=%%h
if /i "%~1"=="news" goto newsonly
if %HOUR% GEQ 12 goto newsonly

echo --- collect >> %LOG%
%PY% pipeline\collect.py --commit --days-back 14 --days-ahead 60 >> %LOG% 2>&1
if errorlevel 1 (echo collect FAILED - not publishing >> %LOG% & exit /b 1)

echo --- fetch_docs >> %LOG%
%PY% pipeline\fetch_docs.py >> %LOG% 2>&1
if errorlevel 1 echo fetch_docs failed - continuing with what is there >> %LOG%

echo --- ocr (scanned files) >> %LOG%
%PY% pipeline\fetch_docs.py --ocr >> %LOG% 2>&1
if errorlevel 1 echo ocr failed - continuing >> %LOG%

echo --- analyze >> %LOG%
%PY% pipeline\analyze.py >> %LOG% 2>&1
if errorlevel 1 echo analyze failed - continuing with what is there >> %LOG%

echo --- appointments >> %LOG%
%PY% pipeline\analyze.py --appointments >> %LOG% 2>&1
if errorlevel 1 echo appointments failed - continuing >> %LOG%

echo --- issues >> %LOG%
%PY% pipeline\analyze.py --issues >> %LOG% 2>&1
if errorlevel 1 echo issues failed - continuing >> %LOG%

echo --- topics >> %LOG%
%PY% pipeline\analyze.py --topics >> %LOG% 2>&1
if errorlevel 1 echo topics failed - continuing >> %LOG%

echo --- news fetch + tag >> %LOG%
%PY% pipeline\news.py >> %LOG% 2>&1
if errorlevel 1 echo news fetch failed - continuing >> %LOG%
%PY% pipeline\news.py --tag >> %LOG% 2>&1
if errorlevel 1 echo news tag failed - continuing >> %LOG%

echo --- render >> %LOG%
%PY% pipeline\render.py --min-meetings 200 >> %LOG% 2>&1
if errorlevel 1 (echo render stopped - not publishing >> %LOG% & exit /b 1)

echo --- publish >> %LOG%
git add issues.json >> %LOG% 2>&1
git diff --quiet HEAD -- index.html issues.json
if not errorlevel 1 (echo index.html unchanged - nothing to push >> %LOG% & goto done)
git add index.html issues.json >> %LOG% 2>&1
git commit -m "Daily update %TODAY%" >> %LOG% 2>&1
git push origin main >> %LOG% 2>&1
if errorlevel 1 (echo push FAILED >> %LOG% & exit /b 1)

:done
echo ===== %DATE% %TIME% done >> %LOG%
exit /b 0

:newsonly
echo --- news fetch only (afternoon run) >> %LOG%
%PY% pipeline\news.py >> %LOG% 2>&1
if errorlevel 1 (echo news fetch failed >> %LOG% & exit /b 1)
echo ===== %DATE% %TIME% news done >> %LOG%
exit /b 0
