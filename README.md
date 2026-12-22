# Fastget

A lightweight, local-first HTTP multipart download engine and command-line tool in Rust.

## Getting started

Install a current stable Rust toolchain, then build and run:

```sh
cargo build --release --locked
cargo run --release --locked -- https://example.com/archive.zip -o archive.zip -w 4
```

Use `--workers 1` for sequential downloads. The default is four workers (CLI limit: 16). The URL must be a direct HTTP(S) file endpoint; redirects are intentionally rejected. Existing destination files are never overwritten.

## How it works

Fastget probes the server with `Range: bytes=0-0`. If the server supports byte ranges and supplies a strong ETag, it splits the file into disjoint ranges and streams them concurrently into a staged file. It checks HTTP status, range boundaries, representation identity, and byte counts before publishing that file. When the server ignores the range or lacks a usable validator, it downloads sequentially. Downloads do not require loading the entire file into RAM.

Parallel transfers may help when connection throughput is individually limited, but will not exceed the shared network or disk bottleneck. See the reproducible benchmark harness in [benchmarks/](benchmarks/).

## Verification

```sh
cargo test --locked
cargo build --release --locked
python3 tests/cli_integration.py target/release/fastget
python3 benchmarks/run.py --binary target/release/fastget
```

On Windows, use `target/release/fastget.exe`. Python 3.11+ is required for the local fixtures.

## Scope

CLI-first v0.1. Resume/pause, persistent metadata, progress UI, redirect policy and retry/backoff are candidates for a later release. Transfer checks validate the HTTP response; they are not a cryptographic authenticity check against a trusted digest. The benchmark and integration fixture compare actual file bytes.
