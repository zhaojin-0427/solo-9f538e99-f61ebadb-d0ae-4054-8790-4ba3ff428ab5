#!/bin/sh
# 容器启动前：建表并幂等写入演示数据（单进程执行，避免多 worker 竞争播种）。
set -e

echo "[entrypoint] initializing SQLite at ${NUCMDB_DB:-/data/app.db}"
python -m app.seed

exec "$@"
