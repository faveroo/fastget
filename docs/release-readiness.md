# Before v1.0

The CLI is approaching a feature-complete public beta, but synthetic tests do not replace real operator validation.

1. Validate on an actual Windows desktop and at least two additional consenting test environments or network conditions. Use public or authorized synthetic artifacts only, not personal or production patient files. See [pilot](pilot.md).
2. Capture effective download rates and peak RAM on the test host, verify the publisher's digest, interrupt a partially completed transfer, and record bytes reused.
3. Compare curl and aria2 using the same source and verification timing. The [fixed three-client loopback suite](../benchmarks/compare/README.md) covers synthetic measurements; actual network/client workflows still need consented pilots. Do not claim universal speedup.
4. The **Fastget** name overlaps with unrelated downloaders. Use the full `faveroo/fastget` repository identity; do not publish a package-manager name before reviewing conflicts. This is not trademark clearance.
5. Project code is licensed under MIT. Preserve third-party notices in every binary package; dependencies remain under their own licenses.
6. Publish versioned, checksum-bearing Windows and Linux binaries from a successful CI run. Keep candidates marked as prereleases. Provide documentation and raw benchmark data.

A release is not marked 1.0 as a substitute for these acceptance checks.
