param(
    [ValidateSet('setup','browser','desktop','check')][string]$Mode='browser',
    [switch]$UiOnly,
    [string]$PythonExe
)
$ErrorActionPreference = 'Stop'
$extra = @()
if ($UiOnly) { $extra += '--ui-only' }

# Python Launcher registrations may still point to a previous source-export
# location. Prefer this checkout's base runtime and probe before selecting it.
$candidates = @()
if ($PythonExe) {
    $candidates += @{ File=$PythonExe; Prefix=@() }
} else {
    $candidates += @{ File=(Join-Path $PSScriptRoot 'build-cache/toolchains/python312/python.exe'); Prefix=@() }
    if ($env:LOCALAPPDATA) {
        foreach ($version in @('312', '313')) {
            $candidates += @{ File=(Join-Path $env:LOCALAPPDATA "Programs/Python/Python$version/python.exe"); Prefix=@() }
        }
    }
    $candidates += @{ File='py'; Prefix=@('-3.12') }
    $candidates += @{ File='py'; Prefix=@('-3.13') }
    $candidates += @{ File='python'; Prefix=@() }
}
$selected = $null
$probe = 'import sys,struct; sys.exit(1) if sys.version_info[:2] not in ((3,12),(3,13)) or struct.calcsize("P") != 8 else print(sys.executable)'
foreach ($candidate in $candidates) {
    $command = Get-Command $candidate.File -CommandType Application -ErrorAction SilentlyContinue
    if (!$command -or $command.Source -match '\\Microsoft\\WindowsApps\\') { continue }
    try {
        $probeArgs = @($candidate.Prefix) + @('-c', $probe)
        $result = & $command.Source @probeArgs 2>$null
        if ($LASTEXITCODE -eq 0 -and $result) {
            $selected = ([string]($result | Select-Object -Last 1)).Trim()
            if (Test-Path -LiteralPath $selected -PathType Leaf) { break }
            $selected = $null
        }
    } catch { $selected = $null }
}
if (!$selected) {
    throw 'No working 64-bit Python 3.12/3.13 was found. Install Python for this PC, or pass -PythonExe "D:\path\to\python.exe". Copied environments and stale Python Launcher registrations are not portable.'
}
Write-Host "Development Python: $selected"
& $selected (Join-Path $PSScriptRoot 'scripts/develop.py') $Mode @extra
exit $LASTEXITCODE
