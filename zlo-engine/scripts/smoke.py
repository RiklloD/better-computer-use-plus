#!/usr/bin/env python3
"""Smoke-test a built package on a CI runner: start it the way ZLO does, list
apps, and read one app with get_app_state (the screenshot should come back as
MCP image content).

    smoke.py <package_dir> <app name>

Writes a Markdown table to $GITHUB_STEP_SUMMARY when set. Runner desktops differ
from real ones (permissions, accessibility buses), so the workflow treats this
step as informative.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp_client import Engine  # noqa: E402


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    package, app = Path(sys.argv[1]).resolve(), sys.argv[2]
    rows: list[str] = []
    engine = Engine(package, timeout=90)
    try:
        init = engine.initialize()
        rows.append(f"| initialize | ok | {init.get('serverInfo')} |")
        for tool, args in (("list_apps", {}), ("get_app_state", {"app": app})):
            started = time.monotonic()
            try:
                result = engine.request("tools/call", {"name": tool, "arguments": args})
            except Exception as error:  # noqa: BLE001 - reported, not fatal
                rows.append(f"| {tool} | FAILED ({time.monotonic() - started:.0f}s) | {str(error)[:200]} |")
                continue
            parts = result.get("content", [])
            images = [p for p in parts if p.get("type") == "image"]
            text = " ".join(p.get("text", "") for p in parts if p.get("type") == "text")
            text = text.replace("\n", " ").replace("|", "/")[:200]
            mark = "error" if result.get("isError") else "ok"
            extra = f" · {len(images)} image {images[0].get('mimeType')}" if images else ""
            rows.append(f"| {tool} | {mark} ({time.monotonic() - started:.2f}s){extra} | {text} |")
    finally:
        engine.close()
    table = "| call | result | detail |\n|---|---|---|\n" + "\n".join(rows) + "\n"
    print(table)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as handle:
            handle.write(f"### Smoke test ({app})\n\n{table}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
