# Changelog

## 0.5.0

- Coalesce HTTP response frames into bounded 256 KiB write buffers (up to one per active worker).
- For disposable multipart transfers, avoid computing unused part digests; always compute and validate the final SHA-256. Persistent resume still records and revalidates individual part digests.
- Scan final file hashes using a bounded 1 MiB blocking read loop rather than dispatching an async filesystem operation for every read.
- Include boundary, retry, ordering, overlong-body and memory regression tests.
- Compare v0.4 and v0.5 under controlled network profiles with equivalent final SHA-256 verification.

## 0.4.0

- Add durable range checkpoints, local part revalidation, bounded retries, restricted redirects, SHA-256 validation and TTY progress.
- Offer adaptive worker selection and a shared per-transfer byte budget.
- Add JSON reports, bounded manifests, and optional verified local content cache.
- Protect resume state against links and output clobbering, including Windows handle checks.
- Add comparative benchmarks and CI executable artifacts for Windows and Linux.

## 0.1.0

- Initial HTTP range downloader and reproducible synthetic benchmark.
