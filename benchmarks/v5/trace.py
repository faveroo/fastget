#!/usr/bin/env python3
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v2"))
from run import Server, MIB, digest

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--size", type=int, default=64)
    p.add_argument("--output", type=Path, default=Path("benchmarks/v5/results/strace.txt"))
    a = p.parse_args()
    if a.size < 1:
        p.error("positive size required")
    outputs = [f"Separate Linux syscall-count profiles ({a.size} MiB, uncapped).",
               "Strace tracing changes overhead; these are counts, not benchmark timings."]
    sha = digest(a.size * MIB)
    for name, executable in (("v0.4", a.baseline), ("v0.5", a.candidate)):
        for workers in (1, 4):
            with Server(a.size * MIB, '"' + sha + '"', 0, 0) as s, tempfile.TemporaryDirectory() as temp:
                t = threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
                t.start()
                out = Path(temp) / "out.bin"
                try:
                    run = subprocess.run(["strace", "-f", "-c", "-e", "trace=read,write,pread64,pwrite64,futex,fsync,fdatasync",
                                          str(executable.resolve(strict=True)), f"http://127.0.0.1:{s.server_port}/fixture.bin",
                                          "--workers", str(workers), "--output", str(out), "--sha256", sha, "--no-resume"],
                                         capture_output=True, text=True, timeout=90)
                    if run.returncode:
                        raise RuntimeError(run.stderr)
                    with out.open("rb") as f:
                        assert hashlib.file_digest(f, "sha256").hexdigest() == sha
                    outputs.extend(["", f"=== {name}, workers={workers} ===", run.stderr.strip()])
                finally:
                    s.shutdown()
                    t.join()
    a.output.parent.mkdir(parents=True, exist_ok=True)
    a.output.write_text("\n".join(outputs) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()

