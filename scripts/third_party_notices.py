#!/usr/bin/env python3
"""Collect the shipped dependency license notices from the locked Cargo graph.

The policy is a review gate: a new license expression or a missing notice must
receive manual review before a binary is packaged. Cargo checks crate checksums.
"""
import json
import re
import subprocess
from pathlib import Path

# Reviewed expressions in Cargo.lock. For OR expressions the permissive
# alternative is selected (MIT where offered); all supplied notices are
# retained. AND terms, including Unicode and ring's ISC/Apache terms, remain
# applicable. LGPL is not selected for the optional UEFI-only r-efi crate.
REVIEWED = {
    "(MIT OR Apache-2.0) AND Unicode-3.0",
    "Apache-2.0",
    "Apache-2.0 AND ISC",
    "Apache-2.0 OR BSL-1.0",
    "Apache-2.0 OR ISC OR MIT",
    "Apache-2.0 OR MIT",
    "Apache-2.0 WITH LLVM-exception OR Apache-2.0 OR MIT",
    "BSD-3-Clause",
    "CDLA-Permissive-2.0",
    "ISC",
    "MIT",
    "MIT OR Apache-2.0",
    "MIT OR Apache-2.0 OR LGPL-2.1-or-later",
    "MIT OR Apache-2.0 OR Zlib",
    "MIT/Apache-2.0",
    "Unicode-3.0",
    "Unlicense OR MIT",
    "Zlib OR Apache-2.0 OR MIT",
}
NOTICE_NAME = re.compile(r"^(?:LICEN[CS]E|COPYING|COPYRIGHT|NOTICE)(?:[._-].*|$)", re.I)


def collect(root: Path, target: str) -> str:
    # The metadata graph is filtered to match the platform actually built.
    # Dev/build dependencies may be included deliberately; no unlinked
    # target-only dependencies should be selected.
    metadata = json.loads(subprocess.check_output(
        ["cargo", "metadata", "--locked", "--format-version", "1",
         "--filter-platform", target], cwd=root, text=True, timeout=300
    ))
    graph = metadata["resolve"]
    nodes = {node["id"]: node for node in graph["nodes"]}
    visited = set()
    pending = [graph["root"]]
    while pending:
        item = pending.pop()
        if item in visited:
            continue
        visited.add(item)
        pending.extend(nodes[item]["dependencies"])
    packages = sorted(
        (p for p in metadata["packages"] if p["id"] in visited and p["id"] != graph["root"]),
        key=lambda p: (p["name"], p["version"])
    )
    if not packages:
        raise RuntimeError("empty dependency license manifest")
    entries = [
        "Fastget third-party notices\n",
        f"Cargo locked dependency graph, platform: {target}.",
        "Dependency code retains its own licensing; the project MIT license does not replace it.",
        "All available license/copyright/notice texts are retained. Optional and build/dev dependencies may be included.",
    ]
    for p in packages:
        crate = f'{p["name"]} {p["version"]}'
        if not str(p["source"]).startswith("registry+https://github.com/rust-lang/crates.io-index"):
            raise RuntimeError(f"unreviewed dependency source: {crate}")
        if p["license"] not in REVIEWED:
            raise RuntimeError(f"unreviewed dependency license: {crate} ({p['license']})")
        source = Path(p["manifest_path"]).parent
        notices = sorted(
            path for path in source.rglob("*")
            if not path.is_symlink() and path.is_file()
            and (NOTICE_NAME.fullmatch(path.name) or
                 any(part.upper() in {"LICENSES", "LICENCES"} for part in path.relative_to(source).parts[:-1]))
        )
        if p.get("license_file"):
            explicit = (source / p["license_file"]).resolve()
            if not explicit.is_relative_to(source.resolve()) or not explicit.is_file():
                raise RuntimeError(f"missing or invalid declared license file: {crate}")
            notices = sorted(set(notices + [explicit]))
        if not notices:
            raise RuntimeError(f"missing upstream license text: {crate}")
        entries.extend(["\n" + "=" * 72, f"{crate} ({p['license']})",
                        f"https://crates.io/crates/{p['name']}/{p['version']}"])
        for file in notices:
            if not file.resolve().is_relative_to(source.resolve()):
                raise RuntimeError(f"notice escapes crate: {crate}")
            if file.stat().st_size > 2_000_000:
                raise RuntimeError(f"unexpectedly large notice: {crate}")
            entries.extend([f"\n--- {file.relative_to(source)} ---", file.read_text(encoding="utf-8")])
    entries.append("\n")
    return "\n".join(entries)
