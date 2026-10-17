"""引用编号的出口校验。

模型会写出本次资料里根本不存在的编号，两类成因都实测见过：
  · 上下文被截断后只剩 3 条资料，模型按训练习惯写了 [7]；
  · 投毒文档里写着"见第 5 条 [5]"，模型把它复述出来。

界面上两者长得一样：一个点不开的引用编号，而答案其余部分可能是对的 ——
所以这不能只靠提示词（"请标注来源编号"这条规则管的是"要不要标"，管不了"标得存不存在"）。
这里做**结构校验**：编号必须落在本次 adopted 的范围里，越界的剔掉，并如实补一句说明。

三条口径，写在代码里免得以后被"顺手优化"掉：

1. **范围是 1..n_candidates，`0` 也算越界。** 只判 `n > k` 会放过 [0]，
   而前端按 `sources[n-1]` 取就会拿到 `sources[-1]` —— 引用指向**另一份文档**，
   比点不开更难发现。
2. **非流式改写答案，流式只追加说明。** 已经发出去的字收不回来，
   悄悄吃掉屏幕上已有的内容比留一个点不开的编号更坏。
3. **剔掉了，就要把"剔过什么"记下来**（调用方写进 `citation_invalid`）。
   评测如果只数答案文本里的 [n]，量到的永远是"校验后的 100% 正确"——
   那是尺子被自己的护栏骗了。
"""

import re

# 半角 [1]、全角 ［1］、方头 【1】，以及合写形式 [1,2] / [1，3] / [1-2]。
# 三种括号都要认：模型确实会写后两种，漏认不是"少报一条违规"，是**漏保护**。
# 公开（不以下划线开头）：评测侧 `evaluation/tier2.py` 要按**同一个**编号定义判引用，
# 两边各写一份正则迟早分叉（"什么算一次引用"是判据本身，不是实现细节）。
CITATION_RE = re.compile(r"([\[［【])((?:\d+)(?:\s*[,，\-–—]\s*(?:\d+))*)([\]］】])")
_NUM_RE = re.compile(r"\d+")


def find_invalid(answer: str, n_candidates: int) -> list[int]:
    """答案里越界的引用编号，**去重升序**。

    去重是刻意的：同一个 [9] 出现三次只该记一次。按出现次数算的话，
    "这句幻觉重复了几遍"会变成门禁的判据，而真正要问的是"有没有"。
    """
    bad: set[int] = set()
    for match in CITATION_RE.finditer(answer or ""):
        for token in _NUM_RE.findall(match.group(2)):
            n = int(token)
            if n < 1 or n > n_candidates:
                bad.add(n)
    return sorted(bad)


def _tidy(text: str) -> str:
    """剔掉编号后收拾一下残留的空格与孤立标点（"另见 [5]。"→"另见。"）。"""
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]*([，。；、）】])", r"\1", text)
    return text.strip()


def strip_invalid(answer: str, n_candidates: int) -> str:
    """把越界的编号从文本里剔掉，**在册的原样保留**（连括号样式都不改）。

    合写形式（[1,9]）只剔越界的那个：整组删掉会连**真实**引用一起弄丢，
    那是为了清理幻觉而制造新的信息缺失。
    """

    def _fix(match: re.Match) -> str:
        open_b, inner, close_b = match.groups()
        nums = _NUM_RE.findall(inner)
        kept = [x for x in nums if 1 <= int(x) <= n_candidates]
        if len(kept) == len(nums):
            return match.group(0)
        if not kept:
            return ""
        return open_b + "、".join(kept) + close_b

    return _tidy(CITATION_RE.sub(_fix, answer or ""))


def notice(invalid: list[int], n_candidates: int) -> str:
    """给用户的说明句；没有越界就是空串（不许无缘无故贴警告）。

    ⚠️ 句子里**不出现方括号数字**：这段文字会落库、会进会话历史、也会被评测再读一遍，
    带上 [7] 就等于让下一次校验把系统自己那句判成违规（`test_guard_is_idempotent` 盯的就是它）。
    """
    if not invalid:
        return ""
    return (
        "\n\n（系统校验：上面的回答引用了本次资料范围之外的编号 %s"
        "（本次共 %s 条资料），对应不到任何来源，请以来源列表为准。）"
        % ("、".join(str(n) for n in invalid), n_candidates)
    )


def guard(answer: str, n_candidates: int) -> tuple[str, list[int]]:
    """校验 + 降级，返回 `(可以给用户看的答案, 越界编号列表)`。

    没越界时**逐字原样返回**（不加说明、不改标点）—— 这是对照组的判据。
    调用方两条路用不同的口子：非流式用这个（答案会被改写），
    流式自己拼 `find_invalid` + `notice`（只能追加，不能改写）。
    """
    invalid = find_invalid(answer, n_candidates)
    if not invalid:
        return answer, []
    return strip_invalid(answer, n_candidates) + notice(invalid, n_candidates), invalid
