# Integrity-checked comparison: Fastget, curl, aria2

This benchmark complements the [candidate suite](../rc/README.md). It uses one deterministic HTTP fixture (v2), generated locally on demand; the listener binds only to `127.0.0.1`. There are 60 randomized, sequential trials: 16/64 MiB, uncapped or one aggregate 32 MiB/s server cap, three repetitions, curl with one connection, and Fastget/aria2 with requested concurrency of one or four.

## Reproduce on Linux

Python 3.11+, curl, aria2c, GNU time and sha256sum are required. Obtain the tools from a trusted package source, e.g. the signed Ubuntu repositories. No tool is downloaded by the harness. Each client starts in an isolated temporary directory, receives only a loopback URL, has no inherited proxy or credential environment, and has a 45-second process-group timeout. No release or application source code changes are involved.

```sh
cargo build --locked --release
python3 benchmarks/compare/run.py --binary target/release/fastget --output-dir /tmp/fastget-comparison
```

The output directory must not exist. The fixed matrix comprises 2,400 MiB of useful verified output; server writes may be larger because of probe requests or overlapping/aborted ranges. CI uploads the raw results and logs the observations.

## Measurement rules

- Fastget runs with normal resume-enabled mode, an expected SHA-256 digest, and JSON reporting. Fresh destination directories exclude cache/resume reuse.
- aria2 uses one URI, no configuration file or netrc, no RPC, no DHT/local peer discovery, no automatic Metalink/torrent following, no preallocation, and fixed requested `--split` and `--max-connection-per-server` of one or four. SHA-256 verification is enabled with `--check-integrity=true` and `--checksum=sha-256=...` ([official manual](https://aria2.github.io/manual/en/html/aria2c.html)).
- curl disables config/proxies, allows only HTTP, uses one stream, and includes a separately timed `sha256sum` verification process. All three outputs then independently pass exact size and SHA-256 checks outside timing.
- Total time includes process startup and integrity verification. Linux GNU time records peak RSS of each command. Reported peak is the larger of the download command and any separate checksum command (they are sequential); it is not the sum and excludes the local HTTP server.
- Report requested concurrency and Fastget-reported workers separately. Server-side maximum active GET handlers is an observation, not exact client socket count. Requests include HEAD and GET; application bytes handed to sockets include probes/overlap and do not represent TCP retransmissions.
- This is a stable, non-hostile fixture: guarantees are not identical (Fastget checks validators and creates resumable state), and defaults, architectures or versions differ. Small samples and shared CI runners can be noisy. Do not claim universal speedup, physical-disk performance or real WAN behavior.

See `runs.csv`, `metadata.json` and the generated markdown table in each run's results. Actual consented multi-network pilots and a stable v1.0 release remain separate gates.

## Recorded results

- [Linux, 2026-12-23](results/linux-2026-12-23/README.md): 60/60 independent size and digest checks; exact CI provenance and raw CSV preserved.
