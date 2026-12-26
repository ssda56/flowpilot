$ErrorActionPreference = 'Stop'

$BaseDir = 'd:\new\flowpilot\local_services'
$RedisCli = Join-Path $BaseDir 'redis\redis-cli.exe'

$targets = Get-CimInstance Win32_Process | Where-Object {
    ($_.Name -in @('redis-server.exe', 'qdrant.exe')) -and
    ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($BaseDir, [System.StringComparison]::OrdinalIgnoreCase))
}

if (-not $targets) {
    Write-Host '[Info] No FlowPilot local Redis or Qdrant processes are running.'
    exit 0
}

# Attempt graceful shutdown for FlowPilot Redis first
$redisProcs = @($targets | Where-Object { $_.Name -eq 'redis-server.exe' })
if ($redisProcs.Count -gt 0 -and (Test-Path $RedisCli)) {
    try {
        & $RedisCli -h 127.0.0.1 -p 6379 shutdown nosave 2>$null | Out-Null
        Start-Sleep -Milliseconds 500
    } catch {}
}

foreach ($proc in $targets) {
    $stillRunning = Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue
    if ($stillRunning) {
        Write-Host "[Stop] Stopping $($proc.Name) (PID $($proc.ProcessId))..."
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    } else {
        Write-Host "[Stop] $($proc.Name) (PID $($proc.ProcessId)) already exited gracefully."
    }
}

Write-Host '[OK] FlowPilot local services stopped.'
exit 0
