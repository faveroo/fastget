# Install a tested private build

Start at [GitHub Releases](https://github.com/faveroo/fastget/releases) and download the Windows x64 ZIP or Linux x64 tar.gz plus its adjacent `.sha256` file. The repository is private; sign in with authorized access. Preview releases are candidates, not stable 1.0 releases. If no release is available, choose a successful [GitHub Actions run](https://github.com/faveroo/fastget/actions), download `fastget-portable-windows-x64` or `fastget-portable-linux-x64`, and unpack the GitHub Actions outer ZIP into a fresh directory you control; inside are the versioned package and adjacent `.sha256`. CI verifies each inner file hash, executable version/help, and local HTTP integration tests before uploading.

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

No administrative install is required. To invoke it from any directory, add your own executable directory to your user PATH.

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

Run from the verified extracted directory:

```sh
url=https://nodejs.org/dist/v24.11.1/node-v24.11.1-win-x64.zip
sha=5355ae6d7c49eddcfde7d34ac3486820600a831bf81dc3bdca5c8db6a9bb0e76
./fastget "$url" --output node.zip --workers 4 --sha256 "$sha"
# After interrupting the running command with Ctrl+C, use the identical path and URL:
./fastget status --output node.zip
./fastget "$url" --output node.zip --workers 4 --sha256 "$sha" --json
```

The example downloads an authorized public test artifact; it does not install Node.js. The expected digest comes from the [publisher checksum file](https://nodejs.org/dist/v24.11.1/SHASUMS256.txt). On either platform, the resume command is identical to the original download apart from optional JSON formatting. If the transfer already completed, Fastget will refuse to overwrite the destination instead of resuming.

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

Private CI artifacts expire after seven days. An explicitly authorized private prerelease may provide versioned packages for testing. Public or stable releases require the remaining pilot acceptance criteria and confirmation of the project name, licensing and intended visibility.
