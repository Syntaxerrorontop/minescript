. (Join-Path $PSScriptRoot 'common.ps1')

$checks = [Collections.Generic.List[object]]::new()
function Add-Check([string]$State, [string]$Name, [string]$Detail) {
    $checks.Add([pscustomobject]@{ State = $State; Name = $Name; Detail = $Detail })
    Write-MsjrState -State $State -Name $Name -Detail $Detail
}

try { $config = Get-MsjrConfig; Add-Check PASS 'Local config' 'JSON valid; workspace and configured instance paths match.' }
catch { Add-Check FAIL 'Local config' $_.Exception.Message; exit 1 }

$root = Split-Path -Parent $script:MsjrRoot
$gitRoot = (& git -C $script:MsjrRoot rev-parse --show-toplevel 2>$null | Out-String).Trim()
if ($gitRoot -and [IO.Path]::GetFullPath($gitRoot).TrimEnd('\') -eq [IO.Path]::GetFullPath($root).TrimEnd('\')) {
    Add-Check PASS 'Central Git repository' $gitRoot
} else { Add-Check FAIL 'Central Git repository' 'Expected the MineScript parent directory as the sole repository root.' }
if (Test-Path -LiteralPath (Join-Path $script:MsjrRoot '.git')) { Add-Check FAIL 'Nested Git metadata' 'MSJR must not contain a nested .git directory.' }
else { Add-Check PASS 'Nested Git metadata' 'None found.' }

try {
    $meta = Get-InstanceMetadata $config
    $expectedName = Split-Path -Leaf ([IO.Path]::GetFullPath($config.canonical_instance).TrimEnd('\'))
    if ($meta.name -eq $expectedName -and [IO.Path]::GetFullPath($meta.installPath).TrimEnd('\') -eq [IO.Path]::GetFullPath($config.canonical_instance).TrimEnd('\')) {
        Add-Check PASS 'CurseForge instance' "Profile $($meta.name); game $($meta.gameVersion)."
    } else { Add-Check FAIL 'CurseForge instance' "Instance metadata does not match the configured $expectedName profile." }
} catch { Add-Check FAIL 'CurseForge instance' $_.Exception.Message }

$modsDir = $config.mods_directory
$msJar = Get-ChildItem -LiteralPath $modsDir -Filter 'minescript-fabric-*.jar' -ErrorAction SilentlyContinue | Select-Object -First 1
if ($msJar) {
    try {
        $info = Get-FabricJarMetadata $msJar.FullName
        if ($info.Manifest.id -eq 'minescript' -and $info.Manifest.version -eq $config.environment.minescript_version -and $info.VersionText -eq $config.environment.minescript_version) {
            Add-Check PASS 'MineScript' "$($msJar.Name); version $($info.VersionText)."
        } else { Add-Check FAIL 'MineScript' "Expected $($config.environment.minescript_version); found $($info.Manifest.version) / $($info.VersionText)." }
    } catch { Add-Check FAIL 'MineScript' $_.Exception.Message }
} else { Add-Check FAIL 'MineScript' 'No canonical MineScript Fabric jar found.' }

$python = $config.python_executable
if (Test-Path -LiteralPath $python -PathType Leaf) {
    $pythonInfo = (& $python -c 'import platform,sys; print(platform.python_implementation(), platform.architecture()[0], sys.version_info[:3])' 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -eq 0 -and $pythonInfo -match 'CPython 64bit \(3, 15, 3\)') { Add-Check PASS 'Project Python' $pythonInfo }
    else { Add-Check FAIL 'Project Python' "Expected 64-bit CPython 3.15.3; got $pythonInfo" }
    $bin = Split-Path -Parent $python
    foreach ($tool in @('ruff','pytest','mypy')) {
        $exe = Join-Path $bin "$tool.exe"
        if (Test-Path -LiteralPath $exe -PathType Leaf) { Add-Check PASS $tool ((& $exe --version 2>&1 | Out-String).Trim()) }
        else { Add-Check FAIL $tool "Not installed in the project environment: $exe" }
    }
} else { Add-Check FAIL 'Project Python' "Missing: $python" }

$javac = $config.javac_executable
if (Test-Path -LiteralPath $javac -PathType Leaf) {
    $version = (& $javac -version 2>&1 | Out-String).Trim()
    if ($version -match 'javac 25\.') { Add-Check PASS 'Development JDK' $version }
    else { Add-Check FAIL 'Development JDK' "Expected Java 25; found $version" }
} else { Add-Check FAIL 'Development JDK' "Missing: $javac" }

$mineConfig = Get-Content -LiteralPath $config.minescript_config -Raw -ErrorAction SilentlyContinue
$expectedPython = [regex]::Escape([IO.Path]::GetFullPath($python))
if ($mineConfig -and $mineConfig -match ('(?m)^python="' + $expectedPython + '"\s*$')) { Add-Check PASS 'MineScript Python setting' 'Points at this project virtual environment.' }
else { Add-Check FAIL 'MineScript Python setting' "Expected python=$python in $($config.minescript_config)" }

$minecraftJava = $config.minecraft_java_candidate
if (Test-Path -LiteralPath $minecraftJava -PathType Leaf) {
    $runtimeVersion = (& $minecraftJava -version 2>&1 | Select-Object -First 1).ToString()
    Add-Check PASS 'Minecraft Java candidate' $runtimeVersion
} else { Add-Check 'NOT VERIFIED' 'Minecraft Java candidate' "Not present: $minecraftJava" }

$failures = @($checks | Where-Object State -eq 'FAIL').Count
$warnings = @($checks | Where-Object State -in @('WARNING','NOT VERIFIED','REQUIRES MANUAL TEST')).Count
Write-Output "`nDoctor summary: $($checks.Count - $failures - $warnings) PASS, $warnings WARNING/NOT VERIFIED/MANUAL, $failures FAIL."
if ($failures -gt 0) { exit 1 }
