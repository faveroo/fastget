"""Run with: python3 tests/cli_integration.py target/release/fastget."""
import http.server
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager

BINARY = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else (
    Path("target/debug") / ("fastget.exe" if os.name == "nt" else "fastget")
).resolve()
PAYLOAD = bytes(range(256)) * 513 + b"odd"
ETAG = '"stable-v1"'


@contextmanager
def origin(payload=PAYLOAD, mode="ranges"):
    received = []
    lock = threading.Lock()
    simultaneous = threading.Event()
    active = 0
    peak = 0

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_body(self, head=False):
            nonlocal active, peak
            requested = self.headers.get("Range")
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", requested or "")
            with lock:
                received.append((self.command, requested, self.headers.get("If-Match"),
                                 self.headers.get("If-Range")))
            if match and mode != "ignore":
                start, end = map(int, match.groups())
                if start < len(payload) and end >= start:
                    end = min(end, len(payload) - 1)
                    part = payload[start:end+1]
                    is_probe = start == end == 0
                    if not is_probe and mode == "parallel":
                        with lock:
                            active += 1
                            peak = max(peak, active)
                            if active >= 2:
                                simultaneous.set()
                        simultaneous.wait(timeout=1)
                        with lock:
                            active -= 1
                    if mode == "precondition" and not is_probe:
                        self.send_response(412)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    if mode == "encoded" and not is_probe:
                        self.send_header("Content-Encoding", "gzip")
                    if mode != "no-tag":
                        tag = 'W/' + ETAG if mode == "weak-tag" else ETAG
                        if mode == "changed" and not is_probe:
                            tag = '"changed-v2"'
                        self.send_header("ETag", tag)
                    declared_range = f"bytes {start}-{end}/{len(payload)}"
                    if mode == "bad-range" and not is_probe:
                        declared_range = f"bytes {start}-{end}/{len(payload)+1}"
                    self.send_header("Content-Range", declared_range)
                    self.send_header("Content-Length", str(len(part)))
                    self.end_headers()
                    if not head:
                        self.wfile.write(part[:-1] if mode == "truncated" and not is_probe else part)
                    return
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(payload)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("ETag", ETAG)
            self.end_headers()
            if not head:
                self.wfile.write(payload)

        def do_GET(self):
            try:
                self.send_body()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_HEAD(self):
            self.send_body(head=True)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/file.bin", received, lambda: peak
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class FastgetTest(unittest.TestCase):
    def invoke(self, url, dest, workers):
        return subprocess.run(
            [str(BINARY), url, "--output", str(dest), "--workers", str(workers), "--no-resume"],
            capture_output=True, text=True, timeout=20,
            env={**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"},
        )

    def download(self, workers=4, mode="ranges", payload=PAYLOAD, success=True):
        with tempfile.TemporaryDirectory() as d, origin(payload, mode) as (url, requests, peak):
            output = Path(d) / "result.bin"
            result = self.invoke(url, output, workers)
            if success:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.read_bytes(), payload)
                self.assertEqual(sorted(os.listdir(d)), ["result.bin"], "surplus temporary files")
            else:
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertFalse(output.exists(), "corrupt result was published")
                self.assertEqual(os.listdir(d), [], "temporary files survived failure")
            return requests[:], peak()

    def test_single_worker(self):
        requests, _ = self.download(workers=1)
        self.assertIn(("GET", None, None, None), requests)

    def test_uneven_ranges_cover_every_byte_and_run_concurrently(self):
        requests, peak = self.download(mode="parallel")
        parts = []
        for method, requested, if_match, if_range in requests:
            if method == "GET" and requested and requested != "bytes=0-0":
                parts.append(tuple(map(int, requested[6:].split("-"))))
                self.assertIn(ETAG, (if_match, if_range), "missing strong validator")
        self.assertEqual(len(parts), 4)
        self.assertGreaterEqual(peak, 2)
        next_start = 0
        for start, end in sorted(parts):
            self.assertEqual(start, next_start)
            next_start = end + 1
        self.assertEqual(next_start, len(PAYLOAD))

    def test_tiny_payload_smaller_than_worker_count(self):
        for payload in [b"x", b"abc"]:
            with self.subTest(payload=payload):
                self.download(workers=8, payload=payload)

    def test_empty_payload(self):
        self.download(payload=b"")

    def test_server_ignoring_range(self):
        requests, _ = self.download(mode="ignore")
        self.assertFalse(any(requested and requested != "bytes=0-0"
                             for _, requested, _, _ in requests))

    def test_no_strong_validator_falls_back(self):
        for mode in ("no-tag", "weak-tag"):
            with self.subTest(mode=mode):
                requests, _ = self.download(mode=mode)
                self.assertTrue(any(method == "GET" and requested is None
                                    for method, requested, _, _ in requests))

    def test_invalid_partial_response_is_not_published(self):
        for mode in ("bad-range", "truncated", "changed", "precondition", "encoded"):
            with self.subTest(mode=mode):
                self.download(mode=mode, success=False)

    def test_existing_file_unchanged(self):
        with tempfile.TemporaryDirectory() as d, origin() as (url, _, _):
            output = Path(d) / "result.bin"
            output.write_bytes(b"do not overwrite")
            result = self.invoke(url, output, 4)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_bytes(), b"do not overwrite")
            self.assertEqual(sorted(os.listdir(d)), ["result.bin"])

    def test_invalid_worker_counts(self):
        for count in ("0", "17", "banana"):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as d:
                output = Path(d) / "result.bin"
                result = self.invoke("http://127.0.0.1:1/", output, count)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("worker", result.stderr.lower())
                self.assertEqual(os.listdir(d), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
