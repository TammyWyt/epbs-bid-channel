"""Convert relayscan bid-archive CSV zips to Parquet (streaming, no unzip to disk).

`value` (wei) is kept as a string: it exceeds int64 above ~9.22 ETH. It is cast
to HUGEINT in DuckDB by scripts/bids_analyze.py.

Usage (from the repository root):
    uv run --no-project --with pyarrow python -I scripts/bids_to_parquet.py \
        --raw data/bids/raw --days 2026-11-12 ... 2026-11-18

Writes <raw>/parquet/<day>_<kind>.parquet (raw/ is a symlink to the data disk) and a
per-file summary (zip size, row count) to data/bids/archive_files.csv.
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.csv as pcsv
import pyarrow.parquet as pq

COLUMN_TYPES = {
    "source_type": pa.int8(),
    "received_at_ms": pa.int64(),
    "timestamp_ms": pa.float64(),
    "slot": pa.int64(),
    "slot_t_ms": pa.float64(),
    "value": pa.string(),
    "block_hash": pa.string(),
    "parent_hash": pa.string(),
    "builder_pubkey": pa.string(),
    "block_number": pa.int64(),
    "block_fee_recipient": pa.string(),
    "relay": pa.string(),
    "proposer_pubkey": pa.string(),
    "proposer_fee_recipient": pa.string(),
    "optimistic_submission": pa.string(),
}


def convert(src: Path, dst: Path) -> int:
    if dst.exists():
        print(f"exists, skipping: {dst}")
        return pq.ParquetFile(dst).metadata.num_rows
    tmp = dst.with_suffix(".parquet.part")
    n = 0
    with zipfile.ZipFile(src) as z:
        names = [x for x in z.namelist() if x.endswith(".csv")]
        assert len(names) == 1, names
        with z.open(names[0]) as f:
            reader = pcsv.open_csv(
                f,
                read_options=pcsv.ReadOptions(block_size=64 << 20),
                convert_options=pcsv.ConvertOptions(
                    column_types=COLUMN_TYPES, strings_can_be_null=True
                ),
            )
            writer = None
            for batch in reader:
                if writer is None:
                    writer = pq.ParquetWriter(tmp, batch.schema, compression="zstd")
                writer.write_batch(batch)
                n += batch.num_rows
            writer.close()
    tmp.rename(dst)
    print(f"{src.name}: {n} rows -> {dst}")
    return n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", default="data/bids/raw")
    ap.add_argument("--days", nargs="+", required=True)
    ap.add_argument("--kinds", nargs="+", default=["all", "top"])
    ap.add_argument("--summary", default="data/bids/archive_files.csv")
    args = ap.parse_args()
    raw = Path(args.raw)
    out = raw / "parquet"
    out.mkdir(exist_ok=True)
    rows = []
    for day in args.days:
        for kind in args.kinds:
            src = raw / f"{day}_{kind}.csv.zip"
            n = convert(src, out / f"{day}_{kind}.parquet")
            rows.append(f"{day},{kind},{src.stat().st_size},{n}")
    with open(args.summary, "w") as f:
        f.write("day,kind,zip_bytes,rows\n" + "\n".join(rows) + "\n")
    print(open(args.summary).read())


if __name__ == "__main__":
    main()
