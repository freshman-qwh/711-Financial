"""Fetch only the versioned models used by the offline application build."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1] / "models"
BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0"
MODELS = {
    "onnx/PP-OCRv6/det/PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
    "onnx/PP-OCRv6/rec/PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
    "onnx/PP-OCRv4/cls/ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    "paddle/PP-OCRv6/rec/PP-OCRv6_rec_small/ppocrv6_dict.txt": "b5f2bfe2bdd9448429e3e82b51c789775d9b42f2403d082b00662eb77e401c5d",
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
