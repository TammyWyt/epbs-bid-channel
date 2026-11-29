"""How complete is the relayscan bid archive? Compare it with the relay Data API.

For N random sample slots (fixed seed) and each relay, query
/relay/v1/data/bidtraces/builder_blocks_received?slot=<slot>, store the raw JSON
in data/bids/raw/received/, and compare the distinct block hashes the relay
returns with the distinct block hashes the archive holds for that relay and slot.

Writes data/bids/coverage_check.csv (per relay and slot) and prints a summary.

Note: the archive stores each bid once, under the first relay its collector saw
it at, so the per-relay ratio here understates archive coverage for relays that
receive the same bids late. scripts/bids_census.py measures recall on the union
of all relays from the responses this script stores.

Usage (from the repository root):
  uv run --no-project --with duckdb --with pandas --with tabulate python -I \
      scripts/bids_coverage_check.py --days 2026-11-12 ... 2026-11-18 --n 300
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
import time
import urllib.parse
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).parent


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main() -> None:
    bf, ba = load("bids_fetch"), load("bids_analyze")
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7732)
    args = ap.parse_args()
    raw = Path(args.raw)
    first, last = ba.slot_range(args.days)
    slots = sorted(random.Random(args.seed).sample(range(first, last + 1), args.n))
    rdir = raw / "received"
    rdir.mkdir(exist_ok=True)

    con = duckdb.connect()
    pq = [str(raw / "parquet" / f"{d}_all.parquet") for d in args.days]
    arch = con.execute(f"""
        SELECT relay, slot, count(DISTINCT block_hash) AS archive_blocks,
               count(DISTINCT block_hash) FILTER (WHERE source_type = 1) AS archive_blocks_data_api
        FROM read_parquet({pq}) WHERE slot IN ({",".join(map(str, slots))}) GROUP BY 1, 2""").df()

    rows = []
    for name, host in bf.RELAYS.items():
        hostname = urllib.parse.urlparse(host).hostname
        dead = False
        for s in slots:
            if dead:
                rows.append(dict(relay=name, slot=s, status="skipped (host unreachable)", api_rows=0, api_blocks=0,
                                 archive_blocks=0, archive_blocks_data_api=0))
                continue
            f = rdir / f"{name}_{s}.json"
            if f.exists():
                rec = json.loads(f.read_text())
            else:
                status, data = bf.get_json(f"{host}/relay/v1/data/bidtraces/builder_blocks_received?slot={s}")
                rec = {"status": str(status), "data": data if isinstance(data, list) else None}
                f.write_text(json.dumps(rec))
                time.sleep(0.3)
            if rec["status"].startswith("error") and "Name or service not known" in rec["status"]:
                dead = True  # DNS failure: skip the remaining slots of this relay
            data = rec["data"] or []
            a = arch[(arch.relay == hostname) & (arch.slot == s)]
            rows.append(dict(relay=name, slot=s, status=rec["status"], api_rows=len(data),
                             api_blocks=len({x["block_hash"] for x in data}),
                             archive_blocks=int(a.archive_blocks.sum()) if len(a) else 0,
                             archive_blocks_data_api=int(a.archive_blocks_data_api.sum()) if len(a) else 0))
    df = pd.DataFrame(rows)
    df.to_csv("data/bids/coverage_check.csv", index=False)
    summ = df.groupby("relay").agg(slots=("slot", "count"), ok=("status", lambda x: (x == "200").sum()),
                                   api_blocks=("api_blocks", "sum"), archive_blocks=("archive_blocks", "sum"),
                                   archive_blocks_data_api=("archive_blocks_data_api", "sum")).reset_index()
    tot = summ[["api_blocks", "archive_blocks", "archive_blocks_data_api"]].sum()
    summ = pd.concat([summ, pd.DataFrame([{"relay": "ALL", "slots": args.n, "ok": None, **tot.to_dict()}])], ignore_index=True)
    summ["archive_over_api"] = summ.archive_blocks / summ.api_blocks.where(summ.api_blocks > 0)
    summ.to_csv("data/bids/coverage_summary.csv", index=False)
    print(summ.to_markdown(index=False, floatfmt=".4g"))


if __name__ == "__main__":
    main()
