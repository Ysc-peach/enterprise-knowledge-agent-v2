"""扫描件转录 —— 用兼容 OpenAI 协议的视觉模型把"图片型 PDF 页"变成文本。

为什么单独一个模块而不是塞进 `loader.py`：`loader` 的职责是"按格式抽出文本"，
这里做的事是"没有文本可抽时，向模型要一份"。两者的失败模式完全不同 ——
前者是文件坏了，后者是**上游模型读错了字**。混在一个文件里，
第二条失败会被第一条的 `except` 一起吞掉，而它恰恰是最需要单独说话的那种。

⚠️ 这一层引入的是**新的、本项目原本不存在的误差源**：
系统立身于"答案里的数字能溯源到原文"，而转录块没有"原文文本层"可溯 ——
能溯到的是"模型说这页写了什么"。所以转录结果必须带来源标记（P2）、
转录质量必须单独有一档评测（P3）。这两件事没做完之前，本模块保持默认关闭。

依赖：栅格化 PDF 页需要 `pypdfium2`（PDFium 绑定，BSD/Apache 系许可）。
**刻意不用 PyMuPDF** —— 它是 AGPL-3.0，一旦引入，整个仓库的许可叙事就得重写。
没装时抛明确的 AppException 并说清缺什么，而不是让 `ImportError`
长成一句"PDF 打开失败"。
"""

import base64
import io
import logging

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode

# 与 `loader.PageText` 同构，但**不 import 它**：loader 顶层要 import 本模块
# （这样 `monkeypatch.setattr(loader, "ocr", …)` 才换得掉），反向再依赖回去就是循环导入。
# 一行类型别名的重复，比一个"改导入顺序就炸"的隐式耦合便宜。
PageText = tuple[int | None, str]

logger = logging.getLogger(__name__)

# 给模型的指令。刻意只要求"照抄"，不要求"整理 / 翻译 / 补全"：
# 任何后处理都会让"转录准确率"失去可测性 —— 读错和改写混在一起就分不开了。
TRANSCRIBE_PROMPT = (
    "转录这页文档的全部可见文字，保持原有顺序与表格结构（表格用 | 分隔单元格）。"
    "不要总结、不要翻译、不要补全被截断的内容；无法辨认的字符用 ▢ 占位。"
    "只输出转录文本本身。"
)

_client = None


def _get_client():
    """惰性单例，与 `embedding.py` / `llm.py` 同一套纪律。

    复用 EMBEDDING_* 那对 base_url/key：视觉模型与 embedding 在同一家供应商，
    少一个凭据就少一处泄露点。真要换供应商，加独立的 `OCR_BASE_URL`，
    而不是把这里改成硬编码。
    """
    global _client
    if _client is None:
        if not settings.EMBEDDING_API_KEY or not settings.EMBEDDING_BASE_URL:
            raise AppException(
                ErrorCode.FILE_ERROR,
                "未配置转录模型凭据（复用 EMBEDDING_API_KEY / EMBEDDING_BASE_URL）",
            )
        from openai import OpenAI  # 延迟 import：没开 OCR 时不付这个导入成本

        _client = OpenAI(
            api_key=settings.EMBEDDING_API_KEY,
            base_url=settings.EMBEDDING_BASE_URL,
            timeout=settings.OCR_TIMEOUT,
            # 同 llm.py / embedding.py：SDK 默认 max_retries=2 会把一次上游抖动
            # 变成三次付费调用。转录是**按页**调用的，放大系数正好等于页数。
            max_retries=0,
        )
        logger.info(
            "转录客户端就绪 model=%s base_url=%s timeout=%ss",
            settings.OCR_MODEL, settings.EMBEDDING_BASE_URL, settings.OCR_TIMEOUT,
        )
    return _client


def reset_client() -> None:
    """丢掉缓存的客户端（与 embedding/llm 同一处约定，测试与改配置时用）。"""
    global _client
    _client = None


