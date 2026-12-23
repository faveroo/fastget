# Install a tested beta build

Start at [GitHub Releases](https://github.com/faveroo/fastget/releases) and download the Windows x64 ZIP or Linux x64 tar.gz plus its adjacent `.sha256` file. Preview releases are candidates, not stable 1.0 releases. Use only the versioned assets from a release whose source commit and checksums you can verify. CI verifies each inner file hash, executable version/help, and local HTTP integration tests before uploading.

## Windows (PowerShell)

Replace the example version in the file name with the version in your artifact.

```powershell
$archive = "fastget-0.6.1-windows-x64.zip"
$expected = (Get-Content "$archive.sha256").Split(' ')[0]
if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne $expected) { throw "Archive checksum mismatch" }
if (Test-Path -LiteralPath fastget-portable) { throw "Choose a fresh extraction path" }
Expand-Archive -LiteralPath $archive -DestinationPath fastget-portable
Set-Location fastget-portable
Get-Content .\BUILD.json
foreach ($line in Get-Content .\SHA256SUMS) {
    $digest, $file = $line -split '  ', 2
    if ($file -notmatch '^[a-zA-Z0-9_.-]+$' -or $digest -notmatch '^[a-fA-F0-9]{64}$') { throw "Invalid checksum manifest" }
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $digest) { throw "File checksum mismatch: $file" }
}
.\fastget.exe --version
.\fastget.exe --help
```

No administrative install is required. Starting with 0.6.1-rc.3, the verified Windows ZIP also includes optional offline installation scripts. Older ZIPs remain portable.

### Install for your Windows user (Windows PowerShell 5.1 or PowerShell 7)

After verifying the outer ZIP, all its inner files (including the scripts), and the intended source commit using the procedure above, run:

```powershell
.\install.ps1
fastget --version
```

The script copies only the verified package to `%LOCALAPPDATA%\Programs\Fastget`, adds that folder once to your **user** PATH and updates the current PowerShell session. It preserves the existing PATH entries and raw registry value type, does not touch machine PATH, and requires no administrator access. You can also invoke `fastget --help` from newly opened terminals; if an already-running terminal application has inherited an old environment, restart it. If an existing `fastget` executable or shell command has precedence, the installer warns rather than replacing it; use the installed full path or review your command resolution.

The installer runs offline, does not alter PowerShell execution policy, and is not an Authenticode-signed MSI. If your policy does not allow the scripts, use the portable executable or an installation method approved by your organization. Integrity hashes alone do not authenticate a publisher; only run scripts obtained from a trusted release after checking its outer archive and member hashes.

To update, verify and extract the newer release to a new folder and run its `install.ps1` again. Reinstallation does not append duplicate PATH entries or overwrite an unrecognized directory. Close running Fastget processes first. The installer validates the previous package and refuses unexpected files; keep downloads outside the installation directory. If a file has been changed or added there, move it aside and restore the original verified package before updating or uninstalling.

From a directory outside the installed folder, run the installed uninstaller:

```powershell
& "$env:LOCALAPPDATA\Programs\Fastget\uninstall.ps1"
```

It removes the verified installation and the exact PATH entry it added, but does not remove an equivalent user PATH entry that existed before installation. Uninstall does not remove downloaded files, resume state, cache, or other user data. If the install directory contains unrecognized files, it refuses to remove it; move those files somewhere safe and retry.

### Portable mode

The executable can still be used directly from the verified extraction directory without running any installer, including older releases.

## Linux x64

```sh
archive=fastget-0.6.1-linux-x64.tar.gz
sha256sum -c "$archive.sha256" || exit 1
mkdir fastget-portable || exit 1
tar -xzf "$archive" -C fastget-portable
cd fastget-portable
cat BUILD.json
sha256sum -c SHA256SUMS || exit 1
./fastget --version
./fastget --help
```

Check that `BUILD.json` identifies the intended commit and platform; the run's source commit must match. Linux compatibility is validated on the CI runner, not every distribution. No macOS package is claimed yet. SHA-256 provides integrity, not proof of authenticity if an attacker controls the archive and checksum.

## First verified download on Linux

Run from the directory where you want to save the file, using the executable in your verified extracted directory (the example assumes that directory is the current one):

```sh
url=https://nodejs.org/dist/v24.11.1/node-v24.11.1-win-x64.zip
sha=5355ae6d7c49eddcfde7d34ac3486820600a831bf81dc3bdca5c8db6a9bb0e76
./fastget "$url" --sha256 "$sha"
# After interrupting the running command with Ctrl+C, use the identical URL and directory:
./fastget status --output node-v24.11.1-win-x64.zip
./fastget "$url" --sha256 "$sha" --json
```

Omitting `--output` requires RC4 or newer and saves the file using its original URL filename. For older releases or a custom local name, supply `--output node.zip` in both download commands and use `node.zip` for status. On installed Windows, run `fastget` in your desired download directory instead of `./fastget`. The example downloads an authorized public test artifact; it does not install Node.js. The expected digest comes from the [publisher checksum file](https://nodejs.org/dist/v24.11.1/SHASUMS256.txt). On either platform, the resume command is identical to the original download apart from optional JSON formatting. If the transfer already completed, Fastget will refuse to overwrite the destination instead of resuming.

## Rebuild a package from source

Check out the intended revision, then build and test it on the native platform with current stable Rust and Python 3.11+:

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
python3 scripts/package.py --binary target/release/fastget --target linux-x64 --commit "$(git rev-parse HEAD)" --output packages
```

On Windows use `python scripts/package.py --binary target/release/fastget.exe --target windows-x64 --commit (git rev-parse HEAD) --output packages`. The packaging step re-verifies every extracted file and tests the packaged executable. Build from a clean checkout: the recorded commit describes the source, not dirty changes. Compiler, runner and archive metadata may vary; this is a repeatable process, not a bit-for-bit reproducibility claim.

Alternatively, install from a trusted checked-out revision using `cargo install --path . --locked`.

CI artifacts expire after seven days. Versioned releases are the durable distribution channel. The public beta is intentionally not v1.0: see the remaining [release readiness criteria](release-readiness.md).
