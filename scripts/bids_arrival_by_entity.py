"""Improving-bid arrival time relative to slot start, per builder entity (top 10).

Rebuilds the entity-level improving bids of scripts/bids_analyze.py from the same
inputs with the same SQL (sample slots, pubkey-level dedupe, entity mapping,
entity-level dedupe, improving flag, dt_ms = earliest relay receipt minus slot
start; negative = before slot start) and writes:

  data/bids/arrival_by_entity.csv       per top-10 entity (rk, entity): n improving bids,
                                        share with dt_ms <= 0 (by slot start), quantiles of dt_ms
  data/bids/arrival_by_entity_hist.csv  per entity: improving bids in 100 ms bins of dt_ms
                                        on [-12000, 6000) ms, plus underflow and overflow rows

Both files also carry an 'all entities' row (rk = 0) over every entity.

Validation (the run aborts if any check fails):
  * the all-entities row reproduces data/bids/arrival_time.csv, row
    'improving bids (entity level)' (n, p1, p10, p50, p90, p99, p99.9, max, mean);
  * the top-10 ranking equals data/bids/builder_shares.csv (wins desc, bids desc);
  * per entity, the per-(slot, parent) improving and improving-by-slot-start counts
    reproduce data/bids/d0_bidlimit_top_entities.csv (max, p99, p50).

Usage (from the repository root):
  uv run --no-project --with duckdb --with pandas python -I \
      scripts/bids_arrival_by_entity.py --days 2026-11-12 ... 2026-11-18
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

import duckdb
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bids_analyze import GENESIS, SLOT_S, slot_range  # noqa: E402

QUANTS = [0.01, 0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95, 0.99]
BIN_MS = 100
LO_MS, HI_MS = -12000, 6000
T0 = time.time()


def log(msg: str) -> None:
    print(f"[{time.time() - T0:.0f} s] {msg}", file=sys.stderr, flush=True)


def close(a: float, b: float) -> bool:
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-6)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--out", default="data/bids")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--memory", default="12GB")
    ap.add_argument("--threads", type=int, default=10)
    args = ap.parse_args()
    raw = Path(args.raw).resolve()
    out = Path(args.out)
    first, last = slot_range(args.days)

    tmp = raw / "duckdb_tmp"
    tmp.mkdir(exist_ok=True)
    dbf = raw / "arrival_by_entity.duckdb"  # own file; bids_analyze.py's analysis.duckdb is left untouched
    for f in (dbf, raw / "arrival_by_entity.duckdb.wal"):
        f.unlink(missing_ok=True)
    con = duckdb.connect(str(dbf))
    con.execute(f"SET temp_directory='{tmp}'; SET memory_limit='{args.memory}'; SET threads={args.threads}; "
                "SET preserve_insertion_order=false")
    q = lambda s: con.execute(s).df()  # noqa: E731

    # ---- the following blocks are copied verbatim from bids_analyze.py ----
    files = [str(raw / "parquet" / f"{d}_all.parquet") for d in args.days]
    con.execute(f"CREATE VIEW raw_all AS SELECT * FROM read_parquet({files}) WHERE slot BETWEEN {first} AND {last}")

    dfiles = sorted(str(p) for p in raw.glob("delivered_*.jsonl") if p.stat().st_size > 0)
    con.execute(f"""
        CREATE TABLE deliv_raw AS
        SELECT regexp_extract(filename, 'delivered_(.*)\\.jsonl', 1) AS relay,
               CAST(slot AS BIGINT) AS slot, block_hash, parent_hash, builder_pubkey,
               CAST(value AS HUGEINT) AS value_wei, CAST(block_number AS BIGINT) AS block_number
        FROM read_json({dfiles}, format='newline_delimited', columns={{'slot':'VARCHAR','block_hash':'VARCHAR',
             'parent_hash':'VARCHAR','builder_pubkey':'VARCHAR','value':'VARCHAR','block_number':'VARCHAR'}},
             filename=true)
        WHERE CAST(slot AS BIGINT) BETWEEN {first} AND {last}""")
    con.execute("""CREATE TABLE pkd AS
        SELECT pubkey_hex, CAST(row_number() OVER (ORDER BY pubkey_hex) AS SMALLINT) AS builder_pubkey
        FROM (SELECT DISTINCT builder_pubkey AS pubkey_hex FROM raw_all WHERE builder_pubkey IS NOT NULL
              UNION SELECT DISTINCT builder_pubkey FROM deliv_raw)""")
    log("pkd built")

    dedup_sql = """
        SELECT r.slot, hash(r.parent_hash) AS parent_hash, hash(r.block_hash) AS block_hash, d.builder_pubkey,
               max(CAST(r.value AS HUGEINT)) AS value_wei,
               CAST(max(CAST(r.value AS HUGEINT)) AS DOUBLE) / 1e18 AS value_eth,
               (min(CAST(r.value AS HUGEINT)) <> max(CAST(r.value AS HUGEINT))) AS val_conflict,
               min(r.timestamp_ms) AS t_relay_ms,
               min(r.timestamp_ms) - ({g} + {s} * r.slot) * 1000.0 AS dt_ms,
               min(r.slot_t_ms) AS slot_t_ms,
               CAST(count(*) AS INTEGER) AS n_rows,
               bool_or(r.source_type = 2) AS seen_us_stream,
               bool_or(r.source_type = 1) AS seen_data_api
        FROM raw_all r JOIN pkd d ON r.builder_pubkey = d.pubkey_hex
        WHERE r.slot BETWEEN {a} AND {b}
        GROUP BY r.slot, hash(r.parent_hash), hash(r.block_hash), d.builder_pubkey"""
    chunk = 1800
    fmt = dict(g=GENESIS, s=SLOT_S)
    con.execute("CREATE TABLE bids AS " + dedup_sql.format(a=first, b=min(last, first + chunk - 1), **fmt))
    for a in range(first + chunk, last + 1, chunk):
        con.execute("INSERT INTO bids " + dedup_sql.format(a=a, b=min(last, a + chunk - 1), **fmt))
    log("bids deduped")

    con.execute("""
        CREATE TABLE winners AS
        SELECT x.slot, hash(x.block_hash) AS block_hash, min(x.block_hash) AS block_hash_hex,
               min(d.builder_pubkey) AS builder_pubkey, min(x.builder_pubkey) AS pubkey_hex,
               max(x.value_wei) AS value_wei, CAST(max(x.value_wei) AS DOUBLE) / 1e18 AS value_eth,
               min(x.block_number) AS block_number,
               count(DISTINCT x.relay) AS n_relays, string_agg(DISTINCT x.relay, ',') AS relays
        FROM deliv_raw x JOIN pkd d ON x.builder_pubkey = d.pubkey_hex GROUP BY x.slot, x.block_hash""")
    con.execute("""CREATE TABLE win1 AS SELECT * FROM winners
                   QUALIFY row_number() OVER (PARTITION BY slot ORDER BY value_wei DESC, block_hash) = 1""")

    ent_path = out / "builder_entities.csv"
    con.execute(f"CREATE TABLE ent AS SELECT builder_pubkey, entity, entity_source FROM read_csv('{ent_path}', header=true, all_varchar=true)")
    con.execute("""CREATE TABLE pk AS
        SELECT d.builder_pubkey, d.pubkey_hex, coalesce(e.entity, 'unmapped:' || substr(d.pubkey_hex, 1, 12)) AS entity,
               coalesce(e.entity_source, 'unmapped') AS entity_source
        FROM pkd d LEFT JOIN ent e ON e.builder_pubkey = d.pubkey_hex
        WHERE d.builder_pubkey IN (SELECT DISTINCT builder_pubkey FROM bids UNION SELECT builder_pubkey FROM win1)""")
    con.execute("""CREATE TABLE ebids AS
        SELECT b.slot, b.parent_hash, b.block_hash, p.entity, max(b.value_wei) AS value_wei, max(b.value_eth) AS value_eth,
               min(b.t_relay_ms) AS t_relay_ms, min(b.dt_ms) AS dt_ms, count(*) AS n_pubkeys
        FROM bids b JOIN pk p USING (builder_pubkey) GROUP BY 1, 2, 3, 4""")
    log("ebids built")

    # Top entities: same ranking as bids_analyze.py's builder_shares (wins desc, then entity-level bids desc).
    sh = q("""
        WITH w AS (SELECT p.entity, count(*) AS wins FROM win1 w JOIN pk p USING (builder_pubkey) GROUP BY 1),
             b AS (SELECT entity, count(*) AS bids FROM ebids GROUP BY 1)
        SELECT coalesce(w.entity, b.entity) AS entity, coalesce(wins, 0) AS wins, coalesce(bids, 0) AS bids
        FROM w FULL OUTER JOIN b USING (entity) ORDER BY wins DESC, bids DESC""")
    top_entities = sh.head(args.top)["entity"].tolist()
    con.execute("CREATE TABLE top_ent AS SELECT unnest(?) AS entity, generate_subscripts(?, 1) AS rk", [top_entities, top_entities])

    con.execute("""
        CREATE TABLE ebids_o AS
        SELECT *,
          value_wei > coalesce(max(value_wei) OVER (PARTITION BY slot, parent_hash ORDER BY t_relay_ms, block_hash, entity
                                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), -1) AS improving
        FROM ebids WHERE t_relay_ms IS NOT NULL""")
    con.execute("""
        CREATE TABLE eps AS
        SELECT slot, parent_hash, entity, count(*) AS n_bids, sum(improving::INT) AS n_improving,
               sum((improving AND dt_ms <= 0)::INT) AS n_improving_pre,
               max(value_eth) AS max_bid_eth
        FROM ebids_o GROUP BY 1, 2, 3""")
    # ---- end of verbatim blocks ----
    log("improving flag computed")

    con.execute("""CREATE TABLE impr AS
        SELECT coalesce(t.rk, -1) AS rk, e.entity, e.dt_ms FROM ebids_o e LEFT JOIN top_ent t USING (entity) WHERE e.improving""")
    qsql = ", ".join(f"quantile_cont(dt_ms, {p}) AS p{round(p * 100)}" for p in QUANTS)
    stats_sql = f"count(*) AS n_improving, avg((dt_ms <= 0)::INT) AS share_by_slot_start, {qsql}"
    per = q(f"""SELECT rk, entity, {stats_sql} FROM impr WHERE rk > 0 GROUP BY 1, 2
                UNION ALL SELECT 0, 'all entities', {stats_sql} FROM impr ORDER BY rk""")

    # ---------------- validation ----------------
    ok = True
    ref = pd.read_csv(out / "arrival_time.csv").set_index("set").loc["improving bids (entity level)"]
    chk = q("""SELECT count(*) AS n, avg(dt_ms) AS dt_mean, quantile_cont(dt_ms, 0.5) AS dt_p50,
                      quantile_cont(dt_ms, 0.9) AS dt_p90, quantile_cont(dt_ms, 0.99) AS dt_p99,
                      quantile_cont(dt_ms, 0.999) AS dt_p99_9, max(dt_ms) AS dt_max,
                      quantile_cont(dt_ms, 0.01) AS dt_p1, quantile_cont(dt_ms, 0.1) AS dt_p10 FROM impr""").iloc[0]
    for c in chk.index:
        good = close(chk[c], ref[c])
        ok &= good
        print(f"arrival_time.csv  {c:9s} committed={ref[c]!r:>22}  recomputed={chk[c]!r:>22}  {'OK' if good else 'MISMATCH'}")

    ref_sh = pd.read_csv(out / "builder_shares.csv").head(args.top)["entity"].tolist()
    good = ref_sh == top_entities
    ok &= good
    print(f"builder_shares.csv top-{args.top} ranking: {'OK' if good else 'MISMATCH ' + str(top_entities)}")

    d0a = q("""SELECT t.rk, e.entity, max(n_improving) AS req_improving_max, quantile_cont(n_improving, 0.99) AS req_improving_p99,
                      quantile_cont(n_improving, 0.5) AS req_improving_p50,
                      max(n_improving_pre) AS req_impr_preslot_max, quantile_cont(n_improving_pre, 0.99) AS req_impr_preslot_p99,
                      quantile_cont(n_improving_pre, 0.5) AS req_impr_preslot_p50
               FROM eps e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    ref_d0 = pd.read_csv(out / "d0_bidlimit_top_entities.csv")
    assert len(d0a) == len(ref_d0) == args.top, "d0_bidlimit row count"
    for (_, a), (_, b) in zip(d0a.iterrows(), ref_d0.iterrows()):
        cols = [c for c in d0a.columns if c not in ("rk", "entity")]
        good = a["entity"] == b["entity"] and all(close(a[c], b[c]) for c in cols)
        ok &= good
        print(f"d0_bidlimit_top_entities.csv rk={a['rk']:2d} {a['entity'][:32]:32s} {'OK' if good else 'MISMATCH'}")
    # Per-entity totals of improving bids must equal the per-(slot, parent) sums.
    tot = q("SELECT t.rk, sum(n_improving) AS n, sum(n_improving_pre) AS n_pre FROM eps JOIN top_ent t USING (entity) GROUP BY 1 ORDER BY 1")
    for _, r in tot.iterrows():
        p = per.set_index("rk").loc[int(r["rk"])]
        good = int(r["n"]) == int(p["n_improving"]) and close(r["n_pre"] / r["n"], p["share_by_slot_start"])
        ok &= good
        if not good:
            print(f"per-entity total mismatch rk={r['rk']}")
    if not ok:
        sys.exit("validation failed: outputs not written")

    # ---------------- outputs ----------------
    per.to_csv(out / "arrival_by_entity.csv", index=False)
    nb = (HI_MS - LO_MS) // BIN_MS
    hist = q(f"""
        WITH g AS (SELECT rk, entity FROM top_ent UNION ALL SELECT 0, 'all entities'),
             b AS (SELECT * FROM range({nb}) r(i)),
             src AS (SELECT rk, entity, dt_ms FROM impr WHERE rk > 0 UNION ALL SELECT 0, 'all entities', dt_ms FROM impr),
             c AS (SELECT rk,
                          CASE WHEN dt_ms < {LO_MS} THEN -1 WHEN dt_ms >= {HI_MS} THEN {nb}
                               ELSE CAST(floor((dt_ms - {LO_MS}) / {BIN_MS}) AS BIGINT) END AS i,
                          count(*) AS n
                   FROM src GROUP BY 1, 2),
             cells AS (SELECT g.rk, g.entity, b.i FROM g CROSS JOIN b
                       UNION ALL SELECT rk, entity, -1 FROM g UNION ALL SELECT rk, entity, {nb} FROM g)
        SELECT cells.rk, cells.entity,
               CASE WHEN cells.i = -1 THEN 'underflow' WHEN cells.i = {nb} THEN 'overflow' ELSE 'bin' END AS kind,
               CASE WHEN cells.i BETWEEN 0 AND {nb - 1} THEN {LO_MS} + cells.i * {BIN_MS} WHEN cells.i = {nb} THEN {HI_MS} END AS bin_lo_ms,
               CASE WHEN cells.i BETWEEN 0 AND {nb - 1} THEN {LO_MS} + (cells.i + 1) * {BIN_MS} WHEN cells.i = -1 THEN {LO_MS} END AS bin_hi_ms,
               coalesce(c.n, 0) AS n_improving
        FROM cells LEFT JOIN c ON c.rk = cells.rk AND c.i = cells.i
        ORDER BY cells.rk, cells.i""")
    hist["bin_lo_ms"] = hist["bin_lo_ms"].astype("Int64")
    hist["bin_hi_ms"] = hist["bin_hi_ms"].astype("Int64")
    sums = hist.groupby("rk")["n_improving"].sum()
    assert (sums.values == per.set_index("rk").loc[sums.index, "n_improving"].values).all(), "histogram totals"
    hist.to_csv(out / "arrival_by_entity_hist.csv", index=False)
    print(per.to_string(index=False))
    log("done")
    con.close()
    for f in (dbf, raw / "arrival_by_entity.duckdb.wal"):
        f.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
