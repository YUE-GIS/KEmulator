@echo off
rem Step-by-step screenshot driver for the bridge build.
rem Usage:
rem   run_capture.bat <game.jar> [rms-save-dir]
rem or drag a .jar file onto this .bat.
setlocal
set HERE=%~dp0
if "%~1"=="" (
  echo usage: run_capture.bat game.jar [rms-save-dir]
  pause
  exit /b 1
)
set JAVA=%JAVA_HOME%\bin\java.exe
if not exist "%JAVA%" set JAVA=C:\Program Files\Java\jre1.8.0_351\bin\java.exe
if not exist "%JAVA%" (
  echo JRE 8 not found. Edit JAVA= in this file.
  pause
  exit /b 1
)
set RMSARG=
if not "%~2"=="" set RMSARG=--rms "%~2"
python "%HERE%capture_maps.py" "%~1" --java "%JAVA%" --workdir "%HERE%" --emu-jar "%HERE%KEmulator-bridge.jar" --device SonyEricssonK800 --out "%HERE%shots" %RMSARG%
pause
