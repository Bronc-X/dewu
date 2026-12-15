param(
    [Parameter(Mandatory = $true)]
    [string]$SourceRoot,

    [Parameter(Mandatory = $true)]
    [string]$CacheTar,

    [Parameter(Mandatory = $true)]
    [string]$BiRefNetDir,

    [Parameter(Mandatory = $true)]
    [string]$Checkpoint,

    [Parameter(Mandatory = $true)]
    [string]$OutputParent,

    [int]$Workers = 6,
    [int]$SyntheticGreenCount = 600,
    [int]$SyntheticGreenValCount = 64,
    [int]$BackgroundSeedSubjects = 48
)

$ErrorActionPreference = "Stop"
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$source = (Resolve-Path -LiteralPath $SourceRoot).Path
$cache = (Resolve-Path -LiteralPath $CacheTar).Path
$model = (Resolve-Path -LiteralPath $BiRefNetDir).Path
$checkpointPath = (Resolve-Path -LiteralPath $Checkpoint).Path

New-Item -ItemType Directory -Force -Path $OutputParent | Out-Null
$outputBase = (Resolve-Path -LiteralPath $OutputParent).Path
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$stage = Join-Path $outputBase "cutout_1_1_aliyun_$timestamp"
New-Item -ItemType Directory -Force -Path $stage | Out-Null

python (Join-Path $scriptRoot "prepare_dataset.py") `
    --source-root $source `
    --output-root $stage `
    --cache-tar $cache `
    --workers $Workers `
    --synthetic-green-count $SyntheticGreenCount `
    --synthetic-green-val-count $SyntheticGreenValCount
if ($LASTEXITCODE -ne 0) {
    throw "Dataset preparation failed with exit code $LASTEXITCODE"
}

$modelTarget = Join-Path $stage "models\BiRefNet_HR-matting"
New-Item -ItemType Directory -Force -Path $modelTarget | Out-Null
Copy-Item -Path (Join-Path $model "*") -Destination $modelTarget -Recurse -Force

$checkpointTarget = Join-Path $stage "checkpoints"
New-Item -ItemType Directory -Force -Path $checkpointTarget | Out-Null
Copy-Item -LiteralPath $checkpointPath -Destination (Join-Path $checkpointTarget "cutout_1_1_best.pt") -Force

$deliveryFiles = @(
    "train_refiner.py",
    "verify_checkpoint.py",
    "requirements.txt",
    "run_dsw.sh",
    "README.md"
)
foreach ($name in $deliveryFiles) {
    Copy-Item -LiteralPath (Join-Path $scriptRoot $name) -Destination (Join-Path $stage $name) -Force
}
Copy-Item -LiteralPath (Join-Path $scriptRoot "adaptive_background") -Destination $stage -Recurse -Force

python (Join-Path $stage "adaptive_background\build_teacher_requests.py") `
    --cutout-dir (Join-Path $source "photoroom_cutouts") `
    --manifest (Join-Path $stage "data\manifest.csv") `
    --output-root (Join-Path $stage "adaptive_background\seed_batch") `
    --subject-count $BackgroundSeedSubjects
if ($LASTEXITCODE -ne 0) {
    throw "Adaptive-background request preparation failed with exit code $LASTEXITCODE"
}

$archive = Join-Path $outputBase "cutout_1_1_aliyun_$timestamp.tar.gz"
tar -czf $archive -C $outputBase (Split-Path -Leaf $stage)
if ($LASTEXITCODE -ne 0) {
    throw "Archive creation failed with exit code $LASTEXITCODE"
}

$hash = Get-FileHash -LiteralPath $archive -Algorithm SHA256
[pscustomobject]@{
    Stage = $stage
    Archive = $archive
    ArchiveGiB = [math]::Round((Get-Item -LiteralPath $archive).Length / 1GB, 3)
    SHA256 = $hash.Hash
    DatasetSummary = Join-Path $stage "data\dataset_summary.json"
    BackgroundSummary = Join-Path $stage "adaptive_background\seed_batch\teacher_batch_summary.json"
} | ConvertTo-Json -Depth 3
