# Windows PowerShell 5.1 compatible. Run this copy from the export root.
# This script changes environment variables only in this PowerShell process.
[CmdletBinding()]
param(
    [string]$HalconRoot = $(if ($env:HALCON_ROOT) { $env:HALCON_ROOT } else { $env:HALCONROOT }),

    [string]$LicenseFile = $env:HALCON_LICENSE_FILE,

    [string]$PythonExe = 'python.exe',
    [string]$NodeExe = 'node.exe',
    [string]$SampleDir = '',
    [switch]$LatestExport,
    [switch]$SkipDependencies,
    [switch]$SkipFrontend
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$savedEnvironment = @{}

function Resolve-Application {
    param([string]$Name)
    if (Test-Path -LiteralPath $Name -PathType Leaf) {
        return (Resolve-Path -LiteralPath $Name).ProviderPath
    }
    $command = Get-Command -Name $Name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -eq $command) {
        throw "Cannot find '$Name'. Install it or supply its full executable path."
    }
    return $command.Source
}

function Invoke-Native {
    param([string]$Executable, [string[]]$Arguments, [string]$WorkingDirectory)
    Push-Location -LiteralPath $WorkingDirectory
    try {
        & $Executable @Arguments
        if ($LASTEXITCODE -ne 0) {
            throw "Command failed with exit code ${LASTEXITCODE}: $Executable"
        }
    }
    finally {
        Pop-Location
    }
}

function Save-ProcessEnvironment {
    param([string]$Name)
    if (-not $script:savedEnvironment.ContainsKey($Name)) {
        $script:savedEnvironment[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
    }
}

try {
    if ($env:OS -ne 'Windows_NT') {
        throw 'Build-Windows.ps1 must run on Windows. Linux cannot produce this Windows EXE or HALCON DLL.'
    }
    $exportRoot = $PSScriptRoot
    if (-not (Test-Path -LiteralPath (Join-Path $exportRoot 'BACKEND\build_portable.py'))) {
        # Also allow running the original checked-in copy under BACKEND/packaging/windows.
        $exportRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..\..'))
    }
    $backend = Join-Path $exportRoot 'BACKEND'
    $frontend = Join-Path $exportRoot 'FRONTEND\NEW'
    $nativeSource = Join-Path $exportRoot 'HALCON-EXPORT'
    $algorithm = Join-Path $nativeSource 'DSM BV 4Cam'
    $release = Join-Path $exportRoot 'RELEASE'
    $data = Join-Path $release 'data'
    foreach ($required in @(
        (Join-Path $backend 'build_portable.py'),
        (Join-Path $backend 'requirements-build.txt'),
        (Join-Path $frontend 'package-lock.json'),
        (Join-Path $nativeSource 'CMakeLists.txt'),
        (Join-Path $algorithm 'DSM_BV.hdev'),
        (Join-Path $algorithm 'DSM_BV.hdpl')
    )) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
            throw "Incomplete export. Required file is missing: $required"
        }
    }
    foreach ($envFile in @((Join-Path $data '.env'), (Join-Path $data 'config.env'))) {
        if (Test-Path -LiteralPath $envFile) {
            throw "This builder manages RELEASE\data\config.json, but '$envFile' overrides JSON settings. Back it up, migrate its settings into config.json, and move the env file outside data before rebuilding. No file was removed."
        }
    }

    if ([string]::IsNullOrWhiteSpace($HalconRoot)) {
        throw 'HALCONROOT (or HALCON_ROOT) is not set. Use the HALCON installation environment on this PC, or pass -HalconRoot for this build only.'
    }
    $halcon = (Resolve-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($HalconRoot))).ProviderPath
    $license = ''
    if (-not [string]::IsNullOrWhiteSpace($LicenseFile)) {
        $license = (Resolve-Path -LiteralPath ([Environment]::ExpandEnvironmentVariables($LicenseFile))).ProviderPath
        if (-not (Test-Path -LiteralPath $license -PathType Leaf)) {
            throw "LicenseFile must be a real license file: $license"
        }
    }
    foreach ($required in @(
        (Join-Path $halcon 'include\halconcpp\HalconCpp.h'),
        (Join-Path $halcon 'include\hdevengine\HDevEngineCpp.h'),
        (Join-Path $halcon 'lib\x64-win64\halconcpp.lib'),
        (Join-Path $halcon 'lib\x64-win64\hdevenginecpp.lib')
    )) {
        if (-not (Test-Path -LiteralPath $required -PathType Leaf)) {
            throw "HALCON x64 development installation is incomplete: $required"
        }
    }

    $python = Resolve-Application $PythonExe
    # Single-quoted Python literals avoid the legacy native-argument quote
    # removal in Windows PowerShell 5.1; paths remain separate arguments.
    $pythonQuery = @'
