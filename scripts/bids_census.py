"""Census subsample: complete per-slot bid sets from the relays' own Data API.

Reads the builder_blocks_received responses stored by scripts/bids_coverage_check.py
(data/bids/raw/received/<relay>_<slot>.json, the same random slots: seed 7732,
n 300) and the relayscan archive rows of the same slots, then

1. measures archive recall per slot as set overlap of (block_hash, builder_pubkey)
   bids, over the union of all reachable relays (the archive stores a bid once,
   under the first relay it was seen at, so a per-relay comparison is biased);
2. recomputes bids per entity per slot and parent, improving bids, the maximum bid
   per entity per slot, and the D0 binding grid on the union of relay-API and
   archive bids (the relay lists are not a superset of the archive), next to the
   relay API alone and the archive alone on the same slots;
3. checks which delivered (winning) block hashes each set contains.

Dedupe and "improving" follow scripts/bids_analyze.py: a pubkey-level bid is
(slot, parent_hash, block_hash, builder_pubkey) with the earliest relay timestamp
and the maximum value; an entity-level bid merges pubkeys of one entity.

Usage (from the repository root):
  uv run --no-project --with duckdb --with pandas --with tabulate python -I \
      scripts/bids_census.py --days 2026-11-12 ... 2026-11-18
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import random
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
    ba, bf = load("bids_analyze"), load("bids_fetch")
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--out", default="data/bids")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--seed", type=int, default=7732)
    args = ap.parse_args()
    raw, out = Path(args.raw), Path(args.out)
    first, last = ba.slot_range(args.days)
    slots = sorted(random.Random(args.seed).sample(range(first, last + 1), args.n))

    recs = []
    status = []
    for name in bf.RELAYS:
        for s in slots:
            f = raw / "received" / f"{name}_{s}.json"
            if not f.exists():
                status.append((name, s, "missing", 0))
                continue
            rec = json.loads(f.read_text())
            status.append((name, s, rec["status"], len(rec["data"] or [])))
            for x in rec["data"] or []:
                recs.append((s, name, x["parent_hash"], x["block_hash"], x["builder_pubkey"], x["value"],
                             float(x.get("timestamp_ms") or 0) or None))
    api = pd.DataFrame(recs, columns=["slot", "relay", "parent_hash", "block_hash", "builder_pubkey", "value", "timestamp_ms"])
    st = pd.DataFrame(status, columns=["relay", "slot", "status", "rows"])
    stat = st.groupby(["relay", "status"]).agg(slots=("slot", "count"), slots_with_rows=("rows", lambda r: int((r > 0).sum())),
                                                rows=("rows", "sum")).reset_index()

    con = duckdb.connect()
    con.register("api_df", api)
    q = lambda s: con.execute(s).df()  # noqa: E731
    pq = [str(raw / "parquet" / f"{d}_all.parquet") for d in args.days]
    slot_list = ",".join(map(str, slots))
    con.execute(f"""CREATE TABLE arch_raw AS SELECT slot, relay, parent_hash, block_hash, builder_pubkey, value, timestamp_ms
                    FROM read_parquet({pq}) WHERE slot IN ({slot_list}) AND builder_pubkey IS NOT NULL""")
    ent = pd.read_csv(out / "builder_entities.csv")[["builder_pubkey", "entity"]]
    con.register("ent_df", ent)

    def build(src: str, tag: str) -> None:
        con.execute(f"""CREATE TABLE {tag}_bids AS
            SELECT slot, parent_hash, block_hash, builder_pubkey,
                   max(CAST(value AS HUGEINT)) AS value_wei, CAST(max(CAST(value AS HUGEINT)) AS DOUBLE) / 1e18 AS value_eth,
                   min(timestamp_ms) AS t_ms, string_agg(DISTINCT relay, ',') AS relays
            FROM {src} GROUP BY 1, 2, 3, 4""")
        con.execute(f"""CREATE TABLE {tag}_ebids AS
            SELECT b.slot, b.parent_hash, b.block_hash, coalesce(e.entity, 'unmapped:' || substr(b.builder_pubkey, 1, 12)) AS entity,
                   max(value_wei) AS value_wei, max(value_eth) AS value_eth, min(t_ms) AS t_ms
            FROM {tag}_bids b LEFT JOIN ent_df e USING (builder_pubkey) GROUP BY 1, 2, 3, 4""")
        con.execute(f"""CREATE TABLE {tag}_eps AS
            WITH o AS (SELECT *, value_wei > coalesce(max(value_wei) OVER (PARTITION BY slot, parent_hash ORDER BY t_ms, block_hash, entity
                                 ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), -1) AS improving
                       FROM {tag}_ebids WHERE t_ms IS NOT NULL)
            SELECT slot, parent_hash, entity, count(*) AS n_bids, sum(improving::INT) AS n_improving,
                   sum((improving AND t_ms <= ({ba.GENESIS} + {ba.SLOT_S} * slot) * 1000.0)::INT) AS n_improving_pre,
                   max(value_eth) AS max_bid_eth
            FROM o GROUP BY 1, 2, 3""")

    build("api_df", "api")
    build("arch_raw", "arch")
    # Union: the relay lists are not a superset of the archive (e.g. relays whose Data API returns no
    # bids, Ultra Sound stream rows), so the most complete per-slot set is API rows plus archive rows.
    con.execute("""CREATE VIEW union_src AS
        SELECT slot, relay, parent_hash, block_hash, builder_pubkey, value, timestamp_ms FROM api_df
        UNION ALL SELECT slot, relay, parent_hash, block_hash, builder_pubkey, value, timestamp_ms FROM arch_raw""")
    build("union_src", "uni")

    # Winner completeness: delivered payloads of the census slots found in each set.
    dfiles = sorted(str(p) for p in raw.glob("delivered_*.jsonl") if p.stat().st_size > 0)
    con.execute(f"""CREATE TABLE win AS
        SELECT DISTINCT CAST(slot AS BIGINT) AS slot, block_hash
        FROM read_json({dfiles}, format='newline_delimited', columns={{'slot':'VARCHAR','block_hash':'VARCHAR',
             'builder_pubkey':'VARCHAR','value':'VARCHAR'}})
        WHERE CAST(slot AS BIGINT) IN ({slot_list})""")
    wc = q(f"""SELECT count(*) AS delivered_slots_in_census, count(DISTINCT slot) AS distinct_slots,
                      avg((block_hash IN (SELECT block_hash FROM api_bids))::INT) AS share_in_relay_api,
                      avg((block_hash IN (SELECT block_hash FROM arch_bids))::INT) AS share_in_archive,
                      avg((block_hash IN (SELECT block_hash FROM uni_bids))::INT) AS share_in_union
               FROM win""")
    ba.show("Census: winning block hashes found in each bid set", wc, out, "census_winner_match.csv")
    wt = q(f"""WITH t AS (SELECT w.slot, min(b.t_ms) - ({ba.GENESIS} + {ba.SLOT_S} * w.slot) * 1000.0 AS dt
                          FROM win w JOIN uni_bids b USING (slot, block_hash) GROUP BY w.slot)
               SELECT count(*) AS n, {ba.qcols('dt', 'dt')} FROM t""")
    ba.show("Census: winning-bid arrival relative to slot start (ms, union set)", wt, out, "census_winner_arrival.csv")

    # 1. recall: set overlap on (slot, block_hash, builder_pubkey)
    cov = q("""WITH a AS (SELECT DISTINCT slot, block_hash, builder_pubkey FROM api_bids),
                    r AS (SELECT DISTINCT slot, block_hash, builder_pubkey FROM arch_bids)
               SELECT (SELECT count(*) FROM a) AS api_bids, (SELECT count(*) FROM r) AS archive_bids,
                      (SELECT count(*) FROM a SEMI JOIN r USING (slot, block_hash, builder_pubkey)) AS in_both,
                      (SELECT count(*) FROM r ANTI JOIN a USING (slot, block_hash, builder_pubkey)) AS archive_only""")
    cov["archive_recall"] = cov.in_both / cov.api_bids
    ba.show("Census: archive recall of the relays' own bid lists (union over reachable relays)", cov, out, "census_recall.csv")
    covr = q("""WITH a AS (SELECT DISTINCT slot, block_hash, builder_pubkey, unnest(string_split(relays, ',')) AS relay FROM api_bids),
                     r AS (SELECT DISTINCT slot, block_hash, builder_pubkey FROM arch_bids)
                SELECT relay, count(*) AS api_bids, sum((r.slot IS NOT NULL)::INT) AS in_archive,
                       sum((r.slot IS NOT NULL)::INT) / count(*) AS archive_recall
                FROM a LEFT JOIN r USING (slot, block_hash, builder_pubkey) GROUP BY 1 ORDER BY api_bids DESC""")
    ba.show("Census: archive recall by relay that returned the bid", covr, out, "census_recall_by_relay.csv")
    ba.show("Census: relay responses", stat, out, "census_relay_status.csv")

    # 2. per-slot statistics, census vs archive on identical slots
    qc = ba.qcols
    d = q(" UNION ALL ".join(
        f"""SELECT '{lab}' AS source, count(*) AS n, {qc('n_bids', 'bids')}, {qc('n_improving', 'impr')},
                   {qc('n_improving_pre', 'impr_pre')}, {qc('max_bid_eth', 'maxbid')} FROM {tag}_eps"""
        for tag, lab in [("api", "relay API"), ("arch", "archive"), ("uni", "union")]))
    ba.show("Census vs archive: bids per (entity, slot, parent)", d, out, "census_bids_per_entity_slot.csv")
    shares = pd.read_csv(out / "builder_shares.csv").head(10)
    con.register("top_df", shares[["entity"]].assign(rk=range(1, len(shares) + 1)))
    dt = q(f"""SELECT t.rk, t.entity, count(*) AS slot_parent_obs,
                      quantile_cont(c.n_bids, 0.5) AS union_bids_p50, quantile_cont(c.n_bids, 0.99) AS union_bids_p99, max(c.n_bids) AS union_bids_max,
                      quantile_cont(c.n_improving, 0.5) AS union_impr_p50, quantile_cont(c.n_improving, 0.99) AS union_impr_p99, max(c.n_improving) AS union_impr_max,
                      quantile_cont(c.n_improving_pre, 0.99) AS union_impr_pre_p99, max(c.n_improving_pre) AS union_impr_pre_max,
                      max(c.max_bid_eth) AS union_maxbid_eth
               FROM top_df t JOIN uni_eps c USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    da = q("""SELECT t.rk, quantile_cont(a.n_bids, 0.5) AS archive_bids_p50, max(a.n_bids) AS archive_bids_max,
                     quantile_cont(a.n_improving, 0.5) AS archive_impr_p50, max(a.n_improving) AS archive_impr_max
              FROM top_df t JOIN arch_eps a USING (entity) GROUP BY 1""")
    ba.show("Census: top entities, bids per slot and parent (union set) with archive on same slots",
            dt.merge(da, on="rk", how="left"), out, "census_top_entities.csv")
    sp = q(f"""WITH s AS (SELECT slot, count(DISTINCT builder_pubkey) AS pubkeys, count(*) AS bids FROM uni_bids GROUP BY 1),
                    e AS (SELECT slot, count(DISTINCT entity) AS entities FROM uni_ebids GROUP BY 1)
               SELECT count(*) AS slots, {qc('pubkeys', 'pubkeys')}, {qc('entities', 'entities')}, {qc('bids', 'bids_per_slot')}
               FROM s JOIN e USING (slot)""")
    ba.show("Census: distinct builders and bids per slot (union set)", sp, out, "census_builders_per_slot.csv")

    rows = []
    for B in ba.BALANCE_GRID:
        rows.append(q(f"""SELECT {B} AS free_balance_eth,
                          avg((n_bids > floor({B}))::INT) AS share_bidcount_all_binds,
                          avg((n_improving > floor({B}))::INT) AS share_bidcount_improving_binds,
                          avg((n_improving_pre > floor({B}))::INT) AS share_bidcount_improving_preslot_binds,
                          avg((max_bid_eth > {B} - {ba.MIN_DEPOSIT_ETH})::INT) AS share_valuecap_binds
                          FROM uni_eps"""))
    ba.show("Census (union set): share of (entity, slot, parent) observations constrained at free balance B",
            pd.concat(rows, ignore_index=True), out, "census_binding_grid.csv")


if __name__ == "__main__":
    main()
