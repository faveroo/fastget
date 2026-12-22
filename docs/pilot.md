# Pilot before 1.0

Test only a file you have permission to download (for example, a public vendor ISO or a synthetic release artifact). An authenticated digest published separately is preferred. Never use patient/customer data for these first tests.

## Acceptance matrix

| Scenario | What to observe |
|---|---|
| Stable network, same large file | Compare ordinary curl and Fastget at 1 and 4 workers; record wall time and output digest. |
| Interrupted download | Interrupt once after at least one chunk completes, then rerun the exact command. Count reused bytes and confirm the final digest. |
| Changed remote resource | A changed validator must refuse the old state rather than combine different versions. |
| Shared constrained network | Rate-cap a single transfer; verify that other applications remain usable. Compare adaptive mode without a client cap. |
| Repeat artifact in manifest | Obtain it once, then request a new destination with the same digest and disconnected origin. Confirm the reported cache hit and exact bytes. |
| Scripts/CI | Use JSON and the exit code. A failed SHA-256 check must not publish the named output. |

Avoid running a large speed test on a shared production network without the operator's approval. Record OS, filesystem, network type, artifact size, timing, RAM usage, retries and reused bytes. Never record signed URLs or private identifiers in public reports. Distinguish local synthetic benchmarks from real download times.

A 1.0 release requires repeatable success on the supported deployment platforms and feedback from real operators. A speed regression on a shared bottleneck is acceptable only if the security/recovery benefit and resource costs are clear.
