# Runs against the actual Windows user's registry and filesystem on a disposable CI runner.
[CmdletBinding()]
param([Parameter(Mandatory)] [string] $Package)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-True($Condition, [string] $Message) {
    if (-not $Condition) { throw $Message }
}
function Expect-Failure([scriptblock] $Action, [string] $Message) {
    $failed = $false
    try { & $Action } catch { $failed = $true }
    Assert-True $failed $Message
}
function Read-RawPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    try {
        if ($null -eq $key -or 'Path' -notin $key.GetValueNames()) { return @{ present = $false; raw = ''; kind = $null } }
        return @{ present = $true
            raw = $key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            kind = $key.GetValueKind('Path') }
    } finally { if ($null -ne $key) { $key.Close() } }
}
function Set-RawPath([string] $Value, [Microsoft.Win32.RegistryValueKind] $Kind) {
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try { $key.SetValue('Path', $Value, $Kind) } finally { $key.Close() }
}
function Clear-RawPath {
    $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try { $key.DeleteValue('Path', $false) } finally { $key.Close() }
}
function Assert-Path([string] $Expected, [Microsoft.Win32.RegistryValueKind] $Kind) {
    $current = Read-RawPath
    Assert-True ($current.present -and $current.raw -ceq $Expected -and $current.kind -eq $Kind) 'User PATH or registry type changed unexpectedly.'
}
$local = [Environment]::GetFolderPath('LocalApplicationData')
$parent = Join-Path $local 'Programs'
$dest = Join-Path $parent 'Fastget'
$install = Join-Path $Package 'install.ps1'
$uninstall = Join-Path $Package 'uninstall.ps1'
$exe = Join-Path $dest 'fastget.exe'
$original = Read-RawPath
$originalProcess = [string] $env:Path
$machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
$originalLocation = Get-Location
$fixture = Join-Path ([IO.Path]::GetTempPath()) ('fastget-installer-test-' + [Guid]::NewGuid().ToString('N'))
$initialOwnedDirectories = if (Test-Path -LiteralPath $parent) { @(Get-ChildItem -LiteralPath $parent -Directory -Force -Filter '.fastget-*' | Select-Object -ExpandProperty Name) } else { @() }
$initialOwnedNames = ($initialOwnedDirectories | Sort-Object) -join ';'
$shell = if ($PSVersionTable.PSEdition -eq 'Desktop') { 'powershell.exe' } else { 'pwsh' }
$expectedVersion = 'fastget ' + (Get-Content -LiteralPath (Join-Path $Package 'BUILD.json') -Raw | ConvertFrom-Json).version
if (Test-Path -LiteralPath $dest) { throw 'Installer test requires an isolated Windows user with no existing Fastget installation.' }

