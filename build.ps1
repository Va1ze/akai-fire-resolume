$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectRoot

$venvPython = Join-Path $projectRoot ".venv-build\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    $pythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($null -eq $pythonLauncher) {
        throw "Python 3.12 is required. Install Python and its Windows launcher, then retry."
    }

    & $pythonLauncher.Source -3.12 -m venv (Join-Path $projectRoot ".venv-build")
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the build environment."
    }
}

& $venvPython -m pip install -r requirements.txt -r requirements-build.txt
if ($LASTEXITCODE -ne 0) {
    throw "Could not install application or build dependencies."
}

& $venvPython -m PyInstaller `
    --clean `
    --noconfirm `
    --onefile `
    --console `
    --name AkaiFire-Resolume `
    main.py
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed to build the executable."
}

Write-Host "Build complete: $projectRoot\dist\AkaiFire-Resolume.exe"