def render_page_png(path, page_index: int) -> bytes:
    """把第 page_index 页（0 基）渲染成 PNG 字节。

    单独一个函数是为了让"栅格化"和"调模型"这两件事能分别被打桩 ——
    前者要真库、后者要真钱，测试里两个都不该碰。
    """
    try:
        import pypdfium2 as pdfium
    except ImportError as e:
        raise AppException(
            ErrorCode.FILE_ERROR,
            "无法栅格化扫描页：未安装 pypdfium2（`pip install pypdfium2`）。"
            "未装它时扫描件转录不可用，文档会按失败处理",
        ) from e
    pdf = pdfium.PdfDocument(str(path))
    try:
        # 2.0x 缩放 ≈ 144dpi。1.0 时小字号的中文常常识别不出来；
        # 再往上就是线性膨胀的 base64 体积与上传时间，收益却开始平。
        bitmap = pdf[page_index].render(scale=2.0)
        # ⚠️ 编码用 `save(buf, format=...)`，不是 `tobytes(format=...)` ——
        # 后者是取**原始像素**用的，签名里根本没有 format 参数，写错的表现是
        # TypeError 而不是"图不对"。而且它发生在调模型之前，
        # 线上只会看到一句"转录失败"，看不出跟模型有任何关系。
        out = io.BytesIO()
        bitmap.to_pil().save(out, format="PNG")
        return out.getvalue()
    finally:
        pdf.close()


def transcribe_pdf(path, page_count: int) -> list[PageText]:
    """逐页转录，返回与 `_load_pdf` 同构的 `[(页码, 文本), ...]`。

    页码从 1 开始 —— 上层靠它做"引用显示第 N 页"（需求 §17），
    这里错位一页，引用就会指向隔壁那页，而且**看起来仍然是对的**。

    每页一次调用：多页塞进同一个请求时，模型会把内容跨页混排，
    页号归属就不可信了。所以成本是 N 次调用，`OCR_MAX_PAGES` 是它的上限。
    """
    if page_count > settings.OCR_MAX_PAGES:
        raise AppException(
            ErrorCode.FILE_ERROR,
            f"扫描件共 {page_count} 页，超过转录上限 {settings.OCR_MAX_PAGES} 页；"
            "请拆分文档，或调大 OCR_MAX_PAGES（成本按页数线性增长）",
        )

    client = _get_client()
    pages: list[PageText] = []
    for index in range(page_count):
        png = render_page_png(path, index)
        try:
            resp = client.chat.completions.create(
                model=settings.OCR_MODEL,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": TRANSCRIBE_PROMPT},
                        {"type": "image_url", "image_url": {
                            "url": "data:image/png;base64," + base64.b64encode(png).decode()}},
                    ],
                }],
                max_tokens=2048,
                temperature=0.0,  # 转录要可复现：同一页两次跑出两种文本，评测就没意义
            )
        except Exception as e:  # noqa: BLE001 — 上游异常类型不稳定
            # ⚠️ 原文只进日志：这些异常常带请求 URL 与（个别实现的）鉴权头。
            logger.warning("第 %s 页转录失败 path=%s: %s", index + 1, path, e)
            raise AppException(
                ErrorCode.FILE_ERROR,
                f"扫描件转录失败（第 {index + 1} 页），未落库任何部分转录结果",
            ) from e
        text = (resp.choices[0].message.content or "").strip()
        pages.append((index + 1, text))

    if not any(t.strip() for _, t in pages):
        # 模型返回空 ≠ 这页真的没字。宁可判失败，也不要把一份空转录
        # 当成"这份文档没有内容"入库 —— 那会让后续所有检索都静默 miss。
        raise AppException(ErrorCode.FILE_ERROR, "转录结果为空，无法确认该扫描件内容")
    logger.info("扫描件转录完成 path=%s pages=%s chars=%s", path, page_count,
                sum(len(t) for _, t in pages))
    return pages
