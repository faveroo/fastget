# Fastget

A resumable, verifiable HTTP downloader in Rust for large files and automation.

- Parallel HTTP range requests (1–16 workers), with sequential fallback when ranges are unsupported.
- Checkpoints survive interruptions; verified chunks can be reused.
- SHA-256 integrity checks, bounded retries, optional rate limits and JSON output.

## Download

Get the Windows x64 ZIP or Linux x64 tar.gz from [GitHub Releases](https://github.com/faveroo/fastget/releases), plus its matching `.sha256` file. Extract only after verifying the package hash, then validate the included `SHA256SUMS`. See the [step-by-step install guide](docs/install.md). No administrator privileges are needed. Use the ZIP as-is, or run the included Windows installer (0.6.1-rc.3 and later) for a persistent per-user PATH.

**Public beta:** release candidates are not stable v1.0 releases. This Rust project is maintained at `faveroo/fastget` and is unrelated to other downloaders with the same name.

## Quick start (Windows PowerShell)

For installer-enabled releases, open PowerShell in the verified extracted package and run:

```powershell
.\install.ps1
fastget --version
fastget --help
```

The optional installer adds `%LOCALAPPDATA%\Programs\Fastget` to your user PATH without administrator access. The portable executable still works without installation (`.\fastget.exe`), including older release candidates.

Try this authorized public Node.js archive with its [publisher's SHA-256](https://nodejs.org/dist/v24.11.1/SHASUMS256.txt):

```powershell
$url = "https://nodejs.org/dist/v24.11.1/node-v24.11.1-win-x64.zip"
$sha = "5355ae6d7c49eddcfde7d34ac3486820600a831bf81dc3bdca5c8db6a9bb0e76"
fastget $url --output node.zip --workers 4 --sha256 $sha
```

To resume, interrupt with Ctrl+C while downloading; then run the **same command** from the same directory:

```powershell
fastget status --output node.zip
fastget $url --output node.zip --workers 4 --sha256 $sha --json
```

A compatible server must support ranges and a strong validator. Fastget revalidates saved chunks, never overwrites completed files, and rejects a final checksum mismatch. A changed resource may require a fresh destination. The JSON result includes `reused_bytes` and `sha256`.

Without Windows installation, run `.\fastget.exe` from the extracted folder instead of `fastget`. On Linux, use `./fastget`; the [install guide](docs/install.md) includes native examples. Run the platform-specific executable with `--help` for all options. Do not execute downloaded files unless you trust their publisher.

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
