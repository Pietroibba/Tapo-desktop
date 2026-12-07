@echo off
rem Crea dist\TapoViewer\TapoViewer.exe (non serve piu' Python per avviarlo).
rem Lancia prima "Avvia TapoViewer.bat" almeno una volta.
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Avvia prima "Avvia TapoViewer.bat" per preparare l'ambiente.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m pip install pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm TapoViewer.spec
echo.
echo Fatto: dist\TapoViewer\TapoViewer.exe
pause
