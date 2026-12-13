# Runs packaging/windows/install.ps1 and uninstall.ps1 against a fake wsl. No WSL is needed:
#   pwsh -File tests/packaging/windows_installer.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path (Split-Path $PSScriptRoot)
$install = Join-Path $root "packaging/windows/install.ps1"
$uninstall = Join-Path $root "packaging/windows/uninstall.ps1"
$wsl = Join-Path $PSScriptRoot "fake_wsl.ps1"
$work = Join-Path ([IO.Path]::GetTempPath()) "leafgit-wsl-$PID"
$failures = 0

function Check([bool]$Passed, [string]$Name) {
    if ($Passed) { Write-Host "ok   $Name" } else { Write-Host "FAIL $Name"; $script:failures++ }
}

function Invoke-Setup([hashtable]$Fake) {
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
    New-Item -ItemType Directory $work | Out-Null
    Set-Content (Join-Path $work "leafgit_9.9.9_amd64.deb") "not really a deb"
    $env:FAKE_WSL_LOG = Join-Path $work "calls.log"
    $env:FAKE_WSL_STATUS = "0"
    $env:FAKE_WSL_APT = "0"
    $env:FAKE_WSL_DISTROS = "Ubuntu-24.04"
    $env:FAKE_WSL_KERNEL = "6.6.0-microsoft-standard-WSL2"
    foreach ($key in $Fake.Keys) { Set-Item "env:$key" $Fake[$key] }
    & $install -DebDir $work -InstallDir $work -Wsl $wsl -NoPath -NoPause | Out-Null
    $script:code = $LASTEXITCODE
    $script:calls = Get-Content $env:FAKE_WSL_LOG -ErrorAction SilentlyContinue | Out-String
}

Invoke-Setup @{}
Check ($code -eq 0) "installs into the existing distribution"
Check ($calls -match "-d Ubuntu-24.04 -u root -e apt-get install -y /tmp/leafgit_9.9.9_amd64.deb") "apt gets the bundled deb"
Check ($calls -notmatch "--install") "does not install another distribution"
$cmd = Get-Content (Join-Path $work "lgit.cmd") -Raw
Check ($cmd.Contains('wsl.exe -d Ubuntu-24.04 --cd "%CD%" -e bash -lc "exec lgit \"$@\"" lgit %*')) "writes the lgit command"

& $uninstall -InstallDir $work -Wsl $wsl -NoPath | Out-Null
$calls = Get-Content $env:FAKE_WSL_LOG | Out-String
Check ($calls -match "-u root -e apt-get remove -y leafgit") "uninstall removes the package"
Check (-not (Test-Path (Join-Path $work "lgit.cmd"))) "uninstall removes the command"

Invoke-Setup @{ FAKE_WSL_STATUS = "1" }
Check ($code -eq 2 -and $calls -notmatch "apt-get") "stops when WSL is not set up"
Invoke-Setup @{ FAKE_WSL_DISTROS = "Ubuntu-22.04,docker-desktop" }
Check ($calls -match "--install -d Ubuntu-24.04") "installs Ubuntu when the others are too old"
Invoke-Setup @{ FAKE_WSL_KERNEL = "4.4.0-19041-Microsoft" }
Check ($code -eq 2 -and $calls -notmatch "apt-get") "refuses WSL 1"
Invoke-Setup @{ FAKE_WSL_APT = "100" }
Check ($code -eq 2 -and -not (Test-Path (Join-Path $work "lgit.cmd"))) "reports a failed apt"

Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
if ($failures) { Write-Host "$failures failed"; exit 1 }
Write-Host "all passed"
exit 0
