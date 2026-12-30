[CmdletBinding()]
param(
    [ValidateSet('auto', 'cuda', 'cpu')][string]$Device = 'auto',
    [string]$EnvironmentRoot,
    [string]$DetectionPython,
    [string]$ClassificationPython,
    [string]$DetectionBasePython,
    [string]$ClassificationBasePython,
    [string]$DataDirectory,
    [string]$Wheelhouse,
    [switch]$PrepareWheelhouse,
    [switch]$WheelhouseOnly,
    [switch]$ReplaceModelConfig
)

$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { throw 'Run this setup on the Windows inspection PC.' }
if (!$env:LOCALAPPDATA) { throw 'LOCALAPPDATA is unavailable.' }

function Invoke-Python {
    param([string]$Executable, [string[]]$Arguments)
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python exited with code $LASTEXITCODE. See the output above." }
}
function Ensure-Environment {
    param([string]$Path, [string]$BasePython, [string]$Version)
    $executable = Join-Path $Path 'Scripts/python.exe'
    if (!(Test-Path -LiteralPath $executable -PathType Leaf)) {
        if (!$BasePython -and !(Get-Command py.exe -ErrorAction SilentlyContinue)) {
            $BasePython = Read-Host "Enter the full path to 64-bit Python $Version"
        }
        if ($BasePython) {
            Invoke-Python $BasePython @('-m','venv',$Path) | Out-Host
        } else {
            Invoke-Python 'py.exe' @("-$Version",'-m','venv',$Path) | Out-Host
        }
    }
    $probe = "import struct,sys; assert struct.calcsize('P') == 8 and sys.version_info[:2] == ($($Version.Replace('.',','))), 'Use 64-bit Python $Version'"
    Invoke-Python $executable @('-c',$probe) | Out-Host
    return $executable
}
function Write-ModelConfig {
    param([string]$Target,[string]$Contents)
    if (Test-Path -LiteralPath $Target) {
        if (!$ReplaceModelConfig) {
            $answer = Read-Host "Replace $Target with the exported model settings? A backup is kept (y/N)"
            if ($answer -notmatch '^(y|yes)$') {
                throw 'Model settings were kept. Configure the verified Python and model paths in Settings if you prefer to use those settings.'
            }
        }
        $backup = "$Target.backup-$(Get-Date -Format yyyyMMdd-HHmmss-fff)"
        Copy-Item -LiteralPath $Target -Destination $backup
    }
    $pending = "$Target.pending-$PID"
    [IO.File]::WriteAllText($pending,$Contents,[Text.UTF8Encoding]::new($false))
    if ([IO.File]::Exists($Target)) { [IO.File]::Replace($pending,$Target,$null) }
    else { [IO.File]::Move($pending,$Target) }
}

if ($Device -eq 'auto') {
    $smi = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
    if ($smi) {
        & $smi.Source --query-gpu=name --format=csv,noheader
        if ($LASTEXITCODE -eq 0) { $Device = 'cuda' }
    }
    if ($Device -eq 'auto') {
        $Device = (Read-Host 'CUDA GPU was not detected. Enter cpu to set up CPU inference or cuda to test a GPU environment').Trim().ToLowerInvariant()
        if ($Device -notin @('cpu','cuda')) { throw 'Choose cpu or cuda to continue.' }
    }
}
$variant = if ($Device -eq 'cuda') { 'cu128' } else { 'cpu' }
$models = Join-Path $PSScriptRoot 'ML-ASSETS'
$requirements = Join-Path $PSScriptRoot 'BACKEND'
if (!(Test-Path -LiteralPath $requirements)) { $requirements = $PSScriptRoot }

if ((!$DetectionPython -or !$ClassificationPython) -and !$EnvironmentRoot) {
    $suggested = Join-Path $env:LOCALAPPDATA 'BV4CAM-ML'
    $EnvironmentRoot = Read-Host "Enter the directory for the Windows Python environments, or Enter for $suggested"
    if (!$EnvironmentRoot) { $EnvironmentRoot = $suggested }
}
if ($EnvironmentRoot) { $EnvironmentRoot = [IO.Path]::GetFullPath($EnvironmentRoot) }
$installDetection = !$DetectionPython
$installClassification = !$ClassificationPython
if ($installDetection) { $DetectionPython = Ensure-Environment (Join-Path $EnvironmentRoot "detection-$variant") $DetectionBasePython '3.12' }
if ($installClassification) { $ClassificationPython = Ensure-Environment (Join-Path $EnvironmentRoot 'classification-cpu') $ClassificationBasePython '3.11' }
$DetectionPython = (Resolve-Path -LiteralPath $DetectionPython).Path
$ClassificationPython = (Resolve-Path -LiteralPath $ClassificationPython).Path
$torch = @("torch==2.9.1+$variant","torchvision==0.24.1+$variant")
$detectionRequirements = Join-Path $requirements 'requirements-ml.txt'
$classificationRequirements = Join-Path $requirements 'requirements-classification.txt'

