. (Join-Path $PSScriptRoot 'common.ps1')
$config = Get-MsjrConfig
$meta = Get-InstanceMetadata $config
$expectedName = Split-Path -Leaf ([IO.Path]::GetFullPath($config.canonical_instance).TrimEnd('\'))
if ($meta.name -ne $expectedName -or [IO.Path]::GetFullPath($meta.installPath).TrimEnd('\') -ne [IO.Path]::GetFullPath($config.canonical_instance).TrimEnd('\')) {
    throw "CurseForge metadata does not identify the configured $expectedName instance; refusing to launch."
}
$processes = @(Get-MinecraftClientProcesses)
if ($processes.Count -gt 0) {
    Write-MsjrState -State WARNING -Name 'Minecraft' -Detail "Possible client process already running (PID $($processes.ProcessId -join ', ')); no launcher started."
    exit 0
}
if (-not (Test-Path -LiteralPath $config.curseforge_app -PathType Leaf)) { throw "CurseForge app not found: $($config.curseforge_app)" }
Start-Process -FilePath $config.curseforge_app
Write-MsjrState -State PASS -Name 'CurseForge launcher' -Detail 'Application opened.'
Write-MsjrState -State 'REQUIRES MANUAL TEST' -Name 'Profile selection' -Detail "CurseForge provides no verified instance-specific command here. Select $expectedName manually; the script never selects another profile."
Write-Output 'Launcher opened does not mean Minecraft started or is ready. This script does not use UI input or enter a world.'

