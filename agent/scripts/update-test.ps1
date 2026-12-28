# The self-update on Windows (CI), with a space in the home folder: an old agent
# updates itself, runs a real scan on the new version, and the link still starts
# the agent afterwards.
# It changes this user account, so only run it on a throwaway one.
param([Parameter(Mandatory = $true)][string]$Dist)

$ErrorActionPreference = 'Stop'
$dist = (Resolve-Path $Dist).Path
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

$env:PATH = "$env:PATH;$env:USERPROFILE\.local\bin" # where uv is, if it was just installed
$env:USERPROFILE = "$dist\a home"
$env:LOCALAPPDATA = "$env:USERPROFILE\AppData\Local"
$agent = "$env:LOCALAPPDATA\EdgeMason\edgemason-agent.exe"
New-Item -ItemType Directory -Force -Path (Split-Path $agent) | Out-Null
Copy-Item -Force "$dist\update\old-windows.exe" $agent

$log = "$dist\update-requests.log"
Remove-Item -Force $log -ErrorAction SilentlyContinue
$releases = Start-Process python -PassThru -WindowStyle Hidden -WorkingDirectory "$dist\update\release" `
    -ArgumentList '-m', 'http.server', '8932', '--bind', '127.0.0.1'
$jobs = Start-Process python -PassThru -WindowStyle Hidden `
    -ArgumentList "`"$repo\agent\scripts\jobserver.py`"", '8933', '99.0.0', "`"$log`""
$url = 'edgemason-agent://scan?job=42&token=st_AbC-123_xyz'
try {
    foreach ($second in 1..60) {
        if (Test-Path $log) { break }
        Start-Sleep -Seconds 1
    }
    Start-Sleep -Seconds 3
    # The agent's own messages on stderr must not end the script.
    $ErrorActionPreference = 'Continue'
    & $agent setup-scan --server http://127.0.0.1:8933
    if ($LASTEXITCODE -ne 0) { throw 'setup-scan failed' }
    $fixtures = "$repo\agent\assets\pipeline\tests\fixtures"
    & $agent scan --model "$fixtures\toy_cifar.onnx" --dataset "$fixtures\toy_dataset.zip" `
        --approve-account ci@example.com $url
    if ($LASTEXITCODE -ne 0) { throw 'the scan failed' }
    $ErrorActionPreference = 'Stop'
}
finally {
    Stop-Process -Id $releases.Id, $jobs.Id
}

Get-Content $log
if ((& $agent --version) -ne 'edgemason-agent 99.0.0') { throw 'the agent was not updated' }
$uploads = @(Get-Content $log | Where-Object { $_ -like 'PUT *' })
if (-not $uploads -or ($uploads | Where-Object { $_ -notlike '* 99.0.0' })) { throw 'the new version did not upload' }

# The link leads to the updated agent. A stand-in takes its place to show it.
Copy-Item -Force "$dist\stubs\linkstub-windows.exe" $agent
$argv = "$env:LOCALAPPDATA\EdgeMason\argv.txt"
Start-Process $url
foreach ($second in 1..60) {
    if (Test-Path $argv) { break }
    Start-Sleep -Seconds 1
}
if (-not (Test-Path $argv)) { throw 'the link did not start the agent within 60 s' }
$got = Get-Content $argv
$got
$delivered = $url.Replace('://scan?', '://scan/?')
if ($got.Count -ne 2 -or $got[0] -ne 'scan' -or ($got[1] -cne $url -and $got[1] -cne $delivered)) {
    throw 'wrong arguments'
}
"PASS: self-update on Windows"