import json, struct, sys
print(json.dumps({'version': list(sys.version_info[:3]), 'bits': struct.calcsize('P') * 8, 'platform': sys.platform}))
'@
    $pythonInfoJson = & $python '-c' $pythonQuery
    if ($LASTEXITCODE -ne 0) { throw 'Could not query the selected Python interpreter.' }
    $pythonInfo = ($pythonInfoJson -join "`n") | ConvertFrom-Json
    if ($pythonInfo.platform -ne 'win32' -or $pythonInfo.bits -ne 64 -or
        [int]($pythonInfo.version[0]) -ne 3 -or [int]($pythonInfo.version[1]) -notin @(12, 13)) {
        throw "Use Windows Python 3.12 or 3.13 (64-bit), matching the pinned build dependencies. Selected '$python': $($pythonInfo.version -join '.'), $($pythonInfo.platform), $($pythonInfo.bits)-bit. Pass -PythonExe with the full python.exe path if needed."
    }

    $node = Resolve-Application $NodeExe
    $nodeInfoJson = & $node '-p' 'JSON.stringify({version:process.versions.node,platform:process.platform,arch:process.arch})'
    if ($LASTEXITCODE -ne 0) { throw 'Could not query the selected Node interpreter.' }
    $nodeInfo = ($nodeInfoJson -join "`n") | ConvertFrom-Json
    if ($nodeInfo.platform -ne 'win32' -or $nodeInfo.arch -ne 'x64' -or
        [version]$nodeInfo.version -lt [version]'20.9.0') {
        throw 'Use the official Windows x64 Node.js distribution, version 20.9 or later, including npm.'
    }
    $nodeDirectory = Split-Path -Parent $node
    $npmCandidates = @(
        (Join-Path $nodeDirectory 'node_modules\npm\bin\npm-cli.js'),
        (Join-Path (Split-Path -Parent $nodeDirectory) 'lib\node_modules\npm\bin\npm-cli.js')
    )
    $npmCommand = Get-Command 'npm.cmd' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $npmCommand) {
        $npmCandidates += Join-Path (Split-Path -Parent $npmCommand.Source) 'node_modules\npm\bin\npm-cli.js'
    }
    $npm = $npmCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
        Select-Object -First 1
    if ($null -eq $npm) { throw 'npm-cli.js was not found. Install the official Node distribution with npm.' }

    $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
    if (-not (Test-Path -LiteralPath $vswhere -PathType Leaf)) {
        throw 'Visual Studio 2022 or 2026 Build Tools were not found. Install Desktop development with C++, MSVC x64/x86, Windows SDK and C++ CMake tools. The full Visual Studio IDE is not required.'
    }
    $visualStudio = ''
    $cmakeGenerator = ''
    # Prefer VS 2022, then use an installed VS 2026 with the same x64 C++ workload.
    foreach ($candidate in @(
        @{ VersionRange = '[17.0,18.0)'; Generator = 'Visual Studio 17 2022' },
        @{ VersionRange = '[18.0,19.0)'; Generator = 'Visual Studio 18 2026' }
    )) {
        $vsOutput = & $vswhere '-latest' '-products' '*' '-version' $candidate.VersionRange '-requires' 'Microsoft.VisualStudio.Component.VC.Tools.x86.x64' '-property' 'installationPath'
        if ($LASTEXITCODE -ne 0) { throw 'Visual Studio detection failed.' }
        $visualStudio = ($vsOutput -join "`n").Trim()
        if (-not [string]::IsNullOrWhiteSpace($visualStudio)) {
            $cmakeGenerator = $candidate.Generator
            break
        }
    }
    if ([string]::IsNullOrWhiteSpace($visualStudio)) {
        throw 'Visual Studio 2022 or 2026 C++ x64 tools are missing. Add Desktop development with C++ and a Windows SDK using Visual Studio Installer.'
    }
    $cmakeCommand = Get-Command 'cmake.exe' -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $cmakeCommand) {
        $cmake = $cmakeCommand.Source
    }
    else {
        $cmake = Join-Path $visualStudio 'Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
        if (-not (Test-Path -LiteralPath $cmake -PathType Leaf)) {
            throw 'CMake is missing. Install C++ CMake tools in Visual Studio Installer or add standalone CMake to PATH.'
        }
    }

    # Settings prefer environment variables to JSON. Ignore stale settings only
    # for this build/check, restoring the caller environment in finally.
    $templatePath = Join-Path $backend 'packaging\config.example.json'
    $template = Get-Content -LiteralPath $templatePath -Raw | ConvertFrom-Json
    $environmentNames = @($template.PSObject.Properties.Name | ForEach-Object { $_.ToUpperInvariant() }) + @(
        'LENS_DATA_DIR', 'LENS_CONFIG_FILE', 'LENS_ENV_FILE', 'LENS_MANAGED_CHILD',
        'LENS_UI_CONFIG_FILE', 'LENS_BACKEND_WS_URL', 'BACKEND_API_URL', 'HALCONROOT', 'HALCONARCH'
    )
    $ignoredOverrides = @()
    foreach ($name in ($environmentNames | Select-Object -Unique)) {
        Save-ProcessEnvironment $name
        if ($null -ne $savedEnvironment[$name]) { $ignoredOverrides += $name }
        [Environment]::SetEnvironmentVariable($name, $null, 'Process')
    }
    if ($ignoredOverrides.Count -gt 0) {
        Write-Warning ("Ignoring inherited settings for this build only: " + ($ignoredOverrides -join ', ') + '. Remove or update stale environment settings before launching the EXE from another shell; they override config.json.')
    }
    Save-ProcessEnvironment 'PATH'
    $env:PATH = $nodeDirectory + [IO.Path]::PathSeparator + $env:PATH
    $env:HALCONROOT = $halcon
    $env:HALCONARCH = 'x64-win64'
    if ($license) { $env:HALCON_LICENSE_FILE = $license }

    $venv = Join-Path $backend '.build-venv'
    $buildPython = Join-Path $venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $buildPython -PathType Leaf)) {
        if ($SkipDependencies) {
            throw '-SkipDependencies requires an existing BACKEND\.build-venv. Run once without that option.'
        }
        Write-Host '[1/7] Creating isolated Python build environment...'
        Invoke-Native $python @('-m', 'venv', $venv) $backend
    }
    $venvInfoJson = & $buildPython '-c' $pythonQuery
    if ($LASTEXITCODE -ne 0) { throw 'The existing build virtual environment is invalid. Move BACKEND\.build-venv aside and rerun.' }
    $venvInfo = ($venvInfoJson -join "`n") | ConvertFrom-Json
    if ($venvInfo.platform -ne 'win32' -or $venvInfo.bits -ne 64 -or
        [int]($venvInfo.version[0]) -ne 3 -or [int]($venvInfo.version[1]) -notin @(12, 13)) {
        throw 'BACKEND\.build-venv must use Windows Python 3.12 or 3.13 x64. Move that build-only folder aside and rerun.'
    }
    Write-Host '[2/7] Preparing Python and frontend dependencies...'
    if (-not $SkipDependencies) {
        Invoke-Native $buildPython @('-m', 'pip', 'install', '-r', (Join-Path $backend 'requirements-build.txt')) $backend
        Invoke-Native $node @($npm, 'ci') $frontend
    }
    elseif (-not (Test-Path -LiteralPath (Join-Path $frontend 'node_modules\next') -PathType Container)) {
        throw '-SkipDependencies requires frontend node_modules. Run once without that option.'
    }

    Write-Host '[3/7] Building the native HALCON x64 DLL...'
    $nativeBuild = Join-Path $nativeSource 'build-windows-x64'
    # find_library caches absolute import-library paths. Clear only those two
    # entries so rebuilding with another HALCON root cannot link the old version.
    Invoke-Native $cmake @(
        '-S', $nativeSource, '-B', $nativeBuild,
        '-G', $cmakeGenerator, '-A', 'x64',
        '-U', 'HALCONCPP_LIBRARY', '-U', 'HDEVENGINECPP_LIBRARY',
        "-DCMAKE_GENERATOR_INSTANCE=$visualStudio", "-DHALCON_ROOT=$halcon"
    ) $nativeSource
    Invoke-Native $cmake @('--build', $nativeBuild, '--config', 'Release', '--parallel') $nativeSource
    $bridge = Join-Path $nativeBuild 'Release\lens_halcon_dsm_bridge.dll'
    if (-not (Test-Path -LiteralPath $bridge -PathType Leaf)) {
        throw "CMake did not produce the expected bridge DLL: $bridge"
    }

    Write-Host '[4/7] Building production frontend and single launcher EXE...'
    $buildArguments = @(
        (Join-Path $backend 'build_portable.py'), '--target', 'windows',
        '--frontend', $frontend, '--node', $node,
        '--algorithm-dir', $algorithm, '--output', $release
    )
    if ($SkipFrontend) { $buildArguments += '--skip-frontend' }
    Invoke-Native $buildPython $buildArguments $backend

    Write-Host '[5/7] Installing DLL and configuring external data...'
    $bridgeDirectory = Join-Path $data 'halcon'
    New-Item -ItemType Directory -Path $bridgeDirectory -Force | Out-Null
    Copy-Item -LiteralPath $bridge -Destination (Join-Path $bridgeDirectory 'lens_halcon_dsm_bridge.dll') -Force
    $updateConfiguration = @'
