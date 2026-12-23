# CLI usage

```text
fastget URL [--output PATH] [--workers 1..16] [--no-resume] [--sha256 HEX] [--max-rate BPS] [--adaptive] [--json]
fastget manifest FILE --output-dir DIR [--jobs 1..8] [--cache-dir DIR] [--json]
```

- The default is four workers and resume enabled. Existing outputs are not overwritten.
- `--max-rate` is a byte-per-second budget shared by the workers of one download. Manifest mode limits concurrent downloads through `--jobs`; it does not accept a rate limit.
- `--sha256` verifies the completed output against a trusted 64-character hexadecimal digest. Without an expected hash, the CLI still reports the calculated digest.
- The JSON success report includes `bytes`, `workers`, `elapsed_seconds`, `sha256`, `reused_bytes`, `retries`, and `cache_hit`. A cache hit uses zero workers. Transfer errors return nonzero status and, with `--json`, an error object.

## Choosing a destination

Starting with v0.6.1-rc.4, single-file downloads can omit `--output`:

```text
fastget https://example.com/files/archive.zip
fastget https://example.com/files/archive.zip --output custom.zip
```

The first command selects `archive.zip` in the current working directory. Fastget uses only the original URL's final path component, percent-decodes it once, and ignores query strings, fragments, redirects and `Content-Disposition` filenames. The same rule applies to `--url-env NAME`. Choose `--output` explicitly if a URL ends in a slash or has no safe filename, or if its final component contains an opaque token or sensitive name.

Inference requires a portable, unambiguous filename: no separators, traversal segments, controls, Windows device names or reserved characters, leading/trailing whitespace, trailing dots, or names longer than 240 UTF-8 bytes (to leave room for resume state). An invalid inferred filename fails before networking or creating files; pass a desired path with `--output` instead. Existing completed files are never overwritten.

A repeated URL from the same working directory resolves to the same filename and can reuse saved parts under the existing resume rules. `status` and `discard` still require that exact output path. Manifest jobs still specify their destinations explicitly. Human output displays an inferred basename for direct-URL downloads; URLs provided through environment variables are not printed. JSON fields are unchanged.

## Scripting contract

With valid arguments and `--json`, commands write one JSON object to standard output, followed by a newline. Progress stays off stdout and stderr. Use the exit code, not text matching, to determine success:

| Exit code | Meaning |
|---|---|
| 0 | Command succeeded; for a manifest, every job succeeded. `status` with no saved state is also successful. |
| 1 | A runtime error occurred or at least one manifest job failed. The runtime error object contains an `error` string; manifest job failures are instead represented in the manifest summary. |
| 2 | Invalid command-line syntax (the argument parser emits a human-readable diagnostic to stderr, even with `--json`). |

Other nonzero codes can occur when an operating system terminates the process. `--help` and `--version` are human-readable, not JSON.

Download success fields: `bytes`, `workers`, `reused_bytes`, and `retries` are nonnegative integers; `elapsed_seconds` is a nonnegative number; `sha256` is a lowercase 64-character hexadecimal string; `cache_hit` is a boolean. The reported digest is calculated over the complete output. When an expected digest was passed, a successful transfer matched it before publishing.

A manifest summary has `jobs` (array in input order) and `failed` (number of failed jobs). Each job has a one-based `job` number, a `report` object or null, and an `error` string or null. An optional `cache_warning` string reports cache trouble without marking the file download itself failed. A top-level setup error is an `error` object instead of a summary.

`status`, `discard`, and `cache` have their own result objects described below. Treat human-readable error messages, exact elapsed times and worker decisions as diagnostic values, not stable identifiers. Consumers should tolerate additive JSON fields and check the process exit code before using output.

## Manifest

```json
{
  "jobs": [
    {
      "url": "https://example.com/archive.bin",
      "output": "archives/archive.bin",
      "sha256": "<replace with the trusted 64-character SHA-256>",
      "workers": 4
    }
  ]
}
```

The manifest accepts 1–128 jobs and at most 1 MiB. Every job needs a trusted digest, and `workers` is optional. Paths are relative to `--output-dir`, use forward slashes, and cannot traverse directories, designate conflicting outputs, or pass through pre-existing symlinks or junctions. Only run manifests from sources you trust to select network destinations, and choose private output/cache directories not writable by other users. Checks are not a sandbox against a local process replacing directories concurrently. Batch results are listed in input order; failures do not roll back completed jobs.

The optional cache must be separate from the output tree. Each cache entry contains only verified artifact bytes, named by digest. Cache hits are hashed while copying to a private temporary file; only verified bytes reach the final output. Cache read failures fall back to the original URL; a corrupt cached file is never served or silently replaced.

Jobs with the same digest can download in parallel on a cold cache. A concurrent writer never overwrites an existing entry. Multipart progress on an interactive terminal counts completed ranges, not in-flight data; JSON mode emits no progress lines.

## Interrupted downloads and terminal progress

```text
fastget status --output FILE [--json]
fastget discard --output FILE --yes [--json]
```

In JSON mode, status returns `{"exists":false}` when no saved manifest exists, or an object with `exists: true` and integer fields `completed_parts`, `total_parts`, `total_bytes`, and `state_version`. Successful discard returns `{"discarded":true}`.

Status shows the number of recorded parts, not a fresh verification of their bytes. It does not print the URL, hashes of the saved parts, or internal identity. An active transfer holds the state lock. Discard only removes the recognized partial files for the exact output path, retaining the empty lock to coordinate future operations. It doesn't remove a completed output or unrelated files. Choose an output directory controlled by your account, not a directory writable by untrusted users.

The interactive terminal shows an approximate ETA only once enough fresh bytes have been staged to estimate a rate. Reused work is excluded. At 100%, Fastget still has to verify and finalize the file. Automatic redirected stderr and JSON output do not receive progress lines.

## Cache maintenance

```text
fastget cache list --cache-dir CACHE [--json]
fastget cache clean --cache-dir CACHE --sha256 DIGEST --yes [--json]
```

The JSON list object contains `entries` (each has `sha256`, `bytes`, and `verified`), `skipped` (integer), and `truncated` (boolean). A successful clean returns `removed: true`, `sha256`, and `verified`, where `verified` describes integrity before removal, not whether removal succeeded.

The list command scans at most 1,024 directory entries and reads at most 512 MiB to verify them. It reports skipped entries and whether the entry limit truncated the scan. Regular digest-named files over the verification budget are still listed, with `verified: null` in JSON. Clean re-verifies and removes only the exact named artifact, whether intact or corrupt. It rejects links, directories, and invalid digest names; it never recursively deletes. Don't run clean concurrently with other maintenance in the same cache; the directory must be controlled by your account.

## Signed URLs and bearer tokens

```text
fastget --url-env FASTGET_URL --output file.bin --sha256 TRUSTED_DIGEST
fastget https://example.com/file.bin --output file.bin --bearer-env FASTGET_TOKEN --sha256 TRUSTED_DIGEST
fastget https://example.com/file.bin --output file.bin --bearer-stdin --no-resume < protected-token-file
```

Use an existing environment variable or pipe/file input rather than pasting secrets into commands, interactive stdin, or manifests. Environment variables may be exposed to tools running as the same account. Bearer auth requires HTTPS and allows redirects only to the same origin. Authenticated resume requires a trusted expected SHA-256; `--no-resume` opts out and doesn't require an expected digest. Fastget doesn't store the token in resume state. If a signed URL changes, Fastget cannot safely reuse the previous URL's state: explicitly discard the old state before trying the new URL.
