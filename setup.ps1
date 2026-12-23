param([string]$PythonExecutable = 'python')
$ErrorActionPreference = 'Stop'
$taskEnv = Join-Path $PSScriptRoot '.venv'
$taskTemp = Join-Path $PSScriptRoot '.local\tmp'
$taskCache = Join-Path $PSScriptRoot '.local\cache\pip'
if ([System.IO.Path]::GetPathRoot($PSScriptRoot) -eq 'C:\') { throw 'Place this package on a work drive before setup.' }
New-Item -ItemType Directory -Path $taskTemp, $taskCache -Force | Out-Null
$taskPrevious = @{}
foreach ($taskVariable in @('TEMP','TMP','TMPDIR','PIP_CACHE_DIR','PYTHONDONTWRITEBYTECODE','PYTHONUTF8')) {
    $taskPrevious[$taskVariable] = [Environment]::GetEnvironmentVariable($taskVariable, 'Process')
}
try {
    $env:TEMP = $taskTemp
    $env:TMP = $taskTemp
    $env:TMPDIR = $taskTemp
    $env:PIP_CACHE_DIR = $taskCache
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTHONUTF8 = '1'
    if (-not (Test-Path -LiteralPath (Join-Path $taskEnv 'Scripts\python.exe'))) {
        & $PythonExecutable -m venv $taskEnv
        if ($LASTEXITCODE -ne 0) { throw 'Creating the Python environment failed.' }
    }
    & (Join-Path $taskEnv 'Scripts\python.exe') -m pip install --cache-dir $taskCache -r (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Installing MCP dependencies failed.' }
    Write-Output 'Environment ready. Run bootstrap.py configure for this machine; see DEPLOYMENT.md.'
}
finally {
    foreach ($taskVariable in $taskPrevious.Keys) {
        [Environment]::SetEnvironmentVariable($taskVariable, $taskPrevious[$taskVariable], 'Process')
    }
}
