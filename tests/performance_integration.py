"""Regression coverage for the CLI's buffered writes and digest handling.

Run with: python3 tests/performance_integration.py target/release/fastget
"""
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest

BINARY = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else (
    Path("target/release") / ("fastget.exe" if os.name == "nt" else "fastget")
).resolve()
ENV = {**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
MIB = 1024 * 1024


def payload(size):
    return random.Random(size).getrandbits(8 * size).to_bytes(size, "little")


def digest(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def origin(data, mode="awkward"):
    requests = Counter()
    finishes = []
    guard = threading.Lock()
    later_written = threading.Event()
    stalled = threading.Event()
    release = threading.Event()
    waiting = 0
    fragment_sizes = (1, 63, 4093, 65711, 17, 262147, 5)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_):
            pass

        def do_GET(self):
            try:
                self.transfer()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def transfer(self):
            nonlocal waiting
            span = self.headers.get("Range")
            with guard:
                requests[span] += 1
                attempt = requests[span]
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", span or "")
            if span and not match:
                self.send_error(400)
                return
            view = memoryview(data)
            start = 0
            if match:
                start, end = map(int, match.groups())
                end = min(end, len(view) - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(view)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(view)}")
                view = view[start:end + 1]
            else:
                self.send_response(200)
            probe = span == "bytes=0-0" and self.headers.get("If-Match") is None
            chunked = mode in ("awkward", "too-long") and not probe
            self.send_header("ETag", '"buffer-regression-fixture"')
            self.send_header("Connection", "close")
            self.close_connection = True
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            else:
                self.send_header("Content-Length", str(len(view)))
            self.end_headers()
            if probe:
                self.wfile.write(view)
                return
            if mode == "truncate" and start == 0 and attempt == 1:
                # Cross multiple buffer flush boundaries and leave some tail unwritten.
                limit = len(view) - 73
                for offset in range(0, limit, 4093):
                    # Incorrect bytes from a failed attempt must be overwritten.
                    chunk = view[offset:min(offset + 4093, limit)]
                    self.wfile.write(bytes(byte ^ 0xFF for byte in chunk))
                return
            if mode == "stall" and view:
                # Leave all four workers near EOF simultaneously for RSS sampling.
                self.wfile.write(view[:-1])
                with guard:
                    waiting += 1
                    if waiting == 4:
                        stalled.set()
                release.wait(timeout=10)
                self.wfile.write(view[-1:])
            elif chunked:
                if start == 0 and span:
                    later_written.wait(timeout=2)
                offset = 0
                i = 0
                while offset < len(view):
                    chunk = view[offset:offset + fragment_sizes[i % len(fragment_sizes)]]
                    self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                    self.wfile.write(chunk)
                    self.wfile.write(b"\r\n")
                    offset += len(chunk)
                    i += 1
                if mode == "too-long":
                    self.wfile.write(b"1\r\nX\r\n")
                self.wfile.write(b"0\r\n\r\n")
            else:
                self.wfile.write(view)
            with guard:
                finishes.append(start)
                if start != 0:
                    later_written.set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/fixture", requests, finishes, stalled, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()


def args(url, target, workers, *flags):
    return [str(BINARY), url, "--output", str(target),
            "--workers", str(workers), "--json", *flags]


def run(url, target, workers, *flags):
    return subprocess.run(args(url, target, workers, *flags), env=ENV,
                          capture_output=True, text=True, timeout=30)


class PerformanceTest(unittest.TestCase):
    def assert_result(self, result, target, expected, size):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["sha256"], expected)
        self.assertEqual(report["bytes"], size)
        with target.open("rb") as f:
            self.assertEqual(hashlib.file_digest(f, "sha256").hexdigest(), expected)
        self.assertEqual(target.stat().st_size, size)
        return report

    def test_out_of_order_chunked_bytes_match_in_all_modes(self):
        data = payload(9 * MIB + 131)
        expected = digest(data)
        for label, workers, flags in (
            ("stream", 1, ("--no-resume",)),
            ("parallel", 4, ("--no-resume",)),
            ("resumable", 4, ()),
        ):
            with self.subTest(mode=label), tempfile.TemporaryDirectory() as temp, origin(data) as (
                url, _, finishes, *_,
            ):
                target = Path(temp) / "exact.bin"
                self.assert_result(run(url, target, workers, "--sha256", expected, *flags),
                                   target, expected, len(data))
                if workers > 1:
                    self.assertGreater(len(finishes), 1)
                    self.assertNotEqual(finishes[0], 0)

    def test_retry_overwrites_partial_buffer_and_preserves_other_ranges(self):
        data = payload(7 * MIB + 513)
        expected = digest(data)
        for workers in (1, 3):
            with self.subTest(workers=workers), tempfile.TemporaryDirectory() as temp, origin(
                data, "truncate"
            ) as (url, requests, *_):
                target = Path(temp) / "retry.bin"
                report = self.assert_result(
                    run(url, target, workers, "--no-resume", "--sha256", expected),
                    target, expected, len(data),
                )
                self.assertEqual(report["retries"], 1)
                retried = [span for span, visits in requests.items() if visits == 2]
                self.assertEqual(len(retried), 1, requests)
                self.assertTrue(retried[0] is None or retried[0].startswith("bytes=0-"))

    def test_excess_chunked_body_never_publishes_requested_range(self):
        data = payload(MIB + 59)
        with tempfile.TemporaryDirectory() as temp, origin(data, "too-long") as (url, *_):
            target = Path(temp) / "invalid.bin"
            result = run(url, target, 3, "--no-resume")
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse(target.exists())
            self.assertEqual(list(Path(temp).iterdir()), [])

    def test_deterministic_buffer_boundary_and_worker_edge_sizes(self):
        sizes = (0, 1, 2, 17, 65535, 65536, 65537, 262143, 262144, 262145, MIB + 19)
        for i, size in enumerate(sizes):
            with self.subTest(size=size), tempfile.TemporaryDirectory() as temp, origin(
                payload(size), "straight"
            ) as (url, *_):
                target = Path(temp) / "size.bin"
                workers = (1, 3, 4, 16)[i % 4]
                expected = digest(payload(size))
                result = run(url, target, workers, "--no-resume", "--sha256", expected)
                self.assert_result(result, target, expected, size)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux procfs RSS guard")
    def test_parallel_96_mib_is_not_accumulated_in_memory(self):
        data = payload(96 * MIB + 3)
        expected = digest(data)
        with tempfile.TemporaryDirectory() as temp, origin(data, "stall") as (
            url, _, _, stalled, release,
        ):
            target = Path(temp) / "memory.bin"
            command = args(url, target, 4, "--no-resume", "--sha256", expected)
            with subprocess.Popen(command, env=ENV, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) as proc:
                try:
                    self.assertTrue(stalled.wait(timeout=10), "workers did not reach the EOF barrier")
                    self.assertIsNone(proc.poll())
                    status = Path(f"/proc/{proc.pid}/status").read_text()
                    peak = re.search(r"^VmHWM:\s+(\d+) kB$", status, re.MULTILINE)
                    self.assertIsNotNone(peak, status)
                    # This is a whole-file buffering regression guard, not a memory benchmark.
                    self.assertLess(int(peak[1]) * 1024, 80 * MIB)
                    release.set()
                    stdout, stderr = proc.communicate(timeout=15)
                finally:
                    release.set()
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
            result = subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
            self.assert_result(result, target, expected, len(data))


if __name__ == "__main__":
    unittest.main(verbosity=2)
