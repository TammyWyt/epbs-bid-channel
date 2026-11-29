"""Proposer revenue lost to bid suppression, from MEV-Boost bid timing.

Suppression (paper Section 4) stops every honest public bid below the adversary's
high bid b_H from reaching the target proposer once b_H has become the running
maximum. Honest bids that reached the proposer's node before that moment still
count, so the adversary's moderate bid b_M only has to exceed the running maximum
at the moment suppression starts. If suppression starts Delta seconds before the
proposer chooses, the proposer receives about M(t_sel - Delta) instead of
M(t_sel), where M(t) is the highest bid that reached a relay by time t (relay
timestamp, entity-level bids, the slot's canonical parent). Gossip latency is
ignored. b_H must exceed every honest bid it suppresses, so its builder needs a
free balance of at least M(t_sel) + 1 ETH (value cap); b_H is never paid.

Two choice times t_sel:
  * 'epbs':     slot start (t = 0); V = M(0). Slots with no bid by slot start are dropped.
  * 'mevboost': arrival of the delivered winning bid; V = its value. Slots whose
                winning block hash is not in the bid set are dropped.

Two bid sets:
  * 'archive': full week, the entity-level bids of scripts/bids_analyze.py
               (tables ebids/winners of data/bids/raw/analysis.duckdb).
  * 'census':  the 300 census slots (seed 7732), union of the relays' own
               builder_blocks_received lists and the archive rows, as in
               scripts/bids_census.py.

Canonical parent of a slot: the winning block's parent if the winner is in the set,
else the parent with the most entity-level bids.

Writes
  data/bids/suppression_gap.csv        per (set, t_sel, Delta): slots, quantiles of the
                                       lost fraction 1 - M(t_sel - Delta)/V, share of
                                       slots losing >= 50% / 100%, ETH lost, V total
  data/bids/suppression_gap_curve.csv  same quantiles on a 0.1 s Delta grid (0..12 s)
  data/bids/suppression_capital.csv    quantiles of V + 1 ETH (free balance behind b_H)

Validation (aborts on failure): archive slots with bids = 49,673 (dq_dedupe.csv);
census winner arrival quantiles reproduce census_winner_arrival.csv.

Usage (from the repository root):
  uv run --no-project --with duckdb --with pandas --with tabulate python -I \
      scripts/bids_suppression_gap.py --days 2026-11-12 ... 2026-11-18
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

HERE = Path(__file__).parent
DELTAS = [0.25, 0.5, 1.0, 2.0, 4.0, 8.0]
CURVE = np.round(np.arange(0, 12.0001, 0.1), 1)


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def canonical(con: duckdb.DuckDBPyConnection, eb: str, win: str, src: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Bids of each slot's canonical parent (slot, dt_s, value_eth) from src, and per-slot winner info.

    src may hold only the improving bids: the running maximum changes only at them."""
    con.execute(f"""CREATE OR REPLACE TEMP TABLE cpar AS
        WITH w AS (SELECT DISTINCT e.slot, e.parent_hash FROM {win} x JOIN {eb} e USING (slot, block_hash)),
             c AS (SELECT slot, parent_hash, count(*) AS n FROM {eb} GROUP BY 1, 2),
             m AS (SELECT slot, arg_max(parent_hash, n) AS parent_hash FROM c GROUP BY 1)
        SELECT m.slot, coalesce(w.parent_hash, m.parent_hash) AS parent_hash FROM m LEFT JOIN w USING (slot)""")
    bids = con.execute(f"""SELECT e.slot, e.dt_ms / 1000.0 AS dt_s, e.value_eth
        FROM {src} e JOIN cpar USING (slot, parent_hash) WHERE e.dt_ms IS NOT NULL ORDER BY e.slot, e.dt_ms""").df()
    wins = con.execute(f"""SELECT x.slot, x.value_eth AS win_eth, min(e.dt_ms) / 1000.0 AS win_dt_s
        FROM {win} x LEFT JOIN {eb} e USING (slot, block_hash) GROUP BY 1, 2""").df()
    return bids, wins