if ($Wheelhouse) {
    $Wheelhouse = [IO.Path]::GetFullPath($Wheelhouse)
    $detectionWheels = Join-Path $Wheelhouse "detection-$variant"
    $classificationWheels = Join-Path $Wheelhouse 'classification-cpu'
}
if ($PrepareWheelhouse -or $WheelhouseOnly) {
    if (!$Wheelhouse) { throw 'Supply -Wheelhouse with a destination to prepare offline wheels.' }
    New-Item -ItemType Directory -Force $detectionWheels,$classificationWheels | Out-Null
    Invoke-Python $DetectionPython (@('-m','pip','download','--only-binary=:all:','--dest',$detectionWheels,'--index-url',"https://download.pytorch.org/whl/$variant") + $torch)
    Invoke-Python $DetectionPython (@('-m','pip','download','--only-binary=:all:','--dest',$detectionWheels,'--find-links',$detectionWheels,'-r',$detectionRequirements) + $torch)
    Invoke-Python $ClassificationPython @('-m','pip','download','--only-binary=:all:','--dest',$classificationWheels,'-r',$classificationRequirements)
    if ($WheelhouseOnly) {
        Write-Host "Offline Windows wheels saved to $Wheelhouse. Verify them on the target workstation with this setup script."
        return
    }
}

if ($installDetection) {
    if ($Wheelhouse) {
        Invoke-Python $DetectionPython (@('-m','pip','install','--no-index','--find-links',$detectionWheels,'-r',$detectionRequirements) + $torch)
    } else {
        Invoke-Python $DetectionPython (@('-m','pip','install','--index-url',"https://download.pytorch.org/whl/$variant") + $torch)
        Invoke-Python $DetectionPython (@('-m','pip','install','-r',$detectionRequirements) + $torch)
    }
}
if ($installClassification) {
    $offline = @()
    if ($Wheelhouse) { $offline = @('--no-index','--find-links',$classificationWheels) }
    Invoke-Python $ClassificationPython (@('-m','pip','install') + $offline + @('-r',$classificationRequirements))
}

$runtimeDevice = if ($Device -eq 'cuda') { '0' } else { 'cpu' }
try {
    $probe = if ($Device -eq 'cuda') {
        'import torch,torchvision,ultralytics,pydantic; assert torch.cuda.is_available(), "CUDA unavailable: check the NVIDIA driver and Torch wheel"; print(torch.cuda.get_device_name(0), torch.version.cuda, torch.ones(4,device="cuda").sum().item())'
    } else {
        'import torch,torchvision,ultralytics,pydantic; print(torch.ones(4).sum().item())'
    }
    Invoke-Python $DetectionPython @('-c',$probe)
} catch {
    throw "Detection environment did not pass the $Device test. Supply a working -DetectionPython path or explicitly rerun with -Device cpu. $($_.Exception.Message)"
}
Invoke-Python $ClassificationPython @('-c','import tensorflow as tf, PIL, pydantic, h5py; print(tf.reduce_sum(tf.ones(4)).numpy())')

if (!$DataDirectory) {
    $locator = Join-Path $env:LOCALAPPDATA 'com.emage.bv4cam/storage-location.txt'
    if (Test-Path -LiteralPath $locator) {
        $suggestedData = (Get-Content -LiteralPath $locator -Raw).Trim()
        $DataDirectory = Read-Host "Enter the installed workstation data folder, or Enter for $suggestedData"
        if (!$DataDirectory) { $DataDirectory = $suggestedData }
    } else {
        $DataDirectory = Read-Host 'Enter the same workstation storage folder selected in the installer'
    }
}
if (!$DataDirectory -or ![IO.Path]::IsPathRooted($DataDirectory)) { throw 'An absolute workstation data folder is required.' }
$DataDirectory = [IO.Path]::GetFullPath($DataDirectory)
if (!(Test-Path -LiteralPath (Join-Path $models 'config/ml-inspection.ini'))) { throw 'The exported ML-ASSETS folder must be beside this script.' }

foreach ($relative in @('models/ml/epoch54.pt','models/ml-tiled/last.pt','models/classification/Checkpoint-0148.hdf5')) {
    $source = Join-Path $models $relative
    $target = Join-Path $DataDirectory $relative
    New-Item -ItemType Directory -Force (Split-Path -Parent $target) | Out-Null
    if (!(Test-Path -LiteralPath $target)) {
        $pending = "$target.pending-$PID"
        Copy-Item -LiteralPath $source -Destination $pending
        [IO.File]::Move($pending,$target)
    }
    if ((Get-FileHash -LiteralPath $source).Hash -ne (Get-FileHash -LiteralPath $target).Hash) {
        throw "An existing model differs from the export: $target. Choose its configuration in Settings or move it safely before continuing."
    }
}

$config = Join-Path $DataDirectory 'config'
New-Item -ItemType Directory -Force $config | Out-Null
foreach ($ini in @('ml-inspection.ini','ml-inspection-tiled.ini')) {
    $detection = (Get-Content -LiteralPath (Join-Path $models "config/$ini") -Raw) -replace '(?m)^python_executable\s*=[^\r\n]*$', ('python_executable = ' + $DetectionPython.Replace('$','$$')) -replace '(?m)^device\s*=[^\r\n]*$', "device = $runtimeDevice"
    Write-ModelConfig (Join-Path $config $ini) $detection
}
$classification = Get-Content -LiteralPath (Join-Path $models 'config/classification-inspection.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$classification.python_executable = $ClassificationPython
Write-ModelConfig (Join-Path $config 'classification-inspection.json') ($classification | ConvertTo-Json -Depth 12)
Write-Host "ML detection: $DetectionPython ($Device verified)"
Write-Host "Classification: $ClassificationPython (CPU verified)"
Write-Host "Model settings saved to $config. Start the application and select the models in Settings."
