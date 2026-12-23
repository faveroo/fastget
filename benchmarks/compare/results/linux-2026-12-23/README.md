# Fastget/curl/aria2: Linux loopback, 2026-12-23

[Exact green CI run 51373302895](https://github.com/faveroo/fastget/actions/runs/51373302895), [Linux job 158723577979](https://github.com/faveroo/fastget/actions/runs/51373302895/job/158723577979). Tested PR head `85786adb5c1fb23133406f56ff26096bcec133d6`, checkout commit `452a35979803351bafd31f5beeed927d92de163e`, Fastget binary SHA-256 `a663f8205e662760ebcf1d6e36aafa52d46860312f05a76d76b332802b0ac0ce`. PR #4 was integrated into main as `a4eeb2c0f9192d2e5202ff0c10af9fe4fb536ba5` without source changes relative to the tested head. Raw observations transcribed from the bounded JSON lines emitted by CI; [runs.csv](runs.csv) and [metadata.json](metadata.json) are preserved here rather than relying on a seven-day artifact.

All 60 files passed independent exact size and SHA-256 checks. The useful output totaled 2,400 MiB; server application writes totaled 2,531,786,776 bytes (including probe and overlap). Fastget reported zero retries and no reused data. Requested four workers yielded two reported workers at 16 MiB and four at 64 MiB. Server handler peaks are not exact client socket counts.

- Environment: Linux x86_64, temporary filesystem ext4, shared GitHub-hosted runner; Fastget 0.6.1, curl 8.18.0, aria2 1.37.0. Three shuffled trials per configuration.
- End-to-end duration includes configured integrity verification; a separate SHA-256 process is timed for curl. Additional independent audit excluded for every client.
- Peak RSS is GNU time's peak KiB (larger of client and separate checksum process where applicable; server excluded). Application bytes include any probe/overlap and are not TCP retransmissions.

| Profile | MiB | Client | Workers requested | Median s | Min–max s | Median MiB/s | Median peak RSS KiB | Median application bytes | Max GET handlers |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| shared-32 | 16 | aria2 | 1 | 0.615 | 0.614–0.615 | 26.0 | 16412 | 16777216 | 1 |
| shared-32 | 16 | aria2 | 4 | 0.615 | 0.614–0.615 | 26.0 | 19072 | 16777216 | 4 |
| shared-32 | 16 | curl | 1 | 0.580 | 0.580–0.580 | 27.6 | 12376 | 16777216 | 1 |
| shared-32 | 16 | fastget | 1 | 0.615 | 0.614–0.615 | 26.0 | 7540 | 16777217 | 1 |
| shared-32 | 16 | fastget | 4 | 0.615 | 0.615–0.615 | 26.0 | 7720 | 16777217 | 2 |
| shared-32 | 64 | aria2 | 1 | 2.317 | 2.317–2.317 | 27.6 | 16400 | 67108864 | 1 |
| shared-32 | 64 | aria2 | 4 | 2.267 | 2.267–2.267 | 28.2 | 19052 | 67108864 | 4 |
| shared-32 | 64 | curl | 1 | 2.130 | 2.130–2.131 | 30.0 | 12416 | 67108864 | 1 |
| shared-32 | 64 | fastget | 1 | 2.367 | 2.317–2.367 | 27.0 | 8056 | 67108865 | 1 |
| shared-32 | 64 | fastget | 4 | 2.267 | 2.267–2.267 | 28.2 | 9844 | 67108865 | 4 |
| uncapped | 16 | aria2 | 1 | 0.114 | 0.114–0.114 | 140.5 | 16396 | 16777216 | 1 |
| uncapped | 16 | aria2 | 4 | 0.114 | 0.114–0.334 | 140.5 | 19240 | 19136512 | 4 |
| uncapped | 16 | curl | 1 | 0.047 | 0.047–0.047 | 338.6 | 12412 | 16777216 | 1 |
| uncapped | 16 | fastget | 1 | 0.114 | 0.114–0.116 | 140.4 | 9608 | 16777217 | 1 |
| uncapped | 16 | fastget | 4 | 0.114 | 0.114–0.114 | 140.4 | 9652 | 16777217 | 2 |
| uncapped | 64 | aria2 | 1 | 0.464 | 0.464–0.464 | 137.8 | 16380 | 67108864 | 1 |
| uncapped | 64 | aria2 | 4 | 0.464 | 0.414–0.615 | 137.8 | 19404 | 69337088 | 4 |
| uncapped | 64 | curl | 1 | 0.128 | 0.127–0.128 | 501.7 | 12376 | 67108864 | 1 |
| uncapped | 64 | fastget | 1 | 0.314 | 0.314–0.314 | 203.7 | 10152 | 67108865 | 1 |
| uncapped | 64 | fastget | 4 | 0.314 | 0.314–0.314 | 203.7 | 14636 | 67108865 | 4 |

For 64 MiB uncapped, curl was fastest (0.128 s median), Fastget with four workers took 0.314 s, and aria2 with four took 0.464 s. At a shared 32 MiB/s cap the medians were 2.130, 2.267 and 2.267 s, respectively. The CLI configurations provide different resume/validator guarantees, so these comparisons do not establish a universal speed or RAM advantage.

This is synthetic HTTP over loopback. No WAN, TLS, physical storage throughput, new real-user pilot or stable v1.0 release is implied. See the [benchmark methodology](../../README.md) and [release gates](../../../../docs/release-readiness.md).
