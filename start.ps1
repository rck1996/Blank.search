# Starts SearXNG (in WSL) and the blank. search FastAPI app (Windows), then opens the browser.
# Usage: .\start.ps1 [-NoBrowser]
param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logs = Join-Path $env:TEMP 'blank-search'
New-Item -ItemType Directory -Force -Path $logs | Out-Null

function Test-Url([string]$url) {
    try {
        $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3
        return $r.StatusCode -eq 200
    } catch {
        return $false
    }
}

if (-not (Test-Url 'http://127.0.0.1:8080/healthz')) {
    Write-Host 'Starting SearXNG (WSL)...'
    wsl -u root bash /usr/local/bin/blank-searxng-start.sh
    if ($LASTEXITCODE -ne 0) { throw 'Could not start SearXNG in WSL.' }
}

if (-not (Test-Url 'http://127.0.0.1:8000/')) {
    Write-Host 'Starting blank. search on http://127.0.0.1:8000 ...'
    $python = Join-Path $root '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) {
        throw "Virtual environment not found: $python (run: python -m venv .venv; .\.venv\Scripts\pip install -r requirements.txt)"
    }
    Start-Process -FilePath $python `
        -ArgumentList '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '8000' `
        -WorkingDirectory $root -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $logs 'uvicorn.log') `
        -RedirectStandardError (Join-Path $logs 'uvicorn.err.log') | Out-Null
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-Url 'http://127.0.0.1:8000/') { break }
    }
    if (-not (Test-Url 'http://127.0.0.1:8000/')) {
        throw "uvicorn did not respond. Check $logs\uvicorn.err.log"
    }
}

Write-Host 'blank. search ready at http://127.0.0.1:8000 (SearXNG on 127.0.0.1:8080)'
if (-not $NoBrowser) { Start-Process 'http://127.0.0.1:8000' }
