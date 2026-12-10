param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$NoBrowser
)

Set-Location -Path $PSScriptRoot
Write-Host "Starting SkiAgent Workbench V4.0 on http://${BindHost}:${Port} ..." -ForegroundColor Cyan

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($u)
        Start-Sleep -Seconds 2
        Start-Process $u
    } -ArgumentList "http://localhost:${Port}" | Out-Null
}

python -m uvicorn backend.main:app --host $BindHost --port $Port
