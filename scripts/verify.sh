#!/usr/bin/env bash
# 端到端验证入口：先启动后端（本地或容器映射的 8000），再运行纯标准库验证脚本。
# 用法： ./scripts/verify.sh            # 默认 http://127.0.0.1:8000
#       BASE=http://host:8000 ./scripts/verify.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
exec "$PY" scripts/verify_e2e.py
