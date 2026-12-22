# Install a tested private build

Choose a successful [GitHub Actions run](https://github.com/faveroo/fastget/actions) for the intended revision and platform. Download `fastget-portable-windows-x64` or `fastget-portable-linux-x64`, then unpack the GitHub Actions outer ZIP into a fresh directory you control. Inside are a versioned package and its adjacent `.sha256`. CI has verified every inner file hash, the extracted executable's version and help, and a local HTTP integration suite before uploading it. The legacy bare executable artifacts are still available.

## Windows (PowerShell)

Replace the example version in the file name with the version in your artifact.

```powershell
$archive = "fastget-0.6.0-windows-x64.zip"
$expected = (Get-Content "$archive.sha256").Split(' ')[0]
if ((Get-FileHash $archive -Algorithm SHA256).Hash -ne $expected) { throw "Archive checksum mismatch" }
Expand-Archive $archive -DestinationPath fastget-portable
Set-Location fastget-portable
Get-Content .\BUILD.json
foreach ($line in Get-Content .\SHA256SUMS) {
    $digest, $file = $line -split '  ', 2
    if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $digest) { throw "File checksum mismatch: $file" }
}
.\fastget.exe --version
.\fastget.exe --help
```

No administrative install is required. To invoke it from any directory, add your own executable directory to your user PATH.

## Linux x64

```sh
archive=fastget-0.6.0-linux-x64.tar.gz
sha256sum -c "$archive.sha256" || exit 1
mkdir fastget-portable
tar -xzf "$archive" -C fastget-portable
cd fastget-portable
cat BUILD.json
sha256sum -c SHA256SUMS || exit 1
./fastget --version
./fastget --help
```

Check that `BUILD.json` identifies the intended commit and platform; the run's source commit must match. Linux compatibility is validated on the CI runner, not every distribution. No macOS package is claimed yet. SHA-256 provides integrity, not proof of authenticity if an attacker controls the archive and checksum.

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

Private CI artifacts expire after seven days. Versioned long-lived release assets should be published only after the pilot acceptance criteria are met and the project name/licensing and intended visibility are confirmed.
