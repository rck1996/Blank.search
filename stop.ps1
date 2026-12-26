# Stops the blank. search app and the WSL SearXNG instance.
$ErrorActionPreference = 'SilentlyContinue'

Get-NetTCPConnection -State Listen -LocalPort 8000 |
    ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }

wsl -u root bash -c "pkill -f '[s]earxng-run' || true"

Write-Host 'blank. search and SearXNG stopped.'
