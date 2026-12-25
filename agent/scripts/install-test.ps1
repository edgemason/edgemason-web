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
if ((Get-Content "$env:USERPROFILE\.config\edgemason\scan.json" -Raw) -notmatch 'http://localhost:8000') {
    throw 'the server address was not saved'
}

# The environment is ready: the pipeline runs in it and reads a model.
$fixtures = "$repo\agent\assets\pipeline\tests\fixtures"
Push-Location "$data\pipeline"
$output = & "$data\pipeline-venv\Scripts\python.exe" -m edgemason_pipeline.driver --check-only `
    --model "$fixtures\toy_cifar.onnx" --dataset "$fixtures\toy_dataset.zip" `
    --preprocess-mode imagenet_meanstd --work-dir "$data\i1" --log-file "$data\i1.log"
Pop-Location
$output
if ("$output" -notmatch '"type": "done"') { throw 'the pipeline did not run' }

# The scan command does not exist yet, so a stand-in takes the agent's place and
# records what the link started it with.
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
"PASS: I1 on Windows"
