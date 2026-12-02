# ePBS bid channel: MEV-Boost bid data and analysis

This repository holds the derived MEV-Boost bid datasets and the analysis and
plotting code behind the capital-barrier and suppression-gap results of the
paper. The sample is one week of Ethereum mainnet MEV-Boost bids,
2026-11-12 to 2026-11-18 (UTC), from the relayscan bid archive and the relays'
public Data APIs.

## Layout

```
scripts/          Data pipeline: download, convert, label, analyze
plots/            Plotting scripts for the paper's data figures (pubstyle.py: shared style)
data/bids/        Derived CSVs written by the pipeline (every number the plots read)
figures/security/ The figures as included in the paper
```

| Figure | Plotting script | Input |
| --- | --- | --- |
| Share of entity-slot observations in which free balance is too small, per ePBS rule | `plots/security/plot_capital_barrier.py` | `d0_binding_grid.csv` |
| Free balance the ten largest entities need under the bid limit | `plots/security/plot_capital_entities.py` | `d0_bidlimit_top_entities.csv`, `builder_shares.csv` |
| Improving-bid arrival time per builder entity | `plots/security/plot_arrival_entities.py` | `arrival_by_entity.csv`, `arrival_by_entity_hist.csv` |
| Balance $s$ for the value cap, including the consecutive-win float, against the replenishment lag | `plots/security/plot_consecutive_float.py` | `d0_collateral_top_entities.csv` |
| Share of proposer revenue lost to suppression | `plots/security/plot_suppression_gap.py` | `suppression_gap_curve.csv` |

## Requirements

Python 3.11 or later with `duckdb`, `pandas`, `numpy`, `pyarrow`, `tabulate`
and `matplotlib` (`pip install -r requirements.txt`). The commands below use
[uv](https://docs.astral.sh/uv/) and need no environment setup.

## Regenerating the figures

The plotting scripts read only the committed CSVs:

```bash
for p in plots/security/plot_*.py; do
  uv run --no-project --with pandas --with numpy --with matplotlib python -I "$p"
done
```

## Regenerating the CSVs

The raw downloads (about 38 GB after conversion to Parquet) are not included.
`data/bids/raw/` receives them. Run from the repository root, in this order:

```bash
DAYS="2026-11-12 2026-11-13 2026-11-14 2026-11-15 2026-11-16 2026-11-17 2026-11-18"
UV="uv run --no-project --with duckdb --with pandas --with numpy --with pyarrow --with tabulate python -I"

$UV scripts/bids_fetch.py            --days $DAYS   # bid archive + delivered payloads per relay
$UV scripts/bids_to_parquet.py       --days $DAYS   # archive CSV zips -> Parquet
$UV scripts/bids_entities.py         --days $DAYS   # builder pubkey -> builder entity
$UV scripts/bids_analyze.py          --days $DAYS   # bid statistics and capital-rule checks
$UV scripts/bids_arrival_by_entity.py --days $DAYS  # arrival time per entity
$UV scripts/bids_coverage_check.py   --days $DAYS   # relay Data API on 300 random slots (seed 7732)
$UV scripts/bids_census.py           --days $DAYS   # complete bid sets on the same slots
$UV scripts/bids_suppression_gap.py  --days $DAYS   # proposer revenue lost to suppression
```

Each script documents its inputs, outputs and definitions in its module
docstring. Downloaded files are parsed as data only (JSON, CSV, Parquet) and
never executed.

## Pending material

The client-audit notes, the devnet configuration, the trial logs and
statistics scripts, and the bid-construction and gossip-injection tooling are
added to this repository after the coordinated-disclosure period ends on
28 December 2026.

## License

MIT, see `LICENSE`.
