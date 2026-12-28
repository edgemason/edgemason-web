# Installs the EdgeMason agent for the current user. Run it again to upgrade.
#   & ([scriptblock]::Create((irm <release>/install.ps1))) -Server "<server address>"
# It runs inside the user's own window, so it ends with "throw", never "exit".
param([string]$Server)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$version = '0.1.0'
# EDGEMASON_RELEASE_URL is for testing a release before it is published.
$release = $env:EDGEMASON_RELEASE_URL
if (-not $release) {
    $release = "https://github.com/edgemason/edgemason-web/releases/download/agent-v$version"
}

if (-not $Server) {
    throw 'EdgeMason: give the server address, as in: -Server "https://..."'
}
# PROCESSOR_ARCHITEW6432 is set when a 32-bit PowerShell runs on a 64-bit computer.
$arch = $env:PROCESSOR_ARCHITEW6432
if (-not $arch) { $arch = $env:PROCESSOR_ARCHITECTURE }
if ($arch -ne 'AMD64') {
    throw "EdgeMason: a $arch processor is not supported. EdgeMason runs on Windows x64, macOS 14 or newer on Apple Silicon, and Linux x64 or arm64. Nothing was installed."
}
# Older Windows PowerShell does not offer TLS 1.2 by itself.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$name = 'edgemason-agent-windows-amd64.exe'
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('edgemason-' + [Guid]::NewGuid())
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    Write-Host "Downloading EdgeMason $version..."
    foreach ($file in $name, 'SHA256SUMS') {
        Invoke-WebRequest -UseBasicParsing -Uri "$release/$file" -OutFile (Join-Path $tmp $file)
    }
    $download = Join-Path $tmp $name

    $want = Get-Content (Join-Path $tmp 'SHA256SUMS') |
        Where-Object { $_ -match ('^[0-9a-f]{64} [ *]' + [regex]::Escape($name) + '$') } |
        ForEach-Object { $_.Substring(0, 64) }
    # .NET rather than Get-FileHash, which is missing when PowerShell 7 started this one.
    $sha256 = [Security.Cryptography.SHA256]::Create()
    $got = [BitConverter]::ToString($sha256.ComputeHash([IO.File]::ReadAllBytes($download))).Replace('-', '')
    if ((-not $want) -or ($want -ne $got)) {
        throw "EdgeMason: the checksum of $name does not match SHA256SUMS. Nothing was installed."
    }

    $dir = Join-Path $env:LOCALAPPDATA 'EdgeMason'
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    $exe = Join-Path $dir 'edgemason-agent.exe'
    # A running program cannot be overwritten on Windows, but it can be renamed.
    if (Test-Path $exe) {
        Move-Item -Force $exe (Join-Path $dir ('edgemason-agent.' + [Guid]::NewGuid() + '.old'))
    }
    Move-Item -Force $download $exe
    Get-ChildItem $dir -Filter 'edgemason-agent.*.old' | Remove-Item -Force -ErrorAction SilentlyContinue
    Write-Host "Installed $exe"
}
finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}

# The agent's own messages on stderr must not end the script.
$ErrorActionPreference = 'Continue'
& $exe setup-scan --server $Server
if ($LASTEXITCODE -ne 0) {
    throw 'EdgeMason: setup did not finish. Fix the problem above, then run the install command again.'
}
