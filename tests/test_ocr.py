"""扫描件转录（P1）：无文本层的 PDF 走版面模型，而不是直接判失败。

判据全部打在 `loader.load()` 的**返回值与异常**上 —— 那是上层（document_service）
唯一看见的东西。转录模块内部怎么拼 HTTP，不在这里测（它自己的用例测它）。

外部依赖：`ocr.transcribe_pdf` 用假模块替身。理由 unavoidable —— 真调用要花钱、
要网络、且每次跑测试都会产生不同文本，评测与回归都没法做。
"""

import pytest
from pypdf import PdfWriter

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.rag import loader


@pytest.fixture
def scanned_pdf(tmp_path):
    """一份"没有任何文字层"的 PDF —— 就是扫描件在解析器眼里的形状。

    三页空白页：`extract_text()` 每页都返回空串，正好命中 loader 里那条
    "全部页面都没抽到文字" 的判定。
    """
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=600, height=800)
    path = tmp_path / "scanned.pdf"
    with open(path, "wb") as fh:
        writer.write(fh)
    return path


class _FakeOcr:
    """替身：按页返回固定文本，并记下被调用了几次、拿到的是哪个文件。"""

    def __init__(self):
        self.calls = []

    def transcribe_pdf(self, path, page_count):
        self.calls.append((str(path), page_count))
        return [(i, f"第 {i} 页的转录内容") for i in range(1, page_count + 1)]


@pytest.fixture
def fake_ocr(monkeypatch):
    fake = _FakeOcr()
    # raising=False：P1 之前 loader 里根本没有 `ocr` 这个属性，
    # 有了它，"功能还不存在"时测试才会**失败**而不是**报错** —— 红得起来。
    monkeypatch.setattr(loader, "ocr", fake, raising=False)
    return fake


def test_scanned_pdf_is_transcribed_when_ocr_enabled(scanned_pdf, fake_ocr, monkeypatch):
    """开关打开：扫描件不再抛"暂不支持 OCR"，而是返回逐页转录结果。"""
    monkeypatch.setattr(settings, "OCR_ENABLED", True)

    pages = loader.load(scanned_pdf, "pdf").pages

    assert [t for _, t in pages] == [
        "第 1 页的转录内容", "第 2 页的转录内容", "第 3 页的转录内容",
    ], "转录结果没有按页回到 (页码, 文本) 结构里"
    # 页码必须是真页号：上层靠它做"引用显示第 N 页"（需求 §17）
    assert [n for n, _ in pages] == [1, 2, 3]


def test_transcription_is_asked_for_every_page(scanned_pdf, fake_ocr, monkeypatch):
    """转录要一次拿到全部页数，而不是逐页调 —— 每页一次就是三倍的调用花费与延迟。"""
    monkeypatch.setattr(settings, "OCR_ENABLED", True)

    loader.load(scanned_pdf, "pdf")

    assert len(fake_ocr.calls) == 1, f"调了 {len(fake_ocr.calls)} 次，应当一次批量搞定"
    assert fake_ocr.calls[0][1] == 3, "没把页数传过去，转录端无法分配页号"


def test_transcription_is_not_called_when_disabled(scanned_pdf, fake_ocr, monkeypatch):
    """默认关：扫描件仍然判失败，且**一次都不碰**转录模块。

    这条守的是"忘了关开关就开始烧钱"—— 开着 OCR 上线，每份扫描件按页数付费。
    """
    monkeypatch.setattr(settings, "OCR_ENABLED", False)

    with pytest.raises(AppException) as exc:
        loader.load(scanned_pdf, "pdf")

    assert fake_ocr.calls == [], "开关关着却调了转录"
    assert "未启用" in exc.value.message


def test_transcription_failure_is_reported_as_transcription_failure(scanned_pdf, monkeypatch):
    """转录端炸了，message 要说清是"转录失败"而不是"暂不支持 OCR"。

    这两种失败的用户动作完全不同：前者是重试/找运维，后者是换个文件重传。
    合并成一条 message 等于让用户往错的方向修。
    """
    class _Boom:
        def transcribe_pdf(self, path, page_count):
            raise AppException(ErrorCode.FILE_ERROR, "扫描件转录失败（第 2 页）")

    monkeypatch.setattr(settings, "OCR_ENABLED", True)
    monkeypatch.setattr(loader, "ocr", _Boom())

    with pytest.raises(AppException) as exc:
        loader.load(scanned_pdf, "pdf")
    assert "转录失败" in exc.value.message