import json, os, sys, tempfile
from pathlib import Path
target, template = map(Path, sys.argv[1:3])
source = target if target.is_file() else template
config = json.loads(source.read_text(encoding='utf-8-sig'))
if not isinstance(config, dict):
    raise ValueError('config.json must contain a JSON object')
updates = {
    # Resolve vendor paths from the destination PC's environment/native licensing.
    'halcon_root': '', 'halcon_license_file': '',
    'halcon_bridge_lib': 'halcon/lens_halcon_dsm_bridge.dll',
    'halcon_arch': 'x64-win64', 'dsm_algo_dir': 'halcon/algorithms',
    'frontend_enabled': True, 'frontend_open_browser': True,
    'frontend_node_path': '', 'frontend_server_dir': '',
}
# Accept older uppercase setting names without introducing duplicate aliases.
for key, value in updates.items():
    for existing in list(config):
        if existing.lower() == key and existing != key:
            del config[existing]
    config[key] = value
target.parent.mkdir(parents=True, exist_ok=True)
temporary = None
try:
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=target.parent,
                                     prefix='.config-', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(config, stream, indent=2, ensure_ascii=False)
        stream.write('\n')
    os.replace(temporary, target)
finally:
    if temporary is not None:
        temporary.unlink(missing_ok=True)
