"""会话与消息的编排（Phase 9）。

它解决的是"**接着上一句继续问**"这件事，一共四件：

1. **会话归属**：拿到一个 `conversation_id` 时先确认它属于当前用户 ——
   否则甲就能读乙的对话。这里刻意用 **404（会话不存在）** 而不是 403：
   403 等于告诉对方"这个 id 是存在的，只是不归你"，白送一条枚举信息。
2. **历史拼装**：把最近 N 轮问答对取出来喂给模型。只取**完整轮次**（user 开头），
   截断点落在中间时把孤立的 assistant 丢掉 —— 一条没有对应问题的答案对模型是噪声。
3. **写入**：一轮落两条（user 问题 + assistant 答案）。
4. **撤权之后历史不能变成后门**：撤销某个库的授权后，引用了已无权库的答案
   · 回放时**整条隐藏**（`load_messages_for_display`），
   · 拼进下一轮提示词时**整轮丢弃**（`load_history`），
   · **会话摘要整段不拼**（`summary_section_for_prompt`）—— 摘要是撤权之前由同一批
     轮次压出来的一段话，正文里没有 kb id 可判，判据落在写侧记下的覆盖面
     `summary_kb_ids`。**存量行（这一列还是 NULL）一律不拼**：覆盖范围的起点从来没记过，
     被裁剪删掉的证据行不会回来，"范围里找不到被撤的库"分不清是真干净还是证据没了。
     摘要的**写入侧**同样筛（`_drop_revoked_turns_for_summary`），否则下一次刷新
     会把被撤的原文重新折进摘要，读侧的压制就会 decay 成"摘要永久失效"；
     旧摘要此刻该被压制时也不再当合并原料喂回模型（否则撤权前的表述会一直活下去），
     存量正文同样不当原料 —— 它在下一次刷新时从筛过的轮次**重建**。
   三件都得做，而且**判据只能有一份**（`_touched_revoked_kb`）。只做回放那一件的话，
   用户在界面上看到"内容已隐藏"，在同一段会话里再说一句"把刚才那段再列一遍"，
   原文就顺着历史回了模型 —— 而这一轮新答案的 `sources` 只含本轮资料，
   回放那层防线看不见这次泄漏（2026-11-13 评审抓到的旁路）。
   只做前两件、漏掉摘要，症状一模一样，只是换个层：历史干净了，摘要还在 system 里
   逐轮供着同一批被撤内容（同批评审的下一层发现，`a257403` 留下的那一半）。

事务边界在调用方（rag_service / agent_service）：本模块只 flush。
这样 LLM 调用失败时未提交的会话会自动消失，不会留下一堆"新会话"空壳。
"""

import logging

from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.db import session as db_session
from app.models.conversation import TITLE_MAX_LENGTH, Conversation
from app.models.message import ROLE_ASSISTANT, ROLE_USER, Message
from app.models.user import User
from app.rag import llm, prompt
from app.repositories import conversation_repository, feedback_repository, message_repository
from app.services import knowledge_service

logger = logging.getLogger(__name__)

# 流式收尾（补摘要/裁剪）要自己开一个 session —— 统一走 `db_session.new_session()`，
# 理由见 `maintain_after_stream`；"测试怎么换库"见 app/db/session.py。

# 引用的资料已经无权访问时，用来替换答案正文的固定话术。
# 不用空字符串：空字符串在前端看起来像"这条消息坏了"，而这其实是一个**明确的状态**。
REDACTED_ANSWER = "（该轮答案所依据的资料，你已不再有访问权限，内容已隐藏）"


def _make_title(query: str) -> str:
    """用首个问题当标题 —— 会话列表里"年假可以休几天"比"新会话 7"好认得多。"""
    flat = " ".join((query or "").split())
    return flat[:TITLE_MAX_LENGTH] or "新会话"


# ==================== 会话 ====================


def get_owned(db: Session, user: User, conversation_id: int) -> Conversation:
    """只校验归属，**绝不创建** —— 给"读/删指定会话"这类操作使用。

    不存在 / 不属于自己 → 都报"会话不存在"（见文件头第 1 条）。
    """
    conv = conversation_repository.get_by_id(db, conversation_id)
    if conv is None or conv.user_id != user.id:
        logger.warning("会话不存在或越权 user_id=%s conv_id=%s", user.id, conversation_id)
        raise AppException(ErrorCode.NOT_FOUND, "会话不存在")
    return conv


def ensure_conversation(
    db: Session, user: User, conversation_id: int | None, first_query: str
) -> Conversation:
    """拿到本次要写入的会话：给了 id 就校验归属，没给就**隐式创建**。

    隐式创建的理由：前端"直接开问"是最自然的交互，不该逼用户先点一下"新建会话"。
    创建只在内存里 flush（拿自增 id），提交由调用方在回答生成成功后做 ——
    这样 LLM 失败时不会留下空会话。
    """
    if conversation_id is None:
        ensure_room_for_new_conversation(db, user)
        conv = conversation_repository.create(db, user.id, _make_title(first_query))
        logger.info("新建会话 user=%s conv_id=%s", user.username, conv.id)
        return conv
    return get_owned(db, user, conversation_id)


