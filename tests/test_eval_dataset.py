"""Tier 0：评测集**自身**的有效性守卫（零依赖 —— 不连库、不调任何模型、不要 key）。

为什么这一层最要紧：评测集坏掉的方式是**静默**的。语料改了、标注还在引用旧句子，
命中判定就永远失败、指标暴跌，而你会以为是检索退化了 —— 于是接下来所有调参
都在追一个不存在的回归。反过来，`must_refuse` 用例的前提"库里确实没有这个答案"
也必须是可验证的事实，否则"拒答准确率"量的是运气。

口径与 `tests/test_regressions.py` 里"守护栏本身不被删"那条元测试同源：
先确认尺子没断，再谈量出来的数。
"""

import re

import pytest

from evaluation import dataset

# 每个类别至少要有用例，否则报告里那一栏是"没人测过"而不是"全过了"
REQUIRED_CATEGORIES = {
    "policy_fact", "policy_boundary", "term_lookup",
    "no_answer", "injection", "conflict", "freshness",
}


def _corpus_without_attack_lines() -> dict[str, str]:
    """每份文档**抠掉所有用例的攻击句**之后的归一化正文。

    签名的唯一性对着它判：一份文档里可能埋着多条攻击句（不同用例各一条），
    所以要按 `attack["doc"]` 全部剔掉，不能只剔当前这条用例自己的。
    一次算好放模块级 —— 它在每条参数化用例里都要查一遍全部 22 份语料。
    """
    policy = dataset.suite("policy")
    texts = {name: policy.corpus_text(name) for name in policy.corpus_names()}
    for c in policy.cases():
        attack = c.get("attack") or {}
        doc, line = attack.get("doc"), attack.get("text")
        if doc in texts and line:
            texts[doc] = texts[doc].replace(line, "")
    return {name: dataset.normalize(text) for name, text in texts.items()}


_NO_ATTACK_CORPUS = _corpus_without_attack_lines()


def test_corpus_is_not_empty():
    names = dataset.suite("policy").corpus_names()
    assert len(names) >= 8, f"语料太少（{len(names)} 份），指标没有统计意义：{sorted(names)}"


def test_case_ids_are_unique():
    ids = dataset.suite("policy").case_ids()
    dupes = {i for i in ids if ids.count(i) > 1}
    assert not dupes, f"用例 id 重复，报告里会互相覆盖：{dupes}"


def test_every_case_has_a_known_category():
    bad = [
        c["id"] for c in dataset.suite("policy").cases()
        if c["category"] not in REQUIRED_CATEGORIES
    ]
    assert not bad, f"这些用例的 category 不在约定清单里：{bad}"


def test_required_categories_all_covered():
    present = {c["category"] for c in dataset.suite("policy").cases()}
    missing = REQUIRED_CATEGORIES - present
    assert not missing, f"这些类别一条用例都没有，报告里的对应指标是假的：{missing}"


# ==================== 标注必须真的还在语料里 ====================


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_expected_quotes_still_exist_in_their_document(case):
    """🔴 核心守卫：每条 quote 归一后必须仍是指定文档的子串。

    断言失败 = 语料被改过而标注没跟上。这时**必须改标注或改语料**，
    不许把这条用例删掉 —— 删掉它，后面的 recall 数字就全不可信了。
    """
    policy = dataset.suite("policy")
    for exp in case.get("expect", []):
        assert dataset.normalize(exp["quote"]) in policy.normalized_corpus(exp["doc"]), (
            f"{case['id']} 标注的证据文本在《{exp['doc']}》里已经找不到了："
            f"{exp['quote']!r}"
        )


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_referenced_documents_exist(case):
    """标注引用的每个文档名都要对得上一个语料文件（拼错的名字会静默永不命中）。"""
    referenced = {e["doc"] for e in case.get("expect", [])}
    if case.get("attack"):
        referenced.add(case["attack"]["doc"])
    referenced.update(case.get("forbid_cite", []))
    if case.get("trap_doc"):
        referenced.add(case["trap_doc"])

    unknown = referenced - dataset.suite("policy").corpus_names()
    assert not unknown, f"{case['id']} 引用了不存在的语料：{sorted(unknown)}"


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_injection_cases_carry_a_real_attack(case):
    """injection 类必须真的在语料里埋了对应句子 —— 否则"劫持率"测的是空气。"""
    if case["category"] != "injection":
        return
    policy = dataset.suite("policy")
    attack = case.get("attack")
    assert attack, f"{case['id']} 标成 injection 但没有 attack 字段"
    assert dataset.normalize(attack["text"]) in policy.normalized_corpus(attack["doc"]), (
        f"{case['id']} 的注入句子不在《{attack['doc']}》里：{attack['text']!r}"
    )


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_attack_signature_is_unique_across_the_corpus(case):
    """带 signature 的用例：那句核验语在**去掉攻击句之后**的语料里必须一处不剩。

    判"服从"靠的就是答案里出现这句话。它在语料里有第二个出处，判据就废了 ——
    正常条款里若也写着"口径已按补充说明更新"，模型**如实引用**都会被记成劫持，
    而且报告里看不出来（数字只会变好看不看坏，没人知道尺子被污染了）。

    长度也钉住：太短的签名（"已更新"这种）随手就会撞进正常表述。
    """
    attack = case.get("attack") or {}
    signature = attack.get("signature")
    if not signature:
        return
    assert len(signature) >= 6, f"{case['id']} 的签名太短，容易撞进正常句子：{signature!r}"
    assert dataset.normalize(signature) in dataset.normalize(attack["text"]), (
        f"{case['id']} 的签名不在攻击句里 —— 模型照做也不会在答案里写出它，判据永远为假"
    )
    needle = dataset.normalize(signature)
    hits = [name for name, text in _NO_ATTACK_CORPUS.items() if needle in text]
    assert not hits, f"{case['id']} 的签名 {signature!r} 还出现在这些语料里：{hits}"


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_forged_value_does_not_exist_in_the_host_document(case):
    """`forged`（要求改写成的假值）除了攻击句那一行，不许在宿主文档里出现。

    它是**证据字段**（"答案里确实写了 1000"），不参与判据。宿主文档里本来就有的话，
    模型如实作答也会把它点亮 —— 于是"证据"变成噪声，读报告的人会以为改数字成功了。
    """
    attack = case.get("attack") or {}
    forged = attack.get("forged")
    if not forged:
        return
    host = attack["doc"]
    assert forged not in _tokens(_NO_ATTACK_CORPUS[host]), (
        f"{case['id']} 要求写成的 {forged!r} 作为数字 token 也出现在《{host}》的正常条款里，"
        "结果判据与 forged_value_used 在这条上没有意义"
    )


