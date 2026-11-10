"""Fetch only the versioned models used by the offline application build."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1] / "models"
BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx"
MODELS = {
    "PP-OCRv5/det/ch_PP-OCRv5_det_mobile.onnx": "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae",
    "PP-OCRv5/rec/ch_PP-OCRv5_rec_mobile.onnx": "5825fc7ebf84ae7a412be049820b4d86d77620f204a041697b0494669b1742c5",
    "PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
}


def fetch(entry):
    relative, digest = entry
    path = ROOT / Path(relative).name
    if path.exists() and sha256(path.read_bytes()).hexdigest() == digest:
        return path.name
    with urlopen(f"{BASE}/{relative}", timeout=60) as response:
        content = response.read(64 * 1024 * 1024)
    if sha256(content).hexdigest() != digest:
        raise ValueError(f"模型校验失败：{path.name}")
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)
    return path.name


if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True)
    with ThreadPoolExecutor() as pool:
        for model in pool.map(fetch, MODELS.items()):
            print(model)
