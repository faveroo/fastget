# v0.4 vs. v0.5 performance

- Linux 6.18.64 x86_64; AMD EPYC 9V74 80-Core Processor; temporary storage: tmpfs.
- 3 randomized repetitions per configuration; medians below.
- Mode: `resume-on`; shared cap 256 MiB/s aggregate, not per connection.
- Synthetic loopback HTTP/1.1; no WAN/TLS or physical disk claims.
- Fastget verifies the expected SHA-256 internally; curl/aria2 time includes running sha256sum after download.
- End-to-end includes process startup. Independent checksum validation for every output is outside timing.
- Peak memory is sampled post-exec VmHWM every 10 ms; short processes may be missed. For curl/aria2, max of transfer and verification process samples.
- CPU includes user+system for transfer and timed hash phases, excludes server.
- aria2: unavailable; no result
- [Raw CSV](runs.csv)

- v0.4 measured binary SHA-256: `dd939fd558be29663312089638e7afed64f45bd167209a7427c68ef05daabe1e`.
- v0.5 measured binary SHA-256: `8e1f297183eb7d24ce2f3f92276bb4381c311aa26adee2fe973211c647215531`.
- curl measured binary SHA-256: `52e9ceef96bd7c7dd4c2c9d8ac4c5f466c563dc0d16817720518b430da7a94b7`.
- sha256sum measured binary SHA-256: `89f8c1d1ba3c76138f3771e1a91e2796ade6180b1c1e4258c04698ff32787c97`.

| Profile | MiB | Client | Workers | Total s | External SHA s | MiB/s | CPU s | VmHWM KiB | v0.4/v0.5 |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| uncapped | 256 | v0.4 | 1 | 0.5706 | 0.0000 | 448.6 | 0.6933 | 8732 | — |
| uncapped | 256 | v0.5 | 1 | 0.5171 | 0.0000 | 495.1 | 0.6258 | 10808 | 1.10× |
| uncapped | 256 | v0.4 | 4 | 0.5388 | 0.0000 | 475.1 | 0.6843 | 17096 | — |
| uncapped | 256 | v0.5 | 4 | 0.4993 | 0.0000 | 512.7 | 0.6564 | 18792 | 1.08× |
| uncapped | 256 | curl | 1 | 0.4032 | 0.2387 | 634.9 | 0.4016 | 6468 | — |

All 15 timed outputs matched the fixture size and SHA-256.
