# Product roadmap

The project is intended for infrastructure teams and developers moving verified large HTTP artifacts over unreliable connections, not as a browser-integrated general-purpose download manager.

| Milestone | Acceptance |
|---|---|
| 0.1 | Range probe, bounded parallelism, byte counts and strong ETag checks; sequential fallback; no overwrite. |
| 0.2 | Interruption recovery and revalidation, bounded transient retries, expected SHA-256, controlled redirects; deterministic local integration tests. |
| 0.3 | Conservative optional adaptive concurrency, shared per-transfer rate budget, reproducible comparison against established clients. |
| 0.4 | Manifest + verified local cache, scriptable JSON output, OS CI and usage docs. |
| 1.0 | Stable documented interfaces, repeatable build artifacts, reproducible benchmark methodology and feedback from operators using actual files and networks. |

Before a public release, choose a distinct project name (another Go HTTP downloader already uses FastGet), decide on licensing, confirm the target users' workflows, and verify at least three real environments. Do not equate loopback benchmarks with real WAN speed.