try {
    $null = New-Item -Path $fixture -ItemType Directory
    Set-Location -LiteralPath $fixture
    $sentinel = '%USERPROFILE%\unrelated tools;;C:\another-tool;'
    Set-RawPath $sentinel ExpandString

    # Reject an unowned directory; do not overwrite or recursively delete.
    $null = New-Item -Path $dest -ItemType Directory -Force
    Set-Content -LiteralPath (Join-Path $dest 'unrelated.txt') -Value 'keep me'
    Expect-Failure { & $install } 'Installer accepted an unowned destination.'
    Assert-True (Test-Path -LiteralPath (Join-Path $dest 'unrelated.txt')) 'Unowned file was removed.'
    Assert-Path $sentinel ExpandString
    Remove-Item -LiteralPath (Join-Path $dest 'unrelated.txt')
    [IO.Directory]::Delete($dest, $false)

    # Junction destination must not redirect installation into another folder.
    $target = Join-Path $fixture 'junction-target'
    $null = New-Item -Path $target -ItemType Directory
    Set-Content -LiteralPath (Join-Path $target 'keep.txt') -Value 'keep this'
    $null = New-Item -ItemType Junction -Path $dest -Target $target
    Expect-Failure { & $install } 'Installer accepted a junction destination.'
    Assert-True ((Get-Content -LiteralPath (Join-Path $target 'keep.txt')) -eq 'keep this') 'Junction target changed.'
    Assert-Path $sentinel ExpandString
    [IO.Directory]::Delete($dest, $false)

    # Reject tampering before writing to the intended installation / user PATH.
    $license = Join-Path $Package 'LICENSE'
    $saved = [IO.File]::ReadAllBytes($license)
    try {
        Add-Content -LiteralPath $license -Value 'test checksum corruption'
        Expect-Failure { & $install } 'Installer accepted tampered package.'
        Assert-True (-not (Test-Path -LiteralPath $dest)) 'Tamper refusal created an installation.'
        Assert-Path $sentinel ExpandString
    } finally { [IO.File]::WriteAllBytes($license, $saved) }

    & $install
    Assert-Path "$sentinel;$dest" ExpandString
    Assert-True ((Get-Command fastget).Source -eq $exe) 'Fastget not resolved from another current directory.'
    Assert-True ((& fastget --version) -eq $expectedVersion) 'Installed executable version differs.'
    $child = & $shell -NoProfile -NonInteractive -Command 'fastget --version'
    Assert-True ($LASTEXITCODE -eq 0 -and $child -eq $expectedVersion) 'New process could not invoke installed Fastget.'

    & $install
    Assert-Path "$sentinel;$dest" ExpandString
    Assert-True ((& fastget --version) -eq $expectedVersion) 'Repeat installation did not work.'

    # Test replacement with another internally consistent (synthetic) package.
    $upgrade = Join-Path $fixture 'upgrade'
    $null = New-Item -Path $upgrade -ItemType Directory
    foreach ($file in Get-ChildItem -LiteralPath $Package -File) {
        Copy-Item -LiteralPath $file.FullName -Destination $upgrade
    }
    $readme = Join-Path $upgrade 'README.md'
    Add-Content -LiteralPath $readme -Value 'synthetic installer upgrade test'
    $hash = (Get-FileHash -LiteralPath $readme -Algorithm SHA256).Hash.ToLowerInvariant()
    $checksums = Join-Path $upgrade 'SHA256SUMS'
    $lines = Get-Content -LiteralPath $checksums | ForEach-Object {
        if ($_ -match '  README\.md$') { "$hash  README.md" } else { $_ }
    }
    [IO.File]::WriteAllLines($checksums, [string[]] $lines, [Text.Encoding]::ASCII)
    & (Join-Path $upgrade 'install.ps1')
    Assert-Path "$sentinel;$dest" ExpandString
    Assert-True ((Get-FileHash -LiteralPath (Join-Path $dest 'README.md')).Hash -eq $hash) 'Upgrade did not replace the verified package.'

    # Uninstall refuses unknown contents rather than deleting unrelated files.
    $extra = Join-Path $dest 'local-notes.txt'
    Set-Content -LiteralPath $extra -Value 'unrelated file'
    Expect-Failure { & $uninstall } 'Uninstall accepted an unexpected installed file.'
    Assert-True ((Get-Content -LiteralPath $extra) -eq 'unrelated file') 'Unexpected installed file was removed.'
    Assert-Path "$sentinel;$dest" ExpandString
    Remove-Item -LiteralPath $extra
    & (Join-Path $dest 'uninstall.ps1')
    Assert-True (-not (Test-Path -LiteralPath $dest)) 'Uninstall did not remove its verified directory.'
    Assert-Path $sentinel ExpandString
    Assert-True (-not ($env:Path.Split(';') -contains $dest)) 'Current process still has installer-owned PATH.'
    & $uninstall
    Assert-Path $sentinel ExpandString

    # Existing equivalent PATH entry is kept exactly, including type and variables.
    $existing = '%LOCALAPPDATA%\Programs\fastget\;C:\unrelated'
    Set-RawPath $existing ExpandString
    & $install
    Assert-Path $existing ExpandString
    & $uninstall
    Assert-Path $existing ExpandString

    # The installer sets a newly-created PATH and removes it again on uninstall.
    Clear-RawPath
    & $install
    Assert-Path $dest ExpandString
    & $uninstall
    Assert-True (-not (Read-RawPath).present) 'Uninstall failed to restore absent PATH.'

    # Preserve a literal REG_SZ value and detect command shadowing without taking precedence.
    Set-RawPath 'C:\keep-me' String
    function fastget { 'conflicting function' }
    $conflict = @()
    & $install -WarningVariable conflict
    Assert-True (($conflict -join [Environment]::NewLine) -match 'shadow Fastget') 'Command conflict was not reported.'
    Assert-True ((fastget) -eq 'conflicting function') 'Installer hijacked another command.'
    Remove-Item Function:\fastget
    Assert-Path "C:\keep-me;$dest" String
    & $uninstall
    Assert-Path 'C:\keep-me' String
    Assert-True ([Environment]::GetEnvironmentVariable('Path', 'Machine') -ceq $machine) 'Machine PATH was changed.'
    $finalOwnedNames = (Get-ChildItem -LiteralPath $parent -Directory -Force -Filter '.fastget-*' | Select-Object -ExpandProperty Name | Sort-Object) -join ';'
    Assert-True ($finalOwnedNames -ceq $initialOwnedNames) 'Successful installations left staging or retired directories.'
    Write-Host ('PowerShell version: ' + $PSVersionTable.PSVersion)
    Write-Host 'Windows installer checks passed: tamper refusal, unowned directory, user PATH, new process, repeat, upgrade, uninstall, unknown file, equivalent preexisting path, absent path, command conflict, machine PATH.'
} finally {
    Set-Location -LiteralPath $originalLocation.Path
    # Restore the exact original registry value and process PATH even if a check throws.
    if ($original.present) { Set-RawPath $original.raw $original.kind } else { Clear-RawPath }
    $env:Path = $originalProcess
    if (Test-Path -LiteralPath $fixture) {
        # Only CI-created test fixture; the actual installed directory is never recursively removed.
        Remove-Item -LiteralPath $fixture -Recurse -Force
    }
}
