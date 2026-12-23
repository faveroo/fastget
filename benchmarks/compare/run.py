#!/usr/bin/env python3
"""Fixed, bounded loopback comparison of Fastget, curl and aria2 with SHA-256."""
import argparse
import csv
import contextlib
import hashlib
import json
import os
from pathlib import Path
import platform
import random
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
from run import Handler, MIB, Server, digest

SEED = 20261223
SIZES = (16, 64)
CLIENTS = (("curl", 1), ("fastget", 1), ("fastget", 4), ("aria2", 1), ("aria2", 4))
PROFILES = (("uncapped", 0), ("shared-32", 32))
REPETITIONS = 3


class CountingHandler(Handler):
    def do_GET(self):
        server = self.server
        with server.lock:
            server.gets += 1
            server.range_gets += int("Range" in self.headers)
            server.active_gets += 1
            server.peak_gets = max(server.peak_gets, server.active_gets)
        try:
            super().do_GET()
        finally:
            with server.lock:
                server.active_gets -= 1


class CountingServer(Server):
    def __init__(self, size, tag, shared_rate):
        super().__init__(size, tag, shared_rate, 0)
        self.RequestHandlerClass = CountingHandler
        self.gets = self.range_gets = self.active_gets = self.peak_gets = 0

    def counts(self):
        # Account for responses that end just after the client process exits.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with self.lock:
                if self.active_gets == 0:
                    return self.sent, self.requests, self.gets, self.range_gets, self.peak_gets
            time.sleep(0.02)
        raise RuntimeError("local HTTP handlers did not become idle")


def timed(command, scratch, time_bin, label):
    stats = scratch / (label + ".rss")
    env = {"PATH": os.defpath, "LANG": "C", "LC_ALL": "C", "HOME": str(scratch)}
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        started = time.perf_counter()
        proc = subprocess.Popen(
            [time_bin, "-f", "%M", "-o", str(stats), "--", *command],
            env=env, cwd=scratch, stdout=stdout, stderr=stderr, start_new_session=True,
        )
        try:
            code = proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
            raise RuntimeError(f"{label} timed out") from None
        elapsed = time.perf_counter() - started
        if code:
            stderr.seek(0)
            stdout.seek(0)
            raise RuntimeError(f"{label} exited {code}: {stderr.read(1024)!r} {stdout.read(1024)!r}")
        stdout.seek(0)
        data = stdout.read(65536).decode("utf-8", errors="replace")
    return elapsed, int(stats.read_text().strip()), data


def verify(output, size, expected):
    if output.stat().st_size != size:
        raise RuntimeError("size mismatch")
    with output.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise RuntimeError("independent SHA-256 mismatch")


def trial(tools, binary, profile, cap, mib, client, workers, rep, sha):
    size = mib * MIB
    with CountingServer(size, '"' + sha + '"', cap) as server, tempfile.TemporaryDirectory(prefix="fastget-compare-") as folder:
        scratch = Path(folder)
        output = scratch / "data.bin"
        url = f"http://127.0.0.1:{server.server_port}/fixture.bin"
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            if client == "fastget":
                cmd = [binary, url, "--output", str(output), "--workers", str(workers),
                       "--sha256", sha, "--json"]
            elif client == "curl":
                cmd = [tools["curl"], "-q", "--noproxy", "*", "--proto", "=http", "--max-time", "40",
                       "--silent", "--show-error", "--fail", "--output", str(output), url]
            else:
                cmd = [tools["aria2c"], "--no-conf=true", "--no-netrc=true", "--enable-rpc=false",
                       "--enable-dht=false", "--enable-dht6=false", "--bt-enable-lpd=false",
                       "--follow-torrent=false", "--follow-metalink=false", "--file-allocation=none",
                       "--allow-overwrite=false", "--auto-file-renaming=false",
                       "--max-concurrent-downloads=1", f"--split={workers}",
                       f"--max-connection-per-server={workers}", "--min-split-size=1M",
                       "--max-tries=1", "--connect-timeout=3", "--timeout=15",
                       "--console-log-level=error", "--summary-interval=0",
                       "--check-integrity=true", f"--checksum=sha-256={sha}",
                       f"--dir={scratch}", "--out=data.bin", url]

            download, download_rss, report = timed(cmd, scratch, tools["time"], "download")
            checksum_s = checksum_rss = 0
            actual_workers = retries = ""
            if client == "curl":
                # Count an explicit SHA-256 command in curl's end-to-end time.
                checksum_s, checksum_rss, check = timed(
                    [tools["sha256sum"], str(output)], scratch, tools["time"], "checksum"
                )
                if check.split()[0] != sha:
                    raise RuntimeError("curl checksum mismatch")
                actual_workers = 1
            elif client == "fastget":
                report = json.loads(report)
                if (report["sha256"] != sha or report["bytes"] != size
                        or report["reused_bytes"] != 0 or report["cache_hit"]):
                    raise RuntimeError("Fastget success report mismatch")
                actual_workers, retries = report["workers"], report["retries"]
            verify(output, size, sha)  # independent audit of all three, excluded from timing
            sent, requests, gets, range_gets, peak_gets = server.counts()
            total = download + checksum_s
            row = dict(profile=profile, size_mib=mib, client=client, workers_requested=workers,
                       workers_reported=actual_workers, rep=rep, download_s=round(download, 6),
                       external_sha_s=round(checksum_s, 6), total_s=round(total, 6),
                       mib_per_s=round(mib / total, 3), peak_rss_kib=max(download_rss, checksum_rss),
                       download_rss_kib=download_rss, external_sha_rss_kib=checksum_rss,
                       server_sent_bytes=sent, server_requests=requests, get_requests=gets,
                       range_get_requests=range_gets, peak_get_handlers=peak_gets,
                       retries=retries, sha256=sha)
            print(f"{profile} {mib} MiB {client}/{workers} #{rep}: {total:.3f}s, RSS {row['peak_rss_kib']} KiB", flush=True)
            return row
        finally:
            server.shutdown()
            thread.join(timeout=3)


