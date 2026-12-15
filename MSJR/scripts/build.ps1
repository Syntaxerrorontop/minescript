Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
$config = Get-MsjrConfig

$javac = [IO.Path]::GetFullPath($config.javac_executable)
$jdkBin = Split-Path -Parent $javac
$jarTool = Join-Path $jdkBin 'jar.exe'
$java = Join-Path $jdkBin 'java.exe'
foreach ($tool in @($javac, $jarTool, $java)) {
    if (-not (Test-Path -LiteralPath $tool -PathType Leaf)) { throw "JDK tool missing: $tool" }
}
$javaVersion = (& $javac -version 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $javaVersion -notmatch 'javac 25\.') { throw "Expected Java 25 javac, found: $javaVersion" }

$sourceRoot = Join-Path $script:MsjrRoot 'java\src\main\java'
$testRoot = Join-Path $script:MsjrRoot 'java\src\test\java'
$buildRoot = Join-Path $script:MsjrRoot 'build\java'
$classes = Join-Path $buildRoot 'classes'
$testClasses = Join-Path $buildRoot 'test-classes'
$jarPath = Join-Path $script:MsjrRoot 'dist\msjr-runtime.jar'
$resolvedBuildRoot = [IO.Path]::GetFullPath($buildRoot)
$resolvedMsjrRoot = [IO.Path]::GetFullPath($script:MsjrRoot).TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
if (-not $resolvedBuildRoot.StartsWith($resolvedMsjrRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to clean build output outside MSJR: $resolvedBuildRoot"
}
if (Test-Path -LiteralPath $resolvedBuildRoot) {
    Remove-Item -LiteralPath $resolvedBuildRoot -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $classes,$testClasses,(Split-Path -Parent $jarPath) | Out-Null

$sources = @(Get-ChildItem -LiteralPath $sourceRoot -Filter '*.java' -Recurse -File | ForEach-Object FullName)
if ($sources.Count -eq 0) { throw "No Java runtime sources found under $sourceRoot" }
$compileArgs = @('--release','25','-proc:none','-Xlint:all','-d',$classes) + $sources
& $javac @compileArgs
if ($LASTEXITCODE -ne 0) { throw "Runtime compilation failed with exit code $LASTEXITCODE" }

$testSources = @(Get-ChildItem -LiteralPath $testRoot -Filter '*.java' -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object FullName)
if ($testSources.Count -gt 0) {
    $testArgs = @('--release','25','-proc:none','-Xlint:all','-classpath',$classes,'-d',$testClasses) + $testSources
    & $javac @testArgs
    if ($LASTEXITCODE -ne 0) { throw "Runtime test compilation failed with exit code $LASTEXITCODE" }
    & $java '-ea' '-classpath' "$classes;$testClasses" msjr.core.ModuleRuntimeTest
    if ($LASTEXITCODE -ne 0) { throw "Runtime tests failed with exit code $LASTEXITCODE" }
    & $java '-ea' '-classpath' "$classes;$testClasses" msjr.core.ModuleRuntimeStressTest
    if ($LASTEXITCODE -ne 0) { throw "Runtime stress tests failed with exit code $LASTEXITCODE" }
    & $java '-ea' '-classpath' "$classes;$testClasses" msjr.core.PreloadRuntimeTest
    if ($LASTEXITCODE -ne 0) { throw "Preload runtime tests failed with exit code $LASTEXITCODE" }
    & $java '-ea' '-classpath' "$classes;$testClasses" msjr.client.Minecraft264ClientServiceTest
    if ($LASTEXITCODE -ne 0) { throw "Client service tests failed with exit code $LASTEXITCODE" }
}

$versionFile = Join-Path $script:MsjrRoot 'VERSION'
$productVersion = if (Test-Path -LiteralPath $versionFile -PathType Leaf) { (Get-Content -LiteralPath $versionFile -Raw).Trim() } else { '0.1.0-alpha' }
$manifestPath = Join-Path $buildRoot 'MANIFEST.MF'
$manifestLines = @(
    'Manifest-Version: 1.0'
    'Implementation-Title: MSJR - MineScript Java Runtime'
    "Implementation-Version: $productVersion"
    'Implementation-Vendor: Syntax Studios'
    'Implementation-URL: https://syntax-studios.org'
    'MSJR-Branding: Made by Syntax Studios - Designing the future.'
    'MSJR-Repository: https://github.com/Syntaxerrorontop/minescript'
)
Set-Content -LiteralPath $manifestPath -Value $manifestLines -Encoding ascii

if (Test-Path -LiteralPath $jarPath) { Remove-Item -LiteralPath $jarPath -Force }
& $jarTool '--create' '--file' $jarPath '--manifest' $manifestPath '-C' $classes '.'
if ($LASTEXITCODE -ne 0) { throw "Runtime jar creation failed with exit code $LASTEXITCODE" }
Write-MsjrState -State PASS -Name 'Runtime build' -Detail "$jarPath ($productVersion)"