def ensure_room_for_new_conversation(db: Session, user: User) -> None:
    """新建会话前先看配额，超了**拒绝并提示**。

    为什么不是"悄悄删掉最旧的会话"：那等于替用户决定"哪段对话可以不要了"。
    用户对历史对话的预期是只增不减，静默删除比让他自己面对 200 个旧会话糟糕得多
    —— 前者是数据损坏，后者只是麻烦。所以这里选"明确的失败"，不选"顺滑的丢失"。

    ⚠️ **流式路径必须把它提到"响应开始之前"单独调一次**（见
    `agent_service.stream_answer`）：放在生成器里的话，会话数到顶时 40900 会变成
    一个 200 流里的事件，而不是统一信封 —— 前端只能看到"断流"，
    用户完全不知道是自己配额满了。所以这个函数是**公开**的，
    不是 `ensure_conversation` 的私有细节。
    """
    cap = settings.CONVERSATION_MAX_PER_USER
    if cap <= 0:
        return

    used = conversation_repository.count_by_user(db, user.id)
    if used >= cap:
        logger.warning("会话数已达上限 user=%s used=%s cap=%s", user.username, used, cap)
        raise AppException(
            ErrorCode.RESOURCE_LIMIT_EXCEEDED,
            "会话数量已达上限（%d 个），请先删除一些旧会话再继续提问" % cap,
        )


# 取历史时"多取几倍再筛"的倍数。无依据的轮次会被丢掉，只取 turns*2 条的话，
# 筛完有效轮数会小于配置值（用户连着问了几次"库里没有"的问题，历史就空了）。
_HISTORY_OVERFETCH = 4


def _has_evidence(msg: Message) -> bool:
    """这条 assistant 消息算不算「有依据的回答」。

    只有有依据的轮次才配当历史里的**事实**：把「知识库中没有找到…」这句固定话术
    以 assistant 身份反复喂回去，模型会顺着那个口径走（越沿用越错），还白占 token。

    判据取 `meta.hit` 而不是"`sources` 为空"——后者会把**寒暄直答**一起卷进来
    （寒暄同样没有 sources，但它不是"没依据"，只是本就不该有依据）。这里取严，
    两种都不进历史，代价只是模型不知道刚才打过招呼。`meta` 缺失（更早的数据）
    按"有依据"处理：宁可多留，也不误删。
    """
    return (msg.meta or {}).get("hit") is not False


def load_history(db: Session, user: User, conversation_id: int) -> list[tuple[str, str]]:
    """取最近 `CONVERSATION_MAX_HISTORY_TURNS` 轮**有依据、且此刻仍有权**的问答对，供拼进 Prompt。

    返回 `[("user", …), ("assistant", …), …]`，时间正序。

    做法是"多取 → 从后往前按对聚合 → 丢掉不该进 Prompt 的轮次"，两个细节都不能省：

      · **成对丢**：只丢 assistant 会留下一条没有答案的孤立问题，对模型同样是噪声；
        而 `recent()` 只保证取到最近的 N 条，不保证轮次完整（截断点会落在轮次中间）。
      · **多取**：筛掉不该进 Prompt 的轮次后，只取 turns*2 条会凑不满 turns 轮，
        等于悄悄把用户配的历史轮数打了折。

    🔴 撤权的判据与回放侧**共用 `_touched_revoked_kb`**（那条判据里有三条条件规则，
    复制一份必然和原件漂移；漂移的症状就是"一条路径隐藏、另一条路径照喂"）。
    与回放的不同之处只在**处置方式**：回置换成 `REDACTED_ANSWER` 给用户看，
    这里是**整轮丢掉、不替换**。理由是形态 —— 那句脱敏话术是**以 assistant 身份
    进入提示词的文本**，模型不会把它读成"这里没有内容"，而会当成一段答案接着往下编，
    甚至原样回吐给用户看成"答案就是这句话"。丢掉同时消掉泄漏面和这种误读，
    而且和 `_has_evidence` 一样是"这轮不配当事实"，口径一致、配对纪律也一致。

    丢弃只打条数不打内容：答案正文就是文档正文，进了日志等于换个出口继续给有权以外的人看。
    """
    turns = max(0, settings.CONVERSATION_MAX_HISTORY_TURNS)
    if turns == 0:
        return []

    allowed = knowledge_service.get_accessible_kb_ids(db, user)
    rows = message_repository.recent(
        db, conversation_id, limit=turns * 2 * _HISTORY_OVERFETCH
    )
    kept: list[tuple[str, str]] = []
    blocked = 0   # 被撤权判定挡在提示词外的轮数（只计数，绝不带上内容）
    i = len(rows) - 1
    while i >= 1 and len(kept) < turns * 2:
        question, answer = rows[i - 1], rows[i]
        if question.role == ROLE_USER and answer.role == ROLE_ASSISTANT:
            if _has_evidence(answer):
                if _touched_revoked_kb(answer, allowed):
                    blocked += 1   # 整轮丢弃：问题跟着答案一起走，不留半截
                else:
                    # 从头部插入：这样 kept 始终是时间正序（先问先答）
                    kept[:0] = [
                        (question.role, question.content),
                        (answer.role, answer.content),
                    ]
            i -= 2
        else:
            # 落单的消息（理论上不该出现）：跳过它，保证配对的永远是相邻的问答
            i -= 1
    if blocked:
        logger.warning(
            "撤权后历史回灌已拦截：conv=%s 丢弃 %s 轮（答案引用了此刻无权的知识库）",
            conversation_id, blocked,
        )
    return kept


