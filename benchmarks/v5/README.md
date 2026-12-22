# Reproduce the v0.5 performance comparison

On Linux with Python 3.11+, curl and sha256sum, build release binaries from the two revisions with the same compiler and retain them separately. Run from the repository root:

```sh
python3 benchmarks/v5/run.py --baseline /path/to/v0.4/fastget --candidate /path/to/v0.5/fastget
```

The default tests 64 MiB, 256 MiB and 1 GiB in two network profiles (uncapped and a **shared** 256 MiB/s limit), with three randomized runs per configuration. Ensure the temporary filesystem has room for the largest output and any staging. Pass `--aria2 /path/to/aria2c` to include a trusted aria2 build if it isn't on PATH.

Timing includes SHA-256 verification: Fastget verifies inside its normal CLI invocation, curl/aria2 are timed through a separate sha256sum process. The verification column shows only this **external** phase, not a decomposition of Fastget's internal hashing. The extra independent fixture check is outside all timings. Small transfers and memory samples are noisy; loopback/tmpfs results do not generalize to physical disks, WAN or TLS.

The primary comparison disables resume and adaptive scheduling for both Fastget releases to isolate core transfer cost. Optional `--mode resume-on --sizes 64 256 --output-dir /some/other/results` starts fresh transfers with resume bookkeeping enabled and does not measure an interrupted restart.

[Primary results](results/README.md) link to the fresh resume-enabled and focused sequential follow-up reports. Reproduce the latter with `--sizes 1024 --profiles uncapped --reps 7 --paired-fastget-only --output-dir /some/other/results`. If your Linux environment permits ptrace, `trace.py` accepts the same `--baseline` and `--candidate` paths for a separate syscall profile; never run it concurrently with timed benchmarks.
