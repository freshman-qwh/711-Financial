from pathlib import Path
import os
import shutil
import socket
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
from PySide6.QtWidgets import QApplication

from .exporter import build_plan, export_plan
from .recognition import recognize, render_preview
from .store import Store


def write_pdf(path, width):
    writer = PdfWriter()
    writer.add_blank_page(width=width, height=240)
    with path.open("wb") as file:
        writer.write(file)


def write_order_image(path):
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    font = ImageFont.truetype(str(fonts / "msyh.ttc"), 44)
    image = Image.new("RGB", (760, 300), "white")
    draw = ImageDraw.Draw(image)
    draw.text((26, 38), "支付记录", font=font, fill="black")
    draw.text((26, 112), "实付金额：89.50", font=font, fill="black")
    draw.text((26, 186), "支付日期：2026-11-10", font=font, fill="black")
    image.save(path)


def run_smoke(model_dir, output_root):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(["reimbursement-self-test"])
    from .ui import MainWindow

    def offline(*args, **kwargs):
        raise OSError("自检阻止应用网络连接")

    with TemporaryDirectory(prefix="reimbursement-smoke-", dir=output_root) as temporary:
        root = Path(temporary)
        with patch.object(socket.socket, "connect", offline), patch.object(socket.socket, "connect_ex", offline):
            invoice, itinerary, screenshot = root / "invoice.pdf", root / "trip.pdf", root / "pay.png"
            write_pdf(invoice, 210)
            write_pdf(itinerary, 310)
            fixture = model_dir.parent / "fixtures" / "payment.png"
            if fixture.is_file():
                shutil.copyfile(fixture, screenshot)
            else:
                write_order_image(screenshot)
            png, count = render_preview(invoice)
            assert png.startswith(b"\x89PNG") and count == 1
            recognized = recognize(screenshot, model_dir)
            if recognized.get("paid_cents") != 8950:
                raise AssertionError(f"本地 OCR 未识别合成支付金额：{recognized}")

            store = Store(root / "data")
            try:
                batch = store.create_batch("测试员", "离线自检", "2026-11-10")
                trip = store.create_trip(batch.id, "测试出差", "2026-11-10", "2026-11-10")
                expense = store.create_expense(batch.id, "差旅", title="打车", date="2026-11-10", kind="打车", trip_id=trip.id)
                for source, kind in [(invoice, "发票"), (itinerary, "行程单")]:
                    item, _ = store.import_file(batch.id, "差旅", source, expense.id)
                    store.update_attachment(item.id, kind=kind, amount_cents=8950)
                store.update_expense(expense.id, amount_cents=8950, status="included")
                plan = build_plan(store.snapshot(batch.id), merge_taxi=True)
                output = export_plan(plan, root)
                merged = next(output.rglob("*发票及行程单*.pdf"))
                with merged.open("rb") as file:
                    pages = PdfReader(file).pages
                    assert [int(page.mediabox.width) for page in pages] == [210, 310]
                assert (output / "报销汇总.xlsx").is_file()
                window = MainWindow(store, model_dir)
                window.show()
                app.processEvents()
                assert "89.50" in window.summary.text()
                window.close()
            finally:
                store.close()
    return {"ok": True, "pdf_preview": True, "ocr_paid_cents": 8950, "pdf_merge": True, "xlsx": True, "qt_window": True}