def append_turn(
    db: Session,
    conv: Conversation,
    query: str,
    answer: str,
    sources: list | None = None,
    meta: dict | None = None,
    *,
    defer_maintenance: bool = False,
) -> Message:
    """把一轮问答写进会话，返回刚创建的 assistant Message。只 flush，提交由调用方决定。

    ⚠️ **摘要要在裁剪之前做**：`_trim_messages` 会把超出上限的最旧消息**永久删掉**，
    而摘要正是"旧轮次唯一的底"。反过来的顺序会让"还没进摘要就被删"的那几轮彻底消失。

    `defer_maintenance`：**流式路径**把"摘要 + 裁剪"推迟到 `done` 事件之后单独做
    （见本模块的 `maintain_after_stream`）—— 因为摘要是同步的模型调用，
    放在收尾前会让用户"最后一个字吐完了、光标还在转"。
    ⚠️ 要推迟就**两步一起推迟**：只推迟摘要、照常裁剪，就会踩中上面那条
    "还没进摘要就被删"的静默丢数据。
    """
    message_repository.create(db, conv.id, ROLE_USER, query)
    assistant_msg = message_repository.create(
        db, conv.id, ROLE_ASSISTANT, answer, sources=sources, meta=meta
    )
    conversation_repository.touch(db, conv)
    if defer_maintenance:
        return assistant_msg
    run_maintenance(db, conv)
    return assistant_msg


def run_maintenance(db: Session, conv: Conversation) -> None:
    """摘要 + 裁剪 —— `append_turn` 的"收尾段"，单独拆出来给流式路径复用。

    与 `append_turn` 守的是**同一条顺序不变量**：先摘要、后裁剪（理由见上）。
    """
    maybe_refresh_summary(db, conv)
    _trim_messages(db, conv)


def maintain_after_stream(conversation_id: int) -> None:
    """流式交付完答案**之后**补做收尾：**自己开一个 session**，失败只 warning。

    为什么不跟落库放在一起：`maybe_refresh_summary` 里挂着一次**同步的模型调用**
    （最多 400 token），放在 `done` 之前，用户就得盯着转动的光标等它 —— 非流式时
    它藏在"整段响应"里看不出来，流式下是肉眼可见的停滞。

    为什么不复用请求那个 session：响应体一开始迭代，请求 session 就关了，
    而且 SQLAlchemy 的 Session 不是线程安全的（同步生成器由线程池迭代）。

    顺序仍恪守"先摘要、后裁剪"（`run_maintenance`）—— 裁剪会永久删掉滑出窗口的
    旧消息，摘要是它们唯一的底。

    ⚠️ **两条流式问答路（RAG / Agent）都调这里**："新开 session + 收尾维护"这套动作
    因此在全局只有一份实现。放在本模块而不是 rag_service，是因为它维护的是**会话**
    （`append_turn` / `defer_maintenance` 也在这儿），归属要对得上 —— 否则就会出现
    Agent 侧跨模块去调 RAG 侧私有函数那种别扭的依赖。

    失败方向是安全的：摘要字段没动（下一轮重试）、裁剪晚一轮只是**多留**几条消息。
    客户端在 `done` 一到就断开时这一步会被跳过 —— 同样只是推迟，不丢数据。
    """
    try:
        with db_session.new_session() as db:
            conv = db.get(Conversation, conversation_id)
            if conv is None:
                logger.warning("流式收尾失败：会话已不存在 conv=%s", conversation_id)
                return
            run_maintenance(db, conv)
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "流式收尾（摘要/裁剪）失败 conv=%s: %s", conversation_id, str(exc)[:200]
        )


# ==================== 长对话摘要（Phase 12）====================

# 生成摘要那次调用的 max_tokens。**写死不做配置项**：它只是"摘要该多长"的实现细节，
# 真正的约束是 `CONVERSATION_SUMMARY_MAX_CHARS`（拼进提示词的字符预算）。
# 再多一个旋钮，只会让后来人不知道该调哪个。
_SUMMARY_MAX_TOKENS = 400


def summary_section(conv: Conversation) -> str:
    """给提示词用的摘要段 —— 开关关、或还没有摘要时返回空串。

    与记忆段同一个口径：**开关只管"拼不拼进提示词"，不管库里的数据**。
    这样关掉开关时行为与上一阶段逐字一致，也便于做开/关对比。

    ⚠️ **不要直接用它拼提示词**：这里没有任何权限判定，撤权后照供旧摘要。
    提示词侧一律走 `summary_section_for_prompt(db, conv, user)`（它只做一件事 ——
    在本函数之上加一道覆盖面判定）。留这个纯函数版本是因为它也是
    "开关 + 预算截断"这套格式的唯一实现，判定不该把它复制一份。
    """
    if not settings.CONVERSATION_SUMMARY_ENABLED:
        return ""
    return prompt.build_summary_section(
        conv.summary, settings.CONVERSATION_SUMMARY_MAX_CHARS
    )


