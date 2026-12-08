@echo off
rem Step-by-step screenshot driver for the KEmulator bridge build.
rem
rem Usage:
rem   run_capture.bat <game.jar>              interactive: press keys, save shots
rem   run_capture.bat <game.jar> <save-dir>   same, but boot from a prepared save
rem or drag a .jar file onto this .bat.
rem
rem No --device here on purpose: the emulator already defaults to
rem "240x320 (COMMON - full screen)". A made-up name like SonyEricssonK800 does
rem not exist in presets.xml and aborts startup with an NPE.
setlocal
set HERE=%~dp0

if "%~1"=="" (
  echo usage: run_capture.bat game.jar [rms-save-dir]
  echo.
  echo Drag a .jar onto this file, or pass it as the first argument.
  pause
  exit /b 1
)

rem ---- java: JRE 8 only, modern JDKs removed APIs KEmulator needs ----
set JAVA=%JAVA_HOME%\bin\java.exe
if not exist "%JAVA%" set JAVA=C:\Program Files\Java\jre1.8.0_351\bin\java.exe
if not exist "%JAVA%" (
  echo JRE 8 not found. Edit the JAVA= line in this file to point at one.
  pause
  exit /b 1
)

rem ---- python 3 ----
set PY=
where python >nul 2>nul && set PY=python
if not defined PY where py >nul 2>nul && set PY=py -3
if not defined PY (
  echo Python 3 not found in PATH. Install it, or edit the PY= line here.
  pause
  exit /b 1
)

set RMSARG=
if not "%~2"=="" set RMSARG=--rms "%~2"

%PY% "%HERE%capture_maps.py" "%~1" --java "%JAVA%" --workdir "%HERE%" --emu-jar "%HERE%KEmulator-bridge.jar" --out "%HERE%shots" %RMSARG%
echo.
echo shots are in %HERE%shots
pause
