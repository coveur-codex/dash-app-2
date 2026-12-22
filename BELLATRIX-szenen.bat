@echo off
setlocal
pushd "%~dp0"
set PYTHONUTF8=1
if not exist ".venv\Scripts\python.exe" (
  echo Bitte zuerst die Worker-Umgebung laut README einrichten.
  popd
  exit /b 1
)
if not defined DASH_SECRET_KEY set DASH_SECRET_KEY=worker-ohne-web-session
if not defined DB_USER set DB_USER=dash2_app
if not defined DB_PASSWORD (
  echo DB_PASSWORD fuer den Worker fehlt.
  popd
  exit /b 1
)
if not defined VIDEOS_ROOT (
  echo VIDEOS_ROOT auf der NAS-Freigabe fehlt.
  popd
  exit /b 1
)
echo Bellatrix v2 - deutsche Kapitel und Whisper-Transkription
".venv\Scripts\python.exe" -m library.speech
if errorlevel 1 (
  echo Spracherkennung nicht bereit. Bitte die Meldung oben pruefen.
  echo Die Kapitelanalyse bleibt verfuegbar.
)
".venv\Scripts\python.exe" manage.py procrastinate worker --queues omni_v2,omni --concurrency 1
set "worker_exit=%errorlevel%"
popd
exit /b %worker_exit%
