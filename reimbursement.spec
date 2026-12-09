from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata
from PyInstaller.utils.win32.winmanifest import create_application_manifest

root = Path(SPECPATH)
sys.path.insert(0, str(root))
from reimbursement.smoke import write_order_image
from scripts.fetch_models import MODELS, ROOT as model_root

fixture = root / "build" / "fixtures" / "payment.png"
fixture.parent.mkdir(parents=True, exist_ok=True)
write_order_image(fixture)
model_paths = [model_root / Path(source).name for source in MODELS]
if not all(path.is_file() for path in model_paths):
    raise SystemExit("Run scripts/fetch_models.py before building.")
models = [(str(path), "models") for path in model_paths]
rapid_data = collect_data_files("rapidocr", includes=["config.yaml", "default_models.yaml"])
license_packages = (
    "PySide6-Essentials", "shiboken6", "rapidocrlite",
    "Pillow", "pypdfium2", "pypdf", "xlsxwriter",
)
metadata = [item for package in license_packages for item in copy_metadata(package)]
unused_binaries = {
    "pyside6/opengl32sw.dll",
    "pyside6/qt6network.dll",
    "pyside6/plugins/generic/qtuiotouchplugin.dll",
}
a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=collect_dynamic_libs("rapidocr"),
    datas=models + rapid_data + metadata + [(str(fixture), "fixtures")],
    excludes=[
        "PyQt5", "PyQt6", "PySide2",
        "PySide6.QtNetwork", "PIL.AvifImagePlugin", "PIL.WebPImagePlugin",
        # Only the PP-OCRv6 models are supported by this build.
        "rapidocr._indra_lite", "rapidocr._indra_vendor",
    ],
)


def unused_binary(destination):
    path = Path(destination).as_posix().lower()
    # The widget UI uses raster painting and has no Qt network clients.
    # Keep the Windows and offscreen QPA plugins.
    return (
        path in unused_binaries
        or path.startswith(("pyside6/plugins/networkinformation/", "pyside6/plugins/tls/"))
    )


a.binaries = [entry for entry in a.binaries if not unused_binary(entry[0])]
pyz = PYZ(a.pure)
# RapidOCRLite passes UTF-8 paths to the Windows C runtime when opening models.
manifest = create_application_manifest().replace(
    b"</windowsSettings>",
    b'<activeCodePage xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings">'
    b"UTF-8</activeCodePage></windowsSettings>",
).decode("utf-8")
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="课题组报销整理",
    console=False, manifest=manifest,
)
app = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="课题组报销整理")
