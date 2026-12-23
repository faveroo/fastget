# Changelog

## 0.6.1-rc.4 (optional download destination)

- Infer a safe filename in the current directory from the original HTTP(S) URL when `--output` is omitted, including URLs supplied via an environment variable; explicit destinations are unchanged.
- Decode the last URL path component once, reject ambiguous or unsafe portable filenames before any network or filesystem operation, and disregard redirects and response-supplied filenames.
- Preserve no-clobber and resumable-download behavior; exercise inference, custom destinations, redirects, credentials, rejection and interruption/recovery in loopback CLI tests.

## 0.6.1-rc.3 (optional Windows installation)

- Add checksummed offline install/uninstall scripts to the Windows ZIP. Install per user with persistent PATH registration, preserve existing PATH entries, retain portable mode and reject unrecognized installation contents.
- Exercise actual user registry changes, command invocation and removal on a disposable Windows CI runner. No downloader engine/version changes.

## 0.6.1-rc.2 (public beta packaging)

- Publish under MIT, preserve reviewed locked Cargo dependency notices in both portable archives and verify their checksums alongside the executable.
- Document private security reporting and distinguish beta releases from stable v1.0. No downloader engine/version changes in this packaging revision.

## 0.6.1

- Recover from a process interruption during checkpoint updates by recognizing one exclusive, validated pending manifest file under the resume lock. Preserve the last committed manifest, reject links and unknown entries during discard, and document manual recovery for older ambiguous temporary files.
- Document the JSON and exit-code scripting contract and test both success and failure cases.

## 0.6.0

- Inspect and explicitly discard interrupted local state by destination path while honoring the active transfer lock and preserving any completed output.
- List bounded cache metadata and verification status; explicitly remove a single digest entry without recursive deletion, including a corrupt entry.
- Read signed URLs and bearer tokens from an environment variable or bounded non-interactive token input instead of argv. Require HTTPS and same-origin redirects for bearer authentication, and an expected digest for authenticated resume.
- Show approximate terminal ETA using fresh staged bytes; keep JSON and nonterminal output free from progress.
- Add local TLS redirect/header tests and CLI usability/security regression tests.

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
