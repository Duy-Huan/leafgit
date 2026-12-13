# Remove LeafGit from its WSL distribution and the `lgit` command from Windows. The
# distribution, your papers and your settings stay.
param(
    [string]$InstallDir = $PSScriptRoot,
    [string]$Wsl = "wsl.exe",
    [switch]$NoPath
)

$record = Join-Path $InstallDir "distro.txt"
if (Test-Path $record) {
    $distro = (Get-Content $record -Raw).Trim()
    if ($distro -match '^[A-Za-z0-9._-]+$') {
        & $Wsl -d $distro -e bash -lc "lgit down"
        & $Wsl -d $distro -u root -e apt-get remove -y leafgit
        if ($LASTEXITCODE -ne 0) {
            Write-Host "LeafGit is still installed in ${distro}: sudo apt remove leafgit"
        }
    }
}
Remove-Item -Force -ErrorAction SilentlyContinue $record, (Join-Path $InstallDir "lgit.cmd")
if (-not $NoPath) {
    $path = [Environment]::GetEnvironmentVariable("Path", "User")
    $kept = ($path -split ";" | Where-Object { $_ -and $_ -ne $InstallDir }) -join ";"
    [Environment]::SetEnvironmentVariable("Path", $kept, "User")
}
exit 0
