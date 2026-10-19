"""LLM 客户端构造参数的守卫。

`stream_usage` 这类"不传也不报错、只是静默少个字段"的参数最容易在重构里丢：
丢了的症状是流式 `done.usage` 恒为 null、前端 tokens 标签消失、`messages.meta`
里也没有用量 —— 没有任何报错，只有成本统计悄悄断掉。所以这里直接钉**构造参数**。

外部依赖全部替掉（不建真的 ChatOpenAI、不打真实 API）。
"""

from app.config import settings
from app.rag import llm


def test_client_disables_sdk_retries_and_sets_timeout(monkeypatch):
    """必须显式 `max_retries=0` 并带上 `timeout`。

    langchain-openai 不传 `max_retries` 时走 OpenAI SDK 默认值 **2**，也就是最坏情况
    一次问答要等 3 × `LLM_TIMEOUT` = 180 秒才失败。更要紧的是：超时是"客户端放弃"，
    服务端可能已经把那条 completion 生成完了 —— 三次尝试就是三次计费，
    而用户那边只看到转圈三分钟。`/api/chat` 是同步等结果的链路，这个乘法直接决定体验。

    为什么把 0 写死而不是做成配置项：重试对付费上游不是中性的 ——
    它同时放大花费、尾延迟和"重复答案"的概率。要打开它应该是一次有意识的代码改动，
    而不是一次环境变量拼写。降级路径本来就有（`AppException` → 服务层给用户明确报错）。
    """
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key", raising=False)
    captured: dict = {}

    class _FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(llm, "ChatOpenAI", _FakeClient)
    monkeypatch.setattr(llm, "_client", None)

    llm._get_client()

    assert captured.get("max_retries") == 0, (
        f"max_retries={captured.get('max_retries')!r}：不写就等于默认重试 2 次，"
        "一次超时最坏 3 × LLM_TIMEOUT 且每次都可能计费"
    )
    assert captured.get("timeout") == settings.LLM_TIMEOUT, "timeout 丢了会退回 SDK 默认值"
    """`_get_client()` 必须显式传 `stream_usage=True`。

    langchain-openai 只在"没传自定义 base_url（或走 LangSmith 网关）"时才自动开
    stream_usage；我们传了 `base_url=settings.LLM_BASE_URL`，条件不成立 ——
    不显式传的话，流式请求里就没有 `stream_options={"include_usage": true}`，
    上游不会在流末尾给用量，`done.usage` 恒为 null。
    （该参数只影响 `_stream`/`_astream`，非流式的 `invoke` 不受影响。）
    """
    monkeypatch.setattr(settings, "LLM_API_KEY", "test-key", raising=False)
    captured: dict = {}

    class _FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(llm, "ChatOpenAI", _FakeClient)
    # 单例置空，强制 `_get_client` 真的走一遍构造（monkeypatch 会自动还原）
    monkeypatch.setattr(llm, "_client", None)

    llm._get_client()

    assert captured.get("stream_usage") is True, (
        "stream_usage 丢了：流式的 done.usage 会恒为 null，tokens 标签消失"
    )
    # 关思考是同一个构造函数里的另一条硬约定，顺手一起钉住
    assert captured.get("extra_body") == llm.THINKING_DISABLED
