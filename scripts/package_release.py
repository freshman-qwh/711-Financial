import argparse
from pathlib import Path
import shutil
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("staging", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    distribution = root / "dist"
    distribution.mkdir(exist_ok=True)
    app = args.staging / "课题组报销整理"
    shutil.copyfile(root / "README.md", app / "使用说明.md")
    shutil.copyfile(root / "THIRD_PARTY.md", app / "第三方组件.md")
    with (root / "pyproject.toml").open("rb") as metadata:
        version = tomllib.load(metadata)["project"]["version"]
    output = distribution / f"课题组报销整理-v{version}-Windows-x64.zip"
    temporary = output.with_suffix(".tmp")
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=4) as archive:
            for file in sorted(app.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(args.staging))
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(output)
