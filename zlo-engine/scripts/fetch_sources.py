#!/usr/bin/env python3
"""Download the pinned engine archives and check them.

    fetch_sources.py <out_dir> [--source KEY ...]

Sources come from zlo-engine/packaging/engine.json:
  - `fork`: our patched macOS engine from this repository's engine-v0.7.0 release,
    checked against its pinned SHA-256 (the release body states the same hash);
  - `upstream-*`: iFurySt/open-computer-use v1.1.6 CLI archives, checked against
    upstream's SHA256SUMS *and* the pin. Upstream publishes no signatures, so the
    pin in this repository is the trust anchor.
Any mismatch exits non-zero.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path) -> None:
    if dest.exists():
        return
    tmp = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": "zlo-engine-packager"})
    with urllib.request.urlopen(request, timeout=300) as response, tmp.open("wb") as out:
        shutil.copyfileobj(response, out)
    tmp.rename(dest)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if not args:
        print(__doc__, file=sys.stderr)
        return 2
    out = Path(args[0])
    wanted = [args[i + 1] for i, a in enumerate(args) if a == "--source"]
    config = json.loads((HERE / "packaging" / "engine.json").read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    sums_cache: dict[str, dict[str, str]] = {}
    for key in wanted or list(config["sources"]):
        source = config["sources"][key]
        base = f"https://github.com/{source['repo']}/releases/download/{source['tag']}/"
        download(base + source["name"], out / source["name"])
        actual = sha256(out / source["name"])
        if actual != source["sha256"]:
            raise SystemExit(f"{source['name']}: sha256 {actual} does not match the pin {source['sha256']}")
        if key.startswith("upstream-"):
            tag_key = f"{source['repo']}@{source['tag']}"
            if tag_key not in sums_cache:
                sums_path = out / f"SHA256SUMS-{source['repo'].replace('/', '_')}-{source['tag']}"
                download(base + "SHA256SUMS", sums_path)
                sums_cache[tag_key] = {
                    line.split(None, 1)[1].strip().lstrip("*"): line.split(None, 1)[0].lower()
                    for line in sums_path.read_text(encoding="utf-8").splitlines() if line.strip()
                }
            if sums_cache[tag_key].get(source["name"]) != actual:
                raise SystemExit(f"{source['name']}: not listed with sha256 {actual} in upstream SHA256SUMS")
            print(f"{key}: {source['name']} sha256 OK (pin + upstream SHA256SUMS)")
        else:
            print(f"{key}: {source['name']} sha256 OK (pin)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