def per_slot(bids: pd.DataFrame, wins: pd.DataFrame, mode: str, deltas) -> pd.DataFrame:
    """Lost fraction per slot and Delta. Running max by time within each slot."""
    rows = []
    wmap = wins.set_index("slot")
    for slot, g in bids.groupby("slot", sort=False):
        t = g.dt_s.to_numpy()
        runmax = np.maximum.accumulate(g.value_eth.to_numpy())
        if mode == "epbs":
            tsel = 0.0
            i = np.searchsorted(t, tsel, side="right")
            if i == 0:
                continue
            v = runmax[i - 1]
        else:
            if slot not in wmap.index or pd.isna(wmap.at[slot, "win_dt_s"]):
                continue
            tsel, v = float(wmap.at[slot, "win_dt_s"]), float(wmap.at[slot, "win_eth"])
        if v <= 0:
            continue
        d = np.asarray(deltas)
        j = np.searchsorted(t, tsel - d, side="right")
        m = np.where(j > 0, runmax[np.maximum(j - 1, 0)], 0.0)
        rows.append(pd.DataFrame({"slot": slot, "delta_s": d, "v_eth": v, "m_eth": np.minimum(m, v)}))
    df = pd.concat(rows, ignore_index=True)
    df["lost_eth"] = df.v_eth - df.m_eth
    df["lost_frac"] = df.lost_eth / df.v_eth
    return df


def summarize(df: pd.DataFrame, keys: list) -> pd.DataFrame:
    g = df.groupby(keys)
    s = g.agg(slots=("slot", "count"),
              frac_p25=("lost_frac", lambda x: x.quantile(0.25)), frac_p50=("lost_frac", "median"),
              frac_p75=("lost_frac", lambda x: x.quantile(0.75)), frac_p90=("lost_frac", lambda x: x.quantile(0.9)),
              frac_mean=("lost_frac", "mean"),
              share_ge_half=("lost_frac", lambda x: (x >= 0.5).mean()),
              share_all=("lost_frac", lambda x: (x >= 1.0).mean()),
              lost_eth_p50=("lost_eth", "median"), lost_eth_sum=("lost_eth", "sum"), v_eth_sum=("v_eth", "sum"))
    s["value_weighted_frac"] = s.lost_eth_sum / s.v_eth_sum
    return s.reset_index()


