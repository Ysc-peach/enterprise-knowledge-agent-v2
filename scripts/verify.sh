#!/usr/bin/env bash
# 一条命令跑完"这台机器上不需要任何外部服务就能验证的一切"。
#
# 为什么要这么一层薄壳：CI 里如果直接把 pytest 命令抄一遍，那"CI 绿了"和
# "你本地跑的东西"就是两件事 —— 迟早出现 CI 少跑一步、或者本地多跑一步而没人发现。
# 收敛成一个入口之后，CI 只是 `bash scripts/verify.sh`，人和机器跑的是同一份。
#
# 用法：
#   bash scripts/verify.sh              # 默认套件 + 评测 Tier 0/1a（带退出码门禁）
#   bash scripts/verify.sh --skip-eval  # 只跑测试
#
# ⚠️ 它**不覆盖**的部分写在最后打印出来，不是靠人记住。
set -euo pipefail

cd "$(dirname "$0")/.."

PY="${PYTHON:-python3}"
if [ -x ".venv/Scripts/python.exe" ]; then
  PY=".venv/Scripts/python.exe"       # Windows 上的 venv 布局
elif [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"               # Linux / macOS（CI 上是这一支）
fi

echo "== 解释器: $PY"
"$PY" --version

echo
echo "== 1/2 默认测试套件（SQLite + 假上游，不需要 MySQL/Milvus/Redis/API key）"
"$PY" -m pytest

if [ "${1:-}" = "--skip-eval" ]; then
  echo
  echo "已按 --skip-eval 跳过评测。"
  exit 0
fi

echo
echo "== 2/2 评测：Tier 0 + Tier 1a，退出码就是门禁"
# 报告自带退出码语义：0 通过 / 1 硬门禁（非现行文档被召回）/ 2 指标退步 / 3 没跑出结果。
# 让 CI 直接吃这个码，而不是"跑完再人肉看报告"—— 人肉看报告的门禁等于没有门禁。
"$PY" -m evaluation.report

echo
echo "== 全部通过。但这一条命令**没有**验证以下任何一项："
echo "   · 真 MySQL 的 FULLTEXT ngram 分支   → RUN_MYSQL_INTEGRATION=1 + python -m pytest tests/test_mysql_hybrid.py"
echo "   · 并发灌库不死锁（间隙锁只在 InnoDB 存在）→ RUN_MYSQL_INTEGRATION=1 + tests/test_ingest_concurrency_mysql.py"
echo "   · 真向量路 Tier 1b（要 embedding key + Milvus）→ python -m evaluation.report --mysql"
echo "   · 注入鲁棒性 Tier 2（要 LLM key）→ 同上，报告里 tier2 那一档"
echo "   · 容器与前端构建 → deploy/README.md 的应用栈一节"
