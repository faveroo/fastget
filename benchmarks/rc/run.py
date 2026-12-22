#!/usr/bin/env python3
"""Bounded local release-candidate benchmark; see README.md."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v2"))
from run import Server, MIB, digest

ENV = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}


def run(command, timeout=120):
    start = time.perf_counter()
    p = subprocess.run(command, env=ENV, capture_output=True, text=True, timeout=timeout)
    elapsed = time.perf_counter() - start
    if p.returncode:
        raise RuntimeError(f"{Path(command[0]).name} exited {p.returncode}: {p.stderr[-1000:]}")
    return elapsed, p.stdout


def verify(path, size, sha):
    if path.stat().st_size != size:
        raise RuntimeError("size mismatch")
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != sha:
            raise RuntimeError("independent SHA-256 mismatch")


def fg(binary, url, output, workers, sha):
    return [binary, url, "--output", str(output), "--workers", str(workers),
            "--sha256", sha, "--json"]


def controller(server):
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    return thread


def recovery(binary, sha, size):
    with Server(size, '"' + sha + '"', 32, 0) as server, tempfile.TemporaryDirectory(prefix="fastget-restart-") as folder:
        handler = controller(server)
        try:
            out = Path(folder) / "output.bin"
            manifest = out.with_name("." + out.name + ".fastget-state") / "manifest.json"
            url = f"http://127.0.0.1:{server.server_port}/fixture.bin"
            command = fg(binary, url, out, 1, sha)
            start = time.perf_counter()
            child = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=ENV)
            completed = 0
            interrupted = False
            deadline = start + 20
            try:
                while child.poll() is None and time.perf_counter() < deadline:
                    try:
                        state = json.loads(manifest.read_text())
                        completed = sum(item is not None for item in state["completed"])
                    except (OSError, ValueError, KeyError):
                        pass
                    if completed >= 2:
                        child.kill()
                        interrupted = True
                        break
                    time.sleep(.015)
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=10)
            spent = time.perf_counter() - start
            if not interrupted or out.exists():
                raise RuntimeError("could not interrupt after committed checkpoint")
            _, status_json = run([binary, "status", "--output", str(out), "--json"])
            status = json.loads(status_json)
            if status["completed_parts"] < 2 or status["total_bytes"] != size:
                raise RuntimeError(f"checkpoint lost: {status}")
            duration, stdout = run(command)
            result = json.loads(stdout)
            verify(out, size, sha)
            if result["sha256"] != sha or not 0 < result["reused_bytes"] < size:
                raise RuntimeError("restart did not reuse verified bytes")
            _, status_after = run([binary, "status", "--output", str(out), "--json"])
            if json.loads(status_after)["exists"]:
                raise RuntimeError("finished output still has resumable state")
            return {"size_bytes": size, "interruption_s": spent, "resume_s": duration,
                    "status_before": status, "report": result, "status_after": json.loads(status_after)}
        finally:
            server.shutdown()
            handler.join()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--output-dir", type=Path, required=True)
    p.add_argument("--sizes", nargs="+", type=int, default=[64, 256, 512])
    p.add_argument("--shared-sizes", nargs="+", type=int, default=[64, 256])
    p.add_argument("--workers", nargs="+", type=int, default=[1, 2, 4, 8])
    p.add_argument("--reps", type=int, default=3)
    p.add_argument("--resume-mib", type=int, default=128)
    p.add_argument("--shared-mib-sec", type=int, default=128)
    a = p.parse_args()
    if (not sys.platform.startswith("linux") or not 1 <= a.reps <= 10
            or not all(1 <= size <= 1024 for size in a.sizes + a.shared_sizes)
            or not all(1 <= worker <= 16 for worker in a.workers)
            or not 64 <= a.resume_mib <= 512 or not 32 <= a.shared_mib_sec <= 512
            or not set(a.shared_sizes) <= set(a.sizes)
            or any(len(x) != len(set(x)) for x in (a.sizes, a.shared_sizes, a.workers))):
        p.error("invalid or unbounded matrix; Linux required")
    # A valid individual value must not permit an unbounded combinatorial matrix.
    trial_count = (len(a.sizes) + len(a.shared_sizes)) * (1 + len(a.workers)) * a.reps
    requested_mib = (sum(a.sizes) + sum(a.shared_sizes)) * (1 + len(a.workers)) * a.reps
    if trial_count > 100 or requested_mib + 2 * a.resume_mib > 24 * 1024:
        p.error("matrix exceeds the 100-trial / 24 GiB synthetic transfer budget")
    binary = str(a.binary.resolve(strict=True))
    curl = shutil.which("curl")
    if not curl:
        p.error("curl required")
    a.output_dir.mkdir(exist_ok=False, parents=True)
    hashes = {n: digest(n * MIB) for n in set(a.sizes + [a.resume_mib])}
    matrix = [(profile, size, client, worker, rep)
              for profile, sizes in (("uncapped", a.sizes), ("shared", a.shared_sizes))
              for size in sizes for client, worker in [("curl", 1)] + [("fastget", w) for w in a.workers]
              for rep in range(1, a.reps + 1)]
    random.Random(20261222).shuffle(matrix)
    rows = []
    for profile, mib, client, workers, rep in matrix:
        size, sha = mib * MIB, hashes[mib]
        with Server(size, '"' + sha + '"', a.shared_mib_sec if profile == "shared" else 0, 0) as server, tempfile.TemporaryDirectory(prefix="fastget-rc-") as folder:
            thread = controller(server)
            try:
                out = Path(folder) / "data.bin"
                url = f"http://127.0.0.1:{server.server_port}/fixture.bin"
                if client == "fastget":
                    dl, output = run(fg(binary, url, out, workers, sha))
                    report = json.loads(output)
                    external = 0
                    if report["bytes"] != size or report["sha256"] != sha or report["reused_bytes"] != 0:
                        raise RuntimeError("fresh-transfer report mismatch")
                    verified = report["workers"]
                    retries = report["retries"]
                else:
                    dl, _ = run([curl, "-q", "--fail", "--silent", "--show-error", "--output", str(out), url])
                    verify_start = time.perf_counter()
                    verify(out, size, sha)
                    external = time.perf_counter() - verify_start
                    verified, retries = 1, ""
                total = dl + external
                verify(out, size, sha)
                rows.append(dict(profile=profile, size_mib=mib, client=client,
                                 workers_requested=workers, workers_reported=verified, rep=rep,
                                 download_s=dl, external_sha_s=external, total_s=total,
                                 mib_per_s=mib / total, retries=retries, sha256=sha))
                print(f"{profile} {mib} {client}/{workers} #{rep}: {total:.3f}s", flush=True)
            finally:
                server.shutdown()
                thread.join()
    with (a.output_dir / "runs.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    restart = recovery(binary, hashes[a.resume_mib], a.resume_mib * MIB)
    (a.output_dir / "recovery.json").write_text(json.dumps(restart, indent=2) + "\n")
    with open(binary, "rb") as f:
        binary_sha = hashlib.file_digest(f, "sha256").hexdigest()
    meta = {"platform": platform.platform(), "python": sys.version, "fastget": run([binary, "--version"])[1].strip(),
            "binary_sha256": binary_sha, "curl": run([curl, "--version"])[1].splitlines()[0],
            "shared_mib_sec": a.shared_mib_sec, "repetitions": a.reps, "seed": 20261222,
            "temp_dir": tempfile.gettempdir(), "compiler": subprocess.run(["rustc", "--version"],
            capture_output=True, text=True).stdout.strip() if shutil.which("rustc") else "unavailable"}
    if shutil.which("findmnt"):
        meta["temp_fs"] = subprocess.run(["findmnt", "-no", "FSTYPE", "-T", tempfile.gettempdir()],
                                        capture_output=True, text=True).stdout.strip()
    (a.output_dir / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print("| profile | MiB | client | workers | median s | min–max s | median MiB/s |")
    print("|---|---:|---|---:|---:|---:|---:|")
    lines = []
    for profile, size, client, workers in sorted(set((r["profile"], r["size_mib"], r["client"], r["workers_requested"]) for r in rows)):
        vals = [r["total_s"] for r in rows if (r["profile"], r["size_mib"], r["client"], r["workers_requested"]) == (profile, size, client, workers)]
        med = statistics.median(vals)
        line = f"| {profile} | {size} | {client} | {workers} | {med:.3f} | {min(vals):.3f}–{max(vals):.3f} | {size / med:.1f} |"
        print(line)
        lines.append(line)
    summary = ["# Candidate loopback measurements", "", "All measured files passed exact size and independent SHA-256.", "",
               "Fresh resumable Fastget vs. curl + SHA-256, controlled local HTTP. Not WAN performance.",
               "", "| profile | MiB | client | workers | median s | min–max s | median MiB/s |",
               "|---|---:|---|---:|---:|---:|---:|", *lines, "",
               f"Interrupted {a.resume_mib} MiB transfer: {restart['report']['reused_bytes']} bytes reused, final SHA-256 verified.",
               "See runs.csv, recovery.json and metadata.json for raw evidence."]
    (a.output_dir / "README.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
    print("Recovery:", json.dumps(restart), flush=True)


if __name__ == "__main__":
    main()
