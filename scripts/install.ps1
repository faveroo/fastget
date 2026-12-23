# Install or remove a verified, per-user Fastget package without elevation.
[CmdletBinding()]
param([switch] $Uninstall)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$packageFiles = @(
    'fastget.exe', 'README.md', 'CHANGELOG.md', 'INSTALL.md', 'SECURITY.md',
    'SECURITY-PRACTICES.md', 'LICENSE', 'THIRD_PARTY_NOTICES.txt', 'BUILD.json',
    'install.ps1', 'uninstall.ps1'
)
$manifestName = 'SHA256SUMS'
$stateName = '.fastget-install.json'
$local = [Environment]::GetFolderPath('LocalApplicationData')
if ([string]::IsNullOrWhiteSpace($local) -or $local.Contains(';')) {
    throw 'A local application-data directory without semicolons is required.'
}
$parent = Join-Path $local 'Programs'
$destination = Join-Path $parent 'Fastget'

function Assert-OrdinaryItem([string] $Path, [bool] $Directory) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.PSIsContainer -ne $Directory -or
        ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unexpected file type or link: $Path"
    }
}

function Assert-Package([string] $Directory) {
    Assert-OrdinaryItem $Directory $true
    $manifest = Join-Path $Directory $manifestName
    Assert-OrdinaryItem $manifest $false
    if ((Get-Item -LiteralPath $manifest).Length -gt 65536) {
        throw 'Oversized package checksum manifest.'
    }
    $seen = @{}
    foreach ($line in Get-Content -LiteralPath $manifest) {
        if ($line -notmatch '^([a-fA-F0-9]{64})  ([A-Za-z0-9_.-]+)$') {
            throw 'Malformed package checksum manifest.'
        }
        $digest = $Matches[1]
        $name = $Matches[2]
        if ($name -cnotin $packageFiles -or $seen.ContainsKey($name)) {
            throw "Unexpected or duplicate checksum entry: $name"
        }
        $seen[$name] = $true
        $path = Join-Path $Directory $name
        Assert-OrdinaryItem $path $false
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $digest) {
            throw "Package checksum mismatch: $name"
        }
    }
    if ($seen.Count -ne $packageFiles.Count) {
        throw 'Missing checksum entries.'
    }
    $build = Get-Content -Raw -LiteralPath (Join-Path $Directory 'BUILD.json') | ConvertFrom-Json
    if ($build.name -cne 'fastget' -or $build.target -cne 'windows-x64' -or
        $build.version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$' -or
        $build.commit -notmatch '^[0-9a-f]{40}$') {
        throw 'Unexpected package build metadata.'
    }
}

function Read-InstalledState([string] $Directory) {
    Assert-Package $Directory
    $allowed = $packageFiles + @($manifestName, $stateName)
    foreach ($entry in Get-ChildItem -LiteralPath $Directory -Force) {
        if ($entry.Name -cnotin $allowed) {
            throw "Unexpected item in installation; move it somewhere safe first: $($entry.FullName)"
        }
    }
    $statePath = Join-Path $Directory $stateName
    Assert-OrdinaryItem $statePath $false
    if ((Get-Item -LiteralPath $statePath).Length -gt 1024) {
        throw 'Invalid installation record.'
    }
    $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
    if ($state.schema -ne 1 -or $state.ownsPath -isnot [bool] -or
        $state.createdPathValue -isnot [bool]) {
        throw 'Invalid installation record.'
    }
    return $state
}

function Remove-VerifiedDirectory([string] $Directory) {
    # Never recursively delete; only files of the verified installation.
    $null = Read-InstalledState $Directory
    foreach ($name in $packageFiles + @($manifestName, $stateName)) {
        Remove-Item -LiteralPath (Join-Path $Directory $name) -Force
    }
    [IO.Directory]::Delete($Directory, $false)
}

