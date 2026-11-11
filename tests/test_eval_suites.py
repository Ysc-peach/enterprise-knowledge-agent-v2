"""套件注册表本身的有效性守卫（零依赖）。

为什么单开一个文件：注册表是"新套件会不会被静默跳过"的唯一落点。
它一旦能被默认参数绕过，后面所有逐套件的守卫就都只是 policy 的守卫。
"""
import pytest

from evaluation import dataset


def test_registry_has_the_baseline_suite():
    assert "policy" in dataset.SUITES


def test_suite_names_are_unique_by_construction():
    # dict 的键天然唯一，但注册表以后会手写第二份 —— 这条断言的是"名字 == 字段里的名字"
    for name, s in dataset.SUITES.items():
        assert s.name == name, f"注册表的键 {name} 与 Suite.name={s.name} 不一致"


def test_unknown_suite_lists_the_available_ones():
    with pytest.raises(dataset.UnknownSuite) as exc:
        dataset.suite("manufacturingx")
    assert "policy" in str(exc.value), "报错必须列出可用套件，否则使用者无从纠正"


def test_explicit_suite_is_required_for_cases():
    """🔴 不允许 `dataset.cases()` 这种隐式默认调用存在。

    隐式默认正是"新套件被静默跳过"的入口 —— spec 决策 D。
    """
    assert not hasattr(dataset, "cases"), "模块级 cases() 必须删掉，改成 Suite.cases()"
    assert not hasattr(dataset, "corpus_files")
    assert not hasattr(dataset, "corpus_text")


def test_suite_is_hashable_despite_dict_fields():
    """Suite 带 dict 字段（时效设定），frozen dataclass 默认会生成按字段取哈希的
    __hash__ —— 真去哈希就会 TypeError。eq=False 让它退回身份哈希，
    而注册表本来就是单例，按值相等在这里没有意义。
    """
    assert hash(dataset.suite("policy")) is not None
