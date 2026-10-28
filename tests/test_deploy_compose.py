"""交付面（deploy/ + .dockerignore）的守卫。

为什么这一层值得用测试守：Dockerfile 与 compose 里的错**不会让任何 Python 用例变红**。
它们只在"别人照着 README 部署"的那一刻爆炸，而且爆炸点离根因很远：
探活命令写错 = 容器永远 unhealthy，日志里什么异常都没有；
`.dockerignore` 漏了 `.env` = MySQL 密码和两个付费 key 被烤进镜像层，
之后 `docker save` 或推去 registry 就等于把凭据发出去，删文件都拿不回来（层还在历史里）。

外部依赖：只读这些文本文件，加上一个本机 stub HTTP 服务。**不需要 Docker 在跑。**
"""

import json
import subprocess
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "deploy" / "docker-compose.app.yml"
DOCKERFILE = ROOT / "deploy" / "Dockerfile"
WEB_DOCKERFILE = ROOT / "deploy" / "Dockerfile.web"
ENTRYPOINT = ROOT / "deploy" / "docker-entrypoint.sh"
DOCKERIGNORE = ROOT / ".dockerignore"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def _api_healthcheck() -> str:
    test = _compose()["services"]["api"]["healthcheck"]["test"]
    assert isinstance(test, str), f"探活命令的形状变了：{test!r}"
    return test


class _Stub(BaseHTTPRequestHandler):
    """假 /api/health：**HTTP 状态恒 200**，健康与否写在 body 的 code 里。

    这不是偷懒，是被测对象的行为 —— `app/api/health.py` 就是这么约定的
    （"HTTP 状态码仍统一 200"）。所以探活如果只看状态码，它就永远健康。
    """

    code = 0

    def do_GET(self):
        body = json.dumps({"code": type(self).code, "mysql": "ok" if self.code == 0 else "fail"}
                          ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):   # 静音，否则测试输出里全是访问日志
        pass