function Normalize-Entry([string] $Entry) {
    try {
        $value = [Environment]::ExpandEnvironmentVariables($Entry.Trim().Trim('"'))
        if (-not [IO.Path]::IsPathRooted($value)) { return $null }
        return [IO.Path]::GetFullPath($value).TrimEnd('\', '/')
    } catch {
        return $null
    }
}

function Contains-Destination([string] $Value) {
    foreach ($entry in $Value.Split(';')) {
        if ((Normalize-Entry $entry) -eq $destination) { return $true }
    }
    return $false
}

function Append-Destination([string] $Value) {
    if ([string]::IsNullOrEmpty($Value)) { return $destination }
    return "$Value;$destination"
}

function Remove-Destination([string] $Value) {
    # Remove one exact entry written by this installer, not manually added variants.
    $entries = [Collections.Generic.List[string]]::new()
    $entries.AddRange([string[]] $Value.Split(';'))
    for ($index = $entries.Count - 1; $index -ge 0; $index--) {
        if ($entries[$index] -ceq $destination) {
            $entries.RemoveAt($index)
            break
        }
    }
    return ($entries -join ';')
}

function Read-UserPath {
    $registry = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
    try {
        if ($null -eq $registry -or 'Path' -notin $registry.GetValueNames()) {
            return @{ exists = $false; value = ''; kind = [Microsoft.Win32.RegistryValueKind]::ExpandString }
        }
        $kind = $registry.GetValueKind('Path')
        if ($kind -notin @([Microsoft.Win32.RegistryValueKind]::String, [Microsoft.Win32.RegistryValueKind]::ExpandString)) {
            throw 'User PATH is not a string registry value.'
        }
        $value = $registry.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        return @{ exists = $true; value = [string] $value; kind = $kind }
    } finally {
        if ($null -ne $registry) { $registry.Close() }
    }
}

function Write-UserPath($Old, [string] $Value, [bool] $DeleteEmpty) {
    if ($Value -ceq $Old.value -and -not ($DeleteEmpty -and $Old.exists -and $Value -eq '')) {
        return
    }
    if ($Value.Length -gt 32760) { throw 'User PATH would be too long.' }
    # Do not clobber a concurrent edit made since reading the registry.
    $current = Read-UserPath
    if ($current.exists -ne $Old.exists -or $current.kind -ne $Old.kind -or $current.value -cne $Old.value) {
        throw 'User PATH changed during installation; retry.'
    }
    $registry = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
    try {
        if ($DeleteEmpty -and $Value -eq '') {
            $registry.DeleteValue('Path', $false)
        } else {
            $registry.SetValue('Path', $Value, $Old.kind)
        }
    } finally {
        $registry.Close()
    }
    # Notify Explorer and other listeners that the user environment changed.
    try {
        if (-not ('FastgetSetup.EnvNotice' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace FastgetSetup {
    public static class EnvNotice {
        [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern IntPtr SendMessageTimeout(IntPtr hwnd, UInt32 msg, UIntPtr wParam,
            string lParam, UInt32 flags, UInt32 timeout, out UIntPtr result);
    }
}
'@
        }
        $result = [UIntPtr]::Zero
        $null = [FastgetSetup.EnvNotice]::SendMessageTimeout([IntPtr]65535, 0x1A, [UIntPtr]::Zero,
            'Environment', 2, 1000, [ref] $result)
    } catch {
        Write-Warning 'PATH was saved, but environment notification failed. Sign out and back in if a new terminal cannot find Fastget.'
    }
}

function New-PrivateStage {
    $path = Join-Path $parent ('.fastget-stage-' + [Guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $path) { throw 'Staging directory already exists.' }
    $null = New-Item -ItemType Directory -Path $path
    return $path
}

function Retire-Directory([string] $Path) {
    $backup = Join-Path $parent ('.fastget-retired-' + [Guid]::NewGuid().ToString('N'))
    [IO.Directory]::Move($Path, $backup)
    return $backup
}

function Remove-Retired([string] $Path) {
    if (-not $Path) { return }
    try {
        Remove-VerifiedDirectory $Path
    } catch {
        Write-Warning "Could not fully remove retired installation at $Path. Inspect it manually: $_"
    }
}

function Invoke-Uninstall {
    if (-not (Test-Path -LiteralPath $destination)) {
        Write-Host 'Fastget is not installed by this installer.'
        return
    }
    $state = Read-InstalledState $destination
    $old = Read-UserPath
    $updated = $old.value
    if ($state.ownsPath) { $updated = Remove-Destination $old.value }
    $retired = Retire-Directory $destination
    try {
        if ($updated -cne $old.value) {
            Write-UserPath $old $updated $state.createdPathValue
        }
    } catch {
        [IO.Directory]::Move($retired, $destination)
        throw
    }
    if ($state.ownsPath) {
        $env:Path = Remove-Destination ([string] $env:Path)
    }
    Remove-Retired $retired
    Write-Host 'Fastget installation and its installer-added PATH entry removed.'
}

function Invoke-Install {
    Assert-Package $PSScriptRoot
    $old = Read-UserPath
    $state = @{ schema = 1; ownsPath = $false; createdPathValue = $false }
    $existing = Test-Path -LiteralPath $destination
    if ($existing) {
        $previous = Read-InstalledState $destination
        $state.ownsPath = $previous.ownsPath
        $state.createdPathValue = $previous.createdPathValue
    }
    if ((Normalize-Entry $PSScriptRoot) -eq $destination) {
        throw 'Run install.ps1 from a freshly extracted release, not the installed directory.'
    }
    $updated = $old.value
    if (-not (Contains-Destination $old.value)) {
        $updated = Append-Destination $old.value
        $state.ownsPath = $true
        $state.createdPathValue = -not $old.exists
    }
    $stage = New-PrivateStage
    $retired = $null
    $promoted = $false
    try {
        foreach ($name in $packageFiles + @($manifestName)) {
            Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination (Join-Path $stage $name)
        }
        [IO.File]::WriteAllText((Join-Path $stage $stateName), ($state | ConvertTo-Json -Compress))
        $null = Read-InstalledState $stage
        if ($existing) { $retired = Retire-Directory $destination }
        [IO.Directory]::Move($stage, $destination)
        $promoted = $true
        Write-UserPath $old $updated $false
    } catch {
        # Restore the previous installation when publication or PATH update fails.
        if ($promoted) { [IO.Directory]::Move($destination, $stage) }
        if ($retired) { [IO.Directory]::Move($retired, $destination) }
        if (Test-Path -LiteralPath $stage) {
            # An incomplete staging directory may lack a full manifest. Leave it
            # untouched rather than performing any unverified recursive deletion.
            Write-Warning "Unpublished staging files remain at $stage."
        }
        throw
    }
    Remove-Retired $retired
    if (-not (Contains-Destination ([string] $env:Path))) {
        $env:Path = Append-Destination ([string] $env:Path)
    }
    Write-Host "Fastget installed at $destination"
    $resolved = Get-Command fastget -ErrorAction SilentlyContinue
    if ($null -eq $resolved -or $resolved.CommandType -ne 'Application' -or
        $resolved.Source -ne (Join-Path $destination 'fastget.exe')) {
        Write-Warning "Another command may shadow Fastget. Run '$destination\fastget.exe' or review your PATH."
    } else {
        Write-Host 'Use fastget --help from any directory.'
    }
}

# The fixed destination is under the current user only. Do not follow junctions.
Assert-OrdinaryItem $local $true
if (-not (Test-Path -LiteralPath $parent)) {
    if ($Uninstall) { Write-Host 'Fastget is not installed by this installer.'; return }
    $null = New-Item -ItemType Directory -Path $parent
}
Assert-OrdinaryItem $parent $true
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$mutex = [Threading.Mutex]::new($false, "Local\FastgetSetup-$sid")
$locked = $false
try {
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another Fastget installation is in progress.' }
    if ($Uninstall) { Invoke-Uninstall } else { Invoke-Install }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