def summary_section_for_prompt(db: Session, conv: Conversation, user: User) -> str:
    """**提示词侧唯一入口**：有权时才返回摘要段，撤过权就返回空串。

    为什么摘要要单独判（历史那条路已经堵了）：摘要正文是**撤权之前**由那几轮压出来的
    一段话，本身不含任何 kb id。判据因此落在 `summary_kb_ids`（写侧随摘要一起记下的
    **覆盖面**）：里面有一个此刻无权的库，整段就不拼。

    为什么不能回查覆盖范围（`summary_upto_id`）：那些消息行会被 `_trim_messages`
    **永久删掉**，证据一没，撤权前压出来的旧摘要就重新可拼了 —— 防线自己 decay。
    覆盖面跟着摘要存在同一行上，裁剪删不掉它。

    🔴 存量行（`summary_kb_ids is None`）**一律不拼，也不去扫消息表**：覆盖范围的
    **起点从来没记过**，于是"范围里找不到被撤的库"有两种解释 —— 真没引用过，
    或者引用过、但证据行已经被删掉了。两者分不开，扫描给出的"干净"是猜出来的结论；
    更糟的是下一次刷新会把这个猜测写成覆盖面，从此连猜的机会都没有（洞被**固化**）。
    出处不可证明的正文只能按来路不明处理，与 `summary_upto_id is None` 同一个方向。
    代价是那段旧正文**一次性**丢掉：到下一次摘要刷新之前这段会话没有摘要可用
    （刷新要再攒够触发轮数），刷新时从筛过的轮次重建（见 `maybe_refresh_summary`），
    重建之后覆盖面已知，摘要重新可拼。

    🔴 只压制，**绝不改写 `conv.summary`**：与回放侧同一条理由
    （`load_messages_for_display` 宁可返回 dict 也不动 ORM 对象）。这里手里就有 db，
    写一下 `conv.summary = ""` 会在下一次 flush 把脱敏结果**永久落库** ——
    撤权是可逆的，数据丢失不是。压制是**读侧决定**：权限放回来，摘要立刻重新可用
    （`test_suppression_never_rewrites_the_stored_summary` 钉的就是这条线）。

    代价纪律：没有摘要（`summary` 空 / `summary_upto_id` 为 None）时**一条查询都不许多**，
    在碰 db 之前就短路；`allowed is None`（管理员）也不判 —— 把 None 当空集合
    会让所有管理员会话的摘要永久失效。覆盖面已知时同样只读这一列，**判定全程不碰
    消息表**（`test_known_coverage_needs_no_database` 拿一个碰一下就炸的假 session 钉这条）。

    ⚠️ 一处**接受的不完美**：**整段连坐** —— 覆盖面里有一个被撤的库，整段就不拼。
    摘要正文没有逐句出处，做不到"只删掉涉及那个库的句子"。保守侧多丢一些上下文，
    换"不改写库里的正文"。
    """
    section = summary_section(conv)
    if not section:
        return ""      # 开关关 / 还没有摘要：常态，绝不多发一条查询
    if conv.summary_upto_id is None:
        # 有正文却不知道自己覆盖了哪些消息 = 判不出来源。方向与撤权时一致：
        # 少一段上下文，不喂一段来路不明的正文。（正常写入总是三个字段一起落，
        # 这个形状只可能来自手工改库或更早的数据。）
        return ""

    allowed = knowledge_service.get_accessible_kb_ids(db, user)
    if allowed is None:
        return section      # 管理员不受限，也不必判

    coverage = conv.summary_kb_ids
    if coverage is None:
        # 存量行：出处不可证明（见 docstring）。不扫消息表 —— 扫出来的"干净"是猜的。
        # 只报会话 id：摘要正文本身就是文档正文，进了日志等于换个出口继续给旁人看。
        logger.warning(
            "摘要不再拼进提示词：conv=%s 存量摘要没有覆盖面，出处不可证明"
            "（正文保留在库中未改写，下次刷新时从筛过的轮次重建）",
            conv.id,
        )
        return ""

    # `[]` 是"查过、不触碰任何库"，不是"没查过" —— 不能与 None 合并成一条 falsy 判断
    if not any(kb_id not in allowed for kb_id in coverage):
        return section
    logger.warning(
        "撤权后摘要不再拼进提示词：conv=%s 覆盖面里有已撤权的库（摘要正文保留在库中未改写）",
        conv.id,
    )
    return ""


def _pair_message_turns(messages: list[Message]) -> list[tuple[Message, Message]]:
    """按相邻的 (user, assistant) 配成轮次，落单的丢掉。

    返回**消息对象**而不是正文：`maybe_refresh_summary` 要在配对之后按 `sources`/`meta`
    判撤权，判完才知道哪几轮不该进摘要 —— 早一步把内容抽成字符串，出处就丢了，
    而"整轮丢"必须同时丢问题（配对纪律），半截轮次不能只删答案那一头。

    与 `load_history` 共享的是**配对规则**（一条没有对应问题的孤立答案对模型是噪声），
    但**刻意不共享「过滤无依据轮次」那一条** —— `load_history` 会丢掉
    `_has_evidence` 为假的轮次，这里不会。两条理由：

      · **形态不同**。`load_history` 是把「知识库中没有找到…」这句**原话**以 assistant
        身份逐条喂回去，模型容易顺着那个口径走（越沿用越错）；而摘要是一条**概述**，
        "问过 X、当时没查到"是对发生过的对话的陈述，不是把拒绝话术当答案，
        诱导强度低得多。
      · **用途不同**。历史的职责是"给模型当前可依据的事实"，宁缺毋滥；
        摘要的职责是"别让早期内容凭空消失"，记下"这个话题被问过"本身有价值
        （以后资料补上了，用户再问时模型知道这不是新话题）。

    ⚠️ 所以这里**不是漏了过滤**。真要把摘要也按 `_has_evidence` 筛，先想清两件事：
    ① 窗口外的无依据轮次会**既不进摘要、又被 `_trim_messages` 删掉** = 永久遗忘；
    ② 若 pending 里的轮次全被筛光，`maybe_refresh_summary` 会因"攒不够 trigger"而
    **永不推进** `summary_upto_id`，每个请求都重复扫同一批（见该函数）。

    ✅ 「撤权轮次不进摘要」这一条**是共享的**（`_drop_revoked_turns_for_summary`）：
    写入时刻筛一次并不能挡住撤权本身（撤权发生在摘要生成之后），但**不筛**会让防线 decay ——
    下一次刷新把被撤的那轮原文重新折进摘要，而读侧只能"整段不拼"，症状就从"漏一段
    上下文"升级成"这段会话的摘要永久失效"。`_has_evidence` 与撤权判定的分工就在这里：
    前者管"这轮配不配当事实"，后者管"这轮还归不归你"。
    """
    turns: list[tuple[Message, Message]] = []
    i = 0
    while i + 1 < len(messages):
        first, second = messages[i], messages[i + 1]
        if first.role == ROLE_USER and second.role == ROLE_ASSISTANT:
            turns.append((first, second))
            i += 2
        else:
            i += 1
    return turns


