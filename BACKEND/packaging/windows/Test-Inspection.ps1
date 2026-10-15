# Windows PowerShell 5.1: test the copied app without Python/Node installations.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http
$config = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'Application\data\config.json') -Raw | ConvertFrom-Json
$port = if ($env:APP_PORT) { [int]$env:APP_PORT } else { [int]$config.app_port }
$images = Join-Path $PSScriptRoot 'TestImages'
$files = @(Get-ChildItem -LiteralPath $images -File | Where-Object { $_.Name -match '#[1-4]\.(tif|tiff)$' })
if ($files.Count -ne 4) { throw 'Expected four matching TIFF files in TestImages beside this script.' }
$fields = @{'1'='bright_field';'2'='dark_field';'3'='spot';'4'='phase_contrast'}
$client = New-Object System.Net.Http.HttpClient
$client.Timeout = [TimeSpan]::FromMinutes(3)
$body = New-Object System.Net.Http.MultipartFormDataContent
try {
    foreach ($file in $files) {
        [void]($file.Name -match '#([1-4])\.(tif|tiff)$')
        $stream = [IO.File]::OpenRead($file.FullName)
        $part = New-Object System.Net.Http.StreamContent -ArgumentList $stream
        $body.Add($part, $fields[$Matches[1]], $file.Name)
    }
    $response = $client.PostAsync("http://127.0.0.1:$port/api/v1/inspect/frame", $body).GetAwaiter().GetResult()
    $text = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult()
    if (-not $response.IsSuccessStatusCode) { throw "Inspection failed: HTTP $([int]$response.StatusCode): $text" }
    $result = $text | ConvertFrom-Json
    if ($result.status -notin @('OK','NOK','WARN') -or $result.measurements.camera_count -ne 4) {
        throw 'The server did not return a valid four-camera inspection result.'
    }
    [PSCustomObject]@{LicensedInspection='PASS';Result=$result.status;CameraCount=$result.measurements.camera_count;Defects=($result.defects.name -join ', ')} | Format-List
}
finally { $body.Dispose(); $client.Dispose() }
