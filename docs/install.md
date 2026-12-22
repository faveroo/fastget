# Install a tested private build

The repository's [GitHub Actions runs](https://github.com/faveroo/fastget/actions) publish Windows and Linux x64 executable artifacts for successful CI jobs. Each contains the binary and `SHA256SUMS`. Select a successful run for the intended revision, download the matching OS artifact, and extract the archive into a directory you control.

## Windows (PowerShell)

```powershell
Get-FileHash .\fastget.exe -Algorithm SHA256
Get-Content .\SHA256SUMS
.\fastget.exe --version
.\fastget.exe --help
```

Compare the digest of the executable with the corresponding line in the file. No administrative install is required. To invoke it from any directory, add your own executable directory to your user PATH.

## Linux

```sh
sha256sum -c SHA256SUMS
chmod +x fastget
./fastget --version
./fastget --help
```

Alternatively, from a checked-out revision with the current stable Rust compiler, use `cargo install --path . --locked`. Do not install executables obtained from an untrusted URL. SHA-256 supplied by the same untrusted source is not proof of authenticity.

Private CI artifacts expire after seven days. Versioned long-lived release assets should be published only after the pilot acceptance criteria are met and the project name/licensing and intended visibility are confirmed.
