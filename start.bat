@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PORT=8080
set SIM_PORT=9013
if "%ADMIN_INITIAL_PASSWORD%"=="" set ADMIN_INITIAL_PASSWORD=Admin@12345

echo ==^> 准备虚拟环境（首次会装依赖，需要能访问 pip 源）
if not exist .venv python -m venv .venv
call .venv\Scripts\pip install -q --upgrade pip
call .venv\Scripts\pip install -q -r backend\requirements.txt

if not exist backend\data echo ==^> 未检测到 backend\data，首次启动将初始化空库

echo ==^> 启动仿真模型（端口 %SIM_PORT%）—— 仅用于看效果，生产请接入内网真实模型
start "仿真模型（仅演示）" /min .venv\Scripts\python backend\scripts\sim_llm.py --port %SIM_PORT%

echo.
echo     应用地址： http://127.0.0.1:%PORT%
echo     账号密码： admin / %ADMIN_INITIAL_PASSWORD%   （登录后请立即修改）
echo.
cd backend
set LLM_BASE_URL=http://127.0.0.1:%SIM_PORT%/v1
set LLM_MODEL=gemma-4-26b-a4b-it
set LLM_EMBED_MODEL=sim-embed
set OCR_PROVIDER=none
..\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
pause
