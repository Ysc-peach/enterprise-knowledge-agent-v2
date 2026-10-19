# 后端运行时镜像。构建上下文是**仓库根**（不是 deploy/），所以：
#   docker build -f deploy/Dockerfile -t enterprise-kb-api:dev .
#
# 依赖层放最前面是刻意的：`COPY requirements.txt` + `pip install` 之后才 COPY 代码，
# 改一行应用代码不会让 62 个包重装一遍（缓存命中率决定本地迭代的速度）。
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 只带运行时要的东西。评测层（evaluation/）、测试、前端产物都不进镜像 ——
# 它们属于 CI 和本机，混进运行时镜像只会让"这个容器能干什么"变得说不清。
COPY alembic.ini main.py ./
COPY app ./app
COPY migrations ./migrations
# ⚠️ 这一行不是冗余，是**给启动校验当数据源**：prod 要拿 JWT_SECRET 和 `.env.example`
# 里那句公开占位符比对（见 `app/config.py` 的 `_check_deployment_safety`）。
# 模板不带进镜像，容器里就"查不到占位符"，而查不到时报的是拒绝启动而不是放行 ——
# 所以漏掉这行的表现是"prod 容器起不来"，不是"安全校验静默失效"。
COPY .env.example ./

COPY deploy/docker-entrypoint.sh /usr/local/bin/entrypoint.sh
# `sed -i 's/\r$//'` 不是装饰：这份脚本在 Windows 工作树里被 checkout 成 CRLF 的话，
# sh 会把 `\r` 当成命令的一部分，容器起不来，而报的是"no such file or directory"
# —— 指向解释器，完全不指向真正的原因（行尾）。构建期归一化，一次解决所有检出配置。
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh \
    && chmod +x /usr/local/bin/entrypoint.sh

# 非 root 运行。`uploads/` 与 `logs/` 必须归它，否则第一个上传请求就是 500，
# 而报错写的是权限而不是配置。
RUN groupadd --system app \
    && useradd --system --gid app --home-dir /home/app --shell /usr/sbin/nologin app \
    && mkdir -p /app/uploads /app/logs \
    && chown -R app:app /app
USER app

EXPOSE 8000

# `--host 0.0.0.0` 写在 CMD 里而不是读 .env 的 APP_HOST：容器内要监听所有网卡，
# 而 .env 里那个值默认是 127.0.0.1（本机开发的合理默认）。让镜像自己决定它必需的绑定，
# 比要求每个使用者改 .env 更不容易出错。
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
