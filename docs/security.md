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

## Limits

Process-kill recovery is tested; sudden power loss on every filesystem is not. A server without a strong ETag and usable range support falls back to a new sequential transfer, so that transfer may need to restart after failure. A changed signed URL may also invalidate the resume identity. When a server supplies neither a trustworthy length nor an expected hash, a clean end-of-stream cannot prove that the server delivered the intended complete artifact. Use an expected digest for auditable downloads.

Windows reparse points and hard-linked resume entries are rejected, but cleanup after successful publication remains best-effort. Use user-controlled directories and local filesystems; don't infer power-loss safety on network shares or all Windows filesystems from the unit and integration tests.

### Credentials and local maintenance

Bearer authorization is accepted only for HTTPS, never followed across origins, and deliberately not persisted. A resumed authenticated transfer additionally binds the trusted expected SHA-256 to its resource identity. Use `--url-env` for signed URLs and `--bearer-env` or piped `--bearer-stdin` for tokens; variables may remain readable by other processes running as the same account. Rotating the signed URL invalidates the saved identity rather than attempting unsafe reuse.

Status reads metadata under an exclusive lock. Discard is an explicit local operation for one output; unexpected or linked state is refused. Cache maintenance is bounded, requires exact digest for removal, and does not recursively delete. These operations assume the chosen directory is not concurrently modified by an untrusted local account.

### Interrupted checkpoint maintenance

A checkpoint is written to the exact reserved `manifest.pending` name while holding the resume lock, synced, and renamed over the committed manifest. Restart discards only that reserved staging entry, after regular-file/private/single-link checks; it never trusts partially written JSON. Discard also recognizes this entry, but refuses links, reparse points, unexpected entries and ambiguous files before deleting anything. Older builds used random temporary names: if discard refuses such an unknown file, stop all transfers for that output and manually move the entire state directory to a separate private backup path before restarting. Do not recursively delete unidentified files.

### Optional Windows installation

The Windows ZIP can be used portably. Its optional scripts require a trusted, verified release and internally revalidate every package member before installing into the current user's local Programs directory. They do not use elevation, make network requests, or change machine PATH or PowerShell execution policy. The scripts preserve opaque user PATH entries and registry type, refuse existing directories with unexpected contents or links, and never recursively delete an installation. The package and its parent directories must be controlled by the invoking user; concurrent modifications by other processes of that same account are outside the trust model. Review any warning about an existing command with the same name. A successful checksum check alone is not an authenticity signature.

### Inferred single-file destinations

When `--output` is omitted, the original URL supplies only a portable filename in the current working directory. The CLI rejects unsafe or ambiguous filenames before any request, including decoded separators, traversal, control characters, Windows device names and reserved filename characters. Neither redirects nor response headers select the destination. Existing no-clobber and resume checks still apply. Use a private working directory and an explicit destination for opaque or sensitive URL paths; query strings and fragments are never included in the inferred name.
