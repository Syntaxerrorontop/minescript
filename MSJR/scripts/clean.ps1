. (Join-Path $PSScriptRoot 'common.ps1')
$null = Get-MsjrConfig
$safeRoots = @('build','dist','.pytest_cache','.mypy_cache','.ruff_cache','__pycache__') | ForEach-Object { Join-Path $script:MsjrRoot $_ }
foreach ($path in $safeRoots) {
    if (Test-Path -LiteralPath $path) {
        $resolved = (Resolve-Path -LiteralPath $path).Path
        $workspacePrefix = $script:MsjrRoot.TrimEnd('\') + [IO.Path]::DirectorySeparatorChar
        if (-not $resolved.StartsWith($workspacePrefix, [StringComparison]::OrdinalIgnoreCase)) { throw "Refusing to clean outside workspace: $resolved" }
        Remove-Item -LiteralPath $resolved -Recurse -Force
        Write-Output "Removed workspace build/cache path: $resolved"
    }
}
Write-Output 'Kept toolchain, virtual environment, upstream checkouts, deployment backups, and Minecraft files.'

