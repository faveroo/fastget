#!/usr/bin/env python3
"""Build a portable beta package and smoke-test the extracted executable."""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

from third_party_notices import collect

ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(directory, names):
    return "".join(f"{sha256(directory / name)}  {name}\n" for name in sorted(names))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--target", required=True, choices=("linux-x64", "windows-x64"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        parser.error("expected full commit SHA")
    package = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["package"]
    name, version = package["name"], package["version"]
    if name != "fastget" or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        parser.error("unexpected package name/version")
    windows = args.target == "windows-x64"
    binary_name = name + (".exe" if windows else "")
    if args.binary.name != binary_name:
        parser.error("unexpected executable name")
    if (sys.platform == "win32") != windows or (not windows and sys.platform != "linux"):
        parser.error("target must match test host OS")
    args.output.mkdir(parents=True, exist_ok=True)
    base = f"{name}-{version}-{args.target}"
    archive = args.output / (base + (".zip" if windows else ".tar.gz"))
    sidecar = archive.with_name(archive.name + ".sha256")

    # Create and inspect an archive in isolated directories; publish only after smoke checks.
    with tempfile.TemporaryDirectory(prefix="fastget-package-") as tmp:
        work = Path(tmp)
        stage = work / "stage"
        stage.mkdir()
        executable = stage / binary_name
        shutil.copyfile(args.binary, executable)
        executable.chmod(0o755)
        for source, dest in (("README.md", "README.md"), ("CHANGELOG.md", "CHANGELOG.md"),
                             ("docs/install.md", "INSTALL.md"), ("SECURITY.md", "SECURITY.md"),
                             ("docs/security.md", "SECURITY-PRACTICES.md"), ("LICENSE", "LICENSE")):
            shutil.copyfile(ROOT / source, stage / dest)
        if windows:
            for script in ("install.ps1", "uninstall.ps1"):
                shutil.copyfile(ROOT / "scripts" / script, stage / script)
        target = "x86_64-pc-windows-msvc" if windows else "x86_64-unknown-linux-gnu"
        (stage / "THIRD_PARTY_NOTICES.txt").write_text(collect(ROOT, target), encoding="utf-8", newline="\n")
        (stage / "BUILD.json").write_text(
            json.dumps({"name": name, "version": version, "target": args.target,
                        "commit": args.commit}, indent=2) + "\n", encoding="utf-8")
        names = sorted(p.name for p in stage.iterdir())
        (stage / "SHA256SUMS").write_text(manifest(stage, names), encoding="ascii", newline="\n")
        members = sorted(names + ["SHA256SUMS"])
        candidate = work / archive.name
        if windows:
            with zipfile.ZipFile(candidate, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                for member in members:
                    bundle.write(stage / member, member)
        else:
            with tarfile.open(candidate, "w:gz", format=tarfile.PAX_FORMAT) as bundle:
                for member in members:
                    bundle.add(stage / member, arcname=member, recursive=False)

        extracted = work / "extracted"
        extracted.mkdir()
        if windows:
            with zipfile.ZipFile(candidate) as bundle:
                if sorted(bundle.namelist()) != members or bundle.testzip() is not None:
                    raise RuntimeError("unexpected or corrupt ZIP contents")
                bundle.extractall(extracted)
        else:
            with tarfile.open(candidate, "r:gz") as bundle:
                if sorted(bundle.getnames()) != members or not all(m.isfile() for m in bundle.getmembers()):
                    raise RuntimeError("unexpected tar contents")
                bundle.extractall(extracted, filter="data")
        if (extracted / "SHA256SUMS").read_text(encoding="ascii") != manifest(extracted, names):
            raise RuntimeError("archive member checksum mismatch")
        exe = extracted / binary_name
        actual = subprocess.check_output([str(exe), "--version"], text=True, timeout=15).strip()
        if actual != f"{name} {version}":
            raise RuntimeError(f"incorrect binary version: {actual}")
        subprocess.run([str(exe), "--help"], stdout=subprocess.DEVNULL, check=True, timeout=15)
        subprocess.run([sys.executable, str(ROOT / "tests/cli_integration.py"), str(exe)],
                       check=True, timeout=180)
        shutil.copyfile(candidate, archive)
        sidecar.write_text(f"{sha256(archive)}  {archive.name}\n", encoding="ascii", newline="\n")
        print(f"Verified portable package: {archive.name}")


if __name__ == "__main__":
    main()