'@
    Invoke-Native $buildPython @(
        '-c', $updateConfiguration, (Join-Path $data 'config.json'),
        $templatePath
    ) $backend

    Write-Host '[6/7] Checking the packaged configuration...'
    $executable = Join-Path $release 'LensInspection.exe'
    Invoke-Native $executable @('--check-config') $release
    Write-Host '[7/7] Creating transfer folder, clean sources and ZIP...'
    $exportArguments = @((Join-Path $backend 'export_portable.py'), '--output', (Join-Path $exportRoot 'EXPORT'))
    if ($SampleDir) { $exportArguments += @('--sample-dir', $SampleDir) }
    if ($LatestExport) { $exportArguments += '--latest-only' }
    Invoke-Native $buildPython $exportArguments $exportRoot
    Write-Host ''
    Write-Host "SUCCESS: $executable" -ForegroundColor Green
    Write-Host "Settings: $(Join-Path $data 'config.json')"
    Write-Host 'Run LensInspection.exe to start the backend and frontend and open the browser.'
    if ($LatestExport) {
        Write-Host 'Copy the entire EXPORT\Latest folder. Local .dat licenses are included when present; each PC needs a valid license.'
    }
    else {
        Write-Host 'Keep the entire RELEASE folder. No private license or HALCON runtime was copied.'
    }
    Write-Host 'The path check does not prove HALCON license validity; run a real inspection after launch.'
    Write-Host 'On another PC, install matching HALCON; HALCONROOT and HALCON_LICENSE_FILE come from that PC, not this build.'
    exit 0
}
catch {
    Write-Host ''
    Write-Host ("BUILD FAILED: " + $_.Exception.Message) -ForegroundColor Red
    Write-Host 'Stop a running packaged application before replacing its EXE or DLL. Existing history and UI preferences are not deleted.'
    exit 1
}
finally {
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
    }
}
