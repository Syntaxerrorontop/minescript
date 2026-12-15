param([switch]$Force, [switch]$IncludeSmokeTest, [switch]$IncludePreloadSmokeTest)
. (Join-Path $PSScriptRoot 'common.ps1')
$config = Get-MsjrConfig
Assert-CanonicalInstance -Path $config.canonical_instance

$source = Join-Path $script:MsjrRoot $config.diagnostic_script
$targetDirectory = $config.minescript_directory
$target = Join-Path $targetDirectory 'msjr_runtime_diagnostic.py'
if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Diagnostic source missing: $source" }
New-Item -ItemType Directory -Force -Path $targetDirectory | Out-Null

$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$deploymentDirectory = Join-Path $config.artifact_directory "deployments\$timestamp"
$backupDirectory = Join-Path $deploymentDirectory 'backup'
New-Item -ItemType Directory -Force -Path $deploymentDirectory | Out-Null
$backupPath = $null
if (Test-Path -LiteralPath $target -PathType Leaf) {
    if (-not $Force) { throw "Target already exists: $target. Inspect it, then use -Force to back it up before replacing." }
    New-Item -ItemType Directory -Force -Path $backupDirectory | Out-Null
    $backupPath = Join-Path $backupDirectory 'msjr_runtime_diagnostic.py'
    Copy-Item -LiteralPath $target -Destination $backupPath
}

Copy-Item -LiteralPath $source -Destination $target -Force
$manifest = [ordered]@{
    schema = 'msjr-deployment-v1'
    created = (Get-Date).ToString('o')
    instance = $config.canonical_instance
    target = $target
    source = $source
    deployed_sha256 = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash
    backup = $backupPath
}
$manifestPath = Join-Path $deploymentDirectory 'manifest.json'
$manifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $manifestPath -Encoding utf8
Write-MsjrState -State PASS -Name 'Deployment' -Detail $target
Write-MsjrState -State PASS -Name 'Backup manifest' -Detail $manifestPath
if ($IncludeSmokeTest) {
    $smokeSource = Join-Path $script:MsjrRoot 'diagnostics\msjr_live_smoke_test.py'
    $smokeTarget = Join-Path $targetDirectory 'msjr_live_smoke_test.py'
    if (-not (Test-Path -LiteralPath $smokeSource -PathType Leaf)) { throw "Smoke test source missing: $smokeSource" }
    $smokeBackup = $null
    if (Test-Path -LiteralPath $smokeTarget -PathType Leaf) {
        if (-not $Force) { throw "Target already exists: $smokeTarget. Use -Force to back it up before replacing." }
        New-Item -ItemType Directory -Force -Path $backupDirectory | Out-Null
        $smokeBackup = Join-Path $backupDirectory 'msjr_live_smoke_test.py'
        Copy-Item -LiteralPath $smokeTarget -Destination $smokeBackup
    }
    Copy-Item -LiteralPath $smokeSource -Destination $smokeTarget -Force
    $smokeManifest = [ordered]@{
        schema = 'msjr-deployment-v1'
        created = (Get-Date).ToString('o')
        instance = $config.canonical_instance
        target = $smokeTarget
        source = $smokeSource
        deployed_sha256 = (Get-FileHash -LiteralPath $smokeTarget -Algorithm SHA256).Hash
        backup = $smokeBackup
    }
    $smokeManifestPath = Join-Path $deploymentDirectory 'smoke_manifest.json'
    $smokeManifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $smokeManifestPath -Encoding utf8
    Write-MsjrState -State PASS -Name 'Smoke deployment' -Detail $smokeTarget
}
if ($IncludePreloadSmokeTest) {
    $preloadSource = Join-Path $script:MsjrRoot 'diagnostics\msjr_live_preload_smoke_test.py'
    $preloadTarget = Join-Path $targetDirectory 'msjr_live_preload_smoke_test.py'
    if (-not (Test-Path -LiteralPath $preloadSource -PathType Leaf)) { throw "Preload smoke test source missing: $preloadSource" }
    $preloadBackup = $null
    if (Test-Path -LiteralPath $preloadTarget -PathType Leaf) {
        if (-not $Force) { throw "Target already exists: $preloadTarget. Use -Force to back it up before replacing." }
        New-Item -ItemType Directory -Force -Path $backupDirectory | Out-Null
        $preloadBackup = Join-Path $backupDirectory 'msjr_live_preload_smoke_test.py'
        Copy-Item -LiteralPath $preloadTarget -Destination $preloadBackup
    }
    Copy-Item -LiteralPath $preloadSource -Destination $preloadTarget -Force
    $preloadManifest = [ordered]@{
        schema = 'msjr-deployment-v1'
        created = (Get-Date).ToString('o')
        instance = $config.canonical_instance
        target = $preloadTarget
        source = $preloadSource
        deployed_sha256 = (Get-FileHash -LiteralPath $preloadTarget -Algorithm SHA256).Hash
        backup = $preloadBackup
    }
    $preloadManifestPath = Join-Path $deploymentDirectory 'preload_smoke_manifest.json'
    $preloadManifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $preloadManifestPath -Encoding utf8
    Write-MsjrState -State PASS -Name 'Preload smoke deployment' -Detail $preloadTarget
}
Write-MsjrState -State 'REQUIRES MANUAL TEST' -Name 'In-game probe' -Detail 'Do not run automatically. After launching the canonical profile, enter a test world and execute the documented command.'

