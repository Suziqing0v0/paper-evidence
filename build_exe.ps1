$ErrorActionPreference = "Stop"

$ProjectDir = "D:\ai-learning\paper-evidence"
$PythonExe = "D:\Python312\python.exe"
$DistDir = Join-Path $ProjectDir "dist"
$BuildDir = Join-Path $ProjectDir "build"

Set-Location $ProjectDir

& $PythonExe -m PyInstaller `
    --onedir `
    --windowed `
    --noconfirm `
    --clean `
    --name PaperEvidence `
    --distpath $DistDir `
    --workpath $BuildDir `
    --specpath $BuildDir `
    --collect-data certifi `
    --exclude-module pymupdf.layout `
    --exclude-module onnxruntime `
    --exclude-module torch `
    --exclude-module transformers `
    --exclude-module numpy `
    --exclude-module scipy `
    --exclude-module matplotlib `
    --exclude-module pandas `
    --exclude-module sklearn `
    --exclude-module pytest `
    --exclude-module IPython `
    --exclude-module jupyter `
    --exclude-module notebook `
    (Join-Path $ProjectDir "gui_app.py")

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller 打包失败，退出码：$LASTEXITCODE"
}

$OutFolder = Join-Path $DistDir "PaperEvidence"
$OutExe = Join-Path $OutFolder "PaperEvidence.exe"
$SizeBytes = (Get-ChildItem -Path $OutFolder -Recurse -File | Measure-Object -Property Length -Sum).Sum
$SizeMB = [math]::Round($SizeBytes / 1MB, 2)

Write-Host "打包完成：$OutExe"
Write-Host "目录总大小：$SizeMB MB"
