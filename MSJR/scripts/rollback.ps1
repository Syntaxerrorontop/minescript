. (Join-Path $PSScriptRoot 'common.ps1')
$config = Get-MsjrConfig
$processes = @(Get-MinecraftClientProcesses)
if ($processes.Count -gt 0) { throw 'Possible Minecraft process detected; close it manually before rollback.' }

$manifests = @(Get-ChildItem -LiteralPath (Join-Path $config.artifact_directory 'deployments') -Filter 'manifest.json' -Recurse -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)
if ($manifests.Count -eq 0) { throw 'No deployment manifest exists; nothing can be rolled back safely.' }
$manifest = Get-Content -LiteralPath $manifests[0].FullName -Raw | ConvertFrom-Json
Assert-CanonicalInstance -Path $manifest.instance
if ([IO.Path]::GetFullPath($manifest.instance).TrimEnd('\') -ne [IO.Path]::GetFullPath($config.canonical_instance).TrimEnd('\')) { throw 'Manifest targets a different instance; refusing rollback.' }
$expectedTarget = Join-Path $config.minescript_directory 'msjr_runtime_diagnostic.py'
if ([IO.Path]::GetFullPath($manifest.target) -ine [IO.Path]::GetFullPath($expectedTarget)) { throw 'Manifest target is not the MSJR diagnostic path; refusing rollback.' }
if (-not (Test-Path -LiteralPath $manifest.target -PathType Leaf)) { throw 'Tracked deployment file is missing; refusing to alter the instance.' }
$currentHash = (Get-FileHash -LiteralPath $manifest.target -Algorithm SHA256).Hash
if ($currentHash -ne $manifest.deployed_sha256) { throw 'Deployed file changed since installation; preserve it and inspect manually.' }
if ($manifest.backup -and (Test-Path -LiteralPath $manifest.backup -PathType Leaf)) {
    Copy-Item -LiteralPath $manifest.backup -Destination $manifest.target -Force
    Write-MsjrState -State PASS -Name 'Rollback' -Detail "Restored prior file at $($manifest.target)"
} else {
    Remove-Item -LiteralPath $manifest.target -Force
    Write-MsjrState -State PASS -Name 'Rollback' -Detail "Removed MSJR-owned file $($manifest.target)"
}

