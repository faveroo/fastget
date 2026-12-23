# Remove only an installation created by Fastget's user-level installer.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'install.ps1') -Uninstall