@contextmanager
def stub_health(code: int):
    """在随机空闲端口上起一个 stub，返回端口号。

    端口不能写死 8000：那是本机 uvicorn 的端口，测试去抢它会让"跑测试"和
    "跑着应用"两件事互相干扰，而且失败原因完全看不出来。
    """
    handler = type("_Handler", (_Stub,), {"code": code})
    server = HTTPServer(("127.0.0.1", 0), handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def _run_healthcheck(port: int) -> int:
    """把 compose 里那条探活命令原样跑一遍，只是把端口换成 stub 的、解释器换成本次的。"""
    cmd = _api_healthcheck().replace("python -c", f'"{sys.executable}" -c', 1)
    cmd = cmd.replace(":8000", f":{port}")
    assert str(port) in cmd, "命令里没找到 8000 端口，替换没生效 —— 这条测试就没在测东西"
    return subprocess.run(cmd, shell=True).returncode


# ==================== 1. 探活命令必须真的能区分健康与"200 但坏了" ====================


def test_healthcheck_passes_when_all_components_are_ok():
    with stub_health(code=0) as port:
        assert _run_healthcheck(port) == 0, "全健康时探活却失败：容器会被判 unhealthy 起不来"


def test_healthcheck_fails_when_a_component_is_down_despite_http_200():
    """🔴 这条是整个文件存在的理由。

    MySQL 挂着时 `/api/health` 仍然返回 **HTTP 200**（项目约定），差别只在 body 的 code。
    所以"用状态码探活"的实现会通过这条 stub、却在真实故障时永远显示健康 ——
    一个永远绿的检查比没有检查更糟，因为编排系统会信它。
    """
    with stub_health(code=50001) as port:
        assert _run_healthcheck(port) != 0, (
            "探活命令只看得到 HTTP 200，读不出 body 里的 code：组件挂了它照样报健康"
        )


def test_healthcheck_reads_the_code_field_not_the_status_line():
    """钉住"读 code"这件事本身：换成 `curl -f` 之类的状态码探测就会红。

    上面两条测的是行为，这条测的是形状 —— 有人"简化"成 curl 时，
    行为测试可能因为 stub 恰好也返回 200/非 200 而蒙混过去。
    """
    cmd = _api_healthcheck()
    assert "code" in cmd, cmd
    assert "curl" not in cmd, "curl 探活只能看到状态码，而这个接口恒 200"


# ==================== 2. 秘密不进镜像 ====================


def test_dockerignore_blocks_the_env_file():
    """.env 里是 MySQL 密码 + 两个付费 key。它进构建上下文 = 进镜像层。

    只断言"这一行存在"是不够的：`.env.example` 之类的排除项会写成同样的意思，
    所以这里比的是**去掉注释后的条目集合**。
    """
    entries = {
        line.strip() for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert ".env" in entries, sorted(entries)[:5]


def test_dockerfiles_never_copy_the_whole_context():
    """`COPY . .` 会把上下文里的一切带进去 —— 包括 `.env`，如果哪天有人改名单的话。

    两道墙只要留一道就行，但这两道都是"另一道被人删掉时唯一的挡板"，
    而代价是一行断言。
    """
    for dockerfile in (DOCKERFILE, WEB_DOCKERFILE):
        text = dockerfile.read_text(encoding="utf-8")
        assert "COPY . ." not in text and "COPY .  " not in text, dockerfile.name


# ==================== 3. 启动顺序：迁移先于服务 ====================


def test_entrypoint_upgrades_the_schema_before_serving():
    """`main.py` 一被 import 就 `init_db()`，表不全时它抛 RuntimeError。

    那个异常长得像"应用崩了"，真事却是"该跑的迁移没跑"。
    所以镜像必须自己先 `alembic upgrade head`。
    """
    text = ENTRYPOINT.read_text(encoding="utf-8")
    assert "alembic upgrade head" in text
    assert "exec" in text, "入口脚本得把后面的命令接上，不然 CMD 永远轮不到执行"


def test_backend_image_runs_as_non_root():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "USER app" in text, "以 root 跑容器：逃逸时拿到的就是 root"


# ==================== 4. compose 的服务发现与暴露面 ====================


def test_api_overrides_the_loopback_hosts_from_env_file():
    """.env 里的 127.0.0.1 是"本机开发"的默认，在容器里指的是容器自己。

    不盖掉的症状是应用连不上库、日志写着 host 不存在 —— 而那份 .env 看起来完全正常。
    """
    env = _compose()["services"]["api"]["environment"]
    assert env["MYSQL_HOST"] == "mysql"
    assert env["REDIS_HOST"] == "redis"
    assert env["APP_ENV"] == "prod", "容器里跑 dev 会把调试台挂在 /devtools 上"


def test_datastores_are_not_published_to_the_host():
    """MySQL / Redis 不映射端口到宿主机。

    这台机器上已经有一个原生 MySQL80 服务占着 3306；再把容器端口映射出来，
    除了多一个"两个 3306 谁是谁"的坑之外没有收益，而暴露数据库端口在**公司电脑**上
    是一条真实的攻击面（内网里任何人都能来试那个空/弱密码）。
    """
    services = _compose()["services"]
    for name in ("mysql", "redis"):
        assert "ports" not in services[name], f"{name} 把端口映射到宿主机上了"


def test_api_waits_for_the_datastores_to_be_healthy():
    """`depends_on` 不带健康条件等于只保证"起过"，不保证"能用"。

    没这一条时冷启动的第一批请求会打在还没准备好的 MySQL 上 ——
    而 compose 默认重启策略会把它藏起来。
    """
    depends = _compose()["services"]["api"]["depends_on"]
    assert isinstance(depends, dict), depends
    for name in ("mysql", "redis"):
        assert depends[name]["condition"] == "service_healthy", name


# ==================== 5. 变量插值：报错文案不能变成值 ====================


def test_mysql_root_password_interpolates_only_the_variable():
    """`${VAR:?}` 后面**不能再跟任何文字** ——  YAML 会把那段文字拼进值里。

    这是 2026-10-19 第一次真跑应用栈时炸出来的：那行原本写的是

        MYSQL_ROOT_PASSWORD: ${MYSQL_PASSWORD:?}.env 里必须有 MYSQL_PASSWORD

    本意"没填就报错"，实际得到一个 root 密码
    `${MYSQL_PASSWORD}.env 里必须有 MYSQL_PASSWORD`（容器里量到长度 38），
    而 api 用的是干净的 `${MYSQL_PASSWORD}` → 永远 `Access denied`。
    报错文案要生效必须写在**花括号里面**。
    """
    import re

    value = _compose()["services"]["mysql"]["environment"]["MYSQL_ROOT_PASSWORD"]
    assert re.fullmatch(r"\$\{MYSQL_PASSWORD:\?[^}]*\}", value), (
        f"root 密码的插值形状不对，花括号外有残留文字会被拼进密码：{value!r}"
    )


# ==================== 6. MySQL 探活必须真的验凭据 ====================


def test_mysql_healthcheck_verifies_authentication():
    """不能用 `mysqladmin ping`：**它认证失败也返回 0**。

    2026-10-19 实测（同一条命令、同一个 wrongpass）：

        mysqladmin ping   -> 打出 "Access denied" 但退出码 0
        mysqladmin status -> 退出码 1

    用 ping 的后果不是"检查太松"这么轻：`api` 的 `depends_on: service_healthy`
    拿到的是一道**绿色放行**，于是"库密码根本不对"这种整体起不来的故障，
    会被编排系统当成"依赖已就绪"。和本文件第 1 节那条是同一种病，只是换了个组件。
    """
    test = _compose()["services"]["mysql"]["healthcheck"]["test"]
    joined = " ".join(test) if isinstance(test, list) else str(test)
    assert "ping" not in joined, f"ping 不校验凭据，坏了也报健康：{joined}"
    assert "status" in joined or " -e" in joined or "SELECT" in joined.upper(), (
        f"探活里没有任何需要真正认证成功的动作：{joined}"
    )


# ==================== 7. 前端构建要带上仓库自己的 registry 钉法 ====================


def test_backend_image_ships_the_env_template_its_guard_reads():
    """api 镜像必须**真的能拿到** `.env.example` —— prod 的密钥校验拿它当数据源。

    漏掉它的后果不是"校验静默失效"（那才是真怕的那种）：`app/config.py` 在读不到模板时
    选择拒绝启动，所以表现是"prod 容器起不来、日志写着无法核对 JWT_SECRET"。
    但"起不来"要是在人部署的那一刻才发生，排查成本仍然是整晚 —— 所以这里提前挡住。

    2026-10-19 实装时这条被**两个**坑同时挡住过：Dockerfile 忘了 COPY，
    以及 `.dockerignore` 里的 `.env.*` 把模板也排除了（COPY 直接构建失败：
    `"/.env.example": not found`）。只断言 Dockerfile 里有那行是不够的，
    所以两条一起断言。
    """
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")
    assert ".env.example" in dockerfile, (
        "Dockerfile 没把 .env.example 带进镜像，prod 启动校验会查不到占位符而起不来"
    )

    entries = [
        line.strip() for line in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    blocks_env = any(e in (".env.*", ".env.example") for e in entries)
    if blocks_env:
        idx_block = next(i for i, e in enumerate(entries) if e in (".env.*", ".env.example"))
        re_included = [i for i, e in enumerate(entries) if e == "!.env.example"]
        assert any(i > idx_block for i in re_included), (
            ".dockerignore 排除了 .env.* 却没有在其后 `!` 放回 .env.example —— "
            "顺序反了 Docker 不会重新纳入"
        )


def test_web_dockerfile_copies_the_npm_registry_pin():
    """`frontend/.npmrc` 和 package.json 必须同层 COPY 进镜像。

    那份 .npmrc 是**仓库既有约定**（把 registry 钉在 npmmirror），不是某台机器的偏方。
    漏掉它的症状很难看：`npm ci` 会先跑两分半再去 registry.npmjs.org 上撞
    ECONNRESET —— 报的是"网络问题"，而根因是构建没继承项目的源配置。
    写在 Dockerfile 里而不是让人配全局 npm：构建结果不该依赖构建机器的个人环境。
    """
    text = WEB_DOCKERFILE.read_text(encoding="utf-8")
    ci_line = next((ln for ln in text.splitlines() if "npm ci" in ln), "")
    copies = [ln for ln in text.splitlines() if ln.strip().startswith("COPY")]
    deps_copy = next(
        (ln for ln in copies if "package.json" in ln and "package-lock.json" in ln), ""
    )
    assert deps_copy, "找不到依赖层的 COPY"
    assert ".npmrc" in deps_copy, (
        f"依赖层没带上 .npmrc，容器里会退回官方 registry：{deps_copy}"
    )
    assert "npm ci" in text and ci_line, "构建步骤被改动，这条守卫的靶子没了"


def test_every_service_survives_a_docker_daemon_restart():
    """🔴 四个服务都必须带 `restart: unless-stopped`。

    2026-10-29 实测：Docker Desktop 的引擎重启了一次，四个容器全部变成
    `Exited (255)` 躺在那里 —— 镜像在、数据卷在、命令照抄 README 也起得来，
    但 8080 上什么都没有，而**这是你要拿去演示的那一刻**。
    更难受的是它长得像"我昨天明明跑起来了"：容器列表里名字还在，只是状态是 Exited。

    为什么是 `unless-stopped` 而不是 `always`：这套栈是真会被手动 `down`/`stop` 的
    （换 .env、清库重灌），`always` 会在下次引擎启动时把它强行拉回来，
    于是"我故意停掉的"变成"它自己活了"，那种时候人只会怀疑自己按错了按钮。
    """
    services = _compose()["services"]
    assert set(services) == {"mysql", "redis", "api", "web"}, sorted(services)
    for name, svc in services.items():
        assert svc.get("restart") == "unless-stopped", (
            f"{name} 没有 restart 策略：引擎一重启它就留在 Exited 状态，演示现场会直接空掉"
        )


def test_published_host_ports_are_overridable():
    """宿主端口必须能覆盖（默认值保持 8080 / 8000，别让人改习惯）。

    2026-10-29 实测：这台机器上另有 node 与 python 开发服务占了 8080 / 8000，
    而 Windows 上"更精确的监听"（127.0.0.1:8000）会抢走同端口 0.0.0.0:8000 的连接 ——
    结果 `docker port` 显示绑定成功、容器全 healthy、`curl` 拿到的却是**别的应用**的
    404（响应头里 X-Powered-By: Express 与 Server: WSGIServer，一眼就不是 FastAPI）。
    写死端口时这条故障只有一个修法：去关别人的进程。换成可覆盖，演示栈就能避让，
    而默认值不动 —— README 里那串 8080 还是对的。
    """
    services = _compose()["services"]
    web_ports = services["web"]["ports"]
    api_ports = services["api"]["ports"]
    assert any("${WEB_PORT:-8080}:80" in str(p) for p in web_ports), web_ports
    assert any("${API_PORT:-8000}:8000" in str(p) for p in api_ports), api_ports
