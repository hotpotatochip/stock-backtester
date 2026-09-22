param([switch]$Refresh, [switch]$NoOpen)
$ErrorActionPreference = 'Stop'
# Stage Python output outside Documents for Windows installations that block
# Python writes there. PowerShell copies the completed artifacts back.
$taskWork = Join-Path $env:TEMP 'momentum_backtest_work'
$taskPackages = Join-Path $taskWork 'packages'
New-Item -ItemType Directory -Force -Path $taskWork | Out-Null
$priorPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = $taskPackages
    python -c 'import numpy, pandas, requests, yfinance, plotly' 2>$null
    if ($LASTEXITCODE -ne 0) {
        python -m pip install --target $taskPackages -r (Join-Path $PSScriptRoot 'requirements.txt')
        if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    }
    $taskData = Join-Path $taskWork 'data'
    $savedData = Join-Path $PSScriptRoot 'data'
    if (Test-Path -LiteralPath (Join-Path $savedData 'manifest.json')) {
        New-Item -ItemType Directory -Force -Path $taskData | Out-Null
        Copy-Item -Path (Join-Path $savedData '*') -Destination $taskData -Recurse -Force
    }
    if ($Refresh -or -not (Test-Path -LiteralPath (Join-Path $taskData 'manifest.json'))) {
        $downloadArgs = @((Join-Path $PSScriptRoot 'download_data.py'), '--data-dir', $taskData)
        if ($Refresh) { $downloadArgs += '--refresh' }
        python @downloadArgs
        if ($LASTEXITCODE -ne 0) { throw 'Data download failed.' }
    }
    $taskReports = Join-Path $taskWork 'reports'
    python (Join-Path $PSScriptRoot 'backtest.py') --data-dir $taskData --output-dir $taskReports --allow-incomplete
    if ($LASTEXITCODE -ne 0) { throw 'Backtest failed; see the error above.' }
    foreach ($folder in @('data', 'reports')) {
        $destination = Join-Path $PSScriptRoot $folder
        New-Item -ItemType Directory -Force -Path $destination | Out-Null
        Copy-Item -Path (Join-Path (Join-Path $taskWork $folder) '*') -Destination $destination -Recurse -Force
    }
    $reportPath = Join-Path $PSScriptRoot 'reports/report.html'
    Write-Host "Saved report: $reportPath"
    if (-not $NoOpen) { Start-Process $reportPath }
} finally {
    $env:PYTHONPATH = $priorPythonPath
}
