param(
    [ValidateRange(1,50000)][int]$TailLines = 1500,
    [string]$Pattern = 'MineScript|MSJR|ERROR|WARN|Exception|Caused by|compil|class.?load',
    [switch]$Crash,
    [switch]$Raw
)
. (Join-Path $PSScriptRoot 'common.ps1')
$config = Get-MsjrConfig
$log = Join-Path $config.logs_directory 'latest.log'
if ($Crash) {
    $report = Get-ChildItem -LiteralPath $config.crash_reports_directory -Filter '*.txt' -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if (-not $report) { throw "No crash report is present in $($config.crash_reports_directory)" }
    $log = $report.FullName
}
if (-not (Test-Path -LiteralPath $log -PathType Leaf)) { throw "Minecraft log/report not present yet: $log" }
if ($Raw) {
    Write-Output "Raw complete file: $log"
    Get-Content -LiteralPath $log -Raw
} else {
    Get-Content -LiteralPath $log -Tail $TailLines | Select-String -Pattern $Pattern -Context 1,3
}

