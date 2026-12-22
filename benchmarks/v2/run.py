#!/usr/bin/env python3
"""Controlled local Fastget/curl comparison (Linux or POSIX, Python 3.11+)."""
import argparse, csv, hashlib, json, os, platform, random, re, shutil, signal, statistics
import subprocess, tempfile, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MIB = 1024 ** 2
BLOCK = random.Random(42).randbytes(MIB)
CHUNK = 128 * 1024
TAIL = memoryview(BLOCK)[8:]
KILL_AFTER = 2.5

class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, size, tag, shared_rate, latency):
        super().__init__(("127.0.0.1", 0), Handler)
        self.limit = shared_rate * MIB
        self.delay = latency / 1000
        self.size, self.tag = size, tag
        self.lock = threading.Lock()
        self.next_send, self.sent, self.requests = 0, 0, 0
    def schedule(self, size):
        if self.limit:
            with self.lock:
                self.next_send = max(time.perf_counter(), self.next_send) + size / self.limit
                due = self.next_send
            time.sleep(max(0, due - time.perf_counter()))

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *args):
        pass
    def do_HEAD(self):
        self.reply(False)
    def do_GET(self):
        self.reply(True)
    def reply(self, body):
        if self.path != "/fixture.bin":
            self.send_error(404)
            return
        server = self.server
        with server.lock:
            server.requests += 1
        time.sleep(server.delay)
        size, etag = server.size, server.tag
        if self.headers.get("If-Match", etag) not in (etag, "*"):
            self.send_error(412)
            return
        first, end = 0, size - 1
        match = re.fullmatch(r"bytes=([0-9]+)-([0-9]*)", self.headers.get("Range", ""))
        partial = bool(body and match and self.headers.get("If-Range", etag) == etag)
        if partial:
            first = int(match[1])
            end = min(int(match[2]), end) if match[2] else end
        if first > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(206 if partial else 200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Content-Length", str(end - first + 1))
        if partial:
            self.send_header("Content-Range", f"bytes {first}-{end}/{size}")
        self.end_headers()
        if not body:
            return
        start = first
        try:
            while start <= end:
                offset = start % len(BLOCK)
                length = min(CHUNK, len(BLOCK) - offset, end - start + 1)
                server.schedule(length)
                if offset < 8:
                    index = (start // MIB).to_bytes(8, 'big')
                    self.wfile.write(index[offset:min(8, offset + length)])
                    if offset + length > 8:
                        self.wfile.write(TAIL[:offset + length - 8])
                else:
                    self.wfile.write(TAIL[offset - 8:offset + length - 8])
                with server.lock:
                    server.sent += length
                start += length
        except (ConnectionError, OSError):
            pass

def digest(size):
    sha = hashlib.sha256()
    for index in range(size // MIB):
        sha.update(index.to_bytes(8, 'big'))
        sha.update(TAIL)
    return sha.hexdigest()

def execute(command, output, abort=None):
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    with tempfile.TemporaryFile() as log:
        started = time.perf_counter()
        proc = subprocess.Popen(command, env=env, stdout=log, stderr=log)
        def deliver(sig):
            try:
                os.kill(proc.pid, sig)
            except ProcessLookupError:
                pass
        timeout = threading.Timer(180, deliver, args=(signal.SIGKILL,))
        timeout.start()
        timer = threading.Timer(abort, deliver, args=(signal.SIGKILL,)) if abort else None
        if timer:
            timer.start()
        try:
            _, status, usage = os.wait4(proc.pid, 0)
            code = proc.returncode = os.waitstatus_to_exitcode(status)
            elapsed = time.perf_counter() - started
        finally:
            timeout.cancel()
            if timer:
                timer.cancel()
        if code != (-signal.SIGKILL if abort else 0):
            log.seek(0)
            raise RuntimeError(f"{command[0]} exit {code}: {log.read()[-3000:].decode(errors='replace')}")
        log.seek(0)
        report = json.loads(log.read()) if not abort and "--json" in command else {}
    return elapsed, usage.ru_utime + usage.ru_stime, usage.ru_maxrss, report

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, default=Path("benchmarks/v2/results"))
    p.add_argument("--sizes", type=int, nargs="+", default=[1, 64, 256])
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--large", action="store_true", help="also measure 1024 MiB uncapped")
    p.add_argument("--resume-test", action="store_true", help="kill and resume a capped 64 MiB download")
    p.add_argument("--modes", choices=["uncapped", "shared", "latency"], nargs="+",
                   default=["uncapped", "shared", "latency"])
    a = p.parse_args()
    if platform.system() != "Linux":
        p.error("Linux required to report wait4 peak RSS in KiB")
    if a.reps < 1 or min(a.sizes) < 1 or len(set(a.sizes)) != len(a.sizes):
        p.error("positive values and distinct sizes required")
    binary = a.binary.resolve(strict=True)
    modes = {"uncapped": (0, 0), "shared": (64, 0), "latency": (64, 40)}
    curl = shutil.which("curl")
    aria = shutil.which("aria2c")
    clients = ["fastget-1", "fastget-4", "fastget-adaptive"] + (["curl-1"] if curl else []) + (["aria2-4"] if aria else [])
    sizes = sorted(set(a.sizes + ([1024] if a.large else [])))
    selected_modes = list(dict.fromkeys(a.modes + (["uncapped"] if a.large else [])))
    a.output_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    profile_pairs = [(size, mode) for size in sizes for mode in selected_modes
                     if size != 1024 or mode == "uncapped"]
    if a.resume_test:
        profile_pairs.append((64, "restart"))
    for size, mode in profile_pairs:
        sha = digest(size * MIB)
        rate, lag = (16, 20) if mode == "restart" else modes[mode]
        jobs = [(rep, client) for rep in range(1, a.reps + 1) for client in clients
                if mode != "restart" or client not in {"aria2-4", "fastget-adaptive"}]
        random.Random(f"{size}-{mode}").shuffle(jobs)
        for rep, client in jobs:
            with Server(size * MIB, '"' + sha + '"', rate, lag) as server, tempfile.TemporaryDirectory(prefix="fastget-bench-v2-") as scratch:
                output = Path(scratch) / "out.bin"
                url = f"http://127.0.0.1:{server.server_port}/fixture.bin"
                t = threading.Thread(target=server.serve_forever, daemon=True)
                t.start()
                before, restarted_bytes, reused = (0, 0, 0, {}), 0, 0
                if client.startswith("fastget"):
                    cmd = [str(binary), url, "--output", str(output), "--workers",
                           "4" if client == "fastget-adaptive" else client[-1], "--json"]
                    if client == "fastget-adaptive":
                        cmd += ["--adaptive"]
                    if mode != "restart":
                        cmd += ["--no-resume"]
                    resume_cmd = cmd
                elif client == "curl-1":
                    cmd = [curl, "-q", "--silent", "--show-error", "--fail", "--output", str(output), url]
                    resume_cmd = cmd + ["--continue-at", "-"]
                else:
                    cmd = [aria, "--no-conf=true", "--file-allocation=none",
                           "--auto-file-renaming=false", "--allow-overwrite=false", "--summary-interval=0",
                           "--split=4", "--max-connection-per-server=4", "--min-split-size=1M",
                           f"--dir={scratch}", "--out=out.bin", url]
                    resume_cmd = cmd
                try:
                    if mode == "restart":
                        before = execute(cmd, output, abort=KILL_AFTER)
                        time.sleep(0.25)
                        with server.lock:
                            restarted_bytes = server.sent
                        if client == "curl-1":
                            reused = output.stat().st_size
                    measured_cmd = resume_cmd if mode == "restart" else cmd
                    elapsed, cpu, rss, report = execute(measured_cmd, output)
                    if report:
                        if report["sha256"] != sha:
                            raise RuntimeError("Fastget reported an unexpected SHA-256")
                        reused = report["reused_bytes"]
                    actual_workers = report.get("workers", 1 if client == "curl-1" else "")
                    elapsed += before[0]
                    cpu += before[1]
                    rss = max(rss, before[2])
                    with output.open("rb") as f:
                        actual = hashlib.file_digest(f, "sha256").hexdigest()
                    if actual != sha or output.stat().st_size != size * MIB:
                        raise RuntimeError(f"{client} failed integrity check")
                    with server.lock:
                        transferred, requests = server.sent, server.requests
                    excess = max(0, transferred - size * MIB)
                    rows.append((mode, size, client, rep, elapsed, size / elapsed, cpu, rss,
                                 transferred, restarted_bytes, excess, requests, actual, reused, actual_workers))
                    print(f"{mode} {size} MiB {client} #{rep}: {elapsed:.3f}s, {excess:,} excess bytes", flush=True)
                finally:
                    server.shutdown()
                    t.join()
    with (a.output_dir / "runs.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["profile", "size_mib", "client", "repetition", "seconds", "mib_per_s", "cpu_seconds",
                         "peak_rss_kib", "server_bytes", "bytes_before_restart", "excess_server_bytes", "requests", "sha256", "reused_bytes", "reported_workers"])
        writer.writerows(rows)
    with binary.open("rb") as f:
        identity = hashlib.file_digest(f, "sha256").hexdigest()
    cpu_model = platform.machine()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo.read_text(), re.MULTILINE)
        if model:
            cpu_model = model[1]
    temp_fs = "unknown"
    if shutil.which("findmnt"):
        temp_fs = subprocess.run(["findmnt", "-no", "FSTYPE", "-T", tempfile.gettempdir()],
                                 capture_output=True, text=True).stdout.strip() or temp_fs
    info = [
        "# Fastget comparative benchmark", "",
        f"- Linux {platform.machine()}, kernel {platform.release()}; CPU: {cpu_model}; temporary filesystem: {temp_fs}.",
        f"- {a.reps} randomized repetitions per configuration.",
        f"- Fastget binary SHA-256: `{identity}`.",
        "- One shared server upload cap (64 MiB/s total) on capped profiles, across client connections.",
        "- Latency profile also adds 40 ms per HTTP request before headers; not network RTT emulation.",
        f"- Restart profile (if selected): SIGKILL after {KILL_AFTER} s at shared 16 MiB/s + 20 ms/request, then resume.",
        "- Times are end-to-end CLI durations, summed across both processes on restart; artificial 250 ms pause excluded.",
        "- All outputs are verified externally outside timing. Fastget also computes SHA-256 internally as part of its normal transfer; curl/aria2 do not.",
        "- Fastget uses `--no-resume` outside the restart profile; adaptive mode uses fixed-size work segments and can vary active concurrency.",
        "- Curl resume uses the existing byte offset but not Fastget’s identity and per-chunk hash checks. Results use a stable fixture and do not compare equivalent guarantees.",
        "- Server byte counts include probes and bytes handed to sockets that a killed process might not persist. Excess is application bytes beyond file size, not TCP retransmissions.",
        "- Raw RSS is wait4 peak (max across attempts); if values share the launcher floor, treat RSS as inconclusive. CPU sums user and system time.",
        f"- curl: {subprocess.check_output([curl, '--version'], text=True).splitlines()[0] if curl else 'not available'}. Single file, one stream.",
        f"- aria2: {subprocess.check_output([aria, '--version'], text=True).splitlines()[0] if aria else 'not available; not benchmarked'}.",
        "- Synthetic HTTP over loopback; no TLS, WAN, or physical disk claim.",
        "- Full observations: [runs.csv](runs.csv).", "",
        "| Profile | Size (MiB) | Client | Median s | MiB/s | CPU s | RSS (KiB) | Excess bytes |",
        "|---|---:|---|---:|---:|---:|---:|---:|",
    ]
    for mode, size, client in sorted(set(r[:3] for r in rows)):
        group = [r for r in rows if r[:3] == (mode, size, client)]
        seconds, rate, cpu, rss, excess = (statistics.median(r[i] for r in group) for i in (4, 5, 6, 7, 10))
        info.append(f"| {mode} | {size} | {client} | {seconds:.4f} | {rate:.1f} | {cpu:.4f} | {rss:.0f} | {excess:.0f} |")
    if a.resume_test:
        info += ["", "## Restart details", "", "| Client | Median reused (MiB) | Median excess (MiB) | Workers |",
                 "|---|---:|---:|---:|"]
        for client in sorted(set(r[2] for r in rows if r[0] == "restart")):
            group = [r for r in rows if r[0] == "restart" and r[2] == client]
            reused, excess = (statistics.median(r[i] for r in group) / MIB for i in (13, 10))
            workers = ", ".join(map(str, sorted({r[14] for r in group})))
            info.append(f"| {client} | {reused:.2f} | {excess:.2f} | {workers} |")
    info += ["", f"All {len(rows)} completed outputs matched the fixture byte count and SHA-256."]
    (a.output_dir / "README.md").write_text("\n".join(info) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()

