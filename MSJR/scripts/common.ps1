Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$script:MsjrRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$script:MsjrConfigPath = Join-Path $script:MsjrRoot 'config\local.json'

function Get-MsjrConfig {
    if (-not (Test-Path -LiteralPath $script:MsjrConfigPath -PathType Leaf)) {
        throw "Machine-local config missing: $script:MsjrConfigPath. Copy config/config.template.json to config/local.json and fill its paths."
    }
    $config = Get-Content -LiteralPath $script:MsjrConfigPath -Raw | ConvertFrom-Json
    foreach ($property in $config.PSObject.Properties) {
        if ($property.Value -is [string]) {
            $property.Value = [Environment]::ExpandEnvironmentVariables($property.Value)
        }
    }
    if (-not $config.canonical_instance -or -not $config.workspace) {
        throw 'Machine-local config is missing required paths.'
    }
    Assert-CanonicalInstance -Path $config.canonical_instance
    if ([IO.Path]::GetFullPath($config.workspace).TrimEnd('\') -ne $script:MsjrRoot.TrimEnd('\')) {
        throw "Configured workspace does not match this checkout: $($config.workspace)"
    }
    $expectedPaths = @{
        mods_directory = Join-Path $config.canonical_instance 'mods'
        minescript_directory = Join-Path $config.canonical_instance 'minescript'
        minescript_library_directory = Join-Path $config.canonical_instance 'minescript\system\lib'
        minescript_config = Join-Path $config.canonical_instance 'minescript\config.txt'
        logs_directory = Join-Path $config.canonical_instance 'logs'
        crash_reports_directory = Join-Path $config.canonical_instance 'crash-reports'
        artifact_directory = Join-Path $script:MsjrRoot 'artifacts'
        javac_executable = Join-Path $config.development_jdk 'bin\javac.exe'
    }
    foreach ($key in $expectedPaths.Keys) {
        if ([IO.Path]::GetFullPath([string]$config.$key).TrimEnd('\') -ine [IO.Path]::GetFullPath($expectedPaths[$key]).TrimEnd('\')) {
            throw "Configured $key does not match its canonical derived path."
        }
    }
    return $config
}

function Assert-CanonicalInstance {
    param([Parameter(Mandatory)][string]$Path)
    $actual = [IO.Path]::GetFullPath($Path).TrimEnd('\')
    if (-not (Test-Path -LiteralPath $actual -PathType Container)) {
        throw "Configured canonical_instance directory does not exist: '$actual'."
    }
}

function Get-InstanceMetadata {
    param([Parameter(Mandatory)]$Config)
    $path = Join-Path $Config.canonical_instance 'minecraftinstance.json'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Instance metadata missing: $path" }
    return (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json)
}

function Get-FabricJarMetadata {
    param([Parameter(Mandatory)][string]$Path)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $manifestEntry = $archive.GetEntry('fabric.mod.json')
        if (-not $manifestEntry) { throw "fabric.mod.json missing from $Path" }
        $reader = [IO.StreamReader]::new($manifestEntry.Open())
        try { $manifest = $reader.ReadToEnd() | ConvertFrom-Json }
        finally { $reader.Dispose() }
        $versionEntry = $archive.GetEntry('version.txt')
        $versionText = $null
        if ($versionEntry) {
            $versionReader = [IO.StreamReader]::new($versionEntry.Open())
            try { $versionText = $versionReader.ReadToEnd().Trim() }
            finally { $versionReader.Dispose() }
        }
        return [pscustomobject]@{ Manifest = $manifest; VersionText = $versionText }
    } finally { $archive.Dispose() }
}

function Get-MinecraftClientProcesses {
    # Do not expose command lines: they can contain sensitive launcher arguments.
    return @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -in @('javaw.exe', 'Minecraft.exe') } |
        Select-Object Name, ProcessId)
}

function Write-MsjrState {
    param(
        [Parameter(Mandatory)][ValidateSet('PASS','WARNING','FAIL','NOT VERIFIED','REQUIRES MANUAL TEST')][string]$State,
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][string]$Detail
    )
    Write-Output ('{0,-22} {1}: {2}' -f $State, $Name, $Detail)
}

