@echo off
setlocal
cd /d "%~dp0"

rem --- trova Python ---------------------------------------------------------
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
  echo Python non trovato.
  echo Installa Python 3.10 o successivo da https://www.python.org/downloads/
  echo ^(spunta "Add python.exe to PATH" durante l'installazione^), poi rilancia questo file.
  pause
  exit /b 1
)

rem --- primo avvio: ambiente virtuale e dipendenze --------------------------
if not exist ".venv\Scripts\pythonw.exe" (
  echo Primo avvio: preparo l'ambiente, serve qualche minuto...
  %PY% -m venv .venv || ( echo Errore nella creazione dell'ambiente. & pause & exit /b 1 )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || ( echo Installazione dipendenze fallita. & pause & exit /b 1 )
)

start "" ".venv\Scripts\pythonw.exe" tapo_viewer.py
