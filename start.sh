#!/usr/bin/env bash
# 一键启动（Linux / macOS）  bash start.sh   /   PORT=9000 bash start.sh
set -e
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
PORT="${PORT:-8080}"
SIM_PORT="${SIM_PORT:-9013}"
ADMIN_PW="${ADMIN_INITIAL_PASSWORD:-Admin@12345}"

echo "==> 准备虚拟环境（首次会装依赖，需要能访问 pip 源）"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r backend/requirements.txt

[ -d backend/data ] || echo "==> 未检测到 backend/data，首次启动将初始化空库"

echo "==> 启动仿真模型（端口 ${SIM_PORT}）—— 仅用于看效果，生产请接入内网真实模型"
.venv/bin/python backend/scripts/sim_llm.py --port "$SIM_PORT" > sim_llm.log 2>&1 &
SIM_PID=$!
trap 'kill $SIM_PID 2>/dev/null || true' EXIT

echo ""
echo "    应用地址： http://127.0.0.1:${PORT}"
echo "    账号密码： admin / ${ADMIN_PW}   （登录后请立即修改）"
echo ""
cd backend
exec env LLM_BASE_URL="http://127.0.0.1:${SIM_PORT}/v1" \
  LLM_MODEL="gemma-4-26b-a4b-it" LLM_EMBED_MODEL="sim-embed" \
  OCR_PROVIDER="none" ADMIN_INITIAL_PASSWORD="$ADMIN_PW" \
  ../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
