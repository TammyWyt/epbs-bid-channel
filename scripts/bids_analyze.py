"""Descriptive statistics of MEV-Boost bids and the ePBS (EIP-7732) D0 feasibility check.

Inputs (produced by scripts/bids_fetch.py, bids_to_parquet.py, bids_entities.py):
  data/bids/raw/parquet/<day>_all.parquet   relayscan bid archive, all bids
  data/bids/raw/delivered_<relay>.jsonl     relay Data API proposer_payload_delivered
  data/bids/builder_entities.csv            builder pubkey -> entity label

Outputs: small CSVs in data/bids/ (every number of the capital-barrier analysis in the paper), and
the same tables printed as Markdown on stdout.

Usage (from the repository root):
  uv run --no-project --with duckdb --with pandas --with tabulate python -I \
      scripts/bids_analyze.py --days 2026-11-12 ... 2026-11-18

Definitions:
* Sample slots: slots whose start time lies in [first day 00:00:24, last day
  24:00:00 - 24 s) UTC, so that bids sent up to 12 s before the slot and the
  Data API poll at t+20 s fall inside the downloaded days.
* Bid dedupe, pubkey level: one bid = one (slot, parent_hash, block_hash,
  builder_pubkey). Rows of that key seen at several relays or by several
  collection methods are merged: value = max (conflicts counted), arrival time =
  earliest relay receipt timestamp_ms. GetHeader rows (source 0) carry no pubkey
  and no relay timestamp and are dropped; their block hashes that never appear
  with a pubkey are counted. The same block hash under two pubkeys stays two bids
  (two signatures, two builder indices under ePBS).
* Bid dedupe, entity level: pubkey-level bids of the same (slot, parent_hash,
  block_hash, entity) are one bid (earliest arrival, max value). Used for the
  entity-pooled counts and the D0 estimates.
* Slot start = (1606824023 + 12 * slot) * 1000 ms.
* Improving bid: a bid whose value is strictly higher than every bid for the same
  (slot, parent_hash) with an earlier relay timestamp, across all builders. This
  mirrors the ePBS gossip rule that ignores (and does not count) a bid that is not
  the highest seen for the slot and parent.
* Winner of a slot: the block hash returned by proposer_payload_delivered.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import time
from pathlib import Path

import duckdb
import pandas as pd

GENESIS = 1606824023
SLOT_S = 12
# Gloas / phase0 constants (consensus-specs 6ea84333433a840fbd534f8ebbe9dd5e1b599115)
MIN_DEPOSIT_ETH = 1.0  # MIN_DEPOSIT_AMOUNT = 10**9 Gwei (presets/mainnet/phase0.yaml)
SLOTS_PER_EPOCH = 32
PENDING_VECTOR_LEN = 2 * SLOTS_PER_EPOCH  # BuilderPendingPayments.LENGTH
# Top-up windows W (slots): outstanding spent value = wins in [s-W, s-1].
# W=1: each payment is re-deposited from the builder's own payload and credited
# when it settles (only the previous slot's pending payment counts).
WINDOWS = [1, 2, 8, 32, 64, 300, 7200]
BALANCE_GRID = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048]
QS = [0.5, 0.9, 0.99, 0.999]


def slot_range(days: list[str]) -> tuple[int, int]:
    t0 = int(dt.datetime.strptime(min(days), "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp())
    t1 = int(dt.datetime.strptime(max(days), "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()) + 86400
    first = -(-(t0 + 24 - GENESIS) // SLOT_S)
    last = (t1 - 24 - 1 - GENESIS) // SLOT_S
    return first, last


def qcols(expr: str, name: str) -> str:
    parts = [f"quantile_cont({expr}, {q}) AS {name}_p{str(q * 100).rstrip('0').rstrip('.').replace('.', '_')}" for q in QS]
    return ", ".join([f"avg({expr}) AS {name}_mean"] + parts + [f"max({expr}) AS {name}_max"])


T0 = time.time()


def show(title: str, df: pd.DataFrame, out: Path, fname: str) -> None:
    df.to_csv(out / fname, index=False)
    print(f"\n[{time.time() - T0:.0f} s]", file=sys.stderr, flush=True)
    print(f"\n### {title}  ({fname})\n")
    print(df.to_markdown(index=False, floatfmt=".4g"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--out", default="data/bids")
    ap.add_argument("--top", type=int, default=10, help="builders listed individually")
    args = ap.parse_args()
    raw = Path(args.raw).resolve()
    out = Path(args.out)
    first, last = slot_range(args.days)
    n_slots = last - first + 1

    tmp = raw / "duckdb_tmp"
    tmp.mkdir(exist_ok=True)
    dbf = raw / "analysis.duckdb"
    for f in (dbf, raw / "analysis.duckdb.wal"):
        f.unlink(missing_ok=True)
    con = duckdb.connect(str(dbf))
    con.execute(f"SET temp_directory='{tmp}'; SET memory_limit='18GB'; SET threads=10; SET preserve_insertion_order=false")
    q = lambda s: con.execute(s).df()  # noqa: E731

    files = [str(raw / "parquet" / f"{d}_all.parquet") for d in args.days]
    con.execute(f"CREATE VIEW raw_all AS SELECT * FROM read_parquet({files}) WHERE slot BETWEEN {first} AND {last}")

    # ---------------- data quality of the raw archive ----------------
    dq = q("""
        SELECT source_type, count(*) AS rows, count(DISTINCT relay) AS relays,
               avg((builder_pubkey IS NULL)::INT) AS share_no_pubkey,
               avg((timestamp_ms IS NULL)::INT) AS share_no_relay_ts
        FROM raw_all GROUP BY 1 ORDER BY 1""")
    show("Raw archive rows by source type (sample slots)", dq, out, "dq_source_types.csv")
    dqr = q("""SELECT relay, count(*) AS rows, count(DISTINCT slot) AS slots_with_rows,
               sum((source_type=0)::INT) AS s0, sum((source_type=1)::INT) AS s1, sum((source_type=2)::INT) AS s2
               FROM raw_all GROUP BY 1 ORDER BY rows DESC""")
    show("Raw archive rows by relay", dqr, out, "dq_relays.csv")

    # ---------------- delivered payloads (relay Data API) ----------------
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
    # Compact keys: builder pubkey -> small integer id (column name kept as builder_pubkey;
    # the hex string is pubkey_hex); block and parent hashes -> 64-bit hash (only compared
    # within one slot, where a collision is negligible).
    con.execute("""CREATE TABLE pkd AS
        SELECT pubkey_hex, CAST(row_number() OVER (ORDER BY pubkey_hex) AS SMALLINT) AS builder_pubkey
        FROM (SELECT DISTINCT builder_pubkey AS pubkey_hex FROM raw_all WHERE builder_pubkey IS NOT NULL
              UNION SELECT DISTINCT builder_pubkey FROM deliv_raw)""")

    # ---------------- dedupe ----------------
    # Dedupe in slot chunks to bound memory (a slot's rows can sit in two daily files).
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
    dd = q(f"""WITH h AS (SELECT slot, block_hash, count(*) AS npk FROM bids GROUP BY 1, 2),
                    s0 AS (SELECT DISTINCT slot, hash(block_hash) AS block_hash FROM raw_all WHERE source_type = 0)
               SELECT (SELECT count(*) FROM raw_all) AS raw_rows, count(*) AS dedup_bids,
               (SELECT count(*) FROM h) AS distinct_block_hashes,
               (SELECT sum((npk > 1)::INT) FROM h) AS block_hashes_under_several_pubkeys,
               sum(val_conflict::INT) AS bids_with_conflicting_values,
               (SELECT count(*) FROM s0) AS getheader_block_hashes,
               (SELECT count(*) FROM s0 ANTI JOIN h USING (slot, block_hash)) AS getheader_only_block_hashes,
               sum((t_relay_ms IS NULL)::INT) AS bids_without_relay_ts,
               avg(n_rows) AS mean_archive_rows_per_bid,
               avg(seen_us_stream::INT) AS share_seen_in_us_stream,
               avg(seen_data_api::INT) AS share_seen_in_data_api,
               count(DISTINCT slot) AS slots_with_bids, {n_slots} AS sample_slots,
               {first} AS first_slot, {last} AS last_slot,
               count(DISTINCT builder_pubkey) AS distinct_pubkeys
               FROM bids""")
    show("Dedupe summary", dd, out, "dq_dedupe.csv")

    # ---------------- winners (relay Data API) ----------------
    con.execute("""
        CREATE TABLE winners AS
        SELECT x.slot, hash(x.block_hash) AS block_hash, min(x.block_hash) AS block_hash_hex,
               min(d.builder_pubkey) AS builder_pubkey, min(x.builder_pubkey) AS pubkey_hex,
               max(x.value_wei) AS value_wei, CAST(max(x.value_wei) AS DOUBLE) / 1e18 AS value_eth,
               min(x.block_number) AS block_number,
               count(DISTINCT x.relay) AS n_relays, string_agg(DISTINCT x.relay, ',') AS relays
        FROM deliv_raw x JOIN pkd d ON x.builder_pubkey = d.pubkey_hex GROUP BY x.slot, x.block_hash""")
    wq = q(f"""SELECT count(*) AS delivered_rows_dedup, count(DISTINCT slot) AS slots_delivered,
               {n_slots} AS sample_slots, count(DISTINCT slot) / {n_slots} AS share_slots_delivered,
               count(*) - count(DISTINCT slot) AS extra_blockhashes_same_slot,
               avg((w.block_hash IN (SELECT block_hash FROM bids))::INT) AS share_winner_blockhash_in_archive,
               avg((b.block_hash IS NOT NULL)::INT) AS share_winner_blockhash_and_pubkey_in_archive
               FROM winners w LEFT JOIN bids b USING (slot, block_hash, builder_pubkey)""")
    show("Winning payloads (proposer_payload_delivered)", wq, out, "winners_summary.csv")
    wr = q("SELECT relay, count(*) AS rows, min(slot) AS min_slot, max(slot) AS max_slot FROM deliv_raw GROUP BY 1 ORDER BY 2 DESC")
    show("Delivered payload rows by relay", wr, out, "winners_by_relay.csv")
    # One winner per slot: if several block hashes were delivered for one slot, keep the highest value.
    con.execute("""CREATE TABLE win1 AS SELECT * FROM winners
                   QUALIFY row_number() OVER (PARTITION BY slot ORDER BY value_wei DESC, block_hash) = 1""")

    # ---------------- entities ----------------
    ent_path = out / "builder_entities.csv"
    con.execute(f"CREATE TABLE ent AS SELECT builder_pubkey, entity, entity_source FROM read_csv('{ent_path}', header=true, all_varchar=true)")
    con.execute("""CREATE TABLE pk AS
        SELECT d.builder_pubkey, d.pubkey_hex, coalesce(e.entity, 'unmapped:' || substr(d.pubkey_hex, 1, 12)) AS entity,
               coalesce(e.entity_source, 'unmapped') AS entity_source
        FROM pkd d LEFT JOIN ent e ON e.builder_pubkey = d.pubkey_hex
        WHERE d.builder_pubkey IN (SELECT DISTINCT builder_pubkey FROM bids UNION SELECT builder_pubkey FROM win1)""")
    em = q("""SELECT entity_source, count(*) AS pubkeys,
              (SELECT count(*) FROM bids b JOIN pk p2 USING (builder_pubkey) WHERE p2.entity_source = pk.entity_source) AS bids,
              (SELECT count(*) FROM bids b JOIN pk p2 USING (builder_pubkey) WHERE p2.entity_source = pk.entity_source)
                / (SELECT count(*) FROM bids) AS share_of_bids
              FROM pk GROUP BY 1 ORDER BY 2 DESC""")
    show("Entity mapping coverage", em, out, "entity_coverage.csv")

    # Entity-level bids: the same block hash submitted under several pubkeys of one entity is one bid.
    con.execute("""CREATE TABLE ebids AS
        SELECT b.slot, b.parent_hash, b.block_hash, p.entity, max(b.value_wei) AS value_wei, max(b.value_eth) AS value_eth,
               min(b.t_relay_ms) AS t_relay_ms, min(b.dt_ms) AS dt_ms, count(*) AS n_pubkeys
        FROM bids b JOIN pk p USING (builder_pubkey) GROUP BY 1, 2, 3, 4""")

    # ---------------- shares ----------------
    sh = q(f"""
        WITH w AS (SELECT p.entity, count(*) AS wins, sum(value_eth) AS win_value_eth,
                          count(DISTINCT w.builder_pubkey) AS winning_pubkeys
                   FROM win1 w JOIN pk p USING (builder_pubkey) GROUP BY 1),
             b AS (SELECT e.entity, count(*) AS bids, max(k.bidding_pubkeys) AS bidding_pubkeys,
                          count(DISTINCT slot) AS slots_bid
                   FROM ebids e JOIN (SELECT entity, count(*) AS bidding_pubkeys FROM pk
                                      WHERE builder_pubkey IN (SELECT builder_pubkey FROM bids) GROUP BY 1) k USING (entity)
                   GROUP BY 1)
        SELECT coalesce(w.entity, b.entity) AS entity, coalesce(wins, 0) AS wins,
               coalesce(wins, 0) / (SELECT count(*) FROM win1) AS share_of_delivered_slots,
               coalesce(win_value_eth, 0) AS win_value_eth,
               coalesce(win_value_eth, 0) / (SELECT sum(value_eth) FROM win1) AS share_of_win_value,
               coalesce(bids, 0) AS bids, coalesce(bids, 0) / (SELECT count(*) FROM ebids) AS share_of_bids,
               coalesce(slots_bid, 0) / {n_slots} AS share_of_slots_bid_in,
               coalesce(winning_pubkeys, 0) AS winning_pubkeys, coalesce(bidding_pubkeys, 0) AS bidding_pubkeys
        FROM w FULL OUTER JOIN b USING (entity) ORDER BY wins DESC, bids DESC""")
    show("Builder entity shares (top 15 by wins)", sh.head(15), out, "builder_shares.csv")
    sh.to_csv(out / "builder_shares.csv", index=False)
    top_entities = sh.head(args.top)["entity"].tolist()
    con.execute("CREATE TABLE top_ent AS SELECT unnest(?) AS entity, generate_subscripts(?, 1) AS rk", [top_entities, top_entities])
    shp = q("""SELECT p.entity, w.pubkey_hex AS builder_pubkey, count(*) AS wins, count(*) / (SELECT count(*) FROM win1) AS share
               FROM win1 w JOIN pk p USING (builder_pubkey) GROUP BY 1, 2 ORDER BY wins DESC LIMIT 20""")
    show("Top winning pubkeys", shp, out, "builder_pubkey_shares.csv")

    # ---------------- improving bids ----------------
    con.execute("""
        CREATE TABLE bids_o AS
        SELECT *,
          value_wei > coalesce(max(value_wei) OVER (PARTITION BY slot, parent_hash ORDER BY t_relay_ms, block_hash
                                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), -1) AS improving,
          value_wei > coalesce(max(value_wei) OVER (PARTITION BY slot, parent_hash, builder_pubkey ORDER BY t_relay_ms, block_hash
                                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), -1) AS self_improving
        FROM bids WHERE t_relay_ms IS NOT NULL""")
    con.execute("""
        CREATE TABLE ebids_o AS
        SELECT *,
          value_wei > coalesce(max(value_wei) OVER (PARTITION BY slot, parent_hash ORDER BY t_relay_ms, block_hash, entity
                                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), -1) AS improving
        FROM ebids WHERE t_relay_ms IS NOT NULL""")

    # per (builder pubkey, slot, parent)
    con.execute("""
        CREATE TABLE bps AS
        SELECT b.slot, b.parent_hash, b.builder_pubkey, p.entity,
               count(*) AS n_bids, sum(improving::INT) AS n_improving, sum(self_improving::INT) AS n_self_improving,
               max(value_eth) AS max_bid_eth
        FROM bids_o b JOIN pk p USING (builder_pubkey) GROUP BY 1, 2, 3, 4""")
    # per (entity, slot, parent): all pubkeys of an entity pooled into one builder index
    con.execute("""
        CREATE TABLE eps AS
        SELECT slot, parent_hash, entity, count(*) AS n_bids, sum(improving::INT) AS n_improving,
               sum((improving AND dt_ms <= 0)::INT) AS n_improving_pre,
               max(value_eth) AS max_bid_eth,
               max(value_eth) FILTER (WHERE dt_ms <= 0) AS max_bid_eth_pre
        FROM ebids_o GROUP BY 1, 2, 3""")

    d1 = q(f"""SELECT 'all (pubkey, slot, parent)' AS unit, count(*) AS n, {qcols('n_bids', 'bids')},
                      {qcols('n_improving', 'impr')} FROM bps
               UNION ALL
               SELECT 'all (entity, slot, parent)', count(*), {qcols('n_bids', 'bids')}, {qcols('n_improving', 'impr')} FROM eps""")
    show("Bids per builder per slot and parent: all archived bids and improving bids", d1, out, "bids_per_builder_slot.csv")
    d1t = q(f"""SELECT t.rk, e.entity, count(*) AS slot_parent_obs, {qcols('n_bids', 'bids')}, {qcols('n_improving', 'impr')}
                FROM eps e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    show("Bids per slot and parent, top entities (pooled pubkeys)", d1t, out, "bids_per_slot_top_entities.csv")

    d2 = q(f"""WITH s AS (SELECT slot, count(DISTINCT builder_pubkey) AS pubkeys, count(*) AS bids FROM bids GROUP BY slot),
                    e AS (SELECT slot, count(DISTINCT entity) AS entities FROM ebids GROUP BY slot),
                    s2 AS (SELECT * FROM s JOIN e USING (slot))
               SELECT count(*) AS slots, {qcols('pubkeys', 'pubkeys')}, {qcols('entities', 'entities')},
                      {qcols('bids', 'bids_per_slot')} FROM s2""")
    show("Distinct builders per slot", d2, out, "builders_per_slot.csv")

    # ---------------- winning value ----------------
    d3 = q(f"""SELECT count(*) AS slots, {qcols('value_eth', 'win_eth')}, sum(value_eth) AS total_eth FROM win1""")
    show("Winning bid value (ETH), one per delivered slot", d3, out, "winning_value.csv")
    d3b = q("""WITH m AS (SELECT slot, max(value_eth) AS max_bid FROM bids GROUP BY slot)
               SELECT count(*) AS slots, avg((w.value_eth >= m.max_bid)::INT) AS share_winner_is_max_archived_bid,
                      quantile_cont(w.value_eth / nullif(m.max_bid, 0), 0.5) AS ratio_win_to_max_p50,
                      quantile_cont(w.value_eth / nullif(m.max_bid, 0), 0.1) AS ratio_win_to_max_p10
               FROM win1 w JOIN m USING (slot)""")
    show("Winning value vs. highest archived bid in the slot", d3b, out, "winning_vs_max_bid.csv")

    # ---------------- max bid per builder per slot ----------------
    d4 = q(f"""SELECT 'pubkey' AS unit, count(*) AS n, {qcols('max_bid_eth', 'maxbid')} FROM bps
               UNION ALL SELECT 'entity (pooled)', count(*), {qcols('max_bid_eth', 'maxbid')} FROM eps""")
    show("Maximum bid per builder per slot (ETH)", d4, out, "max_bid_per_builder_slot.csv")
    d4t = q("""SELECT b.slot, b.entity, b.value_eth AS bid_eth, w.value_eth AS winning_eth_in_slot,
                      (w.block_hash = b.block_hash) AS bid_was_delivered, b.dt_ms
               FROM ebids b LEFT JOIN win1 w USING (slot)
               ORDER BY b.value_eth DESC LIMIT 15""")
    d4s = q("""WITH m AS (SELECT entity, slot, max(value_eth) AS v FROM ebids GROUP BY 1, 2)
               SELECT m.slot, m.entity, m.v AS max_bid_eth, w.value_eth AS winning_eth_in_slot
               FROM m LEFT JOIN win1 w USING (slot) ORDER BY m.v DESC LIMIT 15""")
    show("Largest 15 per-entity per-slot maximum bids (outlier check)", d4s, out, "largest_entity_slot_max_bids.csv")
    show("Largest 15 archived bids (outlier check)", d4t, out, "largest_bids.csv")

    # ---------------- timing ----------------
    d5 = q(f"""SELECT 'all bids' AS set, count(*) AS n, {qcols('dt_ms', 'dt')},
                      quantile_cont(dt_ms, 0.01) AS dt_p1, quantile_cont(dt_ms, 0.1) AS dt_p10
               FROM bids WHERE t_relay_ms IS NOT NULL
               UNION ALL
               SELECT 'improving bids (entity level)', count(*), {qcols('dt_ms', 'dt')}, quantile_cont(dt_ms, 0.01), quantile_cont(dt_ms, 0.1)
               FROM ebids_o WHERE improving
               UNION ALL
               SELECT 'winning bids', count(*), {qcols('b.dt_ms', 'dt')}, quantile_cont(b.dt_ms, 0.01), quantile_cont(b.dt_ms, 0.1)
               FROM win1 w JOIN bids b USING (slot, block_hash, builder_pubkey) WHERE b.t_relay_ms IS NOT NULL""")
    show("Bid arrival at the relay relative to slot start (ms; negative = before slot start)", d5, out, "arrival_time.csv")
    d5c = q("""SELECT count(*) AS n, quantile_cont(dt_ms - slot_t_ms, 0.01) AS diff_p1, quantile_cont(dt_ms - slot_t_ms, 0.5) AS diff_p50,
                      quantile_cont(dt_ms - slot_t_ms, 0.99) AS diff_p99, avg((abs(dt_ms - slot_t_ms) <= 1)::INT) AS share_within_1ms
               FROM bids WHERE slot_t_ms IS NOT NULL AND t_relay_ms IS NOT NULL""")
    show("Cross-check: genesis-based arrival time minus archive slot_t_ms (ms)", d5c, out, "arrival_crosscheck.csv")

    # ---------------- D0: ePBS capital constraints ----------------
    # (a) bid limit: floor(free / 1 ETH) >= n  <=>  free >= n ETH, per (slot, parent).
    # (b) value cap: free - MIN_DEPOSIT >= v, free = balance - pending (pending = unsettled payments
    #     + queued withdrawals). With consecutive wins the spent value is out of the balance until topped up.
    # The winning value is a bid of the winner even when the archive missed it: max bid = greatest(archived max, win).
    con.execute("""CREATE TABLE ent_slot AS
        SELECT coalesce(b.entity, w.entity) AS entity, coalesce(b.slot, w.slot) AS slot,
               greatest(coalesce(b.max_bid_eth, 0), coalesce(w.win_eth, 0)) AS max_bid_eth,
               greatest(coalesce(b.max_bid_eth_pre, 0), coalesce(w.win_eth, 0)) AS max_bid_eth_pre,
               coalesce(b.max_bid_eth, -1) < coalesce(w.win_eth, 0) AS win_above_archived_max,
               coalesce(b.n_impr, 0) AS n_impr, coalesce(w.win_eth, 0) AS win_eth
        FROM (SELECT entity, slot, max(max_bid_eth) AS max_bid_eth, max(max_bid_eth_pre) AS max_bid_eth_pre, max(n_improving) AS n_impr FROM eps GROUP BY 1, 2) b
        FULL OUTER JOIN (SELECT p.entity, w.slot, sum(w.value_eth) AS win_eth FROM win1 w JOIN pk p USING (builder_pubkey) GROUP BY 1, 2) w
        ON b.entity = w.entity AND b.slot = w.slot""")
    wm = q(f"""SELECT count(*) FILTER (WHERE win_eth > 0) AS entity_slots_with_win,
                      sum(win_above_archived_max::INT) AS wins_above_archived_entity_max,
                      sum((win_above_archived_max AND win_eth > 1)::INT) AS of_which_win_above_1_eth,
                      {qcols('max_bid_eth', 'maxbid_incl_win')}
               FROM ent_slot""")
    show("Per-(entity, slot) maximum bid including the winning value (winners missing from the archive)", wm, out, "max_bid_incl_winners.csv")
    win_cols = ", ".join(
        f"coalesce(sum(win_eth) OVER (PARTITION BY entity ORDER BY slot RANGE BETWEEN {W} PRECEDING AND 1 PRECEDING), 0) AS out_w{W}"
        for W in WINDOWS)
    con.execute(f"CREATE TABLE ent_slot_w AS SELECT *, {win_cols}, sum(win_eth) OVER (PARTITION BY entity) AS out_all FROM ent_slot")
    req_cols = ", ".join(f"{MIN_DEPOSIT_ETH} + max(max_bid_eth + out_w{W}) AS req_w{W}" for W in WINDOWS)
    lock_cols = ", ".join(f"max(out_w{W}) AS lock_w{W}" for W in WINDOWS)
    d0b = q(f"""SELECT t.rk, e.entity, {MIN_DEPOSIT_ETH} + max(max_bid_eth) AS req_maxbid_only,
                       quantile_cont(max_bid_eth, 0.99) + {MIN_DEPOSIT_ETH} AS req_p99_slot_maxbid,
                       {req_cols}, {MIN_DEPOSIT_ETH} + max(max_bid_eth) + max(out_all) AS req_no_topup_7d_upper_bound
                FROM ent_slot_w e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    show("D0(b) free balance (ETH) needed to cover observed bids, by top-up window W (slots)", d0b, out, "d0_collateral_top_entities.csv")
    # Slot-start basis: archived bids restricted to dt_ms <= 0 (present when an ePBS proposer
    # selects), delivered winners kept. Reported as a sensitivity in Section 5.
    req_cols_pre = ", ".join(f"{MIN_DEPOSIT_ETH} + max(max_bid_eth_pre + out_w{W}) AS req_w{W}" for W in WINDOWS)
    d0b_pre = q(f"""SELECT t.rk, e.entity, {MIN_DEPOSIT_ETH} + max(max_bid_eth_pre) AS req_maxbid_only,
                       quantile_cont(max_bid_eth_pre, 0.99) + {MIN_DEPOSIT_ETH} AS req_p99_slot_maxbid,
                       {req_cols_pre}, {MIN_DEPOSIT_ETH} + max(max_bid_eth_pre) + max(out_all) AS req_no_topup_7d_upper_bound
                FROM ent_slot_w e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    show("D0(b) slot-start free balance (ETH): archived bids restricted to dt_ms<=0, delivered winners kept", d0b_pre, out, "d0_collateral_top_entities_preslot.csv")
    d0l = q(f"""SELECT t.rk, e.entity, {lock_cols}, max(out_all) AS total_won_7d
                FROM ent_slot_w e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    show("D0(b) max spent-but-not-yet-replenished winning value (ETH) over window W", d0l, out, "d0_lock_top_entities.csv")
    # Both rules at once: balance - outstanding >= max(improving bid count, MIN_DEPOSIT + max bid).
    comb_cols = ", ".join(f"max(out_w{W} + greatest(n_impr, {MIN_DEPOSIT_ETH} + max_bid_eth)) AS req_w{W}" for W in WINDOWS)
    d0c = q(f"""SELECT t.rk, e.entity, {comb_cols}
                FROM ent_slot_w e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    show("D0 combined: free balance (ETH) meeting the improving-bid limit and the value cap at once, by window W", d0c, out, "d0_combined_top_entities.csv")

    d0a = q(f"""SELECT t.rk, e.entity, max(n_bids) AS req_all_bids_max, quantile_cont(n_bids, 0.99) AS req_all_bids_p99,
                       quantile_cont(n_bids, 0.5) AS req_all_bids_p50,
                       max(n_improving) AS req_improving_max, quantile_cont(n_improving, 0.99) AS req_improving_p99,
                       quantile_cont(n_improving, 0.5) AS req_improving_p50,
                       max(n_improving_pre) AS req_impr_preslot_max, quantile_cont(n_improving_pre, 0.99) AS req_impr_preslot_p99,
                       quantile_cont(n_improving_pre, 0.5) AS req_impr_preslot_p50
                FROM eps e JOIN top_ent t USING (entity) GROUP BY 1, 2 ORDER BY 1""")
    show("D0(a) free balance (ETH) needed for the per-slot bid count (= bids per slot and parent)", d0a, out, "d0_bidlimit_top_entities.csv")
    d0ap = q("""SELECT b.entity, p.pubkey_hex AS builder_pubkey, count(*) AS slots, max(n_bids) AS req_all_max, quantile_cont(n_bids, 0.99) AS req_all_p99,
                       max(n_improving) AS req_impr_max, quantile_cont(n_improving, 0.99) AS req_impr_p99, max(max_bid_eth) + 1 AS req_value_cap
                FROM bps b JOIN pk p USING (builder_pubkey) JOIN top_ent t ON t.entity = b.entity
                GROUP BY 1, 2 ORDER BY slots DESC LIMIT 25""")
    show("D0 per pubkey (one builder index per current pubkey), top entities", d0ap, out, "d0_per_pubkey.csv")

    # Binding grid: share of (entity, slot, parent) observations that a free balance B would constrain.
    rows = []
    for B in BALANCE_GRID:
        r = q(f"""SELECT {B} AS free_balance_eth,
                         avg((n_bids > floor({B}))::INT) AS share_bidcount_all_binds,
                         avg((n_improving > floor({B}))::INT) AS share_bidcount_improving_binds,
                         avg((n_improving_pre > floor({B}))::INT) AS share_bidcount_improving_preslot_binds,
                         avg((max_bid_eth > {B} - {MIN_DEPOSIT_ETH})::INT) AS share_valuecap_binds,
                         sum(((n_bids > floor({B})) AND rk IS NOT NULL)::INT) / nullif(sum((rk IS NOT NULL)::INT), 0) AS top_share_bidcount_all_binds,
                         sum(((n_improving > floor({B})) AND rk IS NOT NULL)::INT) / nullif(sum((rk IS NOT NULL)::INT), 0) AS top_share_bidcount_improving_binds,
                         sum(((max_bid_eth > {B} - {MIN_DEPOSIT_ETH}) AND rk IS NOT NULL)::INT) / nullif(sum((rk IS NOT NULL)::INT), 0) AS top_share_valuecap_binds
                  FROM eps LEFT JOIN top_ent USING (entity)""")
        rows.append(r)
    grid = pd.concat(rows, ignore_index=True)
    show("Share of (entity, slot, parent) observations constrained at free balance B (entity pools its pubkeys)", grid, out, "d0_binding_grid.csv")

    # Winning-slot view: would the winning bid itself have been coverable?
    wgrid = []
    for B in BALANCE_GRID:
        wgrid.append(q(f"SELECT {B} AS free_balance_eth, avg((value_eth > {B} - {MIN_DEPOSIT_ETH})::INT) AS share_winning_bids_above_cap, "
                       f"sum((value_eth > {B} - {MIN_DEPOSIT_ETH})::INT) AS n_winning_bids_above_cap FROM win1"))
    show("Winning bids that exceed the value cap at free balance B", pd.concat(wgrid, ignore_index=True), out, "d0_winning_cap_grid.csv")

    spec = pd.DataFrame([
        {"quantity": "MIN_DEPOSIT_AMOUNT (ETH)", "value": MIN_DEPOSIT_ETH},
        {"quantity": "SLOTS_PER_EPOCH", "value": SLOTS_PER_EPOCH},
        {"quantity": "BuilderPendingPayments length (slots)", "value": PENDING_VECTOR_LEN},
        {"quantity": "unrevealed payload: min slots pending until epoch processing", "value": PENDING_VECTOR_LEN - (SLOTS_PER_EPOCH - 1)},
        {"quantity": "unrevealed payload: max slots pending until epoch processing", "value": PENDING_VECTOR_LEN},
        {"quantity": "revealed payload: slots pending until settled by child block", "value": 1},
    ])
    show("Spec-derived timing constants", spec, out, "d0_spec_constants.csv")


if __name__ == "__main__":
    main()
