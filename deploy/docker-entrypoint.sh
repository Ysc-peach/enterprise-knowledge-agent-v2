#!/bin/sh
# 容器启动前把库结构升到代码的 head，然后才拉起 uvicorn。
#
# 为什么迁移要在这里做，而不是交给 `init_db()`：`main.py` 一被 import 就调 `init_db()`，
# 而它发现表不全时抛的是 RuntimeError("...请先执行 alembic upgrade head") ——
# 那本是一条**运维要做的事**，出现在容器日志里却长得像"应用崩了"，
# 还会让 compose 的 healthcheck 一直红，看不出真正缺的是哪一步。
#
# ⚠️ 多副本同时启动会并发跑同一批迁移（Alembic 没有分布式锁）。当前目标形态是
# 单机部署，所以这里按"启动即升级"；要上多副本，得把它改成一次性的 migration job
# （`compose --profile migrate` 或 K8s Job），而不是加个 sleep 假装解决了。
set -e

echo "[entrypoint] alembic upgrade head"
alembic upgrade head

echo "[entrypoint] init_db"
python -m app.db.init_db

echo "[entrypoint] exec $*"
exec "$@"
