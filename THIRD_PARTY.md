# 第三方组件

- PySide6 / Qt 使用 LGPLv3，随应用以可替换的 DLL 提供。源码及许可见 https://code.qt.io/cgit/pyside/pyside-setup.git/ 和 https://www.qt.io/licensing/。
- OCR 使用 RapidOCR 与 ONNX Runtime。离线模型来自 RapidOCR 模型仓库 v3.10.0 的 PP-OCRv5 mobile 检测与识别和 PP-OCRv4 方向分类。模型下载地址与哈希见项目的 `scripts/fetch_models.py`。
- PDF 预览使用 pypdfium2 / PDFium，页面合并使用 pypdf。工作簿由 XlsxWriter 生成。
- Python 包随附的许可文件在分发目录的 `_internal` 中可查。
