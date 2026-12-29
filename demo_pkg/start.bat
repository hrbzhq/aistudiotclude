@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PORT=8080
set MOCK_PORT=9011

echo ==^> 准备 Python 虚拟环境（首次会安装依赖，需要能访问 pip 源）
if not exist .venv python -m venv .venv
call .venv\Scripts\pip install -q --upgrade pip
call .venv\Scripts\pip install -q -r backend\requirements.txt

if not exist backend\.env (
  copy backend\.env.example backend\.env >nul
  .venv\Scripts\python -c "import re;p='backend/.env';s=open(p,encoding='utf-8').read();s=re.sub(r'^LLM_BASE_URL=.*$','LLM_BASE_URL=http://127.0.0.1:%MOCK_PORT%/v1',s,flags=re.M);open(p,'w',encoding='utf-8').write(s)"
  echo ==^> 已生成 backend\.env（指向演示用 Mock 模型）
)

echo ==^> 启动 Mock 模型（端口 %MOCK_PORT%）—— 返回固定假数据，仅供看界面与链路
start "Mock 模型（仅演示）" /min .venv\Scripts\python backend\scripts\mock_llm.py --port %MOCK_PORT%

echo.
echo     打开： http://127.0.0.1:%PORT%
echo     账号： admin / Sim@123456   （演示库密码，正式使用请立刻修改）
echo.
cd backend
..\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
pause