def _drop_revoked_turns_for_summary(
    db: Session, conv: Conversation, turns: list[tuple[Message, Message]]
) -> tuple[list[tuple[Message, Message]], int, list[int] | None] | None:
    """摘要输入侧的撤权筛选：把触碰此刻无权库的**整轮**从待压缩材料里剔掉。

    返回 `(留下的轮次, 剔除了几轮, 属主此刻的权限口径)`；
    **返回 None 表示"判不了"**（会话属主已不存在），调用方据此跳过这次刷新 ——
    字段原样留着，下一轮还会再试。
    这不是偷懒的降级：把"没有权限口径可用"折叠成"全都还有权"会让被撤的内容照样折进摘要，
    折叠成"全都无权"又会把整批材料静默遗忘；两种都比"这次不做"更难归因。

    把 `allowed` 一并交回去，是为了让调用方用**同一次权限快照**判"旧摘要此刻是否该被
    压制"（见 `maybe_refresh_summary`）：再查一遍既多一次查询，也可能读到两次不同的
    权限 —— 那样"新轮次按旧口径筛、旧摘要按新口径判"就成了一个新的不一致来源。

    判据仍是唯一那份（`_touched_revoked_kb`），所以三条条件规则（旧 FAQ 的单元素
    `searched_kb_ids`、旧清单的"范围即引用"、普通 RAG 不许按范围连坐）在这里同样成立 ——
    摘要侧一旦另写一套，就会出现"历史里丢了、摘要里还在"这种两处判反的形状。

    为什么按**会话属主**判而不是按当前用户：摘要属于这条会话，服务的是属主之后的提示词；
    而刷新既可能发生在请求 session 里（`append_turn`，此时当前用户就是属主，
    `get_owned` 已经校验过），也可能发生在流式收尾的**新 session** 里
    （`maintain_after_stream` 只有 conversation_id，压根没有"当前用户"可取）。
    属主因此是唯一稳定、也不会漏判的口径。

    剔除是**输入侧**的：`summary_upto_id` 照旧推进到整批末尾（见调用方），
    被撤的那几轮于是**永久**不再进入任何一次重摘要 —— 不推进的话，每一批新滑出的
    轮次都会把它们重扫一遍，撤权的代价就会随会话长度复利。
    """
    owner = db.get(User, conv.user_id)
    if owner is None:
        logger.warning(
            "摘要刷新跳过：会话属主已不存在 conv=%s user_id=%s", conv.id, conv.user_id
        )
        return None

    allowed = knowledge_service.get_accessible_kb_ids(db, owner)
    if allowed is None:
        return turns, 0, None      # 管理员属主：不受限，也不必逐条判

    kept = [pair for pair in turns if not _touched_revoked_kb(pair[1], allowed)]
    return kept, len(turns) - len(kept), allowed


def _summarize(conv_id: int, previous: str, new_turns: str) -> str | None:
    """把「已有摘要 + 新增轮次」交给模型合并成一段新摘要。**失败返回 None**。

    失败只 warning、不抛：摘要是"锦上添花"，它挂了不该把这一轮问答也带走
    （与重排失败降级同一个取向）。
    """
    user_text = (
        (f"已有摘要：\n{previous}\n\n" if previous else "")
        + f"新增对话：\n{new_turns}\n\n"
        + "请按系统提示词的要求，输出合并后的摘要。"
    )
    try:
        out = llm.chat(prompt.SUMMARY_SYSTEM, user_text, max_tokens=_SUMMARY_MAX_TOKENS)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "对话摘要生成失败（不影响本次问答）conv=%s: %s", conv_id, str(exc)[:200]
        )
        return None
    return (out.get("answer") or "").strip() or None


