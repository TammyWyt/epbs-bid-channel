"""Map MEV-Boost builder pubkeys to builder entities from public on-chain data.

Source 1 (``extra_data``): for every builder pubkey that won at least one slot in
the sample (relay Data API proposer_payload_delivered), fetch up to K of its
delivered blocks from a public Ethereum RPC (eth_getBlockByNumber), check that
the block hash matches the delivered block hash, and read the block's
``extraData`` (the builder's self-reported tag) and ``miner`` (fee recipient).
The pubkey's entity is its most frequent extraData label.

Source 2 (``fee_recipient``): a pubkey that never won is mapped through the
``block_fee_recipient`` of its archived bids (Ultra Sound stream rows only) when
that address is the ``miner`` of winning blocks of exactly one entity.

Writes data/bids/builder_entities.csv. RPC responses are cached in
data/bids/raw/rpc_blocks.jsonl.

Usage (from the repository root):
  uv run --no-project --with duckdb --with pandas python -I scripts/bids_entities.py \
      --days 2026-11-12 ... 2026-11-18
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import time
import urllib.request
from pathlib import Path

import duckdb

RPCS = ["https://rpc.flashbots.net", "https://1rpc.io/eth", "https://eth-mainnet.public.blastapi.io"]
UA = {"User-Agent": "research-data-client/0.1", "Content-Type": "application/json"}
K = 3

# Label normalisation, applied to the decoded extraData string: non-ASCII
# characters (emoji decorations) are removed and whitespace is collapsed. The
# explicit rules below merge tags that one organisation uses with varying
# suffixes. Each rule: (regex on the decoded label, entity name).
RULES: list[tuple[str, str]] = [
    (r"^Powered by bloXroute", "Powered by bloXroute"),  # "... bloXroute" and "... bloXroute B"
]


def rpc_block(num: int) -> dict | None:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "eth_getBlockByNumber",
                       "params": [hex(num), False]}).encode()
    for url in RPCS:
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, data=body, headers=UA)
                with urllib.request.urlopen(req, timeout=30) as r:
                    res = json.loads(r.read()).get("result")
                if res:
                    return {k: res.get(k) for k in ("number", "hash", "extraData", "miner")}
            except Exception:
                time.sleep(1 + attempt)
    return None


def decode(extra: str) -> str:
    b = bytes.fromhex(extra[2:]) if extra and extra.startswith("0x") else b""
    s = b.decode("utf-8", errors="replace")
    s = "".join(ch for ch in s if ch.isprintable() and ch.isascii())
    return re.sub(r"\s+", " ", s).strip() or f"<extra_data {extra}>"


def label(s: str) -> str:
    for pat, name in RULES:
        if re.search(pat, s, flags=re.I):
            return name
    return s


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--out", default="data/bids/builder_entities.csv")
    args = ap.parse_args()
    raw = Path(args.raw)

    # slot range identical to bids_analyze.py
    import importlib.util
    spec = importlib.util.spec_from_file_location("ba", Path(__file__).with_name("bids_analyze.py"))
    ba = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ba)
    first, last = ba.slot_range(args.days)

    con = duckdb.connect()
    dfiles = sorted(str(p) for p in raw.glob("delivered_*.jsonl") if p.stat().st_size > 0)
    deliv = con.execute(f"""
        SELECT DISTINCT CAST(slot AS BIGINT) AS slot, block_hash, builder_pubkey, CAST(block_number AS BIGINT) AS block_number
        FROM read_json({dfiles}, format='newline_delimited', columns={{'slot':'VARCHAR','block_hash':'VARCHAR',
             'builder_pubkey':'VARCHAR','block_number':'VARCHAR'}})
        WHERE CAST(slot AS BIGINT) BETWEEN {first} AND {last} ORDER BY slot""").df()

    cache_path = raw / "rpc_blocks.jsonl"
    cache = {}
    if cache_path.exists():
        for line in open(cache_path):
            r = json.loads(line)
            cache[int(r["number"], 16)] = r
    by_pk = collections.defaultdict(list)
    for r in deliv.itertuples():
        by_pk[r.builder_pubkey].append((r.slot, r.block_number, r.block_hash))
    rows = []
    with open(cache_path, "a") as cf:
        for pk, blocks in by_pk.items():
            idx = sorted({0, len(blocks) // 2, len(blocks) - 1})[:K]
            labels, miners, checked = [], [], 0
            for i in idx:
                _, num, bh = blocks[i]
                if num not in cache:
                    res = rpc_block(int(num))
                    if res is None:
                        continue
                    cache[num] = res
                    cf.write(json.dumps(res) + "\n")
                    time.sleep(0.1)
                res = cache[num]
                if (res.get("hash") or "").lower() != bh.lower():
                    continue  # delivered block not canonical (or RPC mismatch)
                checked += 1
                labels.append(decode(res["extraData"]))
                miners.append(res["miner"].lower())
            if not labels:
                rows.append(dict(builder_pubkey=pk, entity=None, entity_source="unmapped", extra_data_samples="",
                                 miners="", blocks_checked=0, wins=len(blocks)))
                continue
            top = collections.Counter(labels).most_common(1)[0][0]
            rows.append(dict(builder_pubkey=pk, entity=label(top), entity_source="extra_data",
                             extra_data_samples=" | ".join(sorted(set(labels))),
                             miners=" ".join(sorted(set(miners))), blocks_checked=checked, wins=len(blocks)))

    # Source 2: fee recipient of archived bids for pubkeys without a win.
    miner_ent = collections.defaultdict(set)
    for r in rows:
        if r["entity"]:
            for m in r["miners"].split():
                miner_ent[m].add(r["entity"])
    miner_ent = {m: next(iter(e)) for m, e in miner_ent.items() if len(e) == 1}
    mapped = {r["builder_pubkey"] for r in rows if r["entity"]}
    pq = str(raw / "parquet" / "*_all.parquet")
    fr = con.execute(f"""
        SELECT builder_pubkey, lower(block_fee_recipient) AS fr, count(*) AS n
        FROM read_parquet('{pq}')
        WHERE slot BETWEEN {first} AND {last} AND builder_pubkey IS NOT NULL AND block_fee_recipient IS NOT NULL
        GROUP BY 1, 2""").df()
    for pk, g in fr.groupby("builder_pubkey"):
        if pk in mapped:
            continue
        ents = {miner_ent.get(a) for a in g["fr"]}
        ents.discard(None)
        if len(ents) == 1:
            rows.append(dict(builder_pubkey=pk, entity=ents.pop(), entity_source="fee_recipient",
                             extra_data_samples="", miners=" ".join(sorted(g["fr"])), blocks_checked=0, wins=0))

    import pandas as pd
    df = pd.DataFrame(rows).sort_values(["wins"], ascending=False)
    df.to_csv(args.out, index=False)
    print(df.drop(columns=["builder_pubkey", "miners"]).to_string())
    print(df.groupby("entity_source").size())


if __name__ == "__main__":
    main()
