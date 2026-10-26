"""部署面的启动校验：`APP_ENV` 与 `JWT_SECRET`。

这一层的判据和别的配置不一样：**错了不是"功能差一点"，是"整个身份层可以被伪造"**。
签名密钥还是默认值时，任何人都能自己签一个 admin 的 token 打上接口，而且系统照常启动、
日志照常、测试照常全绿 —— 所以它必须在启动时就拦，而不是等某个接口去检查。

`Settings(...)` 会读项目根的 .env，因此这里的每一条都**显式传自己关心的字段**，
不让断言取决于这台机器上 .env 写了什么。
"""

import pytest
from app.config import (
    DEFAULT_JWT_SECRET,
    MIN_JWT_SECRET_CHARS,
    Settings,
    UnsafeProductionConfig,
)

STRONG = "x" * MIN_JWT_SECRET_CHARS


def test_prod_refuses_the_default_jwt_secret():
    """prod + 默认密钥 → 拒绝启动。

    默认值 `change-me` 是仓库里公开的字符串。带着它上 prod 等于没有鉴权，
    而"没有鉴权"这件事在运行时表现得和正常一模一样。
    """
    with pytest.raises(UnsafeProductionConfig, match="JWT_SECRET"):
        Settings(APP_ENV="prod", JWT_SECRET=DEFAULT_JWT_SECRET)


def test_prod_refuses_a_too_short_jwt_secret():
    """长度不够也一样拒 —— "换个短密码"不叫换密钥。

    下限按 HS256 的惯例取（≥32 字节 = 256 位），而不是取一个更好看的数字：
    密钥短于哈希输出长度时，暴力空间的下限由密钥决定，不由算法决定。
    """
    with pytest.raises(UnsafeProductionConfig, match=f"{MIN_JWT_SECRET_CHARS}"):
        Settings(APP_ENV="prod", JWT_SECRET="abc123")


def test_prod_refuses_an_empty_jwt_secret():
    with pytest.raises(UnsafeProductionConfig, match="JWT_SECRET"):
        Settings(APP_ENV="prod", JWT_SECRET="")


def test_prod_refuses_the_template_placeholder_secret():
    """模板里那句占位符**本身就够长**，两条旧规则一起放行 —— 这条补上那个洞。

    2026-10-19 第一次真跑应用栈实测到的形状：`cp .env.example .env` + compose 里
    `APP_ENV=prod` → 服务正常起来，而 JWT_SECRET 是仓库里公开那句话。
    它不等于 `change-me`（相等规则放过），长度也够（长度规则放过）。

    值从 `.env.example` 现读，不在测试里抄一遍：抄了就等于把"模板改了、校验没跟上"
    这个缺陷模式复制到测试里 —— 两边一起错，测试还一直绿。
    """
    from app.config import MIN_JWT_SECRET_CHARS, example_env_values

    placeholder = example_env_values()["JWT_SECRET"]
    assert len(placeholder) >= MIN_JWT_SECRET_CHARS, (
        "这条用例的前提是占位符能骗过长度检查；模板改了的话，请连同这条判断一起重新想"
    )
    with pytest.raises(UnsafeProductionConfig, match="占位符"):
        Settings(APP_ENV="prod", JWT_SECRET=placeholder)


def test_prod_refuses_when_the_template_is_unreadable():
    """**看不见数据源就拒绝启动**，而不是"没查到占位符 ⇒ 放行"。

    这是校验器最容易被写错的地方：把"没能确认有问题"当成"确认了没问题"。
    这里用 tmp 目录当项目根，让 `.env.example` 真的不存在。
    """
    import app.config as cfg

    monkey_cache = cfg.example_env_values
    cfg.example_env_values = lambda: {}
    try:
        with pytest.raises(UnsafeProductionConfig, match="无法核对"):
            cfg.Settings(APP_ENV="prod", JWT_SECRET=STRONG)
    finally:
        cfg.example_env_values = monkey_cache


