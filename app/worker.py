"""独立异步摄取 Worker 进程入口（`python -m app.worker`）。

职责：
  1. 启动时扫描 DB 中处于 `queued` 或已超租约的 `running` 任务并补投/回收，
     确保 Redis 重启或 Worker 异常退出后不会丢失任务；
  2. 阻塞消费 Redis 队列（`BRPOP`），调用 `ingestion_service.execute_job(job_id)`；
  3. 定期巡检租约超时任务，响应 SIGTERM/SIGINT 优雅退出。
"""

import logging
import signal
import time

from app.config import settings
from app.core.logging import setup_logging
from app.core.redis_client import get_redis
from app.db import session as db_session
from app.repositories import ingestion_job_repository
from app.services import ingestion_service

logger = logging.getLogger(__name__)

_STOP = False


def _handle_signal(signum, _frame):
    global _STOP
    logger.info("收到退出信号 %s，等待当前任务完成后退出…", signum)
    _STOP = True


def _rehydrate_queued_jobs() -> int:
    """启动时把 DB 里仍在 queued 的任务推回 Redis（防 Redis 重启丢队列通知）。"""
    client = get_redis()
    if client is None:
        return 0
    with db_session.new_session() as db:
        queued = ingestion_job_repository.find_queued(db, limit=500)
        ids = [j.id for j in queued]
    if not ids:
        return 0
    for jid in ids:
        client.lpush(settings.WORKER_QUEUE_KEY, str(jid))
    logger.info("Worker 启动恢复 queued 任务 count=%s", len(ids))
    return len(ids)


def run_worker(*, poll_timeout: int = 5, recover_interval: int = 30) -> None:
    setup_logging(settings.DEBUG)
    worker_id = ingestion_service.default_worker_id()
    logger.info(
        "启动摄取 Worker worker_id=%s queue=%s lease=%ss",
        worker_id, settings.WORKER_QUEUE_KEY, settings.WORKER_LEASE_SECONDS,
    )

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    ingestion_service.recover_stale_jobs()
    _rehydrate_queued_jobs()

    last_recover = time.monotonic()

    while not _STOP:
        now_mono = time.monotonic()
        if now_mono - last_recover >= recover_interval:
            try:
                ingestion_service.recover_stale_jobs()
            except Exception:
                logger.exception("巡检超时任务失败")
            last_recover = now_mono

        client = get_redis()
        if client is None:
            logger.warning("Redis 暂不可用，%ss 后重试连接…", poll_timeout)
            time.sleep(poll_timeout)
            continue

        try:
            item = client.brpop(settings.WORKER_QUEUE_KEY, timeout=poll_timeout)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Redis BRPOP 异常：%s", exc)
            time.sleep(2)
            continue

        if not item:
            continue

        _, raw_id = item
        try:
            job_id = int(raw_id)
        except (TypeError, ValueError):
            logger.warning("忽略非法队列消息 raw=%r", raw_id)
            continue

        ingestion_service.execute_job(job_id, worker_id=worker_id)

    logger.info("Worker 已优雅退出 worker_id=%s", worker_id)


if __name__ == "__main__":
    run_worker()
