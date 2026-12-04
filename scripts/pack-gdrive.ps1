param(
    [string]$OutZip = (Join-Path $env:TEMP "rh-canvas-cli.zip")
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$StageDir = Join-Path $env:TEMP "rh-canvas-cli-stage"

if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
if (Test-Path $OutZip) { Remove-Item -Force $OutZip }
New-Item -ItemType Directory -Path $StageDir | Out-Null

# 根目录文件（排除 zip / 临时日志等）
Get-ChildItem -Path $RepoRoot -File | Where-Object {
    $_.Extension -notin @(".zip", ".log")
} | ForEach-Object {
    Copy-Item $_.FullName -Destination $StageDir -Force
}

# 需要同步的核心目录
$DirsToCopy = @("src", "server", "scripts", "docs", ".agent")
foreach ($dir in $DirsToCopy) {
    $srcPath = Join-Path $RepoRoot $dir
    if (Test-Path $srcPath) {
        $dstPath = Join-Path $StageDir $dir
        robocopy $srcPath $dstPath /E /XD __pycache__ node_modules .git dist /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NC /NS | Out-Null
    }
}

# 同步画布项目 JSON 与任务记录（排除 data/outputs、data/assets 大媒体文件）
$DataStage = Join-Path $StageDir "data"
New-Item -ItemType Directory -Path $DataStage -Force | Out-Null
$ProjectsSrc = Join-Path $RepoRoot "data\projects"
if (Test-Path $ProjectsSrc) {
    robocopy $ProjectsSrc (Join-Path $DataStage "projects") /E /NFL /NDL /NJH /NJS /NC /NS | Out-Null
}
foreach ($file in @("tasks.json", "settings.json")) {
    $srcFile = Join-Path $RepoRoot "data\$file"
    if (Test-Path $srcFile) {
        Copy-Item $srcFile -Destination $DataStage -Force
    }
}

Compress-Archive -Path (Join-Path $StageDir "*") -DestinationPath $OutZip -CompressionLevel Optimal -Force
Remove-Item -Recurse -Force $StageDir

$info = Get-Item $OutZip
Write-Output ("PACKED: {0} ({1} MB)" -f $info.FullName, [math]::Round($info.Length / 1MB, 2))
