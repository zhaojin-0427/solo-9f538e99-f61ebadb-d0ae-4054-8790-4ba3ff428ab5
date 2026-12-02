#!/usr/bin/env bash
# 一键自测：编译检查 -> 单元/集成测试（unittest）-> 临时起服务 -> HTTP 端到端冒烟。
# 用法：bash scripts/selftest.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON="${PYTHON:-python3}"
PORT="${SMOKE_PORT:-8011}"

echo "== [1/4] Python 编译检查 =="
"$PYTHON" -m compileall -q app wsgi.py scripts/live_smoke.py
echo "compile OK"

echo "== [2/4] 单元 + Flask 集成测试（unittest） =="
"$PYTHON" -m unittest discover -s tests -v 2>&1 | tail -30

echo "== [3/4] 启动临时演示服务（端口 ${PORT}，独立临时库） =="
TMPDB="$(mktemp -d)"
export NUCMDB_DB="$TMPDB/selftest.db"
export SEED_DEMO=1

if "$PYTHON" -c "import gunicorn" 2>/dev/null; then
  "$PYTHON" -m gunicorn --bind "127.0.0.1:${PORT}" --workers 1 \
    --timeout 60 wsgi:app >"$TMPDB/gunicorn.log" 2>&1 &
else
  PORT="$PORT" "$PYTHON" wsgi.py >"$TMPDB/flask.log" 2>&1 &
fi
SRV_PID=$!

cleanup() {
  kill "$SRV_PID" 2>/dev/null || true
  wait "$SRV_PID" 2>/dev/null || true
  rm -rf "$TMPDB"
}
trap cleanup EXIT

# curl 自带重试，等待健康检查就绪（不依赖前台 sleep）。
curl -sf --retry 40 --retry-delay 1 --retry-connrefused \
  "http://127.0.0.1:${PORT}/api/health" >/dev/null

echo "== [4/4] HTTP 端到端冒烟 =="
"$PYTHON" scripts/live_smoke.py "http://127.0.0.1:${PORT}"

echo
echo "SELFTEST OK：引擎/集成测试与线上业务流全部通过。"
