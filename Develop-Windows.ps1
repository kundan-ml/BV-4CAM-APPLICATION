param([ValidateSet('setup','browser','desktop','check')][string]$Mode='browser', [switch]$UiOnly)
$ErrorActionPreference = 'Stop'
$extra = @()
if ($UiOnly) { $extra += '--ui-only' }
& py -3.12 (Join-Path $PSScriptRoot 'scripts/develop.py') $Mode @extra
exit $LASTEXITCODE
