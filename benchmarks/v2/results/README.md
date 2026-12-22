# Fastget comparative benchmark

- Linux x86_64, kernel 6.18.64; CPU: AMD EPYC 9V74 80-Core Processor; temporary filesystem: tmpfs.
- 3 randomized repetitions per configuration.
- Fastget binary SHA-256: `dd939fd558be29663312089638e7afed64f45bd167209a7427c68ef05daabe1e`.
- One shared server upload cap (64 MiB/s total) on capped profiles, across client connections.
- Latency profile also adds 40 ms per HTTP request before headers; not network RTT emulation.
- Restart profile (if selected): SIGKILL after 2.5 s at shared 16 MiB/s + 20 ms/request, then resume.
- Times are end-to-end CLI durations, summed across both processes on restart; artificial 250 ms pause excluded.
- All outputs are verified externally outside timing. Fastget also computes SHA-256 internally as part of its normal transfer; curl/aria2 do not.
- Fastget uses `--no-resume` outside the restart profile; adaptive mode uses fixed-size work segments and can vary active concurrency.
- Curl resume uses the existing byte offset but not Fastget’s identity and per-chunk hash checks. Results use a stable fixture and do not compare equivalent guarantees.
- Server byte counts include probes and bytes handed to sockets that a killed process might not persist. Excess is application bytes beyond file size, not TCP retransmissions.
- Raw RSS is wait4 peak (max across attempts); if values share the launcher floor, treat RSS as inconclusive. CPU sums user and system time.
- curl: curl 8.14.1 (x86_64-pc-linux-gnu) libcurl/8.14.1 OpenSSL/3.5.10 zlib/1.3.1 brotli/1.1.0 zstd/1.5.7 libidn2/2.3.8 libpsl/0.21.2 libssh2/1.11.1 nghttp2/1.64.0 nghttp3/1.8.0 librtmp/2.3 OpenLDAP/2.6.10. Single file, one stream.
- aria2: not available; not benchmarked.
- Synthetic HTTP over loopback; no TLS, WAN, or physical disk claim.
- Full observations: [runs.csv](runs.csv).

| Profile | Size (MiB) | Client | Median s | MiB/s | CPU s | RSS (KiB) | Excess bytes |
|---|---:|---|---:|---:|---:|---:|---:|
| latency | 1 | curl-1 | 0.0716 | 14.0 | 0.0182 | 21228 | 0 |
| latency | 1 | fastget-1 | 0.0641 | 15.6 | 0.0137 | 21228 | 0 |
| latency | 1 | fastget-4 | 0.1063 | 9.4 | 0.0156 | 21228 | 1 |
| latency | 1 | fastget-adaptive | 0.1106 | 9.0 | 0.0180 | 21228 | 1 |
| latency | 64 | curl-1 | 1.1452 | 55.9 | 0.0709 | 21228 | 0 |
| latency | 64 | fastget-1 | 1.1834 | 54.1 | 0.3133 | 21228 | 0 |
| latency | 64 | fastget-4 | 1.1667 | 54.9 | 0.3192 | 21228 | 1 |
| latency | 64 | fastget-adaptive | 1.3268 | 48.2 | 0.3393 | 21228 | 1 |
| latency | 256 | curl-1 | 4.5293 | 56.5 | 0.3573 | 21228 | 0 |
| latency | 256 | fastget-1 | 4.5512 | 56.2 | 1.0524 | 21228 | 0 |
| latency | 256 | fastget-4 | 4.4024 | 58.1 | 1.4608 | 21228 | 1 |
| latency | 256 | fastget-adaptive | 5.0474 | 50.7 | 1.3639 | 21228 | 1 |
| restart | 64 | curl-1 | 4.2696 | 15.0 | 0.2227 | 21228 | 131072 |
| restart | 64 | fastget-1 | 4.8419 | 13.2 | 0.5356 | 21228 | 4194306 |
| restart | 64 | fastget-4 | 4.6762 | 13.7 | 0.5584 | 21228 | 7733250 |
| shared | 1 | curl-1 | 0.0376 | 26.6 | 0.0171 | 21228 | 0 |
| shared | 1 | fastget-1 | 0.0260 | 38.5 | 0.0120 | 21228 | 0 |
| shared | 1 | fastget-4 | 0.0303 | 33.0 | 0.0209 | 21228 | 1 |
| shared | 1 | fastget-adaptive | 0.0277 | 36.1 | 0.0148 | 21228 | 1 |
| shared | 64 | curl-1 | 1.1186 | 57.2 | 0.1065 | 21228 | 0 |
| shared | 64 | fastget-1 | 1.1151 | 57.4 | 0.2243 | 21228 | 0 |
| shared | 64 | fastget-4 | 1.0841 | 59.0 | 0.2919 | 21228 | 1 |
| shared | 64 | fastget-adaptive | 1.1684 | 54.8 | 0.3440 | 21228 | 1 |
| shared | 256 | curl-1 | 4.5516 | 56.2 | 0.5014 | 21228 | 0 |
| shared | 256 | fastget-1 | 4.5701 | 56.0 | 1.0861 | 21228 | 0 |
| shared | 256 | fastget-4 | 4.3669 | 58.6 | 1.5137 | 21228 | 1 |
| shared | 256 | fastget-adaptive | 4.4672 | 57.3 | 1.8204 | 21228 | 1 |
| uncapped | 1 | curl-1 | 0.0127 | 78.7 | 0.0114 | 21228 | 0 |
| uncapped | 1 | fastget-1 | 0.0161 | 62.0 | 0.0165 | 21228 | 0 |
| uncapped | 1 | fastget-4 | 0.0101 | 99.4 | 0.0140 | 21228 | 1 |
| uncapped | 1 | fastget-adaptive | 0.0114 | 87.6 | 0.0135 | 21228 | 1 |
| uncapped | 64 | curl-1 | 0.0463 | 1382.4 | 0.0451 | 21228 | 0 |
| uncapped | 64 | fastget-1 | 0.0752 | 850.5 | 0.1256 | 21228 | 0 |
| uncapped | 64 | fastget-4 | 0.1753 | 365.0 | 0.2953 | 21228 | 1 |
| uncapped | 64 | fastget-adaptive | 0.1471 | 435.0 | 0.1977 | 21228 | 1 |
| uncapped | 256 | curl-1 | 0.1613 | 1586.9 | 0.1530 | 21228 | 0 |
| uncapped | 256 | fastget-1 | 0.3118 | 821.0 | 0.4608 | 21228 | 0 |
| uncapped | 256 | fastget-4 | 0.6405 | 399.7 | 0.9487 | 21228 | 1 |
| uncapped | 256 | fastget-adaptive | 0.7133 | 358.9 | 0.8607 | 21228 | 1 |
| uncapped | 1024 | curl-1 | 0.4947 | 2069.9 | 0.4483 | 21228 | 0 |
| uncapped | 1024 | fastget-1 | 0.9873 | 1037.1 | 1.5236 | 21228 | 0 |
| uncapped | 1024 | fastget-4 | 2.0251 | 505.7 | 2.6525 | 21228 | 1 |
| uncapped | 1024 | fastget-adaptive | 2.4295 | 421.5 | 3.7408 | 21228 | 1 |

## Restart details

| Client | Median reused (MiB) | Median excess (MiB) | Workers |
|---|---:|---:|---:|
| curl-1 | 37.38 | 0.12 | 1 |
| fastget-1 | 32.00 | 4.00 | 1 |
| fastget-4 | 32.00 | 7.38 | 4 |

All 129 completed outputs matched the fixture byte count and SHA-256.
