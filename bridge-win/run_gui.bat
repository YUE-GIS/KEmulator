@echo off
setlocal
set HERE=%~dp0
set PY=

rem 1. explicit override
if defined PYTHON set "PY=%PYTHON%"

rem 2. uv-managed python (uv python find prints an absolute path)
if not defined PY (
  for /f "usebackq delims=" %%i in (`uv python find 2^>nul`) do set "PY=%%i"
)

rem 3. uv run as a fallback
if not defined PY (
  where uv >nul 2>nul && set "PY=uv run python"
)

rem 4. plain python on PATH
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)

rem 5. official python launcher
if not defined PY (
  where py >nul 2>nul && set "PY=py -3"
)

if not defined PY (
  echo.
  echo Python 3 not found.
  echo Set PYTHON to your python.exe path and retry, e.g.
  echo   set PYTHON=C://path//to//python.exe
  echo.
  pause
  exit /b 1
)

echo.
echo Starting KEmulator console...
echo Open http://localhost:8765 in your browser.
echo Close this window to stop the server ^(and the emulator^).
echo.
start "" http://localhost:8765
%PY% "%HERE%kem_web.py"
echo.
pause
