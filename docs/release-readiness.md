# Before v1.0

The CLI is approaching a feature-complete private pilot, but synthetic tests do not replace real operator validation.

1. Validate on an actual Windows desktop and at least two additional consenting test environments or network conditions. Use public or authorized synthetic artifacts only, not personal or production patient files. See [pilot](pilot.md).
2. Capture effective download rates and peak RAM on the test host, verify the publisher's digest, interrupt a partially completed transfer, and record bytes reused.
3. Compare curl and aria2 using the same source, security requirements, and verification timing. Do not claim universal speedup.
4. Check the project name for conflicts before public distribution. **FetchLatch** is a provisional suggestion combining file fetch and safe checkpointing; a public-web and GitHub repository search did not reveal an obvious same-name downloader. This is not trademark clearance or proof of package-name availability.
5. Recommended license: MIT (permissive license; preserves copyright and permission notice, disclaims warranty). Confirm intended distribution rights, then add the canonical license and package metadata before public publication. See [OSI MIT text](https://opensource.org/license/mit).
6. Publish versioned, checksum-bearing Windows and Linux binaries from a successful CI run. Keep repository visibility private until its owner explicitly chooses otherwise. Provide documentation and raw benchmark data.

A release is not marked 1.0 as a substitute for these acceptance checks.
