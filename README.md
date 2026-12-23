# Fastget

A resumable, verifiable HTTP downloader in Rust for large files and automation.

- Parallel HTTP range requests (1–16 workers), with sequential fallback when ranges are unsupported.
- Checkpoints survive interruptions; verified chunks can be reused.
- SHA-256 integrity checks, bounded retries, optional rate limits and JSON output.

## Download and install

1. Open [GitHub Releases](https://github.com/faveroo/fastget/releases) and choose the Windows x64 ZIP (not the source-code archive) and its matching `.sha256` file. Linux x64 users: choose the tar.gz and follow the [Linux instructions](docs/install.md#linux-x64).
2. On Windows, follow the [checksum and extraction steps](docs/install.md#windows-powershell) before running anything.
3. On Windows, open PowerShell inside the extracted package (**v0.6.1-rc.3 or later**) and run:

```powershell
.\install.ps1
fastget --version
fastget --help
```

The installer registers the Fastget directory in your user PATH without administrator access. You can then use `fastget` from any directory. If an older terminal cannot find it, reopen your terminal application. If another command shadows it, inspect `Get-Command fastget`. If PowerShell policy blocks the installer, use portable mode; do not disable your organization's execution policy.

Prefer portable mode? Skip installation and use `.\fastget.exe` from the verified extracted folder (Linux: `./fastget`). To upgrade, verify and extract a newer release and run its installer again. See [uninstallation](docs/install.md#install-for-your-windows-user-windows-powershell-51-or-powershell-7) and the full installation guide.

**Public beta:** release candidates are not stable v1.0 releases. This Rust project is maintained at `faveroo/fastget` and is unrelated to other downloaders with the same name.

## Quick start

Open a terminal in the directory where you want to save the file. From **v0.6.1-rc.4**, the simplest command is:

```text
fastget URL
```

Fastget uses the original URL's safe filename in the current directory, so `fastget https://example.com/files/archive.zip` saves `archive.zip`. Add `--output custom.zip` to choose your own name or path (required on RC3 and earlier). For URLs without a safe filename, Fastget asks for an explicit destination. Query strings, redirects and server-supplied filenames never choose your local filename. See [destination rules](docs/cli.md#choosing-a-destination).

Fastget uses four workers by default, resumes eligible interrupted downloads automatically, and calculates the completed file's SHA-256. For integrity verification, supply a trusted expected digest.

For a concrete Windows PowerShell example, download the public Node.js archive with its [publisher's SHA-256](https://nodejs.org/dist/v24.11.1/SHASUMS256.txt) (this does not install Node.js):

```powershell
$url = "https://nodejs.org/dist/v24.11.1/node-v24.11.1-win-x64.zip"
$sha = "5355ae6d7c49eddcfde7d34ac3486820600a831bf81dc3bdca5c8db6a9bb0e76"
fastget $url --sha256 $sha
```

### Resume after interruption

Interrupt a running transfer with Ctrl+C. From the same directory, inspect its saved state and rerun the same command (optionally add JSON output). If you opened a new PowerShell session, set `$url` and `$sha` again first:

```powershell
fastget status --output node-v24.11.1-win-x64.zip
fastget $url --sha256 $sha --json
```

The server must support ranges and a strong validator for multipart resume. Fastget revalidates stored chunks. The JSON field `reused_bytes` tells you how many bytes were recovered; `sha256` is the completed file's digest. If a download already finished, Fastget refuses to overwrite it. A changed resource may need a fresh output path.

To practice with the example, add `--output node-resume.zip --max-rate 1048576` to both download commands (1 MiB/s) and use `node-resume.zip` for status. This gives you time to interrupt the transfer.

### Common options

| Option | Purpose |
| --- | --- |
| `--output PATH` | Optional custom destination; existing completed files are not overwritten. |
| `--workers N` | Parallel workers, 1–16 (default 4). |
| `--sha256 HEX` | Compare the completed file with a trusted digest. |
| `--max-rate BPS` | Limit the combined download rate in bytes per second. |
| `--json` | Machine-readable result, without terminal progress. |

For batch downloads, authentication, cache maintenance and additional commands, see the [CLI reference](docs/cli.md). Only execute downloaded files you trust.

## Development and performance

```sh
cargo build --release --locked
cargo test --locked
```

CI tests Windows, Linux and Rust 1.89; it also builds checksummed portable packages. In controlled benchmarks Fastget sometimes improves throughput on shared capped bandwidth, while curl was faster in uncapped cases. No universal speed claim is made. [Benchmarks and raw results](benchmarks/rc/results/linux-2026-12-22/README.md) · [Methodology](benchmarks/rc/README.md) · [Real Windows pilot](docs/pilot-2026-12-22.md).

## More

- [CLI reference](docs/cli.md): flags, JSON, authentication, manifests and cache.
- [Install and verify](docs/install.md) · [Security](docs/security.md)
- [MIT license](LICENSE) · [Report a security vulnerability](SECURITY.md)
- [Roadmap](docs/roadmap.md) · [Release readiness](docs/release-readiness.md) · [Changelog](CHANGELOG.md)
- Historical benchmarks: [v0.1](benchmarks/results/README.md), [v0.4](benchmarks/v2/results/README.md), [v0.5](benchmarks/v5/results/README.md).
