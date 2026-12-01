$ErrorActionPreference = 'Stop'

Push-Location -LiteralPath $PSScriptRoot
try {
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
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
