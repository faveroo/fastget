# v0.4 vs. v0.5 performance

- Linux 6.18.64 x86_64; AMD EPYC 9V74 80-Core Processor; temporary storage: tmpfs.
- 3 randomized repetitions per configuration; medians below.
- Mode: `fixed`; shared cap 256 MiB/s aggregate, not per connection.
- Synthetic loopback HTTP/1.1; no WAN/TLS or physical disk claims.
- Fastget verifies the expected SHA-256 internally; curl/aria2 time includes running sha256sum after download.
- End-to-end includes process startup. Independent checksum validation for every output is outside timing.
- Peak memory is sampled post-exec VmHWM every 10 ms; short processes may be missed. For curl/aria2, max of transfer and verification process samples.
- CPU includes user+system for transfer and timed hash phases, excludes server.
- aria2: aria2 version 1.37.0
- [Raw CSV](runs.csv)

- v0.4 measured binary SHA-256: `dd939fd558be29663312089638e7afed64f45bd167209a7427c68ef05daabe1e`.
- v0.5 measured binary SHA-256: `8e1f297183eb7d24ce2f3f92276bb4381c311aa26adee2fe973211c647215531`.
- curl measured binary SHA-256: `52e9ceef96bd7c7dd4c2c9d8ac4c5f466c563dc0d16817720518b430da7a94b7`.
- sha256sum measured binary SHA-256: `89f8c1d1ba3c76138f3771e1a91e2796ade6180b1c1e4258c04698ff32787c97`.

| Profile | MiB | Client | Workers | Total s | External SHA s | MiB/s | CPU s | VmHWM KiB | v0.4/v0.5 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| uncapped | 64 | v0.4 | 1 | 0.0827 | 0.0000 | 774.2 | 0.1173 | 6636 | — |
| uncapped | 64 | v0.5 | 1 | 0.0690 | 0.0000 | 927.1 | 0.1038 | 6848 | 1.20× |
| uncapped | 64 | v0.4 | 4 | 0.1550 | 0.0000 | 412.8 | 0.2030 | 12180 | — |
| uncapped | 64 | v0.5 | 4 | 0.1304 | 0.0000 | 490.7 | 0.1934 | 14868 | 1.19× |
| uncapped | 64 | curl | 1 | 0.1193 | 0.0725 | 536.3 | 0.1161 | 6468 | — |
| uncapped | 64 | aria2 | 4 | 0.1536 | 0.0650 | 416.8 | 0.1508 | 16844 | — |
| shared | 64 | v0.4 | 1 | 0.3369 | 0.0000 | 189.9 | 0.1542 | 6320 | — |
| shared | 64 | v0.5 | 1 | 0.3455 | 0.0000 | 185.2 | 0.1518 | 6252 | 0.98× |
| shared | 64 | v0.4 | 4 | 0.3393 | 0.0000 | 188.6 | 0.2451 | 7544 | — |
| shared | 64 | v0.5 | 4 | 0.3297 | 0.0000 | 194.1 | 0.1666 | 8996 | 1.03× |
| shared | 64 | curl | 1 | 0.6384 | 0.0657 | 100.3 | 0.2651 | 6468 | — |
| shared | 64 | aria2 | 4 | 0.3402 | 0.0668 | 188.1 | 0.1390 | 16532 | — |
| uncapped | 256 | v0.4 | 1 | 0.2479 | 0.0000 | 1032.6 | 0.3813 | 7588 | — |
| uncapped | 256 | v0.5 | 1 | 0.2241 | 0.0000 | 1142.3 | 0.3536 | 6860 | 1.11× |
| uncapped | 256 | v0.4 | 4 | 0.5148 | 0.0000 | 497.2 | 0.6677 | 13668 | — |
| uncapped | 256 | v0.5 | 4 | 0.4458 | 0.0000 | 574.2 | 0.6828 | 17084 | 1.15× |
| uncapped | 256 | curl | 1 | 0.5048 | 0.2407 | 507.1 | 0.4911 | 6464 | — |
| uncapped | 256 | aria2 | 4 | 0.4786 | 0.2225 | 534.9 | 0.4764 | 16720 | — |
| shared | 256 | v0.4 | 1 | 1.3453 | 0.0000 | 190.3 | 0.6194 | 6656 | — |
| shared | 256 | v0.5 | 1 | 1.4849 | 0.0000 | 172.4 | 0.8652 | 7252 | 0.91× |
| shared | 256 | v0.4 | 4 | 1.2958 | 0.0000 | 197.6 | 0.8394 | 9048 | — |
| shared | 256 | v0.5 | 4 | 1.2418 | 0.0000 | 206.2 | 0.5743 | 10204 | 1.04× |
| shared | 256 | curl | 1 | 1.7785 | 0.2269 | 143.9 | 0.5426 | 6468 | — |
| shared | 256 | aria2 | 4 | 1.4496 | 0.2346 | 176.6 | 0.7207 | 16740 | — |
| uncapped | 1024 | v0.4 | 1 | 1.4213 | 0.0000 | 720.5 | 2.1595 | 7464 | — |
| uncapped | 1024 | v0.5 | 1 | 1.6496 | 0.0000 | 620.7 | 2.3097 | 7716 | 0.86× |
| uncapped | 1024 | v0.4 | 4 | 2.4474 | 0.0000 | 418.4 | 4.6602 | 16012 | — |
| uncapped | 1024 | v0.5 | 4 | 1.5656 | 0.0000 | 654.1 | 3.0440 | 17616 | 1.56× |
| uncapped | 1024 | curl | 1 | 1.7948 | 0.8571 | 570.5 | 1.7881 | 6468 | — |
| uncapped | 1024 | aria2 | 4 | 2.3323 | 0.8740 | 439.1 | 2.3256 | 17072 | — |
| shared | 1024 | v0.4 | 1 | 5.7021 | 0.0000 | 179.6 | 3.3812 | 7652 | — |
| shared | 1024 | v0.5 | 1 | 5.7064 | 0.0000 | 179.4 | 3.4060 | 7780 | 1.00× |
| shared | 1024 | v0.4 | 4 | 5.3420 | 0.0000 | 191.7 | 4.9212 | 12712 | — |
| shared | 1024 | v0.5 | 4 | 5.0539 | 0.0000 | 202.6 | 3.3938 | 12052 | 1.06× |
| shared | 1024 | curl | 1 | 6.5522 | 0.8685 | 156.3 | 2.3694 | 6468 | — |
| shared | 1024 | aria2 | 4 | 5.1928 | 0.8949 | 197.2 | 2.6823 | 16704 | — |

All 108 timed outputs matched the fixture size and SHA-256.

## Follow-up checks and limitations

- [Resume-on, fresh 256 MiB](resume-on/README.md): leaves normal resume bookkeeping enabled but does not interrupt downloads.
- [Sequential 1 GiB, seven paired repeats](sequential-followup/README.md): the original uncapped three-run sequential slowdown did not recur. The candidate was faster in all seven randomized version pairs, but the size of the difference varied substantially.
- aria2 1.37.0 came from official, signature-checked Debian trixie packages, extracted into scratch without installing on the host. In this comparison it was configured for up to four connections; actual connection counts are not asserted.
- A separate strace profiling attempt was blocked by the host's ptrace policy, so no syscall-count claim is made. The timing results above do not run under strace.