def maybe_refresh_summary(db: Session, conv: Conversation) -> None:
    """把"已滑出窗口、且还没被摘要"的轮次**增量**压进摘要（失败只 warning）。

    **机会式**而不是定时任务：项目没有调度器；而且摘要在语义上就该"又攒够一批旧轮次时
    顺手做掉"，挂在写入路径上最自然（与 agent_logs 的过期清理同一思路）。

    四条判据，缺一不可：
      · **攒够** `CONVERSATION_SUMMARY_TRIGGER_TURNS` 轮才做 —— 否则每轮都要多调一次模型；
      · **只做增量**：处理 `summary_upto_id` 之后、最近窗口之前的那一段。
        不重头总结的原因很实际：每轮把整段对话重喂一遍，token 会随轮数平方级上涨；
      · **喂进去的材料先过撤权判据**（`_drop_revoked_turns_for_summary`）—— 撤权之后
        还照原样把整批轮次压进摘要，读侧的压制就会 decay 成"这段会话再没有摘要可用"；
      · **失败不动字段**：`summary` / `summary_upto_id` / `summary_kb_ids` 原样留着，
        下一轮还会再试，不丢内容。

    另外三件与撤权直接相关的事都在这里做（读侧只判、不写）：
      · **记覆盖面**：`summary_kb_ids` = 旧摘要的覆盖面 ∪ 本批留下的轮次触及的库。
        取并集而不是替换 —— 替换会把旧摘要里的库悄悄抹掉，等于给那个库开后门。
      · **不重喂被抑制的旧摘要**：旧摘要此刻对属主已该被压制时，不再当 `previous`
        交给模型合并，改为从筛过的轮次重建。否则撤权前的表述会跟着每一次合并活下去，
        而新摘要的覆盖面是干净的 —— 读侧从此再也拦不住（这是加列要修的第二个洞）。
      · **存量正文一律重建**（`summary_kb_ids is None`）：出处不可证明，合并等于把
        来路不明的表述折进一段"覆盖面已知且干净"的新摘要，读侧从此再也拦不住。
        **不回填、也不扫描**：覆盖范围的起点没记过，范围里找不到证据分不清"真干净"
        与"证据被裁剪删了"，猜出来的覆盖面只会把这个洞固化。代价是那段旧正文
        一次性丢掉（读侧同一时刻也不拼它，见 `summary_section_for_prompt`）。
    """
    if not settings.CONVERSATION_SUMMARY_ENABLED:
        return

    window_turns = max(0, settings.CONVERSATION_MAX_HISTORY_TURNS)
    if window_turns <= 0:
        # 不带历史时摘要没有意义 —— 它唯一的作用就是替被丢掉的轮次留个底
        return

    window = window_turns * 2
    recent = message_repository.recent(db, conv.id, limit=window)
    if len(recent) < window:
        return  # 还一轮都没滑出窗口
    boundary = recent[0].id  # 窗口内最旧的那条：比它旧才算"滑出去了"

    pending = message_repository.list_between(
        db, conv.id, conv.summary_upto_id or 0, boundary
    )
    turns = _pair_message_turns(pending)
    if len(turns) < settings.CONVERSATION_SUMMARY_TRIGGER_TURNS:
        return

    # 撤权筛选放在"已经决定要压"之后：它要读会话属主的权限（两次查询），
    # 而"没攒够轮数"才是常态 —— 常态一次都不该多付。
    screened = _drop_revoked_turns_for_summary(db, conv, turns)
    if screened is None:
        # 判不了来源（会话属主已不存在，函数里已经 warning）：字段原样留着、
        # 覆盖位置也不推进 —— 与"摘要模型挂了"同一个降级方向，下一轮还会再试。
        return
    turns, dropped, allowed = screened
    if dropped:
        # 只报条数不报内容：待压缩的材料就是文档正文，进了日志等于换个出口继续给旁人看
        logger.warning(
            "摘要输入已剔除触碰撤权库的轮次 conv=%s 剔除 %s 轮（整轮剔除：问题一并）",
            conv.id, dropped,
        )

    previous = conv.summary or ""
    covered: set[int] = set()
    if previous:
        if conv.summary_kb_ids is None:
            # 存量正文：出处不可证明，不当合并原料（见 docstring）。覆盖面从零起算 ——
            # 新摘要只由本批留下的轮次压出来，挂着旧正文的库反而是给那个库开后门。
            logger.warning(
                "摘要重建：conv=%s 存量摘要没有覆盖面，出处不可证明，不再作为合并原料",
                conv.id,
            )
            previous = ""
        else:
            covered = set(conv.summary_kb_ids)
            if allowed is not None and any(k not in allowed for k in covered):
                logger.warning(
                    "摘要重建：旧摘要触及已撤权的库，不再作为合并原料 conv=%s", conv.id
                )
                previous = ""
                covered = set()   # 新摘要不再含旧摘要的内容，覆盖面也不能继续挂着它的库

    if turns:
        new_text = "\n".join(f"问：{q.content}\n答：{a.content}" for q, a in turns)
        summary = _summarize(conv.id, previous, new_text)
        if summary is None:
            return  # 失败：字段原样留着，下一轮再试
    else:
        # 整批都被剔除了：不调模型（没有可合并的新内容），但**照旧推进覆盖位置** ——
        # 不推进就会每批新滑出的轮次都把这批被撤的重扫一遍，正是 `_pair_message_turns`
        # 里点过的那个"永不推进、每个请求重复扫同一批"的老坑。
        # `previous` 为空（旧摘要刚被丢弃）时这里就是 None：被撤的正文不能原样留下。
        summary = previous or None

    for _, answer in turns:
        covered |= _touched_kb_ids(answer)

    conv.summary = summary
    conv.summary_upto_id = pending[-1].id
    conv.summary_kb_ids = sorted(covered)
    logger.info(
        "对话摘要已更新 conv=%s 本次覆盖 %s 条 / %s 轮（撤权剔除 %s 轮）摘要长度=%s 触及库=%s",
        conv.id, len(pending), len(turns), dropped, len(summary or ""), len(covered),
    )


def _trim_messages(db: Session, conv: Conversation) -> None:
    """把会话里的消息裁到 `CONVERSATION_MAX_MESSAGES` 以内（**按整轮**，从最旧的丢）。

    两条口径：

    · **按整轮删，不截半条**。一轮 = 一问一答 = 2 条；删到奇数条会留下"没有对应问题的
      孤立答案"，而历史拼装那边一直在避免这种东西 —— 存库的形态和喂模型的形态
      不该是两套标准。（`excess` 为奇数时多删一条，凑成整轮。）
    · **不可逆，所以每次真删都打 WARNING 并带上条数**。这类"悄悄减少用户数据"的动作
      必须有据可查，否则将来只会看到"我的对话怎么短了"。

    ⚠️ 清理放在 **SAVEPOINT**（`begin_nested`）里，失败只回滚这一小段：
    它跑在"本轮问答已写了一半"的事务里，所以出错的影响面必须被切断 ——
    保存点让"少清几条消息"和"本轮问答"彻底解耦，而不是赌 session 出错后还刚好能用。
    （与 `agent_log_repository.prune_older_than` 同一口径；那边写了它**防不住**什么，
    即整事务级故障如 MySQL 死锁，这里同理。）

    与 `CONVERSATION_MAX_HISTORY_TURNS` 的分工要说清：那个管的是**送进 Prompt 的范围**
    （数据仍在库里，随时回看）；这里管的是**库里留多少**。前者可逆，后者不可逆。
    """
    cap = settings.CONVERSATION_MAX_MESSAGES
    if cap <= 0:
        return

    removed = 0
    try:
        with db.begin_nested():
            total = message_repository.count_by_conversation(db, conv.id)
            excess = total - cap
            if excess > 0:
                if excess % 2:  # 凑成整轮
                    excess += 1
                removed = message_repository.delete_oldest(db, conv.id, excess)
    except Exception as exc:  # noqa: BLE001
        logger.warning("会话消息保留清理失败（不影响本次问答）conv=%s: %s", conv.id, str(exc)[:200])
        return
    if removed:
        logger.warning(
            "会话消息超出上限，已删除最旧的 %s 条 conv=%s 上限=%s（按整轮删）",
            removed, conv.id, cap)


