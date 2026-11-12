"""难度守卫：把"故意加难"翻译成可红的断言。

为什么单独一个模块：这些判据只读语料与用例，不连库、不调模型，
和 metrics（吃结果）与 dataset（读文件）都不是一回事。混进 dataset.py
会让"读数据"和"判数据好不好"分不开。

🔴 改这个文件之前先读那两条口径，它们是本套件难度的地基，而且都能被"顺手简化"掉：

1. **问句必须原样说出参数名。** `app/rag/keyword.py` 的
   `extract_keywords(query, limit=8)` 只取前 8 个关键词，单字与停用词一律丢掉。
   一个把槽位让给"生效 / 几分 / 是不是"的问句，目标表块挤不进前五（Task 10-11 实测：
   15 条问句因此重写，recall@5 从 0.8205 才回到 1.0000）。hard 组成立的前提是
   "同族文档里有同一个参数名、数值不同"，而这个前提要靠问句真的点名参数才量得出来。
   把问句写"自然"之后，两组数字会一起好看、`hard − normal` 会静默趋零，
   而本文件每一条守卫仍然全绿 —— 所以这一条写在这里，不是写在注释里。
2. **`value_after_param` 读不到数值就是读不到，宁可让守卫报"取不到数值"。**
   窗口是 12 个归一字符，不是"往后找最近的一个数字"。放大窗口会抓到**下一行**
   属于别的参数的数字，于是两条本来没法核验的标注各抓到一个不同的数 →
   "数值不同" → 一条没人核过的 hard 名额安静地通过检查（那种绿没人会去查）。
   真语料里有三条标注就是这样被机器否掉的（升温速率 ×2、外圆径向跳动：
   参数名先出现在动作句里，那一行后面没有数字）。它们的正确归宿是**不标**，
   不是把窗口调大。

三条判据（抄句 / 干扰分组 / hard 下限）与重合率的定义都来自 spec §7，
那里还写着"变异方向是改数据不是改代码" —— 本文件的阈值一旦红，先查语料与标注。
"""

import re

from evaluation import dataset

# 抄句阈值：中文术语一般 2–4 字，问句和答案句共享三五个字是正常的
# （"回火温度"必然两边都出现），连续 6 字以上重合基本只能是抄的。
# 6 是**量出来的**：manufacturing 现有 83 条里最长的一条公共片段是 5 字
# （mfg-025/033/045/063），阈值压在真实分布上面一格。收到 5 就一起判红，
# 放到 12 就让真抄句过关 —— 两个方向都有用例钉着。
MIN_RUN = 6

# hard 组的下限（spec §7 第 2 条）。它是对**整套证据**的要求，不是对每条用例的要求：
# 不足 20 条时分组数字没有统计意义，"有干扰项"就还是零星装饰。
# 现值是 24 条 —— 离下限只有 4 条，这条守卫是活的（压到 19 就红）。
HARD_FLOOR = 20

# `value_after_param` 的取值窗口（归一字符）。理由见模块 docstring 第 2 条。
VALUE_WINDOW = 12

_NUMBER = re.compile(r"(\d+(?:\.\d+)?)")


def has_long_overlap(question: str, quote: str, min_run: int = MIN_RUN) -> bool:
    """问句里是否出现了 quote 的 ≥`min_run` 字连续片段（归一后比较）。

    判据：问句一旦抄了答案句，命中的就是字符串匹配而不是检索 —— 这条用例对
    检索什么都不证明，而它的 recall@5 一定满分，看不出问题（spec §7 第 1 条）。
    归一规则与 Tier 0/Tier 1 共用 `dataset.normalize`：两处各归一一次，
    就会出现"守卫说没抄、指标说命中"这种看起来像语料坏了的矛盾。
    """
    q = dataset.normalize(question)
    a = dataset.normalize(quote)
    if len(a) < min_run:
        return False
    return any(a[i:i + min_run] in q for i in range(len(a) - min_run + 1))


def value_after_param(text: str, param: str) -> str | None:
    """参数名之后 `VALUE_WINDOW` 个归一字符内的第一个数字；读不到 → None。

    窗口取 12 是因为中文表格里"参数名：约 / 允许偏差"这类前缀一般不超过这个长度；
    超过就取不到，宁可返回 None 让守卫报"取不到数值"，也不要放大窗口误抓到别的数字 ——
    误抓会让"同参数同数值"这种摆设干扰通过检查（模块 docstring 第 2 条）。

    返回 None 而不是抛异常，也**不是** 0 或空串："没这个参数"、"参数是 0"、
    "读不到"是三件事，混成 0 会让分组守卫以为两份文档同值。
    """
    norm = dataset.normalize(text)
    key = dataset.normalize(param)
    at = norm.find(key)
    if at < 0:
        return None
    m = _NUMBER.search(norm[at + len(key): at + len(key) + VALUE_WINDOW])
    return m.group(1) if m else None