def version(command):
    return subprocess.check_output(command, text=True, timeout=5).splitlines()[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("Linux required")
    tools = {name: shutil.which(name) for name in ("curl", "aria2c", "sha256sum")}
    tools["time"] = "/usr/bin/time" if Path("/usr/bin/time").is_file() else None
    if not all(tools.values()):
        parser.error("curl, aria2c, GNU time and sha256sum are required")
    binary = str(args.binary.resolve(strict=True))
    args.output_dir.mkdir(parents=True, exist_ok=False)
    hashes = {n: digest(n * MIB) for n in SIZES}
    jobs = [(profile, cap, mib, client, workers, rep, hashes[mib])
            for profile, cap in PROFILES for mib in SIZES for client, workers in CLIENTS
            for rep in range(1, REPETITIONS + 1)]
    random.Random(SEED).shuffle(jobs)
    rows = [trial(tools, binary, *job) for job in jobs]
    with (args.output_dir / "runs.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    with open(binary, "rb") as f:
        binary_sha = hashlib.file_digest(f, "sha256").hexdigest()
    meta = dict(platform=platform.platform(), python=sys.version, fastget=version([binary, "--version"]),
                binary_sha256=binary_sha, curl=version([tools["curl"], "--version"]),
                aria2=version([tools["aria2c"], "--version"]), seed=SEED, repetitions=REPETITIONS,
                source_commit=os.environ.get("GITHUB_SHA", "local build; source commit not inferred"),
                temp_fs=version(["findmnt", "-no", "FSTYPE", "-T", tempfile.gettempdir()]) if shutil.which("findmnt") else "unknown")
    (args.output_dir / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    lines = ["# Three-client loopback benchmark", "",
             f"All {len(rows)} files passed exact size and independent SHA-256.",
             "End-to-end integrity-checked local HTTP, not WAN performance.", "",
             "| Profile | MiB | Client | Workers requested | Median s | MiB/s | Median peak RSS KiB | Median application bytes | Max GET handlers |",
             "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    for profile, _ in PROFILES:
        for mib in SIZES:
            for client, workers in CLIENTS:
                group = [r for r in rows if (r["profile"], r["size_mib"], r["client"], r["workers_requested"]) == (profile, mib, client, workers)]
                med = statistics.median(r["total_s"] for r in group)
                rss = statistics.median(r["peak_rss_kib"] for r in group)
                sent = statistics.median(r["server_sent_bytes"] for r in group)
                parallel = max(r["peak_get_handlers"] for r in group)
                lines.append(f"| {profile} | {mib} | {client} | {workers} | {med:.3f} | {mib/med:.1f} | {rss:.0f} | {sent:.0f} | {parallel} |")
    lines += ["", "See runs.csv and metadata.json for each observation and provenance.",
              "The same fixture is used for all clients. Fastget uses normal resume-enabled mode,",
              "aria2 verifies the supplied SHA-256 itself and curl includes a separate timed checksum process.",
              "RSS is the larger GNU time peak of the client and any separate checksum process; it excludes the server.",
              "GET handler occupancy is measured at the server, not a proof of exact client socket concurrency.",
              "Server bytes count successful application writes, including probe or overlapping range bytes."]
    (args.output_dir / "README.md").write_text("\n".join(lines) + "\n")
    # Durable, bounded raw observations in CI logs as well as the uploaded artifact.
    print("\n".join(lines), flush=True)
    print("COMPARISON_METADATA=" + json.dumps(meta, separators=(",", ":")), flush=True)
    for row in rows:
        print("COMPARISON_ROW=" + json.dumps(row, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
