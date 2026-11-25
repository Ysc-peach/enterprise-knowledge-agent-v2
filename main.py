import uvicorn

from app import create_app
from app.config import settings
from app.db.init_db import init_db

app = create_app()

if __name__ == "__main__":
    # 建表校验 + 播种角色（幂等）。放在 __main__ 与容器 entrypoint 里显式执行，
    # 避免 `uvicorn main:app --workers N` 多进程 import 时重复并发执行 init_db()。
    init_db()
    # host / port / reload 都从 .env 读：
    #   APP_HOST=0.0.0.0 可让同局域网的手机、另一台电脑访问
    uvicorn.run(
        "main:app",
        host=settings.APP_HOST,
        port=settings.APP_PORT,
        reload=settings.APP_RELOAD,
    )
