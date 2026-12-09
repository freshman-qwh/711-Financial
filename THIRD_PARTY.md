# 第三方组件

- PySide6 / Qt 使用 LGPLv3，随应用以可替换的 DLL 提供。源码及许可见 https://code.qt.io/cgit/pyside/pyside-setup.git/ 和 https://www.qt.io/licensing/。
- OCR 使用 RapidOCRLite 5.0.0a16（Apache-2.0，https://github.com/RapidAI/RapidOCRLite）。离线模型来自 RapidOCR 模型仓库 v3.10.0 的 PP-OCRv6 small 检测与识别和 PP-OCRv4 方向分类。模型、字典的下载地址与 SHA-256 见项目的 `scripts/fetch_models.py`。JPG 和 PNG 读写使用 Pillow。
- PDF 预览使用 pypdfium2 / PDFium，页面合并使用 pypdf。工作簿由 XlsxWriter 生成。
- Python 包随附的许可文件在分发目录的 `_internal` 中可查。