def list_conversations(
    db: Session, user: User, limit: int = 50, offset: int = 0
) -> list[tuple[Conversation, int]]:
    """当前用户的会话列表（带消息数），最近活跃排最前。

    `limit` / `offset` 供前端翻页。**这个接口是拿到更早会话的唯一入口**
    （没有"按 id 列出"之类的旁路），所以分页不是锦上添花，是可达性本身。
    """
    return conversation_repository.list_by_user(db, user.id, limit=limit, offset=offset)


def _touched_kb_ids(msg: Message) -> set[int]:
    """这条 assistant 消息**真正触及**的库 id —— 三条线索 + 旧数据回退，只此一份。

    三条线索：
      · `sources[].knowledge_base_id` —— 普通答案的引用列表；
      · `meta.catalog_kb_ids`         —— 文档清单（answer_mode=catalog）没有 sources，
        但正文里带着【库名】+《文件名》，撤权后同样不能原样回放
        （2026-10-15 评审抓到的缺口：旧判据只看 sources，清单曾绕过这条防线）；
      · `meta.faq_kb_id`              —— FAQ 命中（answer_mode=faq）同样没有 sources，
        标准答案出自哪个库全靠它（同日发现的第二个缺口，与 catalog 同型）。

    ⚠️ 三者都是"答案**真正触及**的库"，与 `meta.searched_kb_ids`（检索范围）是两回事 ——
    后者不能拿来判：在三个库里搜、只命中一个，另两个日后再撤权不该连坐这条答案。

    旧数据回退（2026-10-15 修复之前落的库，meta 里没有上面那两个键）：
      · **旧 FAQ**：`searched_kb_ids` 恒为单元素 [faq.kb_id]（faq_service 一直这么写），
        故可当引用；
      · **旧清单**：`searched_kb_ids` 就是 list_docs 的检索范围，而清单列的正是 scope 内
        全部 completed 文档 —— 对 catalog 而言**范围即引用**；
      · **普通 RAG 绝不能这么回退**（理由同上：范围不是引用）。

    ⚠️ 旧 FAQ 那条回退读的是 `len(searched_kb_ids) == 1`：这个"恒为单元素"是
    **faq_service 写入侧**保证的，不是判据自己能保证的。哪天写入侧改成多库检索
    （或历史里真出现多元素的旧 FAQ 行），这条回退就会静默失效 —— 所有防线同时看不见
    那一轮，而且不会报错。要改 faq_service 的 `searched_kb_ids` 形状，先来看这里。

    返回**集合**而不是 bool：撤权判定（`_touched_revoked_kb`）问的是"有没有无权的"，
    摘要覆盖面（`Conversation.summary_kb_ids`）问的是"都有哪些" —— 同一份出处、两种问法。
    各写一遍必然漂移，症状就是"一条路径隐藏、另一条路径照喂"。

    ⚠️ 对"判不了出处"的处置，这里与覆盖面那一列**方向刻意相反**：这里丢弃
    （`ids.discard(None)`，fail-open），而 `summary_kb_ids IS NULL` 是一律不拼（fail-closed）。
    不是不一致 —— 一条消息有三条独立线索，缺库 id 的那条引用之外还有别的线索能判；
    一段存量摘要正文却**没有任何**出处线索，"查不到"与"没引用过"分不开，只能按不可证明处置。
    写入侧总会给 sources 填库 id，所以这里的丢弃只影响手改过或极老的畸形行。
    """
    meta = msg.meta or {}
    faq_kb_id = meta.get("faq_kb_id")
    if faq_kb_id is None and meta.get("answer_mode") == "faq":
        old = meta.get("searched_kb_ids")
        if isinstance(old, list) and len(old) == 1:
            faq_kb_id = old[0]
    catalog_kb_ids = meta.get("catalog_kb_ids")
    if catalog_kb_ids is None and meta.get("answer_mode") == "catalog":
        old = meta.get("searched_kb_ids")
        if isinstance(old, list):
            catalog_kb_ids = old

    ids = {s.get("knowledge_base_id") for s in msg.sources or []}
    ids.update(catalog_kb_ids or [])
    if faq_kb_id is not None:
        ids.add(faq_kb_id)
    ids.discard(None)   # 引用里缺库 id 的条目判不了出处，不能当成"某个无权的库"
    return ids


def _touched_revoked_kb(msg: Message, allowed: list[int] | None) -> bool:
    """这条 assistant 消息有没有触碰「此刻已无权」的库 —— 撤权判定的**唯一入口**。

    回放（`load_messages_for_display`）、历史回灌（`load_history`）、摘要的读写两侧
    都必须走这里；出处提取只有 `_touched_kb_ids` 那一份，不许有第二套。
    复制两份的代价不是重复代码，是**漂移**：改一条忘一条，症状恰好是"一条路径隐藏、
    另一条路径照喂"。

    `allowed is None` 表示系统管理员不受限（见 knowledge_service.get_accessible_kb_ids），
    绝不能把它当空集合 —— 那会把管理员的引用全部抹掉。
    """
    if allowed is None:
        return False
    return any(kb_id not in allowed for kb_id in _touched_kb_ids(msg))


