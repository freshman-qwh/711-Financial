import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile


QUICK_START = """课题组报销整理｜首次使用

1. 【完整解压再双击】先完整解压 ZIP，再双击解压目录里的「课题组报销整理.exe」。

2. 【导入文件夹/拖拽】新建批次后，点「导入文件夹」，或把 PDF、图片及文件夹拖到对应分类栏。

3. 【一键智能归组】等识别完成后，点「智能归组」，核对建议后生成所选项目。若确认散页与合并件重复，可从批次移除，导入前的原始文件会保留。

4. 【核对确认与导出】对照原件核对发生日期和申报金额，点「确认并计入」。整理完点「预览并导出」，检查文件名与合并状态，导出后可点「打开导出位置」。

【软件内点「使用说明」或按 F1 查看彩色重点指南】
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("staging", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    distribution = args.output_dir if args.output_dir is not None else root / "dist"
    distribution.mkdir(parents=True, exist_ok=True)
    staging = args.staging.resolve()
    app = staging / "课题组报销整理"
    smoke_result = staging / "self-test.json"
    smoke_result.unlink(missing_ok=True)
    system_root = Path(os.environ["SystemRoot"])
    environment = os.environ.copy()
    environment["PATH"] = os.pathsep.join(map(str, (system_root / "System32", system_root)))
    environment["QT_QPA_PLATFORM"] = "offscreen"
    environment.pop("PYTHONPATH", None)
    smoke = subprocess.run(
        [str(app / "课题组报销整理.exe"), "--self-test", str(smoke_result)],
        cwd=app,
        env=environment,
        timeout=120,
    )
    if smoke.returncode or not smoke_result.is_file():
        raise SystemExit(f"打包自检失败（退出码 {smoke.returncode}），结果文件：{smoke_result}")
    (app / "首次使用.txt").write_text(QUICK_START, encoding="utf-8-sig", newline="\r\n")
    shutil.copyfile(root / "README.md", app / "使用说明.md")
    shutil.copyfile(root / "THIRD_PARTY.md", app / "第三方组件.md")
    with (root / "pyproject.toml").open("rb") as metadata:
        version = tomllib.load(metadata)["project"]["version"]
    output = distribution / f"课题组报销整理-v{version}-Windows-x64.zip"
    temporary = output.with_suffix(".tmp")
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=9) as archive:
            for file in sorted(app.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(staging))
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    print(output)
