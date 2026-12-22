# Release-candidate benchmark

Run on Linux, Python 3.11+, curl and a verified Fastget binary from a green build.

```sh
cargo build --release --locked
python3 benchmarks/rc/run.py --binary target/release/fastget --output-dir /tmp/fastget-rc
```

The output directory must not exist. The default matrix uses 64, 256, and 512 MiB uncapped, plus 64 and 256 MiB with an aggregate 128 MiB/s server cap. Every size/configuration compares ordinary curl plus separately timed SHA-256 with Fastget's normal resume-enabled 1/2/4/8-worker transfer; three repetitions are shuffled by seed 20261222. No network outside loopback is used. Each trial uses an independent temporary destination, includes process startup, verifies expected SHA-256 and exact size, and removes the output after validation. The deterministic indexed fixture from v2 is generated on demand. An independent checksum for every transfer is outside timing; curl includes its first independent checksum in its timed total. The latest release candidate reports median, min–max, throughput, requested/actual workers, retries and raw CSV. Context (binary SHA, version, platform, Python, curl, compiler when available, temp filesystem) is recorded.

The recovery exercise uses a 128 MiB deterministic fixture capped by the server at 32 MiB/s. The test reads only the committed manifest, interrupts the launched process after at least two recorded chunks, checks `status`, repeats the identical command, verifies bytes reused, final SHA, size and state cleanup. The first interval is interrupted deliberately, not a speed measurement.

CI runs the default matrix on Linux pull requests and uploads the result bundle. The production engine's HTTP read timeout is tested in the regular cross-platform integration tests. Simulated 429/503, truncated responses, changed validators, corrupt checkpoints, wrong SHA and path safety are covered by the regular test suite.

Do not equate these synthetic HTTP loopback times with WAN/download speeds, hardware disk performance or performance across all workloads. Temporary filesystem and shared runners vary. One real Windows pilot is not a release gate for all platforms.
