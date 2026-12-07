#!/usr/bin/env bash
# 端到端验证入口（纯 Python 标准库）。
# 用法： ./scripts/verify.sh                 # 默认 http://127.0.0.1:8000（需先启动后端）
#       BASE=http://host:8000 ./scripts/verify.sh
#
# 依次执行：
#   1) verify_e2e.py              排班/换班/现场接班基线（118 项断言）
#   2) verify_leave_payroll.py   请假/销假/替班/假额/工资衔接 + 80×20 载荷基准（236 项）
#   3) verify_leave_restart.py   自起 8013 临时进程，真实 kill/重启验证发件箱补投（17 项）
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"

echo "########## 1/3 排班与换班基线 E2E ##########"
BASE="${BASE:-http://127.0.0.1:8000}" "$PY" scripts/verify_e2e.py

echo "########## 2/3 请假/销假/工资衔接 E2E + 载荷基准 ##########"
BASE="${BASE:-http://127.0.0.1:8000}" "$PY" scripts/verify_leave_payroll.py

echo "########## 3/3 真实进程重启恢复（自管临时服务） ##########"
"$PY" scripts/verify_leave_restart.py

echo "全部验证脚本通过。"
