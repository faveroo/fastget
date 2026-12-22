# Fastget benchmark

- Host: Linux x86_64, AMD EPYC 9V74 80-Core Processor
- Measured binary SHA-256: `44da62a60c9ebb644cb6199c947fce8c99b7c3a69bba93bc3ad6afef5dbfad9a`
- Temporary filesystem: 4984 MiB capacity (tmpfs)
- 3 repetitions per configuration; tables use median wall times.
- Local HTTP/1.1 fixture, deterministic in-memory data; output written to disk.
- Capped profile: 16 MiB/s per HTTP response, not a shared bandwidth limit.
- Timing includes CLI startup, HTTP transfers, output creation and finalization. SHA-256 validation is outside the timer.
- These are synthetic loopback measurements, not WAN/TLS performance or a guarantee of speedup.
- Raw per-run data and HTTP 200/206 counts (including the range probe): [runs.csv](runs.csv).

## unlimited

| Size | Workers | Median (s) | MiB/s | vs. 1 worker |
|---:|---:|---:|---:|---:|
| 1 MiB | 1 | 0.0117 | 85.3 | 1.00× |
| 1 MiB | 2 | 0.0156 | 64.2 | 0.75× |
| 1 MiB | 4 | 0.0100 | 100.2 | 1.18× |
| 1 MiB | 8 | 0.0110 | 91.3 | 1.07× |
| 16 MiB | 1 | 0.0219 | 729.3 | 1.00× |
| 16 MiB | 2 | 0.0160 | 1002.1 | 1.37× |
| 16 MiB | 4 | 0.0210 | 760.4 | 1.04× |
| 16 MiB | 8 | 0.0205 | 782.3 | 1.07× |
| 64 MiB | 1 | 0.0503 | 1273.3 | 1.00× |
| 64 MiB | 2 | 0.0416 | 1538.2 | 1.21× |
| 64 MiB | 4 | 0.0473 | 1353.3 | 1.06× |
| 64 MiB | 8 | 0.0554 | 1154.3 | 0.91× |

## per-connection-cap

| Size | Workers | Median (s) | MiB/s | vs. 1 worker |
|---:|---:|---:|---:|---:|
| 1 MiB | 1 | 0.0719 | 13.9 | 1.00× |
| 1 MiB | 2 | 0.0391 | 25.6 | 1.84× |
| 1 MiB | 4 | 0.0239 | 41.9 | 3.01× |
| 1 MiB | 8 | 0.0243 | 41.1 | 2.96× |
| 16 MiB | 1 | 1.0080 | 15.9 | 1.00× |
| 16 MiB | 2 | 0.5152 | 31.1 | 1.96× |
| 16 MiB | 4 | 0.2676 | 59.8 | 3.77× |
| 16 MiB | 8 | 0.1385 | 115.5 | 7.28× |
| 64 MiB | 1 | 4.0404 | 15.8 | 1.00× |
| 64 MiB | 2 | 2.0167 | 31.7 | 2.00× |
| 64 MiB | 4 | 1.0117 | 63.3 | 3.99× |
| 64 MiB | 8 | 0.5172 | 123.7 | 7.81× |

All 72 timed outputs matched the fixture's size and SHA-256.
