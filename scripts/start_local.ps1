param(
    [ValidateRange(1, 65535)][int]$Port = 8765,
    [string]$Database = '.tracerca/tracerca.db'
)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) {
    throw 'Run uv sync --frozen --extra dev in the project directory first.'
}
$healthUrl = "http://127.0.0.1:$Port/api/health"
try {
    $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 1
    if ($health.status -eq 'ok' -and $null -ne $health.advisor_enabled) {
        Write-Output "TraceRCA is already running: http://127.0.0.1:$Port"
        return
    }
} catch { }
$runtimePath = Join-Path $projectRoot '.local'
New-Item -ItemType Directory -Path $runtimePath -Force | Out-Null
$arguments = @('-X', 'utf8', '-B', '-m', 'tracerca.cli', 'serve', '--host', '127.0.0.1', '--port', "$Port", '--db', "`"$Database`"")
$child = Start-Process -FilePath $pythonPath -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $runtimePath 'server.stdout.log') -RedirectStandardError (Join-Path $runtimePath 'server.stderr.log')
$child.Id | Set-Content -LiteralPath (Join-Path $runtimePath 'server.pid') -Encoding utf8
for ($attempt = 0; $attempt -lt 20; $attempt++) {
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 1
        if ($health.status -eq 'ok') {
            Write-Output "TraceRCA started: http://127.0.0.1:$Port (PID $($child.Id))"
            return
        }
    } catch { }
    if ($child.HasExited) { break }
    Start-Sleep -Milliseconds 250
}
throw 'Server did not become healthy; inspect .local/server.stderr.log.'
