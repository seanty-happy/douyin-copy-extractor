@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0.venv\bin\python.exe"

if not exist "%PY%" (
  echo 还没有虚拟环境，先运行 安装依赖.bat
  pause
  exit /b 1
)

echo 正在打开抖音文案提取界面...
echo 关闭这个窗口会停止服务。
"%PY%" "%~dp0app.py"
pause
