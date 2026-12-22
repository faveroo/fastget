# Fastget

A resumable, verifiable HTTP download engine in Rust for large artifacts and automation.

## Get started

Install current stable Rust, clone this repository, then run:

```sh
cargo build --release --locked
cargo run --release --locked -- https://example.com/archive.zip -o archive.zip -w 4
```

Replace the example URL with a file you are authorized to download. Use `--sha256 EXPECTED_DIGEST` when the publisher provides a trusted 64-character SHA-256 digest.

```sh
fastget URL -o archive.zip --workers 8 --adaptive --json
fastget URL -o archive.zip --workers 4 --max-rate 10485760
fastget manifest manifest.json --output-dir downloads --cache-dir cache --jobs 2 --json
```

After building, use `cargo install --path . --locked` to put the CLI on your PATH (or run the executable from `target/release`). The first command reports a machine-readable result; the second paces file consumption at 10 MiB/s across workers of that download. The third processes a manifest with required hashes and an optional content-addressed local cache. See [manifest format](examples/manifest.json) (replace the sample URL and dummy hash).

## Behavior

- Range support is probed; strong ETags and exact content ranges protect against mixed versions. If the server lacks a usable validator or ignores ranges, the engine uses a single full transfer.
- Resume is on by default for compatible range servers. Completed chunks and their hashes are checkpointed, then revalidated on restart. Repeat the same command after an interruption. A changed resource or URL may require a fresh output/state. Use `--no-resume` for a disposable transfer.
- HTTP retries are bounded. Adaptive mode starts conservatively, increases workers only when observed throughput improves, and reduces workers after congestion; `--workers` is a ceiling. When a fixed rate cap is enabled the engine uses fixed concurrency.
- On successful transfers, the final SHA-256 and byte count are reported; a provided expected digest must match before publication. Existing outputs are not overwritten. Use `--json` for scripts.
- Manifest jobs limit concurrent files; each file has its own worker ceiling. Cache hits are rehashed and copied safely, never treated as trusted merely because the name matches. Keep cache/output roots separate; a corrupt cache entry is not trusted or automatically overwritten.

## Manage downloads and credentials

```sh
fastget status --output archive.zip
fastget discard --output archive.zip --yes
fastget cache list --cache-dir cache --json
fastget cache clean --cache-dir cache --sha256 DIGEST --yes
fastget --url-env FASTGET_URL --output archive.zip --sha256 EXPECTED_DIGEST
fastget https://example.com/archive.zip --output archive.zip --bearer-env FASTGET_TOKEN --sha256 EXPECTED_DIGEST
```

Discard removes the saved partial data only; it does not remove a completed output. Cache clean removes the exact digest entry only. The status command reports recorded parts; bytes are revalidated during resume. TTY progress estimates transfer time and may show 100% while final verification is still running.

Signed URLs and bearer tokens can come from environment variables rather than command-line arguments; never paste actual secrets into a manifest. Bearer authentication requires HTTPS, permits only same-origin redirects, and requires a trusted expected SHA-256 for persistent resume. Use `--no-resume` to opt out. See the [CLI reference](docs/cli.md) for stdin authentication and details.

## Performance architecture

The transfer uses bounded write buffers (up to 256 KiB per worker). Multipart mode always computes the final SHA-256; persistent resume additionally hashes each checkpoint. The final scan uses a bounded 1 MiB buffer. No integrity check is skipped to improve timings.

## Verification and benchmarks

The [release-candidate matrix](benchmarks/rc/README.md) measures fresh resumable transfers with 1/2/4/8 workers and interruption recovery. The [private Windows pilot](docs/pilot-2026-12-22.md) verifies real-file recovery without a speed claim. These are not public release approvals.

```sh
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo build --release --locked
python3 tests/cli_integration.py target/release/fastget
python3 tests/roadmap_integration.py target/release/fastget
python3 tests/performance_integration.py target/release/fastget
python3 tests/usability_integration.py target/release/fastget
```

On Windows, use `target/release/fastget.exe` and `python`. Test tooling uses Python 3.11+. CI validates Linux and Windows and produces executable artifacts with SHA-256 files.

The [historical v0.1 results](benchmarks/results/README.md) used local HTTP and tmpfs on commit `c409707df6678f1e021e826b0556e199251291ba` (check out that revision to reproduce the original harness and binary). They showed 7.81× speedup for 64 MiB with a 16 MiB/s cap **per response**, not a shared network. These are synthetic results, not WAN or physical disk claims. The [v0.4 benchmark report](benchmarks/v2/results/README.md) records 129 successful, independently verified transfers on synthetic loopback: 1 MiB to 1 GiB, a shared bandwidth cap, simulated request latency, and process interruption/recovery.

At 256 MiB and a 64 MiB/s shared server cap, the four-worker downloader took 4.37 s versus curl's 4.55 s (median). On uncapped 1 GiB, curl was faster (0.49 s vs. 0.99 s for Fastget one worker). Fastget hashes internally as part of transfer; curl's independent verification is outside its measured duration. Resuming from verified chunks trades some retransmission for representation and per-chunk checks. Throughput alone does not establish superiority.

Reproduce the comparison on Linux using:

```sh
python3 benchmarks/v2/run.py --binary target/release/fastget --large --resume-test
```

Raw observations: [CSV](benchmarks/v2/results/runs.csv).

The [v0.5 comparative results](benchmarks/v5/results/README.md) measured all clients with final SHA-256 verification included. At 1 GiB with four workers and no shared cap, v0.5 took 1.566 s versus v0.4's 2.447 s, curl plus SHA-256's 1.795 s and aria2 plus SHA-256's 2.332 s. On a shared 256 MiB/s cap, v0.5 took 5.054 s versus v0.4's 5.342 s. The initial sequential regression was not reproduced in a seven-pair follow-up (median 1.568 s to 0.925 s), but host variability is substantial. See the [reproduction harness](benchmarks/v5/) and raw runs, including fresh resume-enabled tests. All 137 measured outputs matched size and SHA-256. See the [changelog](CHANGELOG.md) for release changes.

See the [CLI reference](docs/cli.md), [security and reliability](docs/security.md), [product roadmap](docs/roadmap.md), [pilot criteria](docs/pilot.md), [install guide](docs/install.md), and [release readiness](docs/release-readiness.md).
