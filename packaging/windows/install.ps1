# Set up LeafGit inside WSL2 from the .deb beside this script, and put an `lgit` command in
# Windows. Run by the Windows installer, and again by "LeafGit setup" in the Start menu.
# Works with Windows PowerShell 5.1.
param(
    [string]$DebDir = $PSScriptRoot,
    [string]$InstallDir = $PSScriptRoot,
    [string]$Distro = "",
    [string]$Wsl = "wsl.exe",
    [switch]$NoPath,
    [switch]$NoPause
)

$env:WSL_UTF8 = "1" # otherwise wsl.exe lists distributions in UTF-16
$NewDistro = "Ubuntu-24.04"

function Stop-Setup([string]$Message) {
    Write-Host ""
    Write-Host $Message -ForegroundColor Yellow
    if (-not $NoPause) { Read-Host "Press Enter to close" | Out-Null }
    exit 2
}

# Debian 12 and Ubuntu 24.04 are the oldest with a Python new enough for LeafGit.
function Test-Distro([string]$Name) {
    $release = & $Wsl -d $Name -e cat /etc/os-release
    if ($LASTEXITCODE -ne 0) { return $false }
    $id = ""
    $number = ""
    foreach ($line in $release) {
        if ($line -match '^ID=\"?([a-z]+)') { $id = $Matches[1] }
        if ($line -match '^VERSION_ID=\"?([0-9]+)') { $number = $Matches[1] }
    }
    if ($id -eq "ubuntu") { return [int]$number -ge 24 }
    if ($id -eq "debian") { return ($number -eq "") -or ([int]$number -ge 12) }
    return $false
}

function Find-Distro {
    $names = & $Wsl --list --quiet
    if ($LASTEXITCODE -ne 0) { return "" }
    foreach ($name in $names) {
        $name = "$name".Trim()
        if ($name -match '^(Ubuntu|Debian)[A-Za-z0-9._-]*$' -and (Test-Distro $name)) { return $name }
    }
    return ""
}

$noWsl = "WSL is not set up. Open PowerShell as administrator, run:  wsl --install`n" +
    "Restart Windows, then run 'LeafGit setup' from the Start menu."
if (-not (Get-Command $Wsl -ErrorAction SilentlyContinue)) { Stop-Setup $noWsl }
& $Wsl --status | Out-Null
if ($LASTEXITCODE -ne 0) { Stop-Setup $noWsl }

if ($Distro -eq "") { $Distro = Find-Distro }
if ($Distro -eq "") {
    Write-Host "Installing $NewDistro. It asks you for a new user name and password;"
    Write-Host "when its prompt appears, type:  exit"
    & $Wsl --install -d $NewDistro
    $Distro = Find-Distro
    if ($Distro -eq "") {
        Stop-Setup "$NewDistro is not ready yet. Restart Windows if asked, then run 'LeafGit setup'."
    }
}
if ($Distro -notmatch '^[A-Za-z0-9._-]+$') { Stop-Setup "Unexpected distribution name: $Distro" }

$kernel = "$(& $Wsl -d $Distro -e uname -r)"
if ($kernel -notmatch 'WSL2|microsoft-standard') {
    Stop-Setup "$Distro runs under WSL 1. Run:  wsl --set-version $Distro 2   then 'LeafGit setup'."
}
$arch = "$(& $Wsl -d $Distro -e dpkg --print-architecture)".Trim()
$deb = Get-ChildItem -Path $DebDir -Filter "leafgit_*_$arch.deb" | Select-Object -First 1
if (-not $deb) { Stop-Setup "This installer has no package for the architecture '$arch'." }

Write-Host "Installing $($deb.Name) in $Distro (TeX Live is large; this takes a while)..."
$source = "$(& $Wsl -d $Distro -e wslpath -u $deb.FullName)".Trim()
$copy = "/tmp/$($deb.Name)"
& $Wsl -d $Distro -u root -e cp $source $copy
if ($LASTEXITCODE -eq 0) { & $Wsl -d $Distro -u root -e apt-get update }
if ($LASTEXITCODE -eq 0) { & $Wsl -d $Distro -u root -e apt-get install -y $copy }
$failed = $LASTEXITCODE -ne 0
& $Wsl -d $Distro -u root -e rm -f $copy
if ($failed) { Stop-Setup "apt did not install LeafGit; see the messages above." }

# A login shell, so the server and the agents get the PATH of your WSL user.
$command = "@echo off`r`nwsl.exe -d $Distro --cd `"%CD%`" -e bash -lc `"exec lgit \`"`$@\`"`" lgit %*`r`n"
[IO.File]::WriteAllText((Join-Path $InstallDir "lgit.cmd"), $command)
[IO.File]::WriteAllText((Join-Path $InstallDir "distro.txt"), $Distro)
if (-not $NoPath) {
    $path = [Environment]::GetEnvironmentVariable("Path", "User")
    if (($path -split ";") -notcontains $InstallDir) {
        [Environment]::SetEnvironmentVariable("Path", "$path;$InstallDir".TrimStart(";"), "User")
    }
}

Write-Host ""
Write-Host "Done. Open a new terminal and run:  lgit up   then open http://127.0.0.1:8765"
if (-not $NoPause) { Read-Host "Press Enter to close" | Out-Null }
exit 0
