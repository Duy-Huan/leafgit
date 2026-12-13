# Stands in for wsl.exe in windows_installer.ps1: records each call and answers like WSL.
$call = $args -join " "
Add-Content -Path $env:FAKE_WSL_LOG -Value $call
if ($call -eq "--status") { exit [int]$env:FAKE_WSL_STATUS }
if ($call -eq "--list --quiet") {
    if ($env:FAKE_WSL_DISTROS) { $env:FAKE_WSL_DISTROS -split "," } elseif (Test-Path "$env:FAKE_WSL_LOG.installed") { "Ubuntu-24.04" }
    exit 0
}
if ($call -like "--install -d *") { New-Item "$env:FAKE_WSL_LOG.installed" -Force | Out-Null; exit 0 }
if ($call -like "* cat /etc/os-release") {
    if ($call -like "*Ubuntu-22.04*") { 'ID=ubuntu'; 'VERSION_ID="22.04"' } else { 'ID=ubuntu'; 'VERSION_ID="24.04"' }
    exit 0
}
if ($call -like "* uname -r") { $env:FAKE_WSL_KERNEL; exit 0 }
if ($call -like "* dpkg --print-architecture") { "amd64"; exit 0 }
if ($call -like "* wslpath -u *") { "/mnt/c/setup/leafgit_9.9.9_amd64.deb"; exit 0 }
if ($call -like "* apt-get install *") { exit [int]$env:FAKE_WSL_APT }
exit 0
