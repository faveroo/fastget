#!/usr/bin/env python3
"""Read the methodology in benchmarks/v5/README.md."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v2"))
from run import Server, MIB, digest

def execute(command):
    expected_exe = str(Path(command[0]).resolve(strict=True))
    env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
    with tempfile.TemporaryFile() as log:
        start = time.perf_counter()
        proc = subprocess.Popen(command, env=env, stdout=log, stderr=log)
        done = threading.Event()
        peaks = []
        def sample():
            proc_root = Path(f"/proc/{proc.pid}")
            while not done.is_set():
                try:
                    if os.readlink(proc_root / "exe") == expected_exe:
                        status_text = (proc_root / "status").read_text()
                        if match := re.search(r"^VmHWM:\s+(\d+)", status_text, re.MULTILINE):
                            peaks.append(int(match[1]))
                except (OSError, ValueError):
                    pass
                done.wait(0.01)
        def kill():
            try:
                os.kill(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        sampler = threading.Thread(target=sample, daemon=True)
        timer = threading.Timer(180, kill)
        sampler.start()
        timer.start()
        try:
            _, status, usage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            duration = time.perf_counter() - start
        finally:
            done.set()
            timer.cancel()
            sampler.join()
        log.seek(0)
        output = log.read().decode(errors="replace")
        if proc.returncode:
            raise RuntimeError(f"{command[0]} exit {proc.returncode}: {output[-2000:]}")
        return duration, usage.ru_utime + usage.ru_stime, max(peaks, default=0), output

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, default=Path("benchmarks/v5/results"))
    p.add_argument("--sizes", type=int, nargs="+", default=[64, 256, 1024])
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--shared-mib-sec", type=int, default=256)
    p.add_argument("--profiles", choices=("uncapped", "shared"), nargs="+", default=["uncapped", "shared"])
    p.add_argument("--aria2", type=Path, help="optional trusted aria2c executable")
    p.add_argument("--mode", choices=("fixed", "resume-on"), default="fixed",
                   help="resume-on benchmarks fresh resume-enabled downloads, not restarts")
    p.add_argument("--paired-fastget-only", action="store_true",
                   help="one-worker paired comparisons only, randomly ordering versions in each pair")
    args = p.parse_args()
    if not sys.platform.startswith("linux") or min(*args.sizes, args.reps, args.shared_mib_sec) < 1:
        p.error("Linux and positive numeric options are required")
    if len(set(args.sizes)) != len(args.sizes) or len(set(args.profiles)) != len(args.profiles):
        p.error("sizes and profiles must be unique")
    baseline = str(args.baseline.resolve(strict=True))
    candidate = str(args.candidate.resolve(strict=True))
    curl = shutil.which("curl")
    sha256sum = shutil.which("sha256sum")
    aria = str(args.aria2.resolve(strict=True)) if args.aria2 else shutil.which("aria2c")
    if not curl or not sha256sum:
        p.error("curl and sha256sum are required")
    clients = [("v0.4", baseline, 1), ("v0.5", candidate, 1), ("v0.4", baseline, 4),
               ("v0.5", candidate, 4), ("curl", curl, 1)]
    if aria:
        clients += [("aria2", aria, 4)]
    if args.paired_fastget_only:
        clients = clients[:2]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    hashes = {size: digest(size * MIB) for size in args.sizes}
    tmp_fs = subprocess.run(["findmnt", "-no", "FSTYPE", "-T", tempfile.gettempdir()],
                            capture_output=True, text=True).stdout.strip() if shutil.which("findmnt") else "unknown"
    columns = ["mode", "profile", "size_mib", "client", "workers_requested", "workers_reported",
               "rep", "download_s", "external_verify_s", "total_s", "mib_s", "cpu_s",
               "peak_rss_kib", "server_bytes", "requests", "sha256"]
    rows = []
    matrix = [(size, profile, client, executable, workers, rep)
              for size in args.sizes for profile in args.profiles for client, executable, workers in clients
              for rep in range(1, args.reps + 1)]
    rng = random.Random(2026)
    if args.paired_fastget_only:
        pairs = [(size, profile, rep) for size in args.sizes for profile in args.profiles
                 for rep in range(1, args.reps + 1)]
        rng.shuffle(pairs)
        matrix = []
        for size, profile, rep in pairs:
            order = clients.copy()
            rng.shuffle(order)
            matrix.extend((size, profile, client, executable, workers, rep) for client, executable, workers in order)
    else:
        rng.shuffle(matrix)
    for size, profile, client, executable, workers, rep in matrix:
        sha = hashes[size]
        with Server(size * MIB, '"' + sha + '"', args.shared_mib_sec if profile == "shared" else 0, 0) as server, \
             tempfile.TemporaryDirectory(prefix="fastget-v5-") as folder:
            controller = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            controller.start()
            try:
                out = Path(folder) / "out.bin"
                url = f"http://127.0.0.1:{server.server_port}/fixture.bin"
                if client.startswith("v"):
                    cmd = [executable, url, "--output", str(out), "--workers", str(workers), "--sha256", sha, "--json"]
                    if args.mode == "fixed":
                        cmd.append("--no-resume")
                elif client == "curl":
                    cmd = [executable, "-q", "--silent", "--show-error", "--fail", "--output", str(out), url]
                else:
                    cmd = [executable, "--no-conf=true", "--file-allocation=none", "--auto-file-renaming=false",
                           "--allow-overwrite=false", "--summary-interval=0", "--split=4",
                           "--max-connection-per-server=4", "--min-split-size=1M",
                           f"--dir={folder}", "--out=out.bin", url]
                dl, cpu, rss, stdout = execute(cmd)
                transfer_s, actual_workers, verify = dl, 1 if client == "curl" else "", 0
                if client.startswith("v"):
                    report = json.loads(stdout)
                    assert report["sha256"] == sha, (client, report)
                    actual_workers = report["workers"]
                    assert report["bytes"] == size * MIB and report.get("reused_bytes", 0) == 0
                else:
                    verify, verify_cpu, verify_rss, verification = execute([sha256sum, "--binary", str(out)])
                    assert verification.split()[0] == sha
                    cpu += verify_cpu
                    rss = max(rss, verify_rss)
                assert out.stat().st_size == size * MIB
                with out.open("rb") as stream:
                    assert hashlib.file_digest(stream, "sha256").hexdigest() == sha
                total = dl + verify
                with server.lock:
                    rows.append(dict(zip(columns, (args.mode, profile, size, client, workers, actual_workers,
                                 rep, transfer_s, verify, total, size / total, cpu, rss or "",
                                 server.sent, server.requests, sha))))
                print(f"{profile} {size} MiB {client}/{workers} #{rep}: {total:.3f}s (incl. SHA-256)", flush=True)
            finally:
                server.shutdown()
                controller.join()
    with (args.output_dir / "runs.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    cpu = platform.machine()
    if Path("/proc/cpuinfo").is_file():
        if model := re.search(r"^model name\s*:\s*(.+)$", Path("/proc/cpuinfo").read_text(), re.MULTILINE):
            cpu = model[1]
    lines = ["# v0.4 vs. v0.5 performance", "",
             f"- Linux {platform.release()} {platform.machine()}; {cpu}; temporary storage: {tmp_fs}.",
             f"- {args.reps} randomized repetitions per configuration; medians below.",
             "- Focused one-worker comparisons pair the versions at each repetition." if args.paired_fastget_only else "- Configurations and clients are shuffled.",
             f"- Mode: `{args.mode}`; shared cap {args.shared_mib_sec} MiB/s aggregate, not per connection.",
             "- Synthetic loopback HTTP/1.1; no WAN/TLS or physical disk claims.",
             "- Fastget verifies the expected SHA-256 internally; curl/aria2 time includes running sha256sum after download.",
             "- End-to-end includes process startup. Independent checksum validation for every output is outside timing.",
             "- Peak memory is sampled post-exec VmHWM every 10 ms; short processes may be missed. For curl/aria2, max of transfer and verification process samples.",
             "- CPU includes user+system for transfer and timed hash phases, excludes server.",
             f"- aria2: {subprocess.check_output([aria, '--version'], text=True).splitlines()[0] if aria else 'unavailable; no result'}",
             "- [Raw CSV](runs.csv)", ""]
    for name, executable in (("v0.4", baseline), ("v0.5", candidate), ("curl", curl), ("sha256sum", sha256sum)):
        with open(executable, "rb") as stream:
            lines.append(f"- {name} measured binary SHA-256: `{hashlib.file_digest(stream, 'sha256').hexdigest()}`.")
    lines += ["", "| Profile | MiB | Client | Workers | Total s | External SHA s | MiB/s | CPU s | VmHWM KiB | v0.4/v0.5 |",
              "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|"]
    for size in sorted(args.sizes):
        for profile in args.profiles:
            group = [r for r in rows if r["size_mib"] == size and r["profile"] == profile]
            for client, _, workers in clients:
                data = [r for r in group if r["client"] == client and r["workers_requested"] == workers]
                total, verify, cpu_s = (statistics.median(r[k] for r in data) for k in ("total_s", "external_verify_s", "cpu_s"))
                rss = [r["peak_rss_kib"] for r in data if r["peak_rss_kib"]]
                rss_text = f"{statistics.median(rss):.0f}" if rss else "—"
                prior = [r["total_s"] for r in group if r["client"] == "v0.4" and r["workers_requested"] == workers]
                change = f"{statistics.median(prior) / total:.2f}×" if client == "v0.5" else "—"
                lines.append(f"| {profile} | {size} | {client} | {workers} | {total:.4f} | {verify:.4f} | {size / total:.1f} | {cpu_s:.4f} | {rss_text} | {change} |")
    lines += ["", f"All {len(rows)} timed outputs matched the fixture size and SHA-256."]
    (args.output_dir / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()