def split_groups(s: dataset.Suite) -> tuple[list[dict], list[dict]]:
    """按标注分组：填了 `distractor_doc` 归 hard，没填归 normal。

    分组的依据**只有标注这一个字段**，不去猜"这份文档像不像干扰项"——
    抽取要分词或正则，就会把"标注写得好不好"混进"检索行不行"（spec §7 第 2 条）。
    该拒答的用例（`expect: []`）本来没有 `distractor_doc`，若被人标上，
    它照样进 hard —— 那种标注由 `check_distractors` 报错，而不是由分组悄悄吞掉。
    """
    hard, normal = [], []
    for c in s.cases():
        (hard if c.get("distractor_doc") else normal).append(c)
    return hard, normal


def check_distractors(s: dataset.Suite) -> list[str]:
    """逐条核验 hard 标注，返回问题描述列表（空 = 全部核过）。

    未标注的用例**不校验**（spec §7：不要求每条都有干扰项），
    但标了一半的一律是问题 —— 五种坏法按"最容易被静默放过的排前面"的顺序判：

      1. 文档不存在 → 后面两件事根本没发生，必须最先短路（否则 IndexError）。
      2. 只有 `distractor_doc`、没有 `distractor_param` → 若继续往下走，
         `value_after_param(text, None)` 归一后是空串、`find("")` 恒返回 0，
         两边各取正文开头的第一个数字，"忘了填参数名"能碰巧判成"数值不同"而通过。
      3. `expect` 为空（拒答题）占了 hard 名额：没有期望文档，可比的东西不存在。
      4. 任一侧读不到数值 → 报出来，不静默通过（模块 docstring 第 2 条）。
      5. 两侧数值相同 → 干扰项是摆设，hard 名额被白占（🔴 spec §7 最看的一条）。

    返回列表而不是抛异常：调用方要么是测试（要把**全部**问题一次看完），
    要么是报告（未捕获异常 = 进程以 1 退出 = 冒充一次"非现行文档被召回"）。
    """
    problems = []
    for c in s.cases():
        doc, param = c.get("distractor_doc"), c.get("distractor_param")
        if not doc:
            continue
        if doc not in s.corpus_names():
            problems.append(f"{c['id']}：distractor_doc 指向语料里不存在的文档 {doc!r}")
            continue
        if not param:
            problems.append(f"{c['id']}：标了 distractor_doc {doc} 但没有 distractor_param")
            continue
        expected = [e["doc"] for e in c.get("expect", [])]
        if not expected:
            problems.append(f"{c['id']}：该拒答的用例没有期望文档，占了 hard 名额（{doc}）")
            continue
        want = value_after_param(s.corpus_text(expected[0]), param)
        other = value_after_param(s.corpus_text(doc), param)
        if want is None or other is None:
            problems.append(
                f"{c['id']}：参数 {param!r} 在期望或干扰文档里取不到数值"
                f"（期望 {expected[0]} → {want!r} / 干扰 {doc} → {other!r}）"
            )
        elif want == other:
            problems.append(
                f"{c['id']}：干扰文档 {doc} 的参数 {param!r} 数值相同（{want}）—— 干扰项是摆设"
            )
    return problems


# ==================== 重合率（Task 14，软指标） ====================


def bigrams(text: str) -> set[str]:
    """归一之后的字符 bigram 集合。

    先归一再切：quote 是人工抄的表行，标点、空格、全半角都在里面，
    不归一的话一个顿号就能把一段抄句拆成两截，重合率与抄句守卫同时失明。
    """
    norm = dataset.normalize(text)
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def overlap_ratio(question: str, quote: str) -> float:
    """问句与 quote 的字符 bigram 交集 ÷ **问句**的 bigram 数。越低说明问句越不像抄答案。

    分母是问句而不是 quote，因为这个问题问的是"这句话有多大比例是抄来的"：
    拿 quote 当分母的话，问句越长分母越大、比值越小，于是"没抄"这个结论
    可以由答案抄得长来制造 —— 而它本来只能由问句自己证明。
    """
    qb = bigrams(question)
    if not qb:
        # 这里给 0.0 而不是 None（与 `metrics.ratio` 相反）：分母是问句自己，
        # "一句提不出字符对的话抄了多少答案"有确定答案 —— 零，不是"没测"。
        return 0.0
    return len(qb & bigrams(quote)) / len(qb)


def suite_overlap(s: dataset.Suite) -> float | None:
    """套件均值。它是"第二套真的更难"的外部可验证证据：别人复跑能自己算出来。

    只统计有 `expect` 的用例：拒答题没有 quote，把它算成 0 就等于
    "多写几条 no_answer 能让这套语料看起来更难" —— 一个纯标注改动能移动的数
    不是难度证据。空用例集返回 None（没测），不是 0.0（满分）。
    """
    values = [
        overlap_ratio(c["question"], e["quote"])
        for c in s.cases() for e in c.get("expect", [])
    ]
    if not values:
        return None
    return sum(values) / len(values)