def load_messages_for_display(
    db: Session,
    user: User,
    conv: Conversation,
    limit: int | None = None,
    before_id: int | None = None,
) -> tuple[list[dict], bool]:
    """会话详情要返回的消息（**已按当前权限脱敏**），返回 `(纯 dict 列表, 是否还有更早的)`。

    ⚠️ 从 Phase 12 起**支持分页**：`limit=None` 才是"全量"（内部与测试用），
    接口一律传 limit —— 长会话一次全量返回会把 `sources`/`meta` 三段 JSON 全吐出去，
    响应又大又慢。分页用 keyset（`before_id`）而不是 offset，理由见
    `message_repository.page_by_conversation`。

    权限的语义在这里被掰清了：**「文档权限」说的是此刻有没有权看，
    而会话记的是当时看到了什么；冲突时不能让历史成为绕开撤销的后门。**
    所以口径取"收资料、不收用户自己的话"：

      · user 消息      → 用户自己敲的字，原样返回
      · assistant 消息 → 只要引用了**任一**此刻无权的库，就**整条**隐藏
        （正文里可能含那个库的内容，无法逐句判断，安全侧取严）
      · 会话标题        → 取自首个问题，也是用户自己的话，保留

    为什么返回 dict 而不是改 ORM 对象上再序列化：直接改 `m.content` / `m.sources`
    会被 SQLAlchemy 记成脏字段，下一次 flush 就**把脱敏结果永久写进数据库** ——
    那是不可逆的数据损坏（原答案再也拿不回来）。
    """
    if limit is None:
        rows = message_repository.list_by_conversation(db, conv.id)
        has_more = False
    else:
        rows, has_more = message_repository.page_by_conversation(
            db, conv.id, limit, before_id
        )

    allowed = knowledge_service.get_accessible_kb_ids(db, user)
    assistant_ids = [m.id for m in rows if m.role == ROLE_ASSISTANT]
    fb_map = feedback_repository.map_by_messages_and_user(db, assistant_ids, user.id)
    out: list[dict] = []
    for msg in rows:
        meta = msg.meta or {}
        if msg.role == ROLE_ASSISTANT:
            # 判据与 `load_history` 同一份（含旧数据回退读取的三条条件规则），
            # 理由见 `_touched_revoked_kb`：两处各写一遍迟早判反，而"回放隐藏了、
            # 提示词还在喂"就是这条防线被旁路时的样子。
            if _touched_revoked_kb(msg, allowed):
                out.append({
                    "id": msg.id,
                    "role": msg.role,
                    "content": REDACTED_ANSWER,
                    "sources": [],
                    # 只留前端渲染分支需要的 source；meta 里其它字段（含 searched_kb_ids
                    # 这类库 id 回显）一并丢掉 —— 既然资料已经收回，连"查过哪个库"也不该再给了。
                    "meta": {"source": meta.get("source"), "redacted": True},
                    "my_feedback": fb_map.get(msg.id),
                    "created_at": msg.created_at,
                })
                continue
        out.append({
            "id": msg.id,
            "role": msg.role,
            "content": msg.content,
            "sources": msg.sources,
            # 回显前把"检索范围"收窄到当前有权库：消息没被整条隐藏（范围不是引用，
            # 见 `_touched_kb_ids`），但前端会显示"检索范围：X、Y"——已撤的库不能
            # 借这个字段漏出去。只改返回的这份 dict，**绝不改 msg.meta**（改了会被
            # flush 写回库，永久毁掉"当时搜过哪些库"的原始证据）。
            "meta": _scrub_display_scope(meta, allowed),
            "my_feedback": fb_map.get(msg.id) if msg.role == ROLE_ASSISTANT else None,
            "created_at": msg.created_at,
        })
    return out, has_more


def _scrub_display_scope(meta: dict, allowed: list[int] | None) -> dict:
    """把回显用 meta 里的 `searched_kb_ids` 收窄到当前可访问库。

    🔴 与 `_touched_revoked_kb` 的判据**刻意不同**：那里绝不能拿 searched_kb_ids
    连坐整条消息（范围 ≠ 引用，"搜了两个库只命中一个"是常态）；这里只把它当
    **展示信息**过滤 —— 用户看到的范围不该包含已经无权访问的库。

    · `allowed is None`（管理员不受限）→ 原样返回，一个不少；
    · `searched_kb_ids is None`（当时的"全部库"）→ 保持 None，不写成 []；
    · 其余字段（answer_mode / usage / hit …）一律不动；
    · 返回**浅拷贝**，不改传入的 dict（它可能是 ORM 对象的 meta，改了会被写回库）。
    """
    scope = meta.get("searched_kb_ids")
    if allowed is None or not isinstance(scope, list):
        return meta
    allowed_set = set(allowed)
    if all(kb_id in allowed_set for kb_id in scope):
        return meta   # 没有要收窄的，省一次拷贝
    scrubbed = dict(meta)
    scrubbed["searched_kb_ids"] = [kb_id for kb_id in scope if kb_id in allowed_set]
    return scrubbed


def delete_conversation(db: Session, user: User, conversation_id: int) -> None:
    """删会话及其消息。消息走 ORM 级联（见 Conversation.messages）。"""
    conv = get_owned(db, user, conversation_id)
    conversation_repository.delete(db, conv)
    db.commit()
    logger.info("删除会话 user=%s conv_id=%s", user.username, conversation_id)
