@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo 没有找到 python，请先安装 Python 3.10+。
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" if not exist ".venv\bin\python.exe" (
  echo 正在创建虚拟环境...
  python -m venv .venv
)

set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=.venv\bin\python.exe"

echo 正在安装依赖...
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 (
  echo 依赖安装失败。
  pause
  exit /b 1
)

if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo 已创建 .env，请填入 DASHSCOPE_API_KEY 后再启动。
)

echo 安装完成。接下来双击 启动UI.bat 即可。
pause
