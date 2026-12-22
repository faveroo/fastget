# CLI usage

```text
fastget URL --output PATH [--workers 1..16] [--no-resume] [--sha256 HEX] [--max-rate BPS] [--adaptive] [--json]
fastget manifest FILE --output-dir DIR [--jobs 1..8] [--cache-dir DIR] [--json]
```

- The default is four workers and resume enabled. Existing outputs are not overwritten.
- `--max-rate` is a byte-per-second budget shared by the workers of one download. Manifest mode limits concurrent downloads through `--jobs`; it does not accept a rate limit.
- `--sha256` verifies the completed output against a trusted 64-character hexadecimal digest. Without an expected hash, the CLI still reports the calculated digest.
- The JSON success report includes `bytes`, `workers`, `elapsed_seconds`, `sha256`, `reused_bytes`, `retries`, and `cache_hit`. A cache hit uses zero workers. Transfer errors return nonzero status and, with `--json`, an error object.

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