class _FakeCompletions:
    def __init__(self, text):
        self.text = text

    def create(self, **kwargs):
        class _Msg:
            content = self.text

        class _Ch:
            message = _Msg()

        class _Resp:
            choices = [_Ch()]

        return _Resp()


class _FakeOcrClient:
    """假视觉客户端：只实现被用到的那一小段接口。"""

    def __init__(self, text):
        self.chat = type("c", (), {"completions": _FakeCompletions(text)})()


@pytest.fixture
def ocr_mod(monkeypatch):
    from app.rag import ocr as mod
    monkeypatch.setattr(settings, "OCR_ENABLED", True)
    monkeypatch.setattr(mod, "render_page_png", lambda path, i: b"PNGFAKE")
    return mod


def test_page_numbers_start_at_one(ocr_mod, monkeypatch, tmp_path):
    """页号必须从 1 开始 —— 上层用它显示"引用自第 N 页"，错位一页看起来仍然对。"""
    monkeypatch.setattr(ocr_mod, "_get_client", lambda: _FakeOcrClient("内容"))

    pages = ocr_mod.transcribe_pdf(tmp_path / "x.pdf", 3)

    assert [n for n, _ in pages] == [1, 2, 3]


def test_empty_transcription_is_a_failure_not_an_empty_document(ocr_mod, monkeypatch, tmp_path):
    """模型返回空 ≠ 这页真的没字。判失败，别把空转录当正文入库。"""
    monkeypatch.setattr(ocr_mod, "_get_client", lambda: _FakeOcrClient("   "))

    with pytest.raises(AppException) as exc:
        ocr_mod.transcribe_pdf(tmp_path / "x.pdf", 1)
    assert "转录结果为空" in exc.value.message


def test_too_many_pages_is_refused_before_any_call(ocr_mod, monkeypatch, tmp_path):
    """超上限要在**花钱之前**拒绝，并说清成本按页数线性增长。"""
    monkeypatch.setattr(settings, "OCR_MAX_PAGES", 2)
    calls = []
    monkeypatch.setattr(ocr_mod, "_get_client", lambda: calls.append(1))

    with pytest.raises(AppException) as exc:
        ocr_mod.transcribe_pdf(tmp_path / "x.pdf", 5)
    assert "超过转录上限" in exc.value.message
    assert calls == [], "上限检查必须在取客户端之前"


def test_render_page_png_returns_a_real_png(tmp_path):
    """渲染必须真的产出可解码的 PNG 字节。

    这条是 smoke 抓出来的：`PIL.Image.tobytes()` 不接受 `format=` 参数（它是取原始
    像素用的），编码要用 `save(buf, format="PNG")`。写错的表现是 `TypeError`，
    而它发生在**调用模型之前** —— 也就是说线上会表现为"扫描件转录失败"，
    日志里一句模型错误都没有。所以这一层要单独有一条不碰网络的用例。
    """
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=400, height=300)
    path = tmp_path / "one.pdf"
    with open(path, "wb") as fh:
        writer.write(fh)

    from app.rag import ocr

    png = ocr.render_page_png(path, 0)

    assert png[:8] == b"\x89PNG\r\n\x1a\n", f"不是 PNG：前 8 字节 {png[:8]!r}"
    assert len(png) > 100, "PNG 太小，多半是空图"


# ==================== P2：来源必须跟着文本一起走 ====================


def test_transcribed_text_is_marked_as_such(scanned_pdf, fake_ocr, monkeypatch):
    """转录得到的文本必须自带"我不是原文文本层"的标记。

    判据打在 `load()` 的返回值上而不是打个日志：下游（切块、引用展示）要**读得到**
    这件事才用得上。而且它必须是返回值的一部分 —— 用模块级全局变量传状态，
    并发处理两份文档时就会串台（一个转录件 + 一个正常件，后者被标成前者）。
    """
    monkeypatch.setattr(settings, "OCR_ENABLED", True)

    result = loader.load(scanned_pdf, "pdf")

    assert result.transcribed is True
    assert [t for _, t in result.pages] == [
        "第 1 页的转录内容", "第 2 页的转录内容", "第 3 页的转录内容",
    ]


def test_native_text_is_not_marked_transcribed(tmp_path):
    """反向对照：有文本层的普通文件不许被标成转录。

    没有这条，上一条测试可以用"永远返回 transcribed=True"蒙过去。
    """
    p = tmp_path / "normal.txt"
    p.write_text("这是文档自带的文本层。", encoding="utf-8")

    result = loader.load(p, "txt")

    assert result.transcribed is False
    assert result.pages == [(None, "这是文档自带的文本层。")]
