"""Supervises cloudflared quick tunnel and registers its live HTTPS URL in Cloudflare Worker KV."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request

TUNNEL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def register_url(register_endpoint: str, secret: str, upstream_url: str) -> None:
    payload = json.dumps({"upstream_url": upstream_url}).encode("utf-8")
    req = urllib.request.Request(
        register_endpoint,
        data=payload,
        method="POST",
        headers={
            "Authorization": f"Bearer {secret}",
            "Content-Type": "application/json",
            "User-Agent": "hana-drops-tunnel-runner/1.0",
        },
    )
    for attempt in range(1, 6):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    print(f"Registered tunnel URL (attempt {attempt}).", flush=True)
                    return
                print(f"Register returned HTTP {resp.status}", flush=True)
        except Exception as exc:
            print(f"Register attempt {attempt} failed: {type(exc).__name__}", flush=True)
        time.sleep(min(15, attempt * 2))


def main() -> int:
    local_url = os.environ.get("LOCAL_URL", "http://127.0.0.1:8095").strip()
    register_endpoint = os.environ.get("WORKER_REGISTER_URL", "").strip()
    secret = (
        os.environ.get("TUNNEL_REG_SECRET")
        or os.environ.get("HANA_DROPS_TUNNEL_REG_SECRET")
        or ""
    ).strip()
    if not register_endpoint or not secret:
        print("Missing WORKER_REGISTER_URL or TUNNEL_REG_SECRET", file=sys.stderr, flush=True)
        return 2

    proc = subprocess.Popen(
        ["/usr/local/bin/cloudflared", "tunnel", "--no-autoupdate", "--url", local_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    def _stop(_sig: int, _frame: object) -> None:
        proc.terminate()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    last_url = ""
    assert proc.stdout is not None
    for line in proc.stdout:
        m = TUNNEL_RE.search(line)
        if m:
            found = m.group(0)
            if found != last_url:
                last_url = found
                print(f"Discovered live tunnel endpoint: {found}", flush=True)
                register_url(register_endpoint, secret, found)

    return proc.wait()


if __name__ == "__main__":
    raise SystemExit(main())
