#!/usr/bin/env bash
# 演示版一键启动（Linux / macOS）
# 用法：bash start.sh            默认 http://127.0.0.1:8080
#       PORT=9000 bash start.sh  换端口
set -e
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
PORT="${PORT:-8080}"
MOCK_PORT="${MOCK_PORT:-9011}"

echo "==> 准备 Python 虚拟环境（首次会安装依赖，需要能访问 pip 源）"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r backend/requirements.txt

if [ ! -f backend/.env ]; then
  cp backend/.env.example backend/.env
  # 演示版默认指向随包携带的 Mock 模型：只演示链路，不产生真实文风
  .venv/bin/python - "$MOCK_PORT" <<'PY'
import re, sys
port = sys.argv[1]
path = "backend/.env"
text = open(path, encoding="utf-8").read()
text = re.sub(r"^LLM_BASE_URL=.*$", f"LLM_BASE_URL=http://127.0.0.1:{port}/v1", text, flags=re.M)
open(path, "w", encoding="utf-8").write(text)
PY
  echo "==> 已生成 backend/.env（指向演示用 Mock 模型）"
fi

echo "==> 启动 Mock 模型（端口 ${MOCK_PORT}）—— 返回固定假数据，仅供看界面与链路"
.venv/bin/python backend/scripts/mock_llm.py --port "$MOCK_PORT" > mock_llm.log 2>&1 &
MOCK_PID=$!
trap 'kill $MOCK_PID 2>/dev/null || true' EXIT

echo ""
echo "    打开： http://127.0.0.1:${PORT}"
echo "    账号： admin / Sim@123456   （演示库密码，正式使用请立刻修改）"
echo ""
cd backend
exec ../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
