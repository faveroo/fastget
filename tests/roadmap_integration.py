"""Loopback integration tests for the resumable, retriable Fastget CLI."""
from collections import Counter
from contextlib import contextmanager
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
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
MIB = 1024 ** 2
SMALL = bytes(range(251)) * 128 + b"tail"
LARGE = bytes(range(251)) * ((17 * MIB) // 251) + b"tail"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def serve(data=SMALL, fault=None, *, block_after=None, content_disposition=None):
    """Fault callback receives path, Range, and request count for that pair."""
    counters = Counter()
    lock = threading.Lock()
    blocked = threading.Event()
    release = threading.Event()
    config = {"data": data, "etag": '"generation-a"'}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            path = self.path
            span = self.headers.get("Range")
            with lock:
                counters[path, span] += 1
                visit = counters[path, span]
            action = fault(path, span, visit) if fault else None
            if isinstance(action, tuple) and action[0] == "retry-after":
                self.send_response(503)
                self.send_header("Retry-After", str(action[1]))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if isinstance(action, int):
                self.send_response(action)
                if action in (429, 503):
                    self.send_header("Retry-After", "0")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if isinstance(action, tuple) and action[0] == "redirect":
                self.send_response(302)
                self.send_header("Location", action[1])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            payload, etag = config["data"], config["etag"]
            if_match = self.headers.get("If-Match")
            if if_match and if_match != etag:
                self.send_response(412)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", span or "")
            if match:
                start, end = map(int, match.groups())
                if block_after and start > 0 and not release.is_set():
                    blocked.set()
                    release.wait(timeout=30)
                if start >= len(payload) or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(payload)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                end = min(end, len(payload)-1)
                total = len(payload)
                payload = payload[start:end+1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("ETag", etag)
            if content_disposition is not None:
                self.send_header("Content-Disposition", content_disposition)
            self.end_headers()
            if action == "stall":
                # Exceed the production HTTP read timeout without sending a body.
                release.wait(timeout=32)
            if action == "truncate":
                payload = payload[:len(payload)//2]
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", counters, config, blocked, release
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()


def args(url, dest, *flags):
    return [str(BINARY), url, "--output", str(dest), *flags]


def invoke(url, dest, *flags):
    return subprocess.run(args(url, dest, *flags), env=ENV,
                          capture_output=True, text=True, timeout=35)


class RoadmapTest(unittest.TestCase):
    def assert_download(self, result, dest, data=SMALL):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(sha256(dest.read_bytes()), sha256(data))

    def assert_rejected(self, result, dest):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(dest.exists(), "failed transfer published an output")

    def test_transient_range_429_503_and_truncation(self):
        def fault(_, span, visit):
            if span not in (None, "bytes=0-0"):
                return {1: 429, 2: 503, 3: "truncate"}.get(visit)

        with tempfile.TemporaryDirectory() as temp, serve(fault=fault) as (base, requests, *_):
            dest = Path(temp) / "file.bin"
            self.assert_download(invoke(base + "/file", dest, "--workers", "2", "--no-resume"), dest)
            parts = [count for (_, span), count in requests.items() if span not in (None, "bytes=0-0")]
            self.assertEqual(parts, [4, 4], requests)

    def test_read_timeout_retries_and_keeps_integrity(self):
        # This is deliberately a real read timeout, not a shortened mock.
        def fault(_, span, visit):
            if span not in (None, "bytes=0-0") and visit == 1:
                return "stall"
            return None

        with tempfile.TemporaryDirectory() as temp, serve(fault=fault) as (base, requests, *_):
            dest = Path(temp) / "timeout.bin"
            start = time.monotonic()
            result = subprocess.run(
                args(base + "/file", dest, "--workers", "2", "--no-resume",
                     "--sha256", sha256(SMALL), "--json"),
                env=ENV, capture_output=True, text=True, timeout=55,
            )
            self.assert_download(result, dest)
            self.assertGreaterEqual(time.monotonic() - start, 29)
            report = json.loads(result.stdout)
            self.assertGreaterEqual(report["retries"], 1)
            self.assertEqual(report["sha256"], sha256(SMALL))

    def test_retry_limit_for_persistent_failure(self):
        def fault(_, span, _visit):
            return 503 if span is None else None

        with tempfile.TemporaryDirectory() as temp, serve(fault=fault) as (base, requests, *_):
            dest = Path(temp) / "file.bin"
            self.assert_rejected(invoke(base + "/down", dest, "--workers", "1", "--no-resume"), dest)
            self.assertEqual(requests["/down", None], 4)

    def test_excessive_retry_after_is_not_ignored_or_waited_out(self):
        with tempfile.TemporaryDirectory() as temp, serve(fault=lambda *_: ("retry-after", 600)) as (
            base, requests, *_
        ):
            dest = Path(temp) / "after.bin"
            result = subprocess.run(args(base + "/down", dest, "--workers", "1", "--no-resume"),
                                    env=ENV, capture_output=True, text=True, timeout=5)
            self.assert_rejected(result, dest)
            self.assertEqual(requests["/down", None], 1)

    def test_relative_redirect_and_loop(self):
        def fault(path, _span, _visit):
            if path == "/redirect":
                return "redirect", "/file"
            if path == "/loop":
                return "redirect", "/loop"
            if path == "/credentialed":
                return "redirect", base.replace("://", "://ignored:demo-secret@") + "/forbidden"

        with tempfile.TemporaryDirectory() as temp, serve(fault=fault) as (base, requests, *_):
            dest = Path(temp) / "file.bin"
            self.assert_download(invoke(base + "/redirect", dest, "--workers", "2", "--no-resume"), dest)
            self.assertGreater(sum(count for (path, _), count in requests.items() if path == "/file"), 0)
            self.assert_rejected(invoke(base + "/loop", Path(temp) / "loop.bin", "--workers", "1"),
                                 Path(temp) / "loop.bin")
            self.assertLessEqual(requests["/loop", None], 6)
            cred = Path(temp) / "credentialed.bin"
            result = invoke(base + "/credentialed", cred, "--workers", "1", "--no-resume")
            self.assert_rejected(result, cred)
            self.assertEqual(requests["/forbidden", None], 0)
            self.assertNotIn("demo-secret", result.stderr)


    def interrupt_transfer(self, base, blocked, dest):
        proc = subprocess.Popen(args(base + "/large", dest, "--workers", "1"),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV)
        try:
            self.assertTrue(blocked.wait(12), "second chunk did not start")
            self.assertIsNone(proc.poll())
            self.assertFalse(dest.exists())
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)
        path = dest.with_name("." + dest.name + ".fastget-state")
        self.assertTrue((path / "manifest.json").is_file())
        with (path / "manifest.json").open() as f:
            return path, json.load(f)

    def test_resume_after_kill_skips_completed_range(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, requests, _, blocked, release
        ):
            dest = Path(temp) / "resume.bin"
            self.interrupt_transfer(base, blocked, dest)
            completed = [span for path, span in requests if path == "/large" and
                         span and span.startswith("bytes=0-") and span != "bytes=0-0"]
            self.assertEqual(len(completed), 1, requests)
            before = requests["/large", completed[0]]
            release.set()
            result = invoke(base + "/large", dest, "--workers", "1", "--json")
            self.assert_download(result, dest, LARGE)
            report = json.loads(result.stdout)
            self.assertEqual(report["bytes"], len(LARGE))
            self.assertEqual(report["sha256"], sha256(LARGE))
            last = int(completed[0].rsplit("-", 1)[1])
            self.assertEqual(report["reused_bytes"], last + 1)
            self.assertEqual(requests["/large", completed[0]], before, requests)

    def test_changed_etag_rejects_existing_resume_state(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, _, config, blocked, release
        ):
            dest = Path(temp) / "changed.bin"
            _, original = self.interrupt_transfer(base, blocked, dest)
            config["etag"] = '"generation-b"'
            config["data"] = b"y" + LARGE[1:]
            release.set()
            self.assert_rejected(invoke(base + "/large", dest, "--workers", "1"), dest)
            path = dest.with_name("." + dest.name + ".fastget-state")
            with (path / "manifest.json").open() as f:
                self.assertEqual(json.load(f), original)
            self.assert_download(invoke(base + "/large", dest, "--workers", "1", "--no-resume"),
                                 dest, config["data"])

    def test_resource_change_during_live_transfer_never_publishes(self):
        changed = False
        def fault(_, span, _visit):
            nonlocal changed
            if span and not span.startswith("bytes=0-") and not changed:
                config["etag"] = '"generation-b"'
                config["data"] = b"y" + LARGE[1:]
                changed = True

        with tempfile.TemporaryDirectory() as temp, serve(LARGE, fault=fault) as (
            base, _, config, _, _
        ):
            dest = Path(temp) / "changed-live.bin"
            result = invoke(base + "/large", dest, "--workers", "1",
                            "--sha256", sha256(LARGE), "--json")
            self.assertTrue(changed, "did not reach a later data range")
            self.assert_rejected(result, dest)
            # The previously completed valid checkpoint must not be discarded
            # or treated as a completed output of the new entity.
            manifest = dest.with_name("." + dest.name + ".fastget-state") / "manifest.json"
            state = json.loads(manifest.read_text())
            self.assertGreaterEqual(sum(part is not None for part in state["completed"]), 1)
            self.assertFalse(dest.exists())

    def test_corrupted_resume_fetches_the_damaged_range_again(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, requests, _, blocked, release
        ):
            dest = Path(temp) / "corrupt.bin"
            state, _ = self.interrupt_transfer(base, blocked, dest)
            completed = [span for path, span in requests if path == "/large" and
                         span and span.startswith("bytes=0-") and span != "bytes=0-0"]
            self.assertEqual(len(completed), 1, requests)
            before = requests["/large", completed[0]]
            with (state / "data.part").open("r+b") as f:
                f.write(b"\xffBAD")
            release.set()
            result = invoke(base + "/large", dest, "--workers", "1", "--sha256", sha256(LARGE))
            self.assert_download(result, dest, LARGE)
            self.assertEqual(requests["/large", completed[0]], before + 1, requests)

    def test_malformed_state_is_not_used(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, _, _, blocked, release
        ):
            dest = Path(temp) / "malformed.bin"
            state, _ = self.interrupt_transfer(base, blocked, dest)
            invalid = b"{\"data_path\":\"../some-other-file\"}"
            (state / "manifest.json").write_bytes(invalid)
            release.set()
            self.assert_rejected(invoke(base + "/large", dest, "--workers", "1"), dest)
            self.assertEqual((state / "manifest.json").read_bytes(), invalid)

    @unittest.skipIf(os.name == "nt", "symlinks require special privileges on Windows")
    def test_state_symlink_is_rejected_without_touching_target(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE) as (base, *_):
            root = Path(temp)
            dest = root / "symlink.bin"
            outside = root / "do-not-change"
            outside.mkdir()
            (outside / "sentinel").write_bytes(b"keep")
            (root / ".symlink.bin.fastget-state").symlink_to(outside, target_is_directory=True)
            self.assert_rejected(invoke(base + "/large", dest, "--workers", "2"), dest)
            self.assertEqual(list(outside.iterdir()), [outside / "sentinel"])
            self.assertEqual((outside / "sentinel").read_bytes(), b"keep")

    @unittest.skipIf(os.name == "nt", "hard-link multiplicity guard is Unix-specific")
    def test_hardlinked_resume_data_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, _, _, blocked, release
        ):
            root = Path(temp)
            dest = root / "hardlink.bin"
            state, _ = self.interrupt_transfer(base, blocked, dest)
            target = root / "do-not-modify"
            os.link(state / "data.part", target)
            before = sha256(target.read_bytes())
            release.set()
            result = invoke(base + "/large", dest, "--workers", "1")
            self.assert_rejected(result, dest)
            self.assertIn("hard linked", result.stderr)
            self.assertEqual(sha256(target.read_bytes()), before)

    def test_checksum_mismatch_and_match(self):
        with tempfile.TemporaryDirectory() as temp, serve() as (base, *_):
            dest = Path(temp) / "hash.bin"
            self.assert_rejected(invoke(base + "/file", dest, "--no-resume", "--sha256", "0"*64), dest)
            self.assert_download(invoke(base + "/file", dest, "--no-resume", "--sha256", sha256(SMALL)), dest)

    def test_rate_cap_applies_to_whole_download(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE[:MIB]) as (base, *_):
            dest = Path(temp) / "rate.bin"
            start = time.monotonic()
            self.assert_download(invoke(base + "/file", dest, "--workers", "4", "--no-resume", "--max-rate", str(MIB)),
                                 dest, LARGE[:MIB])
            self.assertGreaterEqual(time.monotonic() - start, 0.85)


    def test_adaptive_opens_multiple_connections_within_worker_ceiling(self):
        lock = threading.Lock()
        active = peak = 0

        def delay(_, span, _visit):
            nonlocal active, peak
            if span not in (None, "bytes=0-0"):
                with lock:
                    active += 1
                    peak = max(active, peak)
                time.sleep(0.18)
                with lock:
                    active -= 1

        with tempfile.TemporaryDirectory() as temp, serve(LARGE, fault=delay) as (base, *_):
            dest = Path(temp) / "adaptive.bin"
            self.assert_download(invoke(base + "/file", dest, "--workers", "3", "--adaptive"),
                                 dest, LARGE)
            self.assertGreaterEqual(peak, 2)
            self.assertLessEqual(peak, 3)


def run_manifest(root, jobs, out, cache=None):
    path = root / "manifest.json"
    path.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
    cmd = [str(BINARY), "manifest", str(path), "--output-dir", str(out), "--jobs", "2", "--json"]
    if cache is not None:
        cmd += ["--cache-dir", str(cache)]
    return subprocess.run(cmd, capture_output=True, text=True, env=ENV, timeout=35)


def job(base, output, path="/file"):
    return {"url": base + path, "output": output, "sha256": sha256(SMALL), "workers": 2}


class ManifestTest(unittest.TestCase):
    def test_batch_concurrency_limit_is_observed(self):
        lock = threading.Lock()
        active = peak = 0

        def delay(_, span, _visit):
            nonlocal active, peak
            if span == "bytes=0-0":
                with lock:
                    active += 1
                    peak = max(active, peak)
                time.sleep(0.20)
                with lock:
                    active -= 1

        with tempfile.TemporaryDirectory() as temp, serve(fault=delay) as (base, *_):
            root = Path(temp)
            dest = root / "out"
            dest.mkdir()
            result = run_manifest(root, [job(base, f"{i}.bin", f"/{i}") for i in range(4)], dest)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(peak, 2)
            for i in range(4):
                self.assertEqual((dest / f"{i}.bin").read_bytes(), SMALL)

    def test_unsafe_and_duplicate_paths_rejected_before_network(self):
        for pair in (("normal.bin", "../escape.bin"), ("repeat.bin", "repeat.bin"),
                     ("normal.bin", ".foo.fastget-state/escape.bin")):
            with self.subTest(pair=pair), tempfile.TemporaryDirectory() as temp, serve() as (
                base, requests, *_
            ):
                root = Path(temp)
                dest = root / "out"
                dest.mkdir()
                result = run_manifest(root, [job(base, name) for name in pair], dest, root / "cache")
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(requests, Counter())
                self.assertFalse(any(dest.iterdir()))
                self.assertFalse((root / "escape.bin").exists())

    @unittest.skipIf(os.name == "nt", "symlinks require special privileges on Windows")
    def test_manifest_symlink_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp, serve() as (base, requests, *_):
            root = Path(temp)
            dest = root / "out"
            dest.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (dest / "link").symlink_to(outside, target_is_directory=True)
            result = run_manifest(root, [job(base, "link/escape.bin")], dest, root / "cache")
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertEqual(requests, Counter())
            self.assertFalse(any(outside.iterdir()))

    def test_verified_cache_can_satisfy_new_output_without_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dest = root / "out"
            dest.mkdir()
            cache = root / "cache"
            with serve() as (base, *_):
                result = run_manifest(root, [job(base, "downloaded.bin")], dest, cache)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((dest / "downloaded.bin").read_bytes(), SMALL)
            result = run_manifest(root, [job(base, "offline.bin")], dest, cache)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((dest / "offline.bin").read_bytes(), SMALL)
            report = json.loads(result.stdout)["jobs"][0]["report"]
            self.assertEqual(report["sha256"], sha256(SMALL))
            self.assertIs(report["cache_hit"], True)
            self.assertEqual(report["workers"], 0)
            entries = [p for p in cache.rglob("*") if p.is_file() and p.stat().st_size == len(SMALL)]
            self.assertEqual(len(entries), 1)
            entries[0].write_bytes(b"x" * len(SMALL))
            result = run_manifest(root, [job(base, "corrupt.bin")], dest, cache)
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse((dest / "corrupt.bin").exists())
            self.assertEqual((dest / "offline.bin").read_bytes(), SMALL, "output aliases cache inode")


if __name__ == "__main__":
    unittest.main(verbosity=2)
