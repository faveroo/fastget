# Security and reliability model

Fastget is a local command-line client, not a listening service. Run it as a regular user. Only use URLs you are authorized to retrieve. Never run it against an internal network on behalf of an untrusted caller without applying a separate destination allowlist and egress controls.

- Use HTTPS for sensitive transfers and a trusted SHA-256 from a different, authenticated source when integrity matters. An ETag is a version validator, not a cryptographic signature.
- The engine must not mix versions or publish an output until it has finished. A resumed download must verify recorded ranges locally and match the remote representation before reusing them. A changed remote identity must not silently reuse uncertain bytes.
- Destination, temporary state, manifest output roots and cache roots should be in directories controlled by the invoking account. The filesystem must provide the locking and publication semantics required by the resume store. Network shares and filesystems with unusual link/lock behavior need separate validation.
- Existing destinations are not replaced by a download. Explicitly move aside an unusable resume state and use a new output path after confirming the remote file's identity.
- A manifest is a download instruction set, not inert data: review URLs and hashes before running it. Only relative output names beneath the chosen root are accepted. Avoid keeping signed URLs or credentials in a committed manifest.
- A rate limit controls client consumption/writes; transport and OS buffers may cause short network bursts. Parallel connections must obey server restrictions, and retries must remain bounded.
- A successful SHA-256 comparison establishes equality with the supplied expected digest, not who authored or approved the file. Use signatures/attestations from the publisher when authenticity is required.

## Testing policy

Security/correctness outrank throughput. Do not claim the engine is production-hardened based solely on a synthetic benchmark. Compare sequential and parallel transfer with identical payload, latency, server constraints and hash validation. Test process interruption, changed version, malformed range, truncated body, local state corruption, existing output and symlink cases.
