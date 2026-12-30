[CmdletBinding()]
param(
    [string]$DeploymentFolder,
    [string]$MLWheelhouse
)

$ErrorActionPreference = 'Stop'

Push-Location -LiteralPath $PSScriptRoot
try {
    if ($DeploymentFolder) {
        $DeploymentFolder = [IO.Path]::GetFullPath($DeploymentFolder)
        if (Test-Path -LiteralPath $DeploymentFolder) {
            throw 'Choose a new deployment folder to preserve existing releases.'
        }
        if (!(Test-Path -LiteralPath 'ML-ASSETS/models/ml/epoch54.pt')) {
            throw 'Build a deployment folder from the Windows source handoff containing ML-ASSETS.'
        }
    }
    if ($MLWheelhouse) {
        $MLWheelhouse = (Resolve-Path -LiteralPath $MLWheelhouse).Path
        if (!(Test-Path -LiteralPath (Join-Path $MLWheelhouse 'classification-cpu') -PathType Container) -or
            !(Get-ChildItem -LiteralPath $MLWheelhouse -Directory -Filter 'detection-*')) {
            throw 'The wheelhouse must contain matching Windows detection and classification wheels.'
        }
    }
    $tools = Join-Path $PSScriptRoot 'build-cache/toolchains'
    $cachedNode = Join-Path $tools 'node-v22.22.0-win-x64/node.exe'
    $node = if (Test-Path -LiteralPath $cachedNode) {
        $cachedNode
    } else {
        (Get-Command node.exe).Source
    }
    $env:Path = "$(Split-Path -Parent $node);$env:Path"

    $cargo = Join-Path $tools 'cargo'
    $rustup = Join-Path $tools 'rustup'
    if ((Test-Path -LiteralPath (Join-Path $cargo 'bin/cargo.exe')) -and
        (Test-Path -LiteralPath (Join-Path $rustup 'toolchains'))) {
        $env:CARGO_HOME = $cargo
        $env:RUSTUP_HOME = $rustup
        $env:Path = "$(Join-Path $cargo 'bin');$env:Path"
    }

    if (!(Get-Command git.exe -ErrorAction SilentlyContinue)) {
        $gitDirectories = @(
            "$env:ProgramFiles/Git/cmd",
            "${env:ProgramFiles(x86)}/Beckhoff/TcXaeShell/Common7/IDE/CommonExtensions/Microsoft/TeamFoundation/Team Explorer/Git/cmd"
        )
        $git = $gitDirectories | Where-Object { Test-Path -LiteralPath (Join-Path $_ 'git.exe') } | Select-Object -First 1
        if (!$git) { throw 'Install Git for Windows or make git.exe available on PATH.' }
        $env:Path = "$git;$env:Path"
    }
    # Trust this checkout for the current build process. No Git settings are saved.
    $gitEntry = [int]$env:GIT_CONFIG_COUNT
    Set-Item -Path "Env:GIT_CONFIG_KEY_$gitEntry" -Value 'safe.directory'
    Set-Item -Path "Env:GIT_CONFIG_VALUE_$gitEntry" -Value ($PSScriptRoot.Replace('\', '/'))
    $env:GIT_CONFIG_COUNT = [string]($gitEntry + 1)

    if (!$env:VCToolsInstallDir) {
        $vswhere = "${env:ProgramFiles(x86)}/Microsoft Visual Studio/Installer/vswhere.exe"
        $vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
        if (!$vs) { throw 'Install Visual Studio 2022 Build Tools with Desktop development with C++.' }
        & (Join-Path $vs 'Common7/Tools/Launch-VsDevShell.ps1') -Arch amd64 -HostArch amd64 -SkipAutomaticLocation
    }

    $python = Join-Path $PSScriptRoot 'build-cache/windows-build-venv/Scripts/python.exe'
    $env:NEXT_TELEMETRY_DISABLED = '1'
    $buildArgs = @('scripts/build_desktop.py', '--target', 'windows', '--node', $node)
    $buildStarted = [DateTime]::UtcNow
    if ((Test-Path -LiteralPath $python) -and
        (Test-Path -LiteralPath 'build-cache/windows-build-venv/Lib/site-packages/PyInstaller') -and
        (Test-Path -LiteralPath 'FRONTEND/NEW/node_modules/next') -and
        (Test-Path -LiteralPath 'DESKTOP/node_modules/@tauri-apps/cli')) {
        & $python @buildArgs --skip-dependencies
    } else {
        $cachedPython = Join-Path $tools 'python312/python.exe'
        if (Test-Path -LiteralPath $cachedPython) {
            & $cachedPython @buildArgs
        } else {
            & py -3.12 @buildArgs
        }
    }
    $buildExit = $LASTEXITCODE
    if ($buildExit -ne 0) { exit $buildExit }
    if ($DeploymentFolder) {
        $target = if ($env:CARGO_TARGET_DIR) { $env:CARGO_TARGET_DIR } else { Join-Path $PSScriptRoot 'DESKTOP/src-tauri/target' }
        $installer = Get-ChildItem -LiteralPath (Join-Path $target 'release/bundle/nsis') -File -Filter '*-setup.exe' |
            Where-Object { $_.LastWriteTimeUtc -ge $buildStarted } |
            Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
        if (!$installer) { throw 'No fresh Windows installer was found after the build.' }
        New-Item -ItemType Directory -Path $DeploymentFolder | Out-Null
        Copy-Item -LiteralPath $installer.FullName -Destination $DeploymentFolder
        foreach ($file in @('Setup-ML-Windows.ps1','WINDOWS_HANDOFF.md','BACKEND/requirements-ml.txt','BACKEND/requirements-classification.txt')) {
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $DeploymentFolder
        }
        Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'ML-ASSETS') -Destination $DeploymentFolder -Recurse
        if ($MLWheelhouse) {
            Copy-Item -LiteralPath $MLWheelhouse -Destination (Join-Path $DeploymentFolder 'ML-Wheels') -Recurse
        }
        Write-Host "Windows deployment folder: $DeploymentFolder"
    }
    exit 0
} finally {
    Pop-Location
}
