param([switch]$NoBrowser, [switch]$RestartApi)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$vitePath = Join-Path $projectRoot 'apps\web\node_modules\vite\bin\vite.js'
$logDirectory = Join-Path $projectRoot 'runtime'
$apiUrl = 'http://127.0.0.1:8000'
$webUrl = 'http://paperdex.localhost:5173'
$webProbeUrl = 'http://127.0.0.1:5173'

function Get-LocalResponse([string]$Url) {
    try { return Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 } catch { return $null }
}

if (!(Test-Path -LiteralPath $pythonPath) -or !(Test-Path -LiteralPath $vitePath)) {
    throw 'Paperdex dependencies are missing. Run Install-Paperdex.cmd first.'
}
$nodePath = (Get-Command node.exe -ErrorAction Stop).Source
New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
$api = Get-LocalResponse "$apiUrl/openapi.json"
if ($api -and ($api.Content | ConvertFrom-Json).info.title -ne 'Paperdex Research Workspace API') {
    throw 'Port 8000 is used by another application. Close it before starting Paperdex.'
}
if ($api -and $RestartApi) {
    $listener = @(Get-NetTCPConnection -State Listen -LocalAddress '127.0.0.1' -LocalPort 8000)
    $apiProcesses = @($listener | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($apiProcesses.Count -ne 1) { throw 'Could not identify the running Paperdex API.' }
    $apiProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$($apiProcesses[0])"
    if (!$apiProcess.CommandLine -or
        $apiProcess.CommandLine.IndexOf($pythonPath, [StringComparison]::OrdinalIgnoreCase) -lt 0 -or
        $apiProcess.CommandLine -notlike '*uvicorn apps.api.app:app*--port 8000*') {
        throw 'The API was started outside the Paperdex launcher. Restart it in the terminal that launched it.'
    }
    Stop-Process -Id $apiProcess.ProcessId
    $attempt = 0
    while ((Get-Process -Id $apiProcess.ProcessId -ErrorAction SilentlyContinue) -and $attempt -lt 30) {
        Start-Sleep -Milliseconds 200
        $attempt++
    }
    if (Get-Process -Id $apiProcess.ProcessId -ErrorAction SilentlyContinue) {
        throw 'The Paperdex API did not stop.'
    }
    $api = $null
}
if (!$api) {
    Start-Process -FilePath $pythonPath -ArgumentList @('-m', 'uvicorn', 'apps.api.app:app', '--host', '127.0.0.1', '--port', '8000') -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDirectory 'paperdex-api.log') -RedirectStandardError (Join-Path $logDirectory 'paperdex-api.err.log') | Out-Null
}
$web = Get-LocalResponse $webProbeUrl
if ($web) {
    if ($web.Content -notmatch '<title>Paperdex</title>') { throw 'Port 5173 is used by another application.' }
} else {
    Start-Process -FilePath $nodePath -ArgumentList @(('"' + $vitePath + '"'), '--host', '127.0.0.1', '--port', '5173', '--strictPort') -WorkingDirectory (Join-Path $projectRoot 'apps\web') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $logDirectory 'paperdex-web.log') -RedirectStandardError (Join-Path $logDirectory 'paperdex-web.err.log') | Out-Null
}
for ($attempt = 0; $attempt -lt 30; $attempt++) {
    $health = Get-LocalResponse "$apiUrl/health"
    $page = Get-LocalResponse $webProbeUrl
    if ($health -and $page -and $page.Content -match '<title>Paperdex</title>') {
        Write-Output "Paperdex is ready: $webUrl"
        if (!$NoBrowser) { Start-Process $webUrl }
        exit 0
    }
    Start-Sleep -Milliseconds 500
}
throw "Paperdex did not become ready. Check the logs in $logDirectory."