def main() -> None:
    ba = load("bids_analyze")
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--out", default="data/bids")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7732)
    args = ap.parse_args()
    raw, out = Path(args.raw), Path(args.out)
    first, last = ba.slot_range(args.days)

    # ---- archive, full week ----
    con = duckdb.connect(str(raw / "analysis.duckdb"), read_only=True)
    n_slots = con.execute("SELECT count(DISTINCT slot) FROM ebids").fetchone()[0]
    ref = int(pd.read_csv(out / "dq_dedupe.csv").slots_with_bids[0])
    assert n_slots == ref, (n_slots, ref)
    a_bids, a_wins = canonical(con, "ebids", "winners", "(SELECT * FROM ebids_o WHERE improving)")
    con.close()

    # ---- census, union of relay API lists and archive rows ----
    slots = sorted(random.Random(args.seed).sample(range(first, last + 1), args.n))
    recs = []
    bf = load("bids_fetch")
    for name in bf.RELAYS:
        for s in slots:
            f = raw / "received" / f"{name}_{s}.json"
            if f.exists():
                for x in json.loads(f.read_text())["data"] or []:
                    recs.append((s, name, x["parent_hash"], x["block_hash"], x["builder_pubkey"], x["value"],
                                 float(x.get("timestamp_ms") or 0) or None))
    api = pd.DataFrame(recs, columns=["slot", "relay", "parent_hash", "block_hash", "builder_pubkey", "value", "timestamp_ms"])
    c = duckdb.connect()
    c.register("api_df", api)
    pq = [str(raw / "parquet" / f"{d}_all.parquet") for d in args.days]
    sl = ",".join(map(str, slots))
    c.execute(f"""CREATE TABLE arch_raw AS SELECT slot, relay, parent_hash, block_hash, builder_pubkey, value, timestamp_ms
                  FROM read_parquet({pq}) WHERE slot IN ({sl}) AND builder_pubkey IS NOT NULL""")
    c.register("ent_df", pd.read_csv(out / "builder_entities.csv")[["builder_pubkey", "entity"]])
    c.execute(f"""CREATE TABLE ub AS
        WITH u AS (SELECT * FROM api_df UNION ALL SELECT * FROM arch_raw),
             b AS (SELECT slot, parent_hash, block_hash, builder_pubkey, max(CAST(value AS HUGEINT)) AS value_wei,
                          min(timestamp_ms) AS t_ms FROM u GROUP BY 1, 2, 3, 4)
        SELECT b.slot, b.parent_hash, b.block_hash, coalesce(e.entity, 'unmapped:' || substr(b.builder_pubkey, 1, 12)) AS entity,
               CAST(max(value_wei) AS DOUBLE) / 1e18 AS value_eth,
               min(t_ms) - ({ba.GENESIS} + {ba.SLOT_S} * b.slot) * 1000.0 AS dt_ms
        FROM b LEFT JOIN ent_df e USING (builder_pubkey) GROUP BY 1, 2, 3, 4""")
    dfiles = sorted(str(p) for p in raw.glob("delivered_*.jsonl") if p.stat().st_size > 0)
    c.execute(f"""CREATE TABLE uw AS
        SELECT DISTINCT CAST(slot AS BIGINT) AS slot, block_hash, CAST(CAST(value AS HUGEINT) AS DOUBLE) / 1e18 AS value_eth
        FROM read_json({dfiles}, format='newline_delimited', columns={{'slot':'VARCHAR','block_hash':'VARCHAR',
             'builder_pubkey':'VARCHAR','value':'VARCHAR'}})
        WHERE CAST(slot AS BIGINT) IN ({sl})""")
    c_bids, c_wins = canonical(c, "ub", "uw", "ub")
    wa = c_wins.win_dt_s.dropna() * 1000
    ref = pd.read_csv(out / "census_winner_arrival.csv").iloc[0]
    assert len(wa) == int(ref.n) and abs(wa.median() - ref.dt_p50) < 1e-6 and abs(wa.max() - ref.dt_max) < 1e-6, (len(wa), wa.median())

    parts, curves, caps = [], [], []
    for tag, bids, wins in [("archive", a_bids, a_wins), ("census", c_bids, c_wins)]:
        for mode in ["epbs", "mevboost"]:
            ps = per_slot(bids, wins, mode, DELTAS)
            parts.append(summarize(ps, ["delta_s"]).assign(bid_set=tag, t_sel=mode))
            pc = per_slot(bids, wins, mode, list(CURVE))
            curves.append(summarize(pc, ["delta_s"]).assign(bid_set=tag, t_sel=mode))
            v = ps[ps.delta_s == DELTAS[0]].v_eth + ba.MIN_DEPOSIT_ETH
            caps.append(pd.DataFrame([{"bid_set": tag, "t_sel": mode, "slots": len(v),
                                       **{f"f_needed_p{int(q * 1000) / 10:g}": v.quantile(q) for q in [0.5, 0.9, 0.99, 0.999]},
                                       "f_needed_max": v.max()}]))
    lead = ["bid_set", "t_sel"]
    for df, name, title in [(pd.concat(parts), "suppression_gap.csv", "Proposer revenue lost to suppression starting Delta s before the choice"),
                            (pd.concat(curves), "suppression_gap_curve.csv", "Same, 0.1 s grid"),
                            (pd.concat(caps), "suppression_capital.csv", "Free balance behind b_H (V + 1 ETH)")]:
        df = df[lead + [c for c in df.columns if c not in lead]]
        if name.endswith("curve.csv"):
            df.to_csv(out / name, index=False)
        else:
            ba.show(title, df, out, name)


if __name__ == "__main__":
    main()
