# I1 on Windows (CI): install from a release folder, then open a link.
# It changes this user account, so only run it on a throwaway one.
param([Parameter(Mandatory = $true)][string]$Dist)

$ErrorActionPreference = 'Stop'
$dist = (Resolve-Path $Dist).Path
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$PSVersionTable.PSVersion.ToString()

# The printed command relies on irm giving back text for a release asset, which
# GitHub serves as application/octet-stream. Check it against a real one.
$asset = Invoke-RestMethod 'https://github.com/astral-sh/uv/releases/download/0.13.6/uv-installer.ps1'
if ($asset -isnot [string]) { throw "irm returned $($asset.GetType()) for a GitHub release asset" }
"irm returns text for a GitHub release asset"

$base = 'http://127.0.0.1:8931'
$server = Start-Process python -PassThru -WindowStyle Hidden -WorkingDirectory "$dist\release" `
    -ArgumentList '-m', 'http.server', '8931', '--bind', '127.0.0.1'
try {
    Start-Sleep -Seconds 3
    if (Get-Command uv -ErrorAction SilentlyContinue) { 'uv is already on PATH' }
    else { 'uv is not installed: setup-scan has to install it' }
    $env:EDGEMASON_RELEASE_URL = $base
    # The website's command, twice: the second run is an upgrade.
    foreach ($run in 1, 2) {
        & ([scriptblock]::Create((irm $base/install.ps1))) -Server "http://localhost:8000"
    }
}
finally {
    Stop-Process -Id $server.Id
}

$agent = "$env:LOCALAPPDATA\EdgeMason\edgemason-agent.exe"
$data = "$env:LOCALAPPDATA\edgemason"
& $agent --version
$version = (& $agent --version).Split(' ')[1]
if ((Get-Content "$env:USERPROFILE\.config\edgemason\scan.json" -Raw) -notmatch 'http://localhost:8000') {
    throw 'the server address was not saved'
}

# The environment is ready: the pipeline runs in it and reads a model.
$fixtures = "$repo\agent\assets\pipeline\tests\fixtures"
Push-Location "$data\versions\$version\pipeline"
$output = & "$data\versions\$version\venv\Scripts\python.exe" -m edgemason_pipeline.driver --check-only `
    --model "$fixtures\toy_cifar.onnx" --dataset "$fixtures\toy_dataset.zip" `
    --preprocess-mode imagenet_meanstd --work-dir "$data\i1" --log-file "$data\i1.log"
Pop-Location
$output
if ("$output" -notmatch '"type": "done"') { throw 'the pipeline did not run' }

# A stand-in takes the agent's place for a while: it records exactly what the link
# started it with.
Copy-Item -Force $agent "$dist\real-agent.exe"
Copy-Item -Force "$dist\stubs\linkstub-windows.exe" $agent
$argv = "$env:LOCALAPPDATA\EdgeMason\argv.txt"
$url = 'edgemason-agent://scan?job=42&token=st_AbC-123_xyz'
Start-Process $url
foreach ($second in 1..60) {
    if (Test-Path $argv) { break }
    Start-Sleep -Seconds 1
}
if (-not (Test-Path $argv)) { throw 'the link did not start the agent within 60 s' }
$got = Get-Content $argv
"the link started the agent with:"
$got
# Windows puts "/" after the action when it opens a link, so "scan" has to accept
# both "edgemason-agent://scan?..." and "edgemason-agent://scan/?...".
$delivered = $url.Replace('://scan?', '://scan/?')
if ($got.Count -ne 2 -or $got[0] -ne 'scan' -or ($got[1] -cne $url -and $got[1] -cne $delivered)) {
    throw 'wrong arguments'
}
# The real agent again: a link makes it ask the server it was installed for,
# with the link's token.
Start-Sleep -Seconds 2  # the stand-in has to be gone before its file is replaced
Copy-Item -Force "$dist\real-agent.exe" $agent
$log = "$dist\requests.log"
$record = Start-Process python -PassThru -WindowStyle Hidden `
    -ArgumentList "`"$repo\agent\scripts\recordserver.py`"", "`"$log`""
try {
    # A link opened before the server listens gets no answer, and the agent does
    # not ask again.
    foreach ($second in 1..60) {
        if (Test-Path $log) { break }
        Start-Sleep -Seconds 1
    }
    if (-not (Test-Path $log)) { throw 'the recording server is not listening after 60 s' }
    Start-Process $url
    foreach ($second in 1..60) {
        if ((Get-Item $log).Length -gt 0) { break }
        Start-Sleep -Seconds 1
    }
    if ((Get-Item $log).Length -eq 0) { throw 'the agent did not reach the server within 60 s' }
    Get-Content $log
    if (@(Get-Content $log)[0] -cne 'GET /api/v1/agent/jobs/42 Bearer st_AbC-123_xyz') { throw 'wrong request' }
}
finally {
    Stop-Process -Id $record.Id
    Get-Process edgemason-agent -ErrorAction SilentlyContinue | Stop-Process -Force  # its message window
}
"PASS: I1 on Windows"
