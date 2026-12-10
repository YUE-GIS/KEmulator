@echo off
rem 双击启动：开一个本地网页控制台，然后用浏览器操作模拟器。
setlocal
set HERE=%~dp0

set PY=
where python >nul 2>nul && set PY=python
if not defined PY where py >nul 2>nul && set PY=py -3
if not defined PY (
  echo 没找到 Python 3。请安装后重试。
  pause
  exit /b 1
)

echo 正在启动 KEmulator 控制台...
echo 浏览器会自动打开；如果没有，手动访问 http://localhost:8765
echo.
echo 关闭这个窗口 = 停止服务（模拟器也会退出）。
echo.

rem 延迟开浏览器，等服务先起来
start "" http://localhost:8765
%PY% "%HERE%kem_web.py"
pause
