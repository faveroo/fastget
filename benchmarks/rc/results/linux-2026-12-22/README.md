# Candidate loopback measurements

All measured files passed exact size and independent SHA-256.

Fresh resumable Fastget vs. curl + SHA-256, controlled local HTTP. Not WAN performance.

| profile | MiB | client | workers | median s | min–max s | median MiB/s |
|---|---:|---|---:|---:|---:|---:|
| shared | 64 | curl | 1 | 0.753 | 0.676–0.778 | 85.0 |
| shared | 64 | fastget | 1 | 0.773 | 0.721–0.934 | 82.8 |
| shared | 64 | fastget | 2 | 0.591 | 0.584–0.592 | 108.3 |
| shared | 64 | fastget | 4 | 0.646 | 0.635–0.697 | 99.1 |
| shared | 64 | fastget | 8 | 0.587 | 0.577–0.748 | 108.9 |
| shared | 256 | curl | 1 | 3.001 | 2.845–3.005 | 85.3 |
| shared | 256 | fastget | 1 | 2.996 | 2.837–3.496 | 85.4 |
| shared | 256 | fastget | 2 | 2.450 | 2.416–2.511 | 104.5 |
| shared | 256 | fastget | 4 | 2.385 | 2.367–2.439 | 107.4 |
| shared | 256 | fastget | 8 | 2.324 | 2.312–2.440 | 110.2 |
| uncapped | 64 | curl | 1 | 0.129 | 0.116–0.131 | 495.3 |
| uncapped | 64 | fastget | 1 | 0.163 | 0.136–0.324 | 393.5 |
| uncapped | 64 | fastget | 2 | 0.240 | 0.167–0.264 | 266.7 |
| uncapped | 64 | fastget | 4 | 0.181 | 0.157–0.187 | 353.4 |
| uncapped | 64 | fastget | 8 | 0.194 | 0.159–0.255 | 330.1 |
| uncapped | 256 | curl | 1 | 0.496 | 0.460–0.689 | 516.0 |
| uncapped | 256 | fastget | 1 | 0.707 | 0.575–0.903 | 362.3 |
| uncapped | 256 | fastget | 2 | 0.700 | 0.637–0.764 | 365.6 |
| uncapped | 256 | fastget | 4 | 0.649 | 0.618–1.867 | 394.4 |
| uncapped | 256 | fastget | 8 | 0.832 | 0.714–1.081 | 307.8 |
| uncapped | 512 | curl | 1 | 1.003 | 0.856–1.220 | 510.3 |
| uncapped | 512 | fastget | 1 | 1.848 | 1.042–2.303 | 277.1 |
| uncapped | 512 | fastget | 2 | 1.724 | 1.473–2.605 | 297.0 |
| uncapped | 512 | fastget | 4 | 1.804 | 1.710–1.968 | 283.8 |
| uncapped | 512 | fastget | 8 | 1.247 | 1.100–1.789 | 410.7 |

Interrupted 128 MiB transfer: 16777216 bytes reused, final SHA-256 verified.
See runs.csv, recovery.json and metadata.json for raw evidence.

Measured 2026-12-22 on Linux x86_64 cloud, tmpfs, using verified v0.6.1 binary from [green CI run 51102603446](https://github.com/faveroo/fastget/actions/runs/51102603446), source commit `db9fa4127c8efd8a48bc169441b70a3192a14a73`. Archive SHA-256 `43d8cb84b2bf0305acbdaf43aa6d214f99b671b003d9eac03a391af184069ef8` verified before extraction, followed by included SHA256SUMS verification. Code in this PR changes test/docs only. All 75 rows and 128 MiB recovery were verified; no RAM, physical-disk, TLS, WAN, or aria2 result is implied.
