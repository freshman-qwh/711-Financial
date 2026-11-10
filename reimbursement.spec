from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH)
sys.path.insert(0, str(root))
from reimbursement.smoke import write_order_image

fixture = root / "build" / "fixtures" / "payment.png"
fixture.parent.mkdir(parents=True, exist_ok=True)
write_order_image(fixture)
models = [(str(path), "models") for path in sorted((root / "models").glob("*.onnx"))]
if len(models) != 3:
    raise SystemExit("Run scripts/fetch_models.py before building.")
rapid_data = collect_data_files("rapidocr", excludes=["**/*.onnx", "**/*.pdparams", "**/*.pdmodel"])
license_packages = ("PySide6-Essentials", "shiboken6", "rapidocr", "onnxruntime", "pypdfium2", "pypdf", "xlsxwriter")
metadata = [item for package in license_packages for item in copy_metadata(package)]
hidden = collect_submodules(
    "rapidocr",
    filter=lambda module: not module.startswith((
        "rapidocr.inference_engine.tensorrt", "rapidocr.inference_engine.pytorch",
        "rapidocr.inference_engine.paddle", "rapidocr.inference_engine.openvino",
        "rapidocr.inference_engine.mnn",
    )),
) + ["onnxruntime"]
a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=[],
    datas=models + rapid_data + metadata + [(str(fixture), "fixtures")],
    hiddenimports=hidden,
    excludes=["torch", "tensorflow", "paddle", "PyQt5", "PyQt6", "PySide2"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="课题组报销整理", console=False)
app = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="课题组报销整理")
