#!/usr/bin/env python3
"""Build one ZLO engine package (zlo.computer_use_engine.v1) for one platform.

    build_package.py --platform <platform> --sources <dir> --out <dist_dir> [--keep-stage]

<dir> holds the archives fetched by fetch_sources.py; the SHA-256 pin is checked
again here. The package is assembled in zlo-engine/build/<platform>/package, the
engine is started from there over stdio exactly as ZLO starts it
(scripts/mcp_client.py: scrubbed environment, package root as working directory,
own process group), and catalog.json is written from the engine's own
`initialize` instructions and `tools/list`. Then the package is zipped
deterministically and the zip is checked against the contract's bounds; on macOS
the zip is unpacked again and `codesign --verify --strict` runs on the app.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform as host_platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "scripts"))
from mcp_client import Engine  # noqa: E402

SCHEMA = "zlo.computer_use_engine.v1"
PLATFORMS = ["macos-arm64", "macos-x86_64", "linux-x86_64", "linux-arm64", "windows-x86_64", "windows-arm64"]
MANIFEST_KEYS = {"schema", "engine", "name", "version", "platform", "launch", "macos_app", "catalog",
                 "guidance", "pointer", "result_dialect", "session_env"}
LAUNCH_KEYS = {"executable", "args", "env"}
SESSION_ENV_KEYS = {"cursor_observation_file", "action_screenshots"}
MAX_ZIP = 256 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
MAX_ENTRIES = 20_000
ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def host_platform_name() -> str:
    system = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}[host_platform.system()]
    machine = host_platform.machine().lower()
    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "x86_64", "amd64": "x86_64"}[machine]
    return f"{system}-{arch}"


def safe_member(name: str) -> bool:
    path = PurePosixPath(name.replace("\\", "/"))
    return not path.is_absolute() and ".." not in path.parts


def extract(archive: Path, dest: Path) -> None:
    """Unpack, refusing escapes; drops macOS AppleDouble (`__MACOSX/`, `._*`) entries,
    which carry Finder metadata a strict code-signature check rejects."""
    if archive.name.endswith(".tar.gz"):
        with tarfile.open(archive, "r:gz") as tar:
            members = []
            for member in tar.getmembers():
                if not safe_member(member.name) or member.isdev() or member.isfifo() or member.issym() or member.islnk():
                    raise SystemExit(f"refusing archive member {member.name!r}")
                members.append(member)
            tar.extractall(dest, members=members)
        return
    with zipfile.ZipFile(archive) as zf:
        for info in zf.infolist():
            name = info.filename
            if not safe_member(name):
                raise SystemExit(f"refusing archive member {name!r}")
            parts = PurePosixPath(name).parts
            if parts[0] == "__MACOSX" or parts[-1].startswith("._"):
                continue
            mode = info.external_attr >> 16
            target = dest / name
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if stat.S_ISLNK(mode):
                raise SystemExit(f"refusing symlink {name!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info))
            if mode & 0o777:
                os.chmod(target, mode & 0o777)


def write_zip(stage: Path, out: Path, executables: set[str]) -> None:
    entries = sorted(stage.rglob("*"), key=lambda p: p.relative_to(stage).as_posix())
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in entries:
            rel = path.relative_to(stage).as_posix()
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                raise SystemExit(f"unexpected symlink {rel}")
            if path.is_dir():
                info = zipfile.ZipInfo(rel + "/", ZIP_TIME)
                info.create_system = 3
                info.external_attr = (stat.S_IFDIR | 0o755) << 16 | 0x10
                zf.writestr(info, b"")
                continue
            executable = rel in executables or (os.name != "nt" and st.st_mode & 0o111)
            info = zipfile.ZipInfo(rel, ZIP_TIME)
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            zf.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def check_zip(zip_path: Path, platform: str) -> dict:
    size = zip_path.stat().st_size
    if size > MAX_ZIP:
        raise SystemExit(f"{zip_path.name}: {size} bytes exceeds 256 MiB")
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_ENTRIES:
            raise SystemExit(f"{zip_path.name}: {len(infos)} entries")
        unpacked = sum(i.file_size for i in infos)
        if unpacked > MAX_UNPACKED:
            raise SystemExit(f"{zip_path.name}: {unpacked} bytes unpacked exceeds 1 GiB")
        names = {i.filename: i for i in infos}
        if not all(safe_member(n) for n in names):
            raise SystemExit("unsafe entry name")
        manifest = json.loads(zf.read("zlo-engine.json"))
        if set(manifest) - MANIFEST_KEYS or set(manifest["launch"]) - LAUNCH_KEYS \
                or set(manifest.get("session_env", {})) - SESSION_ENV_KEYS:
            raise SystemExit("zlo-engine.json has unknown fields")
        if manifest["schema"] != SCHEMA or manifest["platform"] != platform:
            raise SystemExit("zlo-engine.json schema/platform mismatch")
        if len(manifest["pointer"]) > 300:
            raise SystemExit("pointer is longer than 300 characters")
        exe = names.get(manifest["launch"]["executable"])
        if exe is None or exe.is_dir() or (exe.external_attr >> 16) & 0o111 == 0:
            raise SystemExit("launch.executable is missing or not executable in the zip")
        for key in ("catalog", "guidance"):
            if manifest[key] not in names:
                raise SystemExit(f"{key} file {manifest[key]} missing")
        if "macos_app" in manifest and not any(n.startswith(manifest["macos_app"] + "/") for n in names):
            raise SystemExit("macos_app bundle missing")
        catalog = json.loads(zf.read(manifest["catalog"]))
        if set(catalog) != {"instructions", "tools"} or not catalog["tools"]:
            raise SystemExit("catalog.json must be {instructions, tools} with tools")
    return {"zip_bytes": size, "entries": len(infos), "unpacked_bytes": unpacked,
            "tools": [t["name"] for t in catalog["tools"]]}


def verify_macos_signature(zip_path: Path, app: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        extract(zip_path, Path(tmp))
        result = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", str(Path(tmp) / app)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise SystemExit(f"codesign --verify --strict failed after the zip round trip:\n{result.stderr}")
    print(f"  codesign --verify --strict OK: {app} (after zip round trip)")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--platform", required=True, choices=PLATFORMS)
    parser.add_argument("--sources", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--keep-stage", action="store_true")
    args = parser.parse_args()

    config = json.loads((HERE / "packaging" / "engine.json").read_text(encoding="utf-8"))
    plat = config["platforms"][args.platform]
    source = config["sources"][plat["source"]]
    archive = args.sources / source["name"]
    if sha256(archive) != source["sha256"]:
        raise SystemExit(f"{archive.name} does not match its pinned sha256")

    build = HERE / "build" / args.platform
    shutil.rmtree(build, ignore_errors=True)
    unpack, stage = build / "source", build / "package"
    unpack.mkdir(parents=True)
    stage.mkdir()
    extract(archive, unpack)
    print(f"{args.platform}: {source['name']} -> {stage}")
    for src_name, dest_name in plat["files"].items():
        src = unpack / src_name
        if src.is_dir():
            shutil.copytree(src, stage / dest_name)
        elif src.is_file():
            shutil.copy2(src, stage / dest_name)
        else:
            raise SystemExit(f"{source['name']} lacks {src_name}")
    shutil.copy2(HERE / plat["guidance"], stage / "guidance.md")
    shutil.copy2(HERE.parent / "licenses" / "Open-Computer-Use-MIT.txt", stage / "LICENSE-open-computer-use.txt")
    if plat["source"] == "fork":
        # engine/patches in this repository are ours, MIT.
        shutil.copy2(HERE.parent / "LICENSE", stage / "LICENSE-engine-patches.txt")

    manifest = {
        "schema": SCHEMA,
        "engine": config["engine"],
        "name": config["name"],
        "version": config["version"],
        "platform": args.platform,
        "launch": {k: v for k, v in plat["launch"].items() if k != "env" or v},
        "catalog": "catalog.json",
        "guidance": "guidance.md",
        "pointer": config["pointer"],
        "result_dialect": config["result_dialect"],
    }
    if "macos_app" in plat:
        manifest["macos_app"] = plat["macos_app"]
    if plat.get("session_env"):
        manifest["session_env"] = plat["session_env"]
    (stage / "zlo-engine.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if host_platform_name() != args.platform:
        raise SystemExit(f"the catalog for {args.platform} must be generated on {args.platform}; "
                         f"this host is {host_platform_name()}")
    engine = Engine(stage)
    try:
        init = engine.initialize()
        tools = engine.list_tools()
    finally:
        engine.close()
    catalog = {"instructions": init.get("instructions", ""), "tools": tools}
    (stage / "catalog.json").write_text(json.dumps(catalog, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    server = init.get("serverInfo", {})
    print(f"  catalog: {len(tools)} tools from {server.get('name')} {server.get('version')}")

    args.out.mkdir(parents=True, exist_ok=True)
    zip_path = args.out / f"zlo-open-computer-use-{config['version']}-{args.platform}.zip"
    write_zip(stage, zip_path, {plat["launch"]["executable"]})
    stats = check_zip(zip_path, args.platform)
    if "macos_app" in plat:
        verify_macos_signature(zip_path, plat["macos_app"])
    digest = sha256(zip_path)
    info = {"platform": args.platform, "version": config["version"], "source": source,
            "server": server, "sha256": digest, "zip": zip_path.name, **stats}
    (args.out / f"{zip_path.name}.build.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(stage / "catalog.json", args.out / f"catalog-{args.platform}.json")
    print(f"  {zip_path.name}: {stats['zip_bytes']} bytes, {stats['entries']} entries, "
          f"tools {stats['tools']}, sha256 {digest}")
    if not args.keep_stage:
        shutil.rmtree(unpack, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
