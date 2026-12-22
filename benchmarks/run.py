#!/usr/bin/env python3
"""Benchmark the Fastget CLI on a deterministic local HTTP range fixture."""
import argparse
import csv
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import os
import platform
import random
import re
import shutil
import statistics
import subprocess
import tempfile
import threading
import time

MIB = 1024**2
CHUNK = 128 * 1024

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_HEAD(self):
        self.reply(False)

    def do_GET(self):
        self.reply(True)

    def reply(self, body):
        asset = self.server.assets.get(self.path)
        if asset is None:
            self.send_error(404)
            return
        data, digest = asset
        etag = '"' + digest + '"'
        expected = self.headers.get("If-Match")
        if expected and expected not in (etag, "*"):
            self.send_error(412)
            return
        size = len(data)
        start, end = 0, size - 1
        requested = self.headers.get("Range")
        match = re.fullmatch(r"bytes=([0-9]+)-([0-9]*)", requested or "")
        partial = body and match and self.headers.get("If-Range", etag) == etag
        if partial:
            start = int(match[1])
            end = min(int(match[2]), end) if match[2] else end
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        if body:
            self.server.responses.append(206 if partial else 200)
        self.send_response(206 if partial else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Content-Type", "application/octet-stream")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if not body:
            return
        rate = self.server.rate
        started = time.perf_counter()
        try:
            for pos in range(start, end + 1, CHUNK):
                stop = min(pos + CHUNK, end + 1)
                if rate:
                    time.sleep(max(0, (stop - start) / rate - (time.perf_counter() - started)))
                self.wfile.write(data[pos:stop])
        except (BrokenPipeError, ConnectionResetError):
            pass

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("benchmarks/results"))
    parser.add_argument("--sizes", type=int, nargs="+", default=[1, 16, 64])
    parser.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4, 8])
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--cap-mib-s", type=int, default=16)
    args = parser.parse_args()
    if min(*args.sizes, *args.workers, args.reps, args.cap_mib_s) < 1 or 1 not in args.workers:
        parser.error("positive values required and --workers must include 1")
    if len(set(args.sizes)) != len(args.sizes) or len(set(args.workers)) != len(args.workers):
        parser.error("sizes and worker counts must not repeat")
    binary = args.binary.resolve(strict=True)
    with binary.open("rb") as f:
        binary_hash = hashlib.file_digest(f, "sha256").hexdigest()
    child_env = {key: value for key, value in os.environ.items()
                 if key.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}}
    destination = args.output_dir
    destination.mkdir(parents=True, exist_ok=True)
    rng = random.Random(421)
    fixture = rng.randbytes(max(args.sizes) * MIB)
    assets = {}
    for size in args.sizes:
        data = memoryview(fixture)[:size * MIB]
        assets[f"/{size}.bin"] = (data, hashlib.sha256(data).hexdigest())
    jobs = [(size, workers, rep) for rep in range(1, args.reps + 1)
            for size in args.sizes for workers in args.workers]
    rows = []
    profiles = [("unlimited", 0), ("per-connection-cap", args.cap_mib_s * MIB)]
    with tempfile.TemporaryDirectory(prefix="fastget-bench-") as temp:
        temporary = Path(temp)
        filesystem = shutil.disk_usage(temporary)
        for name, rate in profiles:
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.assets, server.rate = assets, rate
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                shuffled = jobs.copy()
                rng.shuffle(shuffled)
                for size, workers, rep in shuffled:
                    path = f"/{size}.bin"
                    url = f"http://127.0.0.1:{server.server_port}{path}"
                    output = temporary / "out.bin"
                    server.responses = []
                    started = time.perf_counter()
                    run = subprocess.run([str(binary), url, "--output", str(output), "--workers", str(workers)],
                                         capture_output=True, text=True, timeout=180, env=child_env)
                    elapsed = time.perf_counter() - started
                    if run.returncode:
                        raise RuntimeError(f"{size=} {workers=} {rep=}: {run.stderr.strip()}")
                    with output.open("rb") as f:
                        actual = hashlib.file_digest(f, "sha256").hexdigest()
                    if actual != assets[path][1] or output.stat().st_size != size * MIB:
                        raise RuntimeError("Downloaded bytes differ from the fixture")
                    output.unlink()
                    rows.append((name, size, workers, rep, elapsed, size / elapsed, actual,
                                 server.responses.count(200), server.responses.count(206)))
                    print(f"{name}: {size} MiB, {workers} workers, #{rep}: {elapsed:.3f}s", flush=True)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()
    with (destination / "runs.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["profile", "size_mib", "workers", "repetition", "seconds", "mib_per_second", "sha256", "http_200", "http_206"])
        writer.writerows(rows)
    cpu = platform.processor() or platform.machine()
    linux_cpu = Path("/proc/cpuinfo")
    if linux_cpu.is_file():
        match = re.search(r"^model name\s*:\s*(.+)$", linux_cpu.read_text(), re.MULTILINE)
        if match:
            cpu = match[1]
    temp_mount = ""
    if platform.system() == "Linux" and shutil.which("findmnt"):
        mount = subprocess.run(["findmnt", "-no", "FSTYPE", "-T", tempfile.gettempdir()],
                               capture_output=True, text=True)
        temp_mount = f" ({mount.stdout.strip()})" if mount.stdout.strip() else ""
    report = [
        "# Fastget benchmark", "",
        f"- Host: {platform.system()} {platform.machine()}, {cpu}",
        f"- Measured binary SHA-256: `{binary_hash}`",
        f"- Temporary filesystem: {filesystem.total / MIB:.0f} MiB capacity{temp_mount}",
        f"- {args.reps} repetitions per configuration; tables use median wall times.",
        "- Local HTTP/1.1 fixture, deterministic in-memory data; output written to disk.",
        f"- Capped profile: {args.cap_mib_s} MiB/s per HTTP response, not a shared bandwidth limit.",
        "- Timing includes CLI startup, HTTP transfers, output creation and finalization. SHA-256 validation is outside the timer.",
        "- These are synthetic loopback measurements, not WAN/TLS performance or a guarantee of speedup.",
        "- Raw per-run data and HTTP 200/206 counts (including the range probe): [runs.csv](runs.csv).", "",
    ]
    for name, _ in profiles:
        report += [f"## {name}", "", "| Size | Workers | Median (s) | MiB/s | vs. 1 worker |",
                   "|---:|---:|---:|---:|---:|"]
        for size in args.sizes:
            def seconds(workers):
                return statistics.median(row[4] for row in rows if row[:3] == (name, size, workers))
            baseline = seconds(1)
            for workers in args.workers:
                elapsed = seconds(workers)
                report.append(f"| {size} MiB | {workers} | {elapsed:.4f} | {size / elapsed:.1f} | {baseline / elapsed:.2f}× |")
        report.append("")
    report.append(f"All {len(rows)} timed outputs matched the fixture's size and SHA-256.")
    (destination / "README.md").write_text("\n".join(report) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()