def test_dev_still_tolerates_the_placeholder():
    """反向对照：模板检查只作用在 prod。

    拦到 dev 上的话，"clone 下来 cp .env.example .env 就能跑"这条就断了 ——
    而本地开发拿假密钥签假 token，正是它该有的行为。
    """
    from app.config import example_env_values

    placeholder = example_env_values()["JWT_SECRET"]
    for env in ("dev", "test"):
        assert Settings(APP_ENV=env, JWT_SECRET=placeholder).APP_ENV == env


def test_prod_starts_with_a_strong_secret():
    """反向对照：满足条件时**不该**报错。

    没有这一条，上面三条只证明了"这个函数会抛"，没证明"它能放行正确的配置" ——
    一个永远抛错的校验器同样能让服务起不来。
    """
    assert Settings(APP_ENV="prod", JWT_SECRET=STRONG).JWT_SECRET == STRONG


def test_dev_keeps_the_default_secret_so_cloning_still_runs():
    """dev/test 放过默认值。

    这条不是松：把默认值也拒了，"clone 下来装上依赖就能跑"这个前提就没了，
    每个人的第一步都会变成"先去生成一个随机串"。拦 prod 已经足够，
    因为部署面的错误才是拿真数据冒险的那种。
    """
    for env in ("dev", "test"):
        assert Settings(APP_ENV=env, JWT_SECRET=DEFAULT_JWT_SECRET).APP_ENV == env


def test_unknown_app_env_is_rejected():
    """`APP_ENV` 拼错必须当场报错，而不是"静默当成非 prod"。

    写成 `production` / `Prod ` 都会落进"非 prod"分支，于是整套 prod 校验
    一次都不执行 —— 而日志里看起来一切正常。这类"校验被绕过但不报错"的失败模式
    比校验本身失效更难发现。
    """
    with pytest.raises(UnsafeProductionConfig, match="APP_ENV"):
        Settings(APP_ENV="production", JWT_SECRET=STRONG)


# ==================== 凭据不进异常与 repr ====================


def test_settings_repr_does_not_contain_secret_values():
    """`repr(settings)` 不许带出密钥原文。

    这不是洁癖：pytest 的 monkeypatch 失败信息、任何未捕获异常的 traceback、
    以及 `logger.debug("%s", settings)` 都会调它。实测一次校验失败就把
    MySQL/Redis 口令、JWT 密钥和两个付费 API key 全打进了输出。
    """
    s = Settings(APP_ENV="dev", JWT_SECRET=STRONG, MYSQL_PASSWORD="mysql-pw-ZQ7",
                 REDIS_PASSWORD="redis-pw-KD4", LLM_API_KEY="sk-llm-ZQ7x",
                 EMBEDDING_API_KEY="sk-emb-KD4y")
    text = repr(s)
    for secret in ("mysql-pw-ZQ7", "redis-pw-KD4", STRONG, "sk-llm-ZQ7x", "sk-emb-KD4y"):
        assert secret not in text, f"repr 泄露了 {secret[:6]}… 的原文"


def test_startup_guard_failure_does_not_dump_the_environment():
    """启动校验拒绝时，异常文本里不许有其它配置项的值。

    pydantic 会把 model_validator 抛的 ValueError 包成 ValidationError，
    并在消息里附上**整个 input_value 字典** —— 于是"拒绝带默认密钥启动"这个
    安全守卫，自己成了把全部凭据写进日志的那一行。守卫不能比它防的漏洞更糟。
    """
    exc = None
    try:
        Settings(APP_ENV="prod", JWT_SECRET=DEFAULT_JWT_SECRET,
                 MYSQL_PASSWORD="mysql-pw-ZQ7", LLM_API_KEY="sk-llm-ZQ7x")
    except BaseException as e:  # noqa: BLE001 - 这里要看的正是异常本身
        exc = e
    assert exc is not None, "prod + 默认密钥应当被拒"
    text = str(exc) + repr(exc)
    assert "mysql-pw-ZQ7" not in text, f"异常里带出了 MySQL 口令：{text[:200]}"
    assert "sk-llm-ZQ7x" not in text, f"异常里带出了 API key：{text[:200]}"
    assert "JWT_SECRET" in text, "但必须仍然说清楚是哪个字段出的问题"
