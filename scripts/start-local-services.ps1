$ErrorActionPreference = 'Stop'

$BaseDir = 'd:\new\flowpilot\local_services'
$RedisDir = Join-Path $BaseDir 'redis'
$RedisExe = Join-Path $RedisDir 'redis-server.exe'
$RedisCli = Join-Path $RedisDir 'redis-cli.exe'
$RedisConf = Join-Path $RedisDir 'redis.conf'

$QdrantDir = Join-Path $BaseDir 'qdrant'
$QdrantExe = Join-Path $QdrantDir 'qdrant.exe'
$QdrantConf = Join-Path $QdrantDir 'config.yaml'

$LogDir = Join-Path $BaseDir 'logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $BaseDir 'data\redis') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $BaseDir 'data\qdrant') | Out-Null

function Test-TcpPort {
    param(
        [string]$HostName,
        [int]$Port,
        [int]$TimeoutMs = 500
    )
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect($HostName, $Port, $null, $null)
        $wait = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if (-not $wait) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

# Start Redis if not already listening on 127.0.0.1:6379
if (Test-TcpPort -HostName '127.0.0.1' -Port 6379) {
    Write-Host '[Redis] Already listening on 127.0.0.1:6379'
} else {
    if (-not (Test-Path $RedisExe)) { throw "Missing $RedisExe" }
    if (-not (Test-Path $RedisConf)) { throw "Missing $RedisConf" }
    Write-Host '[Redis] Starting redis-server.exe on 127.0.0.1:6379...'
    $redisProc = Start-Process -FilePath $RedisExe `
        -ArgumentList @('redis.conf') `
        -WorkingDirectory $RedisDir `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogDir 'redis.out.log') `
        -RedirectStandardError (Join-Path $LogDir 'redis.err.log') `
        -PassThru
    Write-Host "[Redis] Started PID $($redisProc.Id)"
}

# Start Qdrant if not already listening on 127.0.0.1:6333
if (Test-TcpPort -HostName '127.0.0.1' -Port 6333) {
    Write-Host '[Qdrant] Already listening on 127.0.0.1:6333'
} else {
    if (-not (Test-Path $QdrantExe)) { throw "Missing $QdrantExe" }
    if (-not (Test-Path $QdrantConf)) { throw "Missing $QdrantConf" }
    Write-Host '[Qdrant] Starting qdrant.exe on 127.0.0.1:6333...'
    $qdrantProc = Start-Process -FilePath $QdrantExe `
        -ArgumentList @('--config-path', $QdrantConf) `
        -WorkingDirectory $QdrantDir `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogDir 'qdrant.out.log') `
        -RedirectStandardError (Join-Path $LogDir 'qdrant.err.log') `
        -PassThru
    Write-Host "[Qdrant] Started PID $($qdrantProc.Id)"
}

# Wait up to 10 seconds for both services to pass health checks
$deadline = (Get-Date).AddSeconds(10)
$redisOk = $false
$qdrantOk = $false

while ((Get-Date) -lt $deadline) {
    if (-not $redisOk) {
        try {
            $pong = (& $RedisCli -h 127.0.0.1 -p 6379 ping 2>$null | Out-String).Trim()
            if ($pong -eq 'PONG') {
                $redisOk = $true
            }
        } catch {}
    }

    if (-not $qdrantOk) {
        try {
            $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:6333/healthz' -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) {
                $qdrantOk = $true
            }
        } catch {}
    }

    if ($redisOk -and $qdrantOk) {
        break
    }
    Start-Sleep -Milliseconds 500
}

if (-not $redisOk) {
    Write-Error '[Redis] Health check failed after 10s (expected PONG from 127.0.0.1:6379).'
    exit 1
}
if (-not $qdrantOk) {
    Write-Error '[Qdrant] Health check failed after 10s (expected HTTP 200 from http://127.0.0.1:6333/healthz).'
    exit 1
}

Write-Host '[OK] Redis (127.0.0.1:6379 -> PONG) and Qdrant (http://127.0.0.1:6333/healthz -> 200) are healthy.'
exit 0
