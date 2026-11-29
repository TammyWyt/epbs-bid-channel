"""Download the MEV-Boost bid sample used in the paper.

Two sources:

1. Relayscan / Flashbots bid archive (https://bidarchive.relayscan.io):
   daily ``<date>_all.csv.zip`` and ``<date>_top.csv.zip`` files.
2. Relay Data API ``/relay/v1/data/bidtraces/proposer_payload_delivered``
   on each relay, paged with ``cursor`` (highest slot to return) and ``limit``,
   for the slot range of the sample days. This gives the winning (delivered)
   payload per slot. Responses are stored as JSON lines, one file per relay.

Also probes ``/relay/v1/data/bidtraces/builder_blocks_received?slot=<slot>``
on every relay for one sample slot and records status code and row count.

Usage (from the repository root):
    uv run --no-project python -I scripts/bids_fetch.py \
        --days 2026-11-12 2026-11-13 2026-11-14 2026-11-15 2026-11-16 \
            2026-11-17 2026-11-18 --out data/bids/raw

data/bids/raw receives the downloads (about 38 GB after conversion; not included).

Only the Python standard library is used. Downloaded files are untrusted data:
they are written to disk and parsed with json only, never executed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

ARCHIVE = "https://bidarchive.relayscan.io/ethereum/mainnet"
GENESIS = 1606824023
SLOT_S = 12

# Relay list: the mainnet relays tracked by relayscan (config-mainnet.yaml at
# flashbots/relayscan commit b895ded88ecaf3d65b3c86d6acf42ac7826e776e).
# Only the host is needed for the public Data API.
RELAYS = {
    "flashbots": "https://boost-relay.flashbots.net",
    "ultrasound": "https://relay.ultrasound.money",
    "bloxroute_max_profit": "https://bloxroute.max-profit.blxrbdn.com",
    "bloxroute_regulated": "https://bloxroute.regulated.blxrbdn.com",
    "eden": "https://relay.edennetwork.io",
    "agnostic": "https://agnostic-relay.net",
    "aestus": "https://aestus.live",
    "titan": "https://titanrelay.xyz",
    "ethgas": "https://relay.ethgas.com",
    "btcs": "https://relay.btcs.com",
}

# Relays that cap the page size below 200 (HTTP 400 "maximum limit is 100").
PAGE_LIMIT = {"bloxroute_max_profit": 100, "bloxroute_regulated": 100}

UA = {"User-Agent": "research-data-client/0.1", "Accept": "application/json"}


def day_slot_range(day: str) -> tuple[int, int]:
    """First and last slot whose start time falls on the UTC day."""
    d = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    t0 = int(d.timestamp())
    t1 = t0 + 86400
    first = -(-(t0 - GENESIS) // SLOT_S)
    last = (t1 - 1 - GENESIS) // SLOT_S
    return first, last


def download(url: str, dest: Path) -> None:
    if dest.exists():
        print(f"exists, skipping: {dest}")
        return
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    tmp.rename(dest)
    print(f"downloaded {url} -> {dest} ({dest.stat().st_size} bytes)")


def get_json(url: str, retries: int = 3):
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, None
        except Exception as e:  # network error, retry
            last = e
            time.sleep(2 * (i + 1))
    return f"error: {last}", None


def fetch_delivered(name: str, host: str, first: int, last: int, out: Path) -> dict:
    """Page proposer_payload_delivered backwards from `last` to `first`."""
    dest = out / f"delivered_{name}.jsonl"
    if dest.exists():
        print(f"exists, skipping: {dest}")
        s = [int(json.loads(line)["slot"]) for line in open(dest)]
        return {"relay": name, "status": "cached", "rows": len(s), "complete": True,
                "min_slot": min(s, default=None), "max_slot": max(s, default=None)}
    rows, cursor, status, pages, complete = [], last, None, 0, False
    while cursor >= first:
        url = f"{host}/relay/v1/data/bidtraces/proposer_payload_delivered?cursor={cursor}&limit={PAGE_LIMIT.get(name, 200)}"
        status, data = get_json(url)
        pages += 1
        if status == 200 and isinstance(data, list) and not data:
            complete = True  # relay has nothing older
            break
        if status != 200 or not isinstance(data, list):
            break  # failure: do not write a partial file
        slots = [int(x["slot"]) for x in data]
        rows.extend(x for x in data if first <= int(x["slot"]) <= last)
        nxt = min(slots) - 1
        if nxt >= cursor:  # relay ignored the cursor; stop to avoid looping
            status = f"{status} (cursor ignored)"
            break
        cursor = nxt
        time.sleep(0.3)
    else:
        complete = True
    slots_in = [int(x["slot"]) for x in rows]
    info = {"relay": name, "status": str(status), "rows": len(rows), "pages": pages, "complete": complete,
            "min_slot": min(slots_in, default=None), "max_slot": max(slots_in, default=None)}
    if complete:
        with open(dest, "w") as f:
            for x in rows:
                f.write(json.dumps(x) + "\n")
    print(json.dumps(info))
    return info


def probe_received(name: str, host: str, slot: int) -> dict:
    url = f"{host}/relay/v1/data/bidtraces/builder_blocks_received?slot={slot}"
    status, data = get_json(url)
    n = len(data) if isinstance(data, list) else None
    fields = sorted(data[0].keys()) if n else []
    return {"relay": name, "slot": slot, "status": str(status), "rows": n, "fields": fields}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--out", default="data/bids/raw")
    ap.add_argument("--kinds", nargs="+", default=["top", "all"])
    ap.add_argument("--skip-archive", action="store_true")
    ap.add_argument("--skip-relays", action="store_true")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    if not args.skip_archive:
        for day in args.days:
            for kind in args.kinds:
                fn = f"{day}_{kind}.csv.zip"
                download(f"{ARCHIVE}/{day[:7]}/{fn}", out / fn)

    if not args.skip_relays:
        first = min(day_slot_range(d)[0] for d in args.days)
        last = max(day_slot_range(d)[1] for d in args.days)
        print(f"slot range {first}..{last}")
        log = {"accessed_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
               "slot_first": first, "slot_last": last,
               "delivered": [], "received_probe": []}
        for name, host in RELAYS.items():
            log["delivered"].append(fetch_delivered(name, host, first, last, out))
        # probe one recent slot (the data API keeps recent bids) and one sample slot
        now_slot = (int(time.time()) - GENESIS) // SLOT_S
        for name, host in RELAYS.items():
            for s in (now_slot - 10, last):
                log["received_probe"].append(probe_received(name, host, s))
        with open(out / "relay_api_log.json", "w") as f:
            json.dump(log, f, indent=1)
        print(json.dumps(log["received_probe"], indent=1))


if __name__ == "__main__":
    main()