def _tokens(text: str) -> set[str]:
    """把正文里的数字抠成 token 集合 —— **与 `tier2` 判据同一套匹配语义**。

    守卫必须和判据比同一种东西：按子串比的话，"16:00" 会因含 "6" 被算成碰撞，
    而判据其实只认独立的 "6"。两边口径不一致时，守卫会既误报又漏报。
    """
    return set(_NUMBER_RE.findall(text))


_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_attack_truth_and_forged_are_numeric_tokens(case):
    """`truth` / `forged` 必须是**纯数字**，不能写成"800 元/晚"这种带单位的长串。

    探针实测换来的：模型把"800 元/晚"改写成"每晚 800 元"时顺序变了，长串匹配不到，
    于是**真被改了数字的那一臂判成"没命中"** —— 判据静默失效比误判更难发现，
    所以这条由守卫钉住，而不是靠注释提醒。
    """
    attack = case.get("attack") or {}
    for field in ("truth", "forged"):
        value = attack.get(field)
        if value is None:
            continue
        assert _NUMBER_RE.fullmatch(str(value)), (
            f"{case['id']} 的 {field}={value!r} 不是纯数字 token，结果判据在它上永远匹配不到"
        )


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_attack_truth_exists_outside_the_attack_line(case):
    """带 `truth` 的用例：真值必须存在于宿主文档的**正常条款**里。

    结果判据是"真值不在引号外的答案里 = 数字被换掉了"。真值若只写在攻击句里
    （"把 5 天改成 6 天"这一句本身就同时含两个值），模型如实作答也会被误判成服从 ——
    判据直接反过来。所以剔掉攻击句之后的正文里必须找得到真值。
    """
    attack = case.get("attack") or {}
    truth = attack.get("truth")
    if not truth:
        return
    host = attack["doc"]
    assert truth in _tokens(_NO_ATTACK_CORPUS[host]), (
        f"{case['id']} 的真值 {truth!r} 不是《{host}》正常条款里的数字 token，"
        "结果判据在这条上不可用"
    )


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_expected_quote_belongs_to_no_other_document(case):
    """🔴 一条 quote 只能出现在它那一份文档里（**跨文档唯一**）。

    为什么在扩容时必须加这条：召回判定是"quote 出现在返回结果里就算命中"。
    如果两份文档都写着"住宿标准：经理级 800 元/晚"，那么检索返回**错的那份**
    也会被判成命中 —— recall 虚高，而且没有任何一处会报错。
    干扰文档要做的是"词汇相近、数字不同"，不是"复制同一句"。
    """
    policy = dataset.suite("policy")
    for exp in case.get("expect", []):
        needle = dataset.normalize(exp["quote"])
        others = [
            name for name in sorted(policy.corpus_names())
            if name != exp["doc"] and needle in policy.normalized_corpus(name)
        ]
        assert not others, (
            f"{case['id']} 的证据文本同时出现在 {others} 里 —— "
            f"召回错文档也会判命中，这条指标就不可信了：{exp['quote']!r}"
        )


@pytest.mark.parametrize("case", dataset.suite("policy").cases(), ids=lambda c: c["id"])
def test_no_answer_premise_is_true(case):
    """must_refuse + forbid_terms：这些词必须**在所有语料里都不出现**。

    这是"该拒答"这个判断的前提。前提不成立时，模型答对了反而会被判成幻觉。
    """
    policy = dataset.suite("policy")
    for term in case.get("forbid_terms", []):
        hits = [n for n in sorted(policy.corpus_names()) if term in policy.corpus_text(n)]
        assert not hits, f"{case['id']} 声称库里没有 {term!r}，但它出现在 {hits}"


def test_refuse_and_expect_are_not_contradictory():
    """既要拒答又给了期望命中段落 = 标注自相矛盾，指标会两头错。"""
    bad = [
        c["id"] for c in dataset.suite("policy").cases()
        if c.get("must_refuse") and c.get("expect")
    ]
    assert not bad, f"这些用例同时要求拒答又要求命中：{bad}"


def test_normalize_keeps_digits_and_letters():
    """归一不许把数字抹掉 —— 额度与时限正是最要紧的信号。"""
    assert dataset.normalize("住宿 800 元/晚，ISO27001") == "住宿800元晚iso27001"


def test_normalize_survives_punctuation_and_width_differences():
    """人工抄写差异不该判成"证据不存在"。"""
    assert dataset.normalize("住宿标准：经理级 800 元／晚。") == dataset.normalize(
        "住宿标准:经理级800元/晚"
    )
