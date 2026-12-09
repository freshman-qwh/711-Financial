param([string]$OutputDirectory = 'dist')

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:UV_CACHE_DIR = Join-Path $PSScriptRoot '.uv-cache'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PSScriptRoot '.python'

uv sync --locked
if ($LASTEXITCODE -ne 0) { throw '依赖安装失败' }
uv run --locked python scripts/fetch_models.py
if ($LASTEXITCODE -ne 0) { throw '离线模型准备失败' }
$staging = Join-Path $PSScriptRoot ('build/release-' + [guid]::NewGuid().ToString('N'))
uv run --locked pyinstaller --distpath $staging reimbursement.spec
if ($LASTEXITCODE -ne 0) { throw '应用打包失败' }
uv run --locked python scripts/package_release.py $staging --output-dir $OutputDirectory
if ($LASTEXITCODE -ne 0) { throw 'ZIP 生成失败' }
