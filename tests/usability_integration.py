"""Fastget v0.6 command, state-management and credential regressions."""
from contextlib import contextmanager
import errno
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BINARY = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 else (
    Path("target/release") / ("fastget.exe" if os.name == "nt" else "fastget")
).resolve()
OLD_ARGS = sys.argv
try:
    sys.argv = OLD_ARGS[:1]
    from roadmap_integration import serve, SMALL, LARGE
finally:
    sys.argv = OLD_ARGS
ENV = {**os.environ, "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
CHECKSUM = hashlib.sha256(SMALL).hexdigest()


def invoke(*args, env=None, stdin=None, cwd=None):
    return subprocess.run(
        [str(BINARY), *map(str, args)], env={**ENV, **(env or {})},
        input=stdin, cwd=cwd, capture_output=True, text=True, timeout=20,
    )


def state_path(dest):
    return dest.with_name("." + dest.name + ".fastget-state")


@contextmanager
def in_progress(url, dest, blocked):
    child = subprocess.Popen(
        [str(BINARY), url, "--output", str(dest), "--workers", "1"],
        env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        if not blocked.wait(12):
            if child.poll() is None:
                child.kill()
            _, stderr = child.communicate(timeout=5)
            raise AssertionError(f"second request never blocked: {stderr!r}")
        yield child
    finally:
        if child.poll() is None:
            child.kill()
        child.communicate(timeout=10)


class UsabilityTest(unittest.TestCase):
    def ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def invalid(self, result, secret=None):
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        if secret:
            self.assertNotIn(secret, result.stdout + result.stderr)
        error = json.loads(result.stdout)["error"]
        self.assertIsInstance(error, str)
        return error

    def test_optional_output_infers_basename_in_current_directory_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as temp, serve() as (base, requests, *_):
            root = Path(temp)
            for path, name in (
                ("/nested/archive.zip", "archive.zip"),
                ("/nested/a%20b%2B.txt?opaque=/other.bin#fragment", "a b+.txt"),
                ("/nested/%E2%82%AC.txt", "\N{EURO SIGN}.txt"),
            ):
                with self.subTest(path=path):
                    result = self.ok(invoke(base + path, "--no-resume", "--json", cwd=root))
                    self.assertEqual(result["sha256"], CHECKSUM)
                    self.assertEqual((root / name).read_bytes(), SMALL)
            self.assertEqual({p.name for p in root.iterdir()}, {"archive.zip", "a b+.txt", "\N{EURO SIGN}.txt"})
            before = requests.copy()
            result = invoke(base + "/nested/archive.zip", "--no-resume", "--json", cwd=root)
            self.assertIn("already exists", self.invalid(result))
            self.assertEqual(requests, before)
            self.assertEqual((root / "archive.zip").read_bytes(), SMALL)
            result = invoke(base + "/display.bin", "--no-resume", cwd=root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Saved as: display.bin", result.stdout)

    def test_optional_output_refuses_ambiguous_paths_but_explicit_output_still_works(self):
        secret = "fake-signed-query-for-filename-check"
        with tempfile.TemporaryDirectory() as temp, serve() as (base, requests, *_):
            root = Path(temp)
            for path in ("/", "/directory/", "/nested/..", "/a/%2e%2e/file.bin",
                         "/a%2Fb.zip", "/a%5Cb.zip", "/NUL.txt", "/file%00.bin", "/file."):
                with self.subTest(path=path):
                    result = invoke("--url-env", "TEST_URL_FASTGET", "--no-resume", "--json",
                                    env={"TEST_URL_FASTGET": base + path + "?sig=" + secret},
                                    cwd=root)
                    self.assertIn("pass --output PATH", self.invalid(result, secret))
                    self.assertFalse(list(root.iterdir()))
                    self.assertFalse(requests)
            result = self.ok(invoke(base + "/?sig=" + secret, "--output", "chosen.bin",
                                    "--no-resume", "--json", cwd=root))
            self.assertEqual(result["sha256"], CHECKSUM)
            self.assertEqual((root / "chosen.bin").read_bytes(), SMALL)

    def test_inferred_name_ignores_redirect_and_content_disposition(self):
        def fault(path, *_):
            if path == "/original.bin":
                return "redirect", "/redirected.bin"
            return None

        with tempfile.TemporaryDirectory() as temp, serve(
            fault=fault, content_disposition='attachment; filename="../wrong.bin"'
        ) as (base, requests, *_):
            root = Path(temp)
            report = self.ok(invoke(base + "/original.bin", "--no-resume", "--json", cwd=root))
            self.assertEqual(report["sha256"], CHECKSUM)
            self.assertTrue(any(path == "/redirected.bin" for path, _ in requests))
            self.assertEqual(list(root.iterdir()), [root / "original.bin"])
            self.assertEqual((root / "original.bin").read_bytes(), SMALL)

    def test_optional_output_supports_url_env_without_exposing_signed_query(self):
        secret = "fake-signed-query-for-inference"
        with tempfile.TemporaryDirectory() as temp, serve() as (base, requests, *_):
            root = Path(temp)
            result = invoke("--url-env", "TEST_URL_FASTGET", "--no-resume", "--json",
                            env={"TEST_URL_FASTGET": base + "/signed.bin?sig=" + secret}, cwd=root)
            self.assertEqual(self.ok(result)["sha256"], CHECKSUM)
            self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertTrue(any(path == "/signed.bin?sig=" + secret for path, _ in requests))
            self.assertEqual((root / "signed.bin").read_bytes(), SMALL)
            # Human output also avoids publishing the URL-derived filename
            # for opaque/sensitive paths supplied by an environment variable.
            result = invoke("--url-env", "TEST_URL_FASTGET", "--no-resume",
                            env={"TEST_URL_FASTGET": base + "/opaque-path-token"}, cwd=root)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn("opaque-path-token", result.stdout + result.stderr)
            self.assertEqual((root / "opaque-path-token").read_bytes(), SMALL)

    def test_resume_reuses_completed_ranges_with_inferred_output(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, requests, _, blocked, release,
        ):
            root = Path(temp)
            dest = root / "resume.bin"
            url = base + "/resume.bin"
            child = subprocess.Popen(
                [str(BINARY), url, "--workers", "1"], cwd=root, env=ENV,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            try:
                self.assertTrue(blocked.wait(12), "second chunk did not start")
                self.assertIsNone(child.poll())
                self.assertFalse(dest.exists())
            finally:
                if child.poll() is None:
                    child.kill()
                child.communicate(timeout=10)
            status = self.ok(invoke("status", "-o", "resume.bin", "--json", cwd=root))
            self.assertEqual(status["completed_parts"], 1)
            completed = [span for path, span in requests if path == "/resume.bin" and
                         span and span.startswith("bytes=0-") and span != "bytes=0-0"]
            self.assertEqual(len(completed), 1, requests)
            before = requests["/resume.bin", completed[0]]
            release.set()
            report = self.ok(invoke(url, "--workers", 1, "--json", cwd=root))
            self.assertEqual(report["reused_bytes"], int(completed[0].rsplit("-", 1)[1]) + 1)
            self.assertEqual(requests["/resume.bin", completed[0]], before)
            self.assertEqual(dest.read_bytes(), LARGE)

    def test_missing_status_and_discard_must_not_touch_final_output(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "completed.bin"
            dest.write_bytes(b"untouched")
            self.assertEqual(self.ok(invoke("status", "-o", dest, "--json")), {"exists": False})
            self.invalid(invoke("discard", "-o", dest, "--yes", "--json"))
            self.assertEqual(dest.read_bytes(), b"untouched")
            self.assertFalse(state_path(dest).exists())

    def test_busy_lock_and_confirmed_discard_force_full_redownload(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, requests, _, blocked, release,
        ):
            dest = Path(temp) / "interrupt.bin"
            url = base + "/file"
            with in_progress(url, dest, blocked):
                self.assertIn("in use", self.invalid(invoke("status", "-o", dest, "--json")))
                self.assertIn("in use", self.invalid(invoke("discard", "-o", dest, "--yes", "--json")))
                self.assertTrue((state_path(dest) / "manifest.json").is_file())
            status = self.ok(invoke("status", "-o", dest, "--json"))
            self.assertIs(status["exists"], True)
            self.assertEqual(status["completed_parts"], 1)
            self.assertEqual(status["total_bytes"], len(LARGE))
            self.assertGreater(status["total_parts"], 1)
            self.assertGreaterEqual(status["state_version"], 1)
            # A missing --yes may be a parser diagnostic or structured rejection.
            self.assertNotEqual(invoke("discard", "-o", dest).returncode, 0)
            self.assertTrue(state_path(dest).is_dir())
            self.assertIs(self.ok(invoke("discard", "-o", dest, "--yes", "--json"))["discarded"], True)
            # Preserve the lock inode to disallow concurrent split locking.
            self.assertEqual(sorted(x.name for x in state_path(dest).iterdir()), ["lock"])
            self.assertEqual(self.ok(invoke("status", "-o", dest, "--json")), {"exists": False})
            self.assertFalse(dest.exists())
            completed = [span for path, span in requests if path == "/file" and
                         span and span.startswith("bytes=0-") and span != "bytes=0-0"]
            self.assertEqual(len(completed), 1, requests)
            release.set()
            result = self.ok(invoke(url, "-o", dest, "-w", 1, "--json"))
            self.assertEqual(result["reused_bytes"], 0)
            self.assertEqual(requests["/file", completed[0]], 2)
            self.assertEqual(dest.read_bytes(), LARGE)

    def test_discard_refuses_unknown_sidecar_content_and_preserves_final(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, _, _, blocked, _,
        ):
            dest = Path(temp) / "state.bin"
            with in_progress(base + "/file", dest, blocked):
                pass
            unrelated = state_path(dest) / "notes.txt"
            unrelated.write_bytes(b"do not remove")
            dest.write_bytes(b"user file")
            self.invalid(invoke("discard", "-o", dest, "--yes", "--json"))
            self.assertEqual(unrelated.read_bytes(), b"do not remove")
            self.assertTrue((state_path(dest) / "manifest.json").is_file())
            self.assertEqual(dest.read_bytes(), b"user file")
            unrelated.unlink()
            response = self.ok(invoke("discard", "-o", dest, "--yes", "--json"))
            self.assertIs(response["discarded"], True)
            self.assertEqual(dest.read_bytes(), b"user file")

    @unittest.skipIf(os.name == "nt", "symlinks require additional Windows privileges")
    def test_discard_and_status_refuse_symlinked_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dest = root / "linked.bin"
            victim = root / "victim"
            victim.mkdir(mode=0o700)
            sentinel = victim / "sentinel.txt"
            sentinel.write_bytes(b"keep")
            state_path(dest).symlink_to(victim, target_is_directory=True)
            self.invalid(invoke("status", "-o", dest, "--json"))
            self.invalid(invoke("discard", "-o", dest, "--yes", "--json"))
            self.assertTrue(state_path(dest).is_symlink())
            self.assertEqual(list(victim.iterdir()), [sentinel])

    def test_discard_refuses_hardlinked_data_without_deleting_other_state(self):
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, _, _, blocked, _,
        ):
            root = Path(temp)
            dest = root / "linked.bin"
            with in_progress(base + "/file", dest, blocked):
                pass
            data = state_path(dest) / "data.part"
            other = root / "do-not-touch.bin"
            os.link(data, other)
            snapshot = (state_path(dest) / "manifest.json").read_bytes()
            self.invalid(invoke("status", "-o", dest, "--json"))
            self.invalid(invoke("discard", "-o", dest, "--yes", "--json"))
            self.assertTrue(os.path.samefile(data, other))
            self.assertEqual((state_path(dest) / "manifest.json").read_bytes(), snapshot)

    def test_cache_listing_and_exact_confirmed_removal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            correct = root / CHECKSUM
            corrupt = root / ("0" * 64)
            unrelated = root / "notes.txt"
            correct.write_bytes(SMALL)
            corrupt.write_bytes(SMALL)
            if os.name != "nt":
                correct.chmod(0o600)
                corrupt.chmod(0o600)
            unrelated.write_bytes(b"no touch")
            listing = self.ok(invoke("cache", "list", "--cache-dir", root, "--json"))
            rows = {entry["sha256"]: entry for entry in listing["entries"]}
            self.assertEqual(set(rows), {CHECKSUM, corrupt.name})
            self.assertGreaterEqual(listing["skipped"], 1)
            self.assertIs(rows[CHECKSUM]["verified"], True)
            self.assertEqual(rows[CHECKSUM]["bytes"], len(SMALL))
            self.assertIs(rows[corrupt.name]["verified"], False)
            self.assertNotEqual(invoke("cache", "clean", "--cache-dir", root,
                                       "--sha256", corrupt.name).returncode, 0)
            self.assertTrue(corrupt.exists())
            result = self.ok(invoke("cache", "clean", "--cache-dir", root,
                                    "--sha256", corrupt.name, "--yes", "--json"))
            self.assertIs(result["removed"], True)
            self.assertIs(result["verified"], False)
            self.assertEqual(result["sha256"], corrupt.name)
            self.assertFalse(corrupt.exists())
            self.assertEqual(correct.read_bytes(), SMALL)
            self.assertEqual(unrelated.read_bytes(), b"no touch")

    def test_cache_clean_rejects_hardlink_and_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "cache"
            root.mkdir(mode=0o700)
            victim = root.parent / "never-remove"
            victim.write_bytes(SMALL)
            if os.name != "nt":
                victim.chmod(0o600)
            candidate = root / CHECKSUM
            os.link(victim, candidate)
            self.invalid(invoke("cache", "clean", "--cache-dir", root,
                                "--sha256", CHECKSUM, "--yes", "--json"))
            self.assertEqual(candidate.read_bytes(), SMALL)
            if os.name != "nt":
                candidate.unlink()
                candidate.symlink_to(victim)
                self.invalid(invoke("cache", "clean", "--cache-dir", root,
                                    "--sha256", CHECKSUM, "--yes", "--json"))
                self.assertTrue(candidate.is_symlink())
            self.assertEqual(victim.read_bytes(), SMALL)

    def test_credentials_refuse_http_before_network_and_never_print_secret(self):
        secret = "fake_test_only.token-Q7"
        with tempfile.TemporaryDirectory() as temp, serve() as (base, requests, *_):
            dest = Path(temp) / "no-auth.bin"
            for method, config in (
                (("--bearer-env", "FASTGET_TEST_BEARER"), {"env": {"FASTGET_TEST_BEARER": secret}}),
                (("--bearer-stdin",), {"stdin": secret + "\n"}),
            ):
                with self.subTest(method=method):
                    result = invoke(base + "/file", "-o", dest, "--no-resume", "--json",
                                    *method, **config)
                    self.assertIn("HTTPS", self.invalid(result, secret))
                    self.assertFalse(dest.exists())
                    self.assertFalse(requests)

    def test_url_env_uses_signed_query_but_does_not_reveal_it(self):
        secret = "synthetic-signed-query-42"
        with tempfile.TemporaryDirectory() as temp, serve(
            fault=lambda path, *_: 404 if path.startswith("/denied") else None,
        ) as (base, requests, *_):
            dest = Path(temp) / "verified.bin"
            result = invoke("--url-env", "TEST_URL_FASTGET", "-o", dest, "--json",
                            env={"TEST_URL_FASTGET": base + "/signed?sig=" + secret})
            report = self.ok(result)
            self.assertEqual(report["sha256"], CHECKSUM)
            self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertTrue(any(path == "/signed?sig=" + secret for path, _ in requests))
            self.assertEqual(dest.read_bytes(), SMALL)
            result = invoke("--url-env", "TEST_URL_FASTGET", "-o", Path(temp) / "failed.bin",
                            "--json", env={"TEST_URL_FASTGET": base + "/denied?sig=" + secret})
            self.invalid(result, secret)

    def test_partial_resume_state_does_not_persist_signed_url(self):
        secret = "synthetic-private-resume-query"
        with tempfile.TemporaryDirectory() as temp, serve(LARGE, block_after=True) as (
            base, _, _, blocked, _,
        ):
            dest = Path(temp) / "private.bin"
            with in_progress(base + "/file?sig=" + secret, dest, blocked):
                pass
            stored = (state_path(dest) / "manifest.json").read_text(encoding="utf-8")
            self.assertNotIn(secret, stored)
            status = invoke("status", "-o", dest, "--json")
            self.assertNotIn(secret, status.stdout + status.stderr)
            self.assertIs(self.ok(status)["exists"], True)

    @unittest.skipIf(os.name == "nt", "Unix pseudo-terminal needed for progress capture")
    def test_terminal_progress_with_eta_is_omitted_in_json_mode(self):
        import pty

        data = LARGE
        with tempfile.TemporaryDirectory() as temp, serve(data) as (base, *_):
            root = Path(temp)
            reader, tty = pty.openpty()
            try:
                with subprocess.Popen(
                    [str(BINARY), base + "/file", "-o", str(root / "terminal.bin"),
                     "-w", "1", "--max-rate", "10485760"],
                    env=ENV, stdout=subprocess.PIPE, stderr=tty,
                ) as process:
                    os.close(tty)
                    tty = None
                    try:
                        stdout, _ = process.communicate(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate()
                        raise
                    self.assertEqual(process.returncode, 0, stdout)
                captured = bytearray()
                while True:
                    try:
                        block = os.read(reader, 4096)
                    except OSError as err:
                        if err.errno != errno.EIO:
                            raise
                        break  # Linux PTYs report closed peers as EIO.
                    if not block:
                        break
                    captured.extend(block)
            finally:
                if tty is not None:
                    os.close(tty)
                os.close(reader)
            self.assertRegex(captured.decode("utf-8", "replace"), re.compile(r"ETA", re.I))
            self.assertEqual((root / "terminal.bin").read_bytes(), data)
            result = invoke(base + "/file", "-o", root / "json.bin", "-w", 1, "--json")
            self.assertEqual(self.ok(result)["bytes"], len(data))
            self.assertEqual(result.stderr, "")

    def test_invalid_or_missing_environment_names_and_values(self):
        secret = "should-never-appear"
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "not-created.bin"
            common = ("-o", dest, "--json")
            for name, env in (
                ("NOT.A.SHELL.NAME", {}),
                ("FASTGET_V060_MISSING_MUST_NOT_EXIST_235", {}),
                ("FASTGET_TEST_URL_BAD", {"FASTGET_TEST_URL_BAD": "bad\n" + secret}),
            ):
                with self.subTest(env_name=name):
                    self.invalid(invoke("--url-env", name, *common, env=env), secret)
                    self.assertFalse(dest.exists())
            denied = invoke("https://127.0.0.1:1/", *common, "--bearer-stdin", stdin=secret)
            self.assertIn("--sha256", self.invalid(denied, secret))
            denied = invoke("https://127.0.0.1:1/", *common, "--no-resume",
                            "--bearer-env", "FASTGET_TEST_TOKEN_BAD",
                            env={"FASTGET_TEST_TOKEN_BAD": "bad\n" + secret})
            self.assertIn("control", self.invalid(denied, secret))
            for token in (f"bad\n{secret}", ("A" * 4097) + secret):
                with self.subTest(length=len(token)):
                    denied = invoke("https://127.0.0.1:1/", *common, "--no-resume",
                                    "--bearer-stdin", stdin=token)
                    self.assertIn("bearer", self.invalid(denied, secret).lower())
                    self.assertFalse(dest.exists())



    def test_script_contract_success_runtime_and_parser_errors(self):
        with tempfile.TemporaryDirectory() as temp, serve() as (base, *_):
            root = Path(temp)
            dest = root / "verified.bin"
            result = invoke(base + "/file", "-o", dest, "-w", 1,
                            "--sha256", CHECKSUM, "--json")
            self.assertEqual(result.stderr, "")
            report = self.ok(result)
            for key in ("bytes", "workers", "reused_bytes", "retries"):
                self.assertIs(type(report[key]), int, key)
                self.assertGreaterEqual(report[key], 0)
            self.assertIn(type(report["elapsed_seconds"]), (int, float))
            self.assertGreaterEqual(report["elapsed_seconds"], 0)
            self.assertIs(report["cache_hit"], False)
            self.assertEqual(report["bytes"], len(SMALL))
            self.assertEqual(report["sha256"], CHECKSUM)
            self.assertEqual(dest.read_bytes(), SMALL)

            bad = root / "bad-digest.bin"
            result = invoke(base + "/file", "-o", bad, "--sha256",
                            "0" * 64, "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, "")
            self.invalid(result)
            self.assertFalse(bad.exists())

            result = invoke(base + "/file", "-o", root / "invalid.bin",
                            "--workers", "0", "--json")
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertTrue(result.stderr)
            self.assertFalse((root / "invalid.bin").exists())

    def test_script_contract_partial_manifest_failure(self):
        with tempfile.TemporaryDirectory() as temp, serve() as (base, *_):
            root = Path(temp)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps({"jobs": [
                {"url": base + "/file", "output": "good.bin", "sha256": CHECKSUM},
                {"url": base + "/file", "output": "bad.bin", "sha256": "0" * 64},
            ]}), encoding="utf-8")
            output = root / "downloads"
            result = invoke("manifest", manifest, "--output-dir", output, "--json")
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stderr, "")
            summary = json.loads(result.stdout)
            self.assertEqual(summary["failed"], 1)
            good, bad = summary["jobs"]
            self.assertEqual([good["job"], bad["job"]], [1, 2])
            self.assertIsNone(good["error"])
            self.assertEqual(good["report"]["sha256"], CHECKSUM)
            self.assertIsNone(bad["report"])
            self.assertIsInstance(bad["error"], str)
            self.assertEqual((output / "good.bin").read_bytes(), SMALL)
            self.assertFalse((output / "bad.bin").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
